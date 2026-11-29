"""Palvelukerros: yhdistää tuonnin, markkinadatan ja laskennan.

Käyttöliittymä puhuu vain tälle luokalle. Kaikki raskas työ (verkkohaku,
aikasarjan rakennus) tehdään :meth:`PortfolioService.load`-kutsussa, jonka UI
ajaa taustasäikeessä.
"""

from __future__ import annotations

import hashlib
import queue
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from . import (
    autoticker,
    background,
    benchmarks,
    dividends,
    forward_dividends,
    fund_navs,
    fundamentals,
    importdir,
    kinds,
    storage,
    targets,
)
from .config import DB_PATH, Settings
from .engine import build_state, ensure_instruments
from .instruments import Registry
from .journal import Journal
from .live import LiveQuotes, fetch_intraday, fetch_live
from .market import FetchPlan, MarketData, latest_expected_close
from .marks import AUTOTICKER, Marks
from .models import PortfolioState, Transaction, tx_sort_key
from .nasdaq import NasdaqShares
from .nordnet import Unrecognized, find_unrecognized, load_many
from .performance import Performance
from .prices import PriceLookup
from .pricestore import PriceStore
from .targets import FetchTargets

#: Esiavauksen kesto (s), jota pidempään kestänyt epäonnistuminen ei saa
#: uutta yritystä: se oli aikakatkaisu eikä hetkellinen yhteysvirhe.
_NORDNET_RETRY_MAX_WAIT = 5.0


class _NordnetJob:
    """Nordnet-haku kahdessa osassa samassa taustasäikeessä: istunto
    avataan heti, haettavat rahastot annetaan myöhemmin (:meth:`send`).

    Lataus antaa rahastot aina tai perii työn (:meth:`cancel`, ks.
    :class:`salkku.background.Jobs`), myös kaatuessaan, joten säie ei jää
    odottamaan eikä istunto auki. Jos esiavaus epäonnistui, rahastot
    haetaan omalla istunnolla: hetkellinen katko latauksen alussa ei estä
    hakua, kun verkko on jo palannut. Aikakatkaisun (yli
    :data:`_NORDNET_RETRY_MAX_WAIT`) jälkeen ei yritetä uudelleen, ettei
    lataus odota kahta aikakatkaisua."""

    def __init__(self, nordnet_funds) -> None:
        self._targets: queue.Queue = queue.Queue(maxsize=1)
        self._job = background.Task(self._run, nordnet_funds, name="nordnet")

    def _run(self, nf):
        started = time.monotonic()
        session, warnings = nf.open_session()
        failed_slowly = time.monotonic() - started >= _NORDNET_RETRY_MAX_WAIT
        targets = self._targets.get()
        if session is not None:
            # Peruttu tai tyhjä lista: haku vain sulkee istunnon.
            return nf.fetch_fund_navs(targets or {}, session=session)
        if not targets:
            return {}, []
        if failed_slowly:
            # Aikakatkaisu: Nordnet ei vastaa, eikä toinen yhtä pitkä odotus
            # todennäköisesti auta — lataus ei saa jumittaa kahta kertaa.
            return {}, warnings
        return nf.fetch_fund_navs(targets)            # uusi yritys omalla istunnolla

    def send(self, targets: dict[str, str]) -> None:
        self._targets.put(targets)

    def result(self):
        return self._job.result()

    def cancel(self) -> None:
        """Lataus kaatui ennen :meth:`send`iä: istunto suljetaan heti.
        Lähetyksen jälkeen ei tee mitään."""
        try:
            self._targets.put_nowait(None)
        except queue.Full:
            pass                      # rahastot jo annettu


@dataclass
class _Fetched:
    """Verkkohakuvaiheen tulos laskennalle (:meth:`PortfolioService._compute`)."""
    start: date
    as_of: date
    plan: FetchPlan
    crypto_tickers: set[str]
    messages: list[str]
    fetched: int = 0
    used_network: bool = False
    live_fetched: bool = False
    funds: set[str] = field(default_factory=set)
    crypto_keys: set[str] = field(default_factory=set)
    company: dict = field(default_factory=dict)


class _Fetch:
    """Yksi latauksen taustahaku (ks. :meth:`PortfolioService._fetch_all`).
    Kaikilla sama elinkaari:

    1. :meth:`start` heti, rahasto- ja kryptolajeilla ennen päätöskursseja,
    2. :meth:`decide` päätöskurssien jälkeen, kun haku on tallentanut
       Yahoon ilmoittamat lajit (uusi instrumentti voi osoittautua
       rahastoksi tai kryptoksi),
    3. :meth:`request` aloittaa vasta nyt selvinneet haut,
    4. :meth:`save` kirjaa tulokset latauksen tulokseen tässä säikeessä.

    ``todo``: onko haettavaa (tilarivin "Haetaan …" -teksti, ``label``)."""

    label = ""

    @property
    def todo(self) -> bool:
        return False

    def start(self, jobs: background.Jobs, funds: set[str], crypto_keys: set[str]) -> None:
        pass

    def decide(self, funds: set[str], crypto_keys: set[str]) -> None:
        pass

    def request(self, jobs: background.Jobs) -> None:
        pass

    def save(self, out: _Fetched) -> None:
        pass


class _NavFetch(_Fetch):
    """Rahastojen arvot Nordnetista. Yahoon rahastoarvo (Morningstar-tunnus
    0P…) tulee usein päivien viiveellä, Nordnetilla jo seuraavana aamuna;
    Nordnet-lähteisille rahastoille tämä on ainoa markkinahinta.

    Istunto avataan heti, jos jokin rahasto on haettavissa nykyisellä
    kannalla (:meth:`start`). Haettavat rahastot päätetään vasta
    päätöskurssien jälkeen (:meth:`decide`), koska Yahoon tuore arvo voi
    poistaa tarpeen ja uuden instrumentin laji selviää vasta haussa."""

    label = "rahastojen arvot"

    def __init__(self, store: PriceStore, plan: FetchPlan, force: bool, open_insts):
        self.store, self.plan, self.force = store, plan, force
        self.open_insts = open_insts
        self.now = datetime.now()
        self.job: _NordnetJob | None = None
        self.wanted: dict[str, tuple[str, str]] = {}

    @property
    def todo(self) -> bool:
        return bool(self.wanted)

    def _wanted(self, funds) -> dict[str, tuple[str, str]]:
        wanted = targets.fund_targets(self.open_insts, funds)
        if not wanted:
            return {}
        return fund_navs.todo(self.store, wanted, self.plan.expected_for,
                              retry_stale=self.force, now=self.now)

    def start(self, jobs, funds, crypto_keys) -> None:
        if self._wanted(funds):
            self.job = jobs.adopt(_NordnetJob(_nordnet_funds()))

    def decide(self, funds, crypto_keys) -> None:
        self.wanted = self._wanted(funds)

    def request(self, jobs) -> None:
        if self.job is None and self.wanted:
            # Rahasto, jonka laji selvisi vasta päätöskurssihaussa.
            self.job = jobs.adopt(_NordnetJob(_nordnet_funds()))
        if self.job is not None:
            # Tyhjä lista vain sulkee esiavatun istunnon.
            self.job.send({isin: cur for isin, cur in self.wanted.values()})

    def save(self, out: _Fetched) -> None:
        if self.job is None or not self.wanted:
            return
        navs, warns = self.job.result()
        n = fund_navs.save(self.store, self.wanted, navs, self.plan.expected_for,
                           now=self.now)
        out.fetched += n
        out.used_network = out.used_network or bool(n)
        out.messages.extend(warns)


class _ForwardFetch(_Fetch):
    """Tulevat osingot (Osingot-välilehden "Tuleva") avoimille
    Yahoo-positioille, kerran per odotettu päätöskurssi (ks.
    :func:`forward_dividends.due`) — ei siis hakua viikonloppuisin.
    Ei riipu päätöskursseista, joten koko haku alkaa heti (:meth:`start`)."""

    label = "tulevat osingot"

    def __init__(self, store: PriceStore, yahoo_open, cutoff):
        self.store, self.yahoo_open, self.cutoff = store, yahoo_open, cutoff
        self.tickers: list[str] = []
        self.job = None

    @property
    def todo(self) -> bool:
        return bool(self.tickers)

    def start(self, jobs, funds, crypto_keys) -> None:
        tickers = sorted({inst.ticker for inst in self.yahoo_open})
        self.tickers = forward_dividends.due(self.store, tickers, self.cutoff)
        if self.tickers:
            self.job = jobs.start(forward_dividends.download, self.tickers)

    def save(self, out: _Fetched) -> None:
        if self.job is not None:
            out.messages.extend(forward_dividends.save(self.store, self.job.result()))


class _FundamentalsFetch(_Fetch):
    """Omistusnäkymän yhtiötiedot (tunnusluvut, raporttipäivä) kerran
    päivässä avoimille osakkeille (ei rahastoille eikä kryptoille).

    Osakelista arvioidaan heti (:meth:`start`) ja uudelleen päätöskurssien
    jälkeen (:meth:`decide`): Yahoon ilmoittama laji tallentuu vasta
    haussa, joten uusi instrumentti voi osoittautua rahastoksi tai
    kryptoksi."""

    label = "tunnusluvut"

    def __init__(self, store: PriceStore, yahoo_open):
        self.store, self.yahoo_open = store, yahoo_open
        self.early: list[str] = []
        self.late: list[str] = []
        self.equity: list[str] = []
        self.now: datetime | None = None
        self._jobs: list = []

    def _due(self, tickers: list[str]) -> list[str]:
        return fundamentals.due(self.store, tickers, date.today())

    def start(self, jobs, funds, crypto_keys) -> None:
        self.early = self._due(targets.equity_tickers(self.yahoo_open, funds, crypto_keys))
        self.now = datetime.now()
        if self.early:
            self._jobs.append(jobs.start(fundamentals.download, self.early))

    def decide(self, funds, crypto_keys) -> None:
        self.equity = targets.equity_tickers(self.yahoo_open, funds, crypto_keys)
        early = set(self.early)
        self.late = [t for t in self._due(self.equity) if t not in early]

    @property
    def todo(self) -> bool:
        return bool(self.early or self.late)

    def request(self, jobs) -> None:
        if self.late:
            self._jobs.append(jobs.start(fundamentals.download, self.late))

    def save(self, out: _Fetched) -> None:
        """Tallentaa haetut ja antaa osakkeiden tunnusluvut kannasta
        (``out.company``)."""
        equity = set(self.equity)
        for job in self._jobs:
            results = job.result()
            if results is not None:
                # Varhain haettu tunnus, joka osoittautui rahastoksi tai
                # kryptoksi, ei kuulu tunnuslukuihin: ei talleteta.
                results = [r for r in results if r[0] in equity]
            fundamentals.save(self.store, results, self.now)
        out.company = {t: f for t in self.equity
                       if (f := fundamentals.load(self.store, t)) is not None}


def _nordnet_funds():
    """Nordnetin rahastohaun moduuli (tuodaan vasta tarvittaessa)."""
    from . import nordnet_funds
    return nordnet_funds


def performance_for(state: PortfolioState) -> Performance:
    """Tuottolaskenta nykytilaan asti (päivänsisäisin kurssein, kun niitä
    on): kaikki kortit, Tuottojaksot, Yhteenveto ja XIRR samasta pisteestä."""
    if state.history_now and state.day is not None:
        return Performance(state.history_now, anchor=state.day.day,
                           day_adjust=state.day.nav_adjust)
    return Performance(state.history, as_of=state.price_asof)


@dataclass
class LoadResult:
    state: PortfolioState
    performance: Performance
    fetched_rows: int
    used_network: bool
    expected_close: date
    last_fetch: datetime | None
    #: Viimeisin päivä, jonka Nordnetin vienti kattaa.
    import_end: date | None = None
    #: Käsin syötettyjen tapahtumien määrä.
    manual_count: int = 0
    #: Rikkinäiset tai lukukelvottomat asetus-/kartta-/päiväkirjatiedostot
    #: (ks. :mod:`salkku.storage`) — käyttöliittymä näyttää nämä erikseen,
    #: koska ne vaativat käyttäjän toimia.
    storage_warnings: list[str] = field(default_factory=list)
    #: Haettiinko tällä latauksella päivänsisäisiä kursseja verkosta.
    live_fetched: bool = False
    #: Osingot-välilehden taulukot (:meth:`PortfolioService._dividend_tables`),
    #: laskettu latauksen yhteydessä taustasäikeessä.
    dividends: tuple | None = None
    #: Vientirivit, joita ohjelma ei tunnista (:func:`find_unrecognized`) —
    #: Tiedot-välilehti näyttää ne ja kehottaa rakentamaan tunnistuksen.
    unrecognized: list[Unrecognized] = field(default_factory=list)
    #: Kryptotunnukset (:meth:`salkku.targets.FetchTargets.crypto_tickers`) — Omistukset-
    #: taulukko näyttää niiden hinnat viidellä merkitsevällä numerolla.
    crypto_tickers: frozenset[str] = frozenset()
    #: Kryptot instrumenttiavaimina (:meth:`salkku.targets.FetchTargets.crypto_keys`) —
    #: myös suljetut positiot, joilla ei ole tunnusta näkymässä.
    crypto_keys: frozenset[str] = frozenset()
    #: Latauksen kurssihaku (vain muistissa): omistusnäkymä lukee
    #: arvopaperin kurssihistorian tästä ilman tietokantaa.
    prices: PriceLookup | None = None
    #: Instrumenttiavain -> laji suomeksi ("Osake", "Rahasto", …).
    kinds: dict[str, str] = field(default_factory=dict)
    #: Yahoo-tunnus -> yhtiön tunnusluvut (:mod:`salkku.fundamentals`).
    fundamentals: dict = field(default_factory=dict)
    #: Kuluvan vuoden vielä saamatta olevat osingot euroina
    #: (:func:`salkku.dividends.forward_estimates`, yhtiöavaimittain).
    dividend_forward: dict[str, float] = field(default_factory=dict)
    #: Instrumenttiavain -> Yahoon seuraava osinkotieto euroina:
    #: (irtoamispäivä, maksupäivä, vuosiosinko €/kpl, viimeisin osinko €/kpl).
    forward_info: dict[str, tuple] = field(default_factory=dict)

    def crypto_split(self) -> tuple[float, float]:
        """Kryptojen osuus omasta pääomasta: (nykyarvo, voitto/tappio) euroina.

        Voitto/tappio = avoimien kryptojen markkina-arvo − FIFO-hankinta-arvo
        (kuluineen) + realisoituneet myyntivoitot (myös suljetuista kryptoista)
        + osingot − verot. Kryptoja ei rahoiteta luotolla, joten niiden oma
        pääoma on pelkkä markkina-arvo."""
        keys = self.crypto_keys
        value = profit = 0.0
        for h in self.state.holdings:
            p = h.position
            if p.key in keys:
                value += h.market_value
                profit += h.gain + p.realized + p.dividends - p.taxes
        for p in self.state.closed:
            if p.key in keys:
                profit += p.realized + p.dividends - p.taxes
        return value, profit

    def holding_detail(self, key: str, ticker: str | None = None,
                       currency: str = "EUR"):
        """Arvopaperin tiedot omistusnäkymään (:func:`salkku.holding.holding_detail`)."""
        from .holding import holding_detail

        return holding_detail(
            self.state, self.prices, key, ticker, currency,
            performance=self.performance,
            dividend_forward=self.dividend_forward.get(
                self.prices.registry.dividend_key(key), 0.0),
            forward_info=self.forward_info.get(key),
            company=self.fundamentals.get(ticker) if ticker else None,
            eur_rate=self.prices.eur_per_unit(key, self.state.as_of),
        )


class PortfolioService:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or Settings.load()
        self.registry = Registry.load()
        self.store = PriceStore()
        #: Kertamuunnos: splittioikaistut kurssit toteutuneiksi (ks.
        #: salkku.splits). Kanta kopioidaan ensin varmuuskopioksi.
        self.store.realize_split_history(
            backup=DB_PATH.with_name(DB_PATH.name + ".ennen-toteutuneita-kursseja"))
        self.market = MarketData(self.store, self.settings, exchange=NasdaqShares())
        self.journal = Journal.load()
        #: Päivänsisäiset kurssit muistissa (ei koskaan kurssivarastoon).
        self.live = LiveQuotes()
        self.transactions: list[Transaction] = []
        #: Viimeisin päivä, jonka tapahtumavienti kattaa.
        self.import_end: date | None = None
        #: Tiedostokohtainen erittely: (polku, rivejä, uusia rivejä).
        self.import_detail: list[tuple[Path, int, int]] = []
        #: Tällä latauksella näytettävien ilmoitusten avaimet (_new_notices).
        self._pending_notices: list[str] = []

    def reload_registry_if_changed(self) -> None:
        """Lue instrumenttikartta uudelleen, jos sitä on muokattu levyllä
        (käsin tai toisella koneella synkronoituna) tämän käynnistyksen aikana.

        Kutsutaan jokaisen latauksen alussa ja ennen kuin käyttöliittymä
        muuttaa karttaa — muuten muistissa oleva vanha versio tallentuisi
        muokkausten päälle. Levyn versio voittaa: tallentamatta jäänyt oma
        muutos (tallennus epäonnistui ja tiedostoa on sen jälkeen muokattu)
        jää pois, ja se kerrotaan tallennuksen epäonnistuessa."""
        if self.registry.changed_on_disk():
            self.registry = Registry.load(self.registry.path)

    # ------------------------------------------------------------ lataus

    def load(self, progress=None, force_network: bool = False,
             live: bool = False) -> LoadResult:
        """Lue tapahtumat, hae puuttuvat päätöskurssit ja laske salkku.

        ``live``: hae myös päivänsisäiset kurssit (käynnistys, F5, ajastettu
        päivitys). Ilman sitä käytetään aiemmin haettuja, jos niitä on.

        Neljä vaihetta: tapahtumat (:meth:`_read_transactions`), instrumentit
        (:meth:`_prepare_instruments`), verkkohaut (:meth:`_fetch`) ja
        laskenta (:meth:`_compute`). Verkkohaut tehdään taustalla, tulokset
        kirjataan tässä säikeessä (:mod:`salkku.background`)."""
        def say(msg: str) -> None:
            if progress:
                progress(msg)

        messages, unrecognized = self._read_transactions(say)
        held, open_insts = self._prepare_instruments(say, force_network, messages)
        fetched = self._fetch(say, force_network, live, held, open_insts, messages)
        return self._compute(say, fetched, unrecognized)

    def _read_transactions(self, say) -> tuple[list[str], list[Unrecognized]]:
        """Vaihe 1: viennit ja omat kirjaukset ``self.transactions``iin.
        Palauttaa (ilmoitukset, tunnistamattomat vientirivit)."""
        say("Luetaan tapahtumia…")
        sources = self.import_sources()
        if not sources:
            raise FileNotFoundError(
                f"Tapahtumavientiä ei löydy.\n\nViennit luetaan kansiosta "
                f"{importdir.IMPORT_DIR}\n\nTuo vienti painikkeesta 'Tuo vienti'."
            )
        notices: list[str] = []
        unrecognized: list[Unrecognized] = []
        imported, self.import_detail, import_errors = load_many(
            sources, self.settings.internal_flow_pattern, notices, unrecognized
        )
        import_errors += self._new_notices(notices)
        unrecognized += find_unrecognized(imported)
        if not imported:
            raise ValueError("Tapahtumaviennistä ei löytynyt yhtään tapahtumaa.")
        # Kirjauspäivän maksimi, ei kauppapäivän (imported on lajiteltu
        # kauppapäivän mukaan, joten viimeinen rivi ei välttämättä ole se jolla
        # on myöhäisin kirjauspäivä). Osingolla kauppapäivä (irtoamispäivä) voi
        # olla viikkoja kirjauspäivää aiempi, jolloin kauppapäivän maksimi
        # aliarvioisi kuinka pitkälle vienti oikeasti kattaa — tämä vaikuttaa
        # myös Omat tapahtumat -ikkunan tietoon viennin kattavuudesta.
        self.import_end = max(t.booked for t in imported)

        # Omat kirjaukset yhdistetään vientiin vasta tässä; vientitiedostoa
        # ei koskaan muokata.
        self.journal = Journal.load()
        self.reload_registry_if_changed()
        self.transactions = sorted(
            imported + self.journal.transactions(), key=tx_sort_key
        )

        messages = list(import_errors)
        if len(sources) > 1:
            messages.append(
                f"{len(sources)} tapahtumavientiä yhdistetty, "
                f"{len(imported)} eri tapahtumaa."
            )
        return messages, unrecognized

    def _prepare_instruments(self, say, force_network: bool, messages: list[str]):
        """Vaihe 2: instrumentit ja hintalähteet uusille omistuksille.
        Palauttaa (omistusjaksot, avoimet instrumentit)."""
        # Samat instrumentit kuin laskennassa (build_state), myös pelkällä
        # arvopaperisiirrolla tulleet — muuten ne puuttuisivat alla
        # hintalähteen hausta, kurssitarpeesta ja päivän kursseista.
        ensure_instruments(self.transactions, self.registry)

        # Omistusjaksot lasketaan kerran (koko tapahtumahistorian läpikäynti)
        # ja jaetaan alla oleville vaiheille. Instrumenttiolio on sama kuin
        # rekisterissä, joten autotickerin muutokset näkyvät myöhemmille
        # vaiheille.
        held = targets.held_span(self.transactions)
        open_insts = [inst for key, (since, until) in held.items()
                      if until is None and (inst := self.registry.get(key))]

        # Uusille omistuksille hintalähde automaattisesti (Yahoo ISINillä,
        # varmistettuna kauppahintoja vasten; muuten Nordnetin rahastoarvo).
        # Kerran per odotettu päätöskurssipäivä, F5 yrittää aina.
        if not self.settings.is_offline:
            expected = latest_expected_close(datetime.now(), self.market.cutoff)
            marks = Marks(self.store)
            candidates = [
                inst for inst in open_insts
                if autoticker.is_candidate(inst)
                and (force_network or not marks.done_for(AUTOTICKER, inst.key, expected))
            ]
            if candidates:
                say(f"Etsitään hintalähdettä uusille instrumenteille ({len(candidates)} kpl)…")
                answered: set[str] = set()
                messages.extend(autoticker.resolve(
                    candidates, self.transactions, date.today(), answered=answered))
                # Vain lopullinen vastaus merkitään: verkkokatkon jälkeen
                # seuraava lataus (myös ajastettu) yrittää uudelleen.
                for key in answered:
                    marks.mark(AUTOTICKER, key, expected)
        self._save_registry(messages)
        return held, open_insts

    def _save_registry(self, messages: list[str]) -> None:
        try:
            self.registry.save()
        except OSError as exc:
            # Kartta on muistissa ajan tasalla; tallennus onnistuu seuraavalla
            # kerralla. Ei syy kaataa koko latausta. (Toisen ohjelman lukitsema
            # tiedosto ei ole virhe: tallennus odottaa, ks. salkku.storage.)
            messages.append(
                f"Instrumenttikarttaa ei voitu tallentaa: {exc.strerror or exc}")

    def _fetch(self, say, force_network: bool, live: bool, held, open_insts,
               messages: list[str]) -> _Fetched:
        """Vaihe 3: verkkohaut. Toisistaan riippumattomat haut alkavat heti
        taustalla; päätöskurssit haetaan tässä säikeessä. Kaikki tulokset
        kirjataan kantaan tässä säikeessä. Jos jokin kaatuu, odottamaan
        jäänyt Nordnet-istunto suljetaan heti (:class:`background.Jobs`)."""
        with background.Jobs() as jobs:
            return self._fetch_all(jobs, say, force_network, live, held,
                                   open_insts, messages)

    def _fetch_all(self, jobs: background.Jobs, say, force_network: bool, live: bool,
                   held, open_insts, messages: list[str]) -> _Fetched:
        as_of = max(date.today(), self.transactions[-1].date)
        # Salkun historia alkaa ensimmäisestä tapahtumasta: sitä ennen salkku oli
        # tyhjä, eivätkä tyhjät päivät kerro mitään. Päivä luetaan aina datasta,
        # jotta uuden viennin tuominen tai vanhemman historian lisääminen siirtää
        # aloituksen itsestään oikeaan kohtaan.
        start = self.transactions[0].date

        say("Selvitetään kurssitarve…")
        pick = self.fetch_targets
        tickers = pick.needing_data(start, as_of, force_network, held)
        # force_network (F5 / "Päivitä kurssit") ohittaa myös market.plan()in
        # oman "jo yritetty tälle päivälle" -eston — muuten painike ei
        # toimisi kuten README lupaa, jos yksittäisen instrumentin kurssi
        # ilmestyy Yahooon vasta odotetun päätöskurssipäivän aikana.
        crypto = pick.crypto_tickers(tickers)
        plan = self.market.plan(tickers, retry_stale=force_network,
                                late_close=pick.late_close_tickers(tickers),
                                round_the_clock=crypto)
        out = _Fetched(start=start, as_of=as_of, plan=plan, crypto_tickers=crypto,
                       messages=messages)
        online = not self.settings.is_offline
        yahoo_open = [inst for inst in open_insts if inst.yahoo_ticker]

        # --- Taustalla heti: haut, jotka eivät tarvitse päätöskursseja.
        live_job = (jobs.start(fetch_live, pick.live_tickers(open_insts))
                    if live and online else None)
        # Rahasto- ja kryptolajit ennen päätöskursseja: Yahoon ilmoittama laji
        # tallentuu vasta haussa, joten ne lasketaan alla uudelleen.
        # Offline-tilassa näitä ei haeta lainkaan.
        fetches: list[_Fetch] = [
            _NavFetch(self.store, plan, force_network, open_insts),
            _ForwardFetch(self.store, yahoo_open, self.market.cutoff),
            _FundamentalsFetch(self.store, yahoo_open),
        ] if online else []
        funds, crypto_keys = pick.fund_keys(), pick.crypto_keys()
        for fetch in fetches:
            fetch.start(jobs, funds, crypto_keys)

        # --- Päätöskurssit ja päivän kurssit tässä säikeessä.
        self._fetch_closes(say, out)
        if live_job is not None:
            say("Haetaan päivän kurssit…")
            quotes, warns = live_job.result()
            self.live.merge(quotes)
            self._store_live_meta(quotes)
            out.messages.extend(warns)
            out.live_fetched = bool(quotes)
            # Verkkoa ei saa väittää käytetyksi, jos mitään ei saatu.
            out.used_network = out.used_network or out.live_fetched

        # Haku tallettaa Yahoon ilmoittaman noteerausvaluutan; se voittaa
        # instrumenttikartan valuutan. Uusi valuutta (korjattu omistus tai
        # ensi kertaa haettu vertailuindeksi) tarvitsee valuuttakurssin heti,
        # muuten arvo luettaisiin euroina 1:1 seuraavaan lataukseen asti.
        currency_messages = self._sync_currencies()
        if currency_messages:
            out.messages.extend(currency_messages)
            self._save_registry(out.messages)
        n, warns = self._fetch_new_fx(start, as_of, force_network, held, tickers)
        out.used_network = out.used_network or bool(n)
        out.fetched += n
        out.messages.extend(warns)

        # --- Haut, jotka riippuvat juuri haetuista päätöskursseista: lajit
        # uudelleen nyt, kun haku on tallentanut Yahoon ilmoittamat lajit;
        # samat joukot laskennalle.
        out.funds, out.crypto_keys = pick.fund_keys(), pick.crypto_keys()
        for fetch in fetches:
            fetch.decide(out.funds, out.crypto_keys)
        wanted = [fetch.label for fetch in fetches if fetch.todo]
        if wanted:
            say(f"Haetaan {', '.join(wanted)}…")
        for fetch in fetches:
            fetch.request(jobs)

        # --- Tulokset kantaan tässä säikeessä.
        for fetch in fetches:
            fetch.save(out)
        return out

    def _fetch_closes(self, say, out: _Fetched) -> None:
        """Puuttuvat päätöskurssit (``out.plan``) kantaan tässä säikeessä."""
        plan = out.plan
        if not plan.needs_network:
            # Koskee vain päätöskursseja: päivän kurssit, valuuttakurssit ja
            # rahastojen arvot haetaan alla silti verkosta, joten "ei
            # verkkohakua" olisi väärin.
            out.messages.append(
                f"Päätöskurssit jo ajan tasalla ({plan.expected:%d.%m.%Y}) — "
                f"niitä ei tarvinnut hakea."
            )
            return
        if not self.settings.is_offline:
            say(f"Haetaan kurssit ({len(plan.needed)} kpl)…")

        def prog(i: int, n: int, t: str) -> None:
            say(f"Haetaan kurssit {i}/{n}: {t}")

        # Offline-tilassa fetch() ei mene verkkoon vaan palauttaa vain
        # ilmoituksen (0 riviä).
        n, warns = self.market.fetch(plan, progress=prog,
                                     exchange_ids=self.fetch_targets.exchange_ids())
        out.fetched += n
        out.messages.extend(warns)
        # Verkkoa ei saa väittää käytetyksi, jos mitään ei saatu (Yahoo ei
        # vastannut, offline): silloin näkyvät luvut ovat välimuistista.
        out.used_network = out.used_network or bool(n)

    def _compute(self, say, f: _Fetched, unrecognized: list[Unrecognized]) -> LoadResult:
        """Vaihe 4: salkun laskenta kannan kursseista (ei verkkoa)."""
        say("Lasketaan salkun tilanne…")
        # Yksi kurssihaku koko laskennalle: omistukset, vertailuindeksit ja
        # osingot lukevat samat sarjat, joten ne luetaan kannasta kerran.
        prices = self._price_lookup()
        state = build_state(self.transactions, self.registry, self.store, f.start,
                            f.as_of, self.settings.base_currency,
                            quotes=self.live.quotes, expected_close=f.plan.expected,
                            prices=prices, nav_lag=f.funds,
                            round_the_clock=f.crypto_keys)
        storage_warnings = storage.drain_warnings()
        # Latauksen ilmoitukset näytetään salkun huomautuksina (Tiedot-välilehti).
        state.warnings.extend(storage_warnings + f.messages)
        benchmarks.attach(state, self.settings.benchmarks, self.store,
                          self.registry, self.live, f.start, prices)
        say("Lasketaan osingot…")
        forward = dividends.forward_estimates(
            state, self.store, self.registry, prices, self.transactions, state.as_of)
        dividend_grids = self._dividend_tables(state, prices, forward)
        # Vasta nyt: kaatunut lataus ei näyttänyt ilmoituksia, joten ne
        # näytetään seuraavalla kerralla uudelleen.
        self._mark_notices_shown()

        return LoadResult(
            state=state,
            performance=performance_for(state),
            live_fetched=f.live_fetched,
            dividends=dividend_grids,
            fetched_rows=f.fetched,
            used_network=f.used_network,
            expected_close=f.plan.expected,
            last_fetch=self.market.last_fetch(),
            import_end=self.import_end,
            manual_count=len(self.journal),
            storage_warnings=storage_warnings,
            unrecognized=unrecognized,
            crypto_tickers=frozenset(f.crypto_tickers),
            crypto_keys=frozenset(f.crypto_keys),
            prices=prices,
            kinds=self.fetch_targets.kind_names(),
            fundamentals=f.company,
            dividend_forward=forward.estimates,
            forward_info=forward.info,
        )

    # ------------------------------------------------------------ tuonti

    def import_sources(self) -> list[Path]:
        """Luettavat viennit (:func:`salkku.importdir.import_sources`)."""
        return importdir.import_sources()

    def import_files(self, paths: list[Path]) -> tuple[list[Path], list[str]]:
        """Kopioi viennit tuontikansioon (:func:`salkku.importdir.import_files`)."""
        return importdir.import_files(paths)

    # ------------------------------------------------------------ apurit

    @property
    def fetch_targets(self) -> FetchTargets:
        """Haettavien tunnusten valinta nykytilasta (:mod:`salkku.targets`).
        Rakennetaan joka kerta: instrumenttikartta voi latautua uudelleen
        (:meth:`reload_registry_if_changed`)."""
        return FetchTargets(self.registry, self.market, self.settings)

    def _sync_currencies(self) -> list[str]:
        """Korjaa Yahoo-lähteisten instrumenttien valuutta Yahoon ilmoittamaksi.

        Instrumenttikartan valuutta on peräisin käyttäjältä, tunnushausta tai
        aiemman version arvauksesta tunnuksen päätteestä; Yahoon kurssihaun
        meta on varma tieto siitä, missä valuutassa talletetut kurssit ovat."""
        messages = []
        pick = self.fetch_targets
        for inst in self.registry.items.values():
            if not inst.yahoo_ticker:
                continue
            cur = pick.quote_currency(inst.yahoo_ticker)
            if cur and cur != inst.currency:
                messages.append(f"{inst.name}: noteerausvaluutta korjattu Yahoon "
                                f"mukaan ({inst.currency} → {cur}).")
                inst.currency = cur
        return messages

    def _fetch_new_fx(self, start: date, as_of: date, force: bool,
                      held, planned) -> tuple[int, list[str]]:
        """Hae valuuttakurssit valuutoille, jotka selvisivät vasta juuri
        tehdyssä haussa (uusi tunnus tai korjattu valuutta)."""
        wanted = self.fetch_targets.needing_data(start, as_of, force, held)
        new = {t: d for t, d in wanted.items() if kinds.is_fx_ticker(t) and t not in planned}
        if not new or self.settings.is_offline:
            return 0, []
        plan = self.market.plan(new, retry_stale=force)
        return self.market.fetch(plan) if plan.needs_network else (0, [])

    def _new_notices(self, notices: list[str]) -> list[str]:
        """Ilmoitukset, joita ei ole vielä näytetty (esim. Nordnetin korjaama
        vientirivi): sama ilmoitus näytetään kerran, ei joka latauksella.
        Muisti on kurssivaraston meta-taulussa (``notice:<tiiviste>``).

        Näytetyksi merkitään vasta onnistuneen latauksen lopussa
        (:meth:`_mark_notices_shown`): jos lataus kaatuu, ilmoitus ei päätynyt
        käyttäjälle, ja se näytetään seuraavalla latauksella."""
        out = []
        self._pending_notices = []
        for msg in notices:
            key = "notice:" + hashlib.sha1(msg.encode("utf-8")).hexdigest()
            if self.store.get_meta(key) is None:
                out.append(msg)
                self._pending_notices.append(key)
        return out

    def _mark_notices_shown(self) -> None:
        """Merkitse :meth:`_new_notices`in palauttamat ilmoitukset näytetyiksi."""
        for key in self._pending_notices:
            self.store.set_meta(key, date.today().isoformat())
        self._pending_notices = []

    def intraday(self, key: str, crypto: bool = False) -> list | None:
        """Omistusnäkymän "1 pv" -käyrän palkit noteerausvaluutassa
        (:func:`salkku.live.fetch_intraday`). None: ei haeta (offline-tila
        tai ei Yahoo-tunnusta). Kutsutaan taustasäikeestä: ei koske kantaan."""
        inst = self.registry.get(key)
        if self.settings.is_offline or inst is None or not inst.yahoo_ticker:
            return None
        return fetch_intraday(inst.yahoo_ticker, crypto)

    def _store_live_meta(self, quotes) -> None:
        """Talleta päivänsisäisen haun noteeraustiedot (valuutta,
        aikavyöhyke, laji) kuten päätöskurssihaku tekee — vain metatietoa.
        Päätöskurssihaku ohittaa ajan tasalla olevat tunnukset, joten ilman
        tätä niiden valuutta tarkistuisi vasta seuraavana kauppapäivänä."""
        for ticker, q in quotes.items():
            info = q.info()
            if info is not None and info.currency:
                self.market.save_quote_info(ticker, info)

    def _price_lookup(self) -> PriceLookup:
        """Kurssihaku omistuksille ja vertailuindekseille. Rakennetaan vasta
        kun instrumenttirekisteri ja valuutat ovat lopullisia (ks. load):
        tapahtumien instrumentit on lisätty rekisteriin jo latauksen
        vaiheessa 2 (:meth:`_prepare_instruments`)."""
        fetch_targets = self.fetch_targets
        return PriceLookup(
            self.registry, self.store, self.transactions, self.settings.base_currency,
            extra={code: fetch_targets.benchmark_currency(code)
                   for code in self.settings.benchmarks},
        )

    # ------------------------------------------------------------ osingot

    def _dividend_tables(self, state: PortfolioState, prices: PriceLookup,
                         forward: dividends.ForwardDividends,
                         ) -> tuple[dividends.Grid, dividends.Grid]:
        """(toteutunut historia — aiemmat vuodet, kuluva vuosi: toteutunut + arvio).

        ``prices`` ja ``forward``: latauksen kurssihaku ja tulevat osingot."""
        # Kalenteripäivä, ei viimeisin kurssipäivä: vuodenvaihteessa
        # (1.–2.1.) viimeisin kurssi on vielä edellisen vuoden puolella, ja
        # kuluvaksi vuodeksi tulisi edellinen vuosi — eri vuosi kuin
        # Vuoden alusta -jaksolla.
        as_of = state.as_of
        history = dividends.build_history_grid(self.transactions, as_of, self.registry)
        current_year = dividends.build_current_year_grid(
            state, self.store, self.registry, prices, self.transactions, as_of, forward
        )
        return history, current_year

    def benchmark_name(self, code: str) -> str:
        return self.settings.benchmarks.get(code, code)

    def close(self) -> None:
        self.store.close()
