"""Markkinadatan haku (yfinance) ja verkkohaun tarpeellisuuden päättely.

Sääntö: päivän päätöskurssi katsotaan saatavaksi vasta klo 19:00 jälkeen
(ma–pe). Ennen sitä — ja aina viikonloppuisin — viimeisin *odotettu*
päätöskurssipäivä on edellinen pörssipäivä. Jos välimuistissa on jo tuon
päivän kurssi, verkkohakua ei tehdä lainkaan.

Pyhäpäivien varalta pidetään kirjaa siitä, mille odotetulle päivälle haku on jo
yritetty: jos pörssi oli kiinni, uutta hakua ei yritetä joka käynnistyksellä.

Yhdysvalloissa noteeratuille tunnuksille (``late_close``) raja on myöhäisempi,
:data:`~salkku.config.US_CLOSE_CUTOFF`: niiden pörssi on klo 19 vielä auki.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from . import background, kinds
from .config import NASDAQ_INDEXES, US_CLOSE_CURRENCIES, US_CLOSE_CUTOFF, Settings
from .marks import (
    EMPTY_STREAK,
    NASDAQ_ORDERBOOK,
    OPEN_ROW,
    PROBED_FROM,
    TRIED,
    UTC_ROWS,
    UTC_TRIED,
    Marks,
)
from .pricestore import EXCHANGE, PriceStore
from .splits import realize_rows, split_factor
from .weekdays import is_weekend, last_weekday, previous_business_day
from .yahoo import limited

#: Pörssin ja talletetun kurssin suurin ero, jolla ankkuripäivä täsmää.
EXCHANGE_TOLERANCE = 0.001

#: Kuinka monta tunnusta haetaan yhtä aikaa. Verkkohaku on I/O-sidonnainen
#: (GIL vapautuu odotuksen ajaksi), joten rinnakkaisuus nopeuttaa hakua
#: moninkertaisesti ilman lisäriskiä paitsi Yahoon mahdollisesta
#: rajoittamisesta (havaittu empiirisesti turvalliseksi: 20 tunnusta 8
#: säikeellä ~9x nopeammin kuin peräkkäin, ei virheitä).
FETCH_WORKERS = 8


#: Yahoon alayksikkövaluutat: hinnat pennejä tai sentteinä (Lontoo GBp/GBX,
#: Johannesburg ZAc, Tel Aviv ILA, Kuwait KWF = 1/1000 KWD). Niitä ei tueta,
#: koska euroistus kertoisi hinnan sadalla tai tuhannella. :func:`is_minor_unit`
#: kattaa myös tuntemattomat pienikirjaimiset koodit.
MINOR_UNIT_CURRENCIES = frozenset({"GBp", "GBX", "ZAc", "ZAX", "ILA", "ILa", "KWF"})

#: Eurooppalaiset valuutat: niissä noteerattu indeksi ei sulkeudu Suomen
#: illalla, vaikka Yahoo ilmoittaisi sille New Yorkin aikavyöhykkeen.
_EUROPEAN_CURRENCIES = frozenset({
    "EUR", "SEK", "DKK", "NOK", "ISK", "CHF", "GBP", "PLN", "CZK", "HUF",
})


def is_minor_unit(currency: str) -> bool:
    """Onko Yahoon ilmoittama valuutta alayksikkö (pennit, sentit)?

    Kirjainkoko on merkitsevä: ``GBp`` on penni, ``GBP`` punta."""
    return currency in MINOR_UNIT_CURRENCIES or currency != currency.upper()


def minor_unit_message(ticker: str, currency: str) -> str:
    return (f"{ticker}: Yahoo noteeraa tunnuksen alayksikössä ({currency}, esim. "
            f"pennit) — sitä ei tueta. Käytä toisen pörssin noteerausta tai jätä "
            f"tunnus tyhjäksi.")


@dataclass(frozen=True)
class QuoteInfo:
    """Yahoon ilmoittamat noteeraustiedot (``history()``-vastauksen meta).

    Noteerausvaluutta luetaan aina tästä — sitä ei arvata tunnuksen päätteestä."""

    currency: str | None = None
    #: Pörssin aikavyöhyke, esim. ``Europe/Helsinki``. Huom: Yahoo ilmoittaa
    #: osalle Pohjoismaiden indekseistä ``America/New_York``.
    timezone: str | None = None
    #: ``EQUITY``, ``ETF``, ``MUTUALFUND``, ``INDEX``, ``CURRENCY``…
    kind: str | None = None

    def to_json(self) -> str:
        return json.dumps({"currency": self.currency, "timezone": self.timezone,
                           "kind": self.kind})

    @classmethod
    def from_json(cls, raw: str | None) -> QuoteInfo | None:
        if not raw:
            return None
        try:
            d = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(d, dict):
            return None
        return cls(**{k: d.get(k) if isinstance(d.get(k), str) else None
                      for k in ("currency", "timezone", "kind")})

    @classmethod
    def from_meta(cls, meta) -> QuoteInfo | None:
        if not isinstance(meta, dict):
            return None
        cur, tz, kind = (meta.get("currency"), meta.get("exchangeTimezoneName"),
                         meta.get("instrumentType"))
        info = cls(
            currency=cur.strip() if isinstance(cur, str) and cur.strip() else None,
            timezone=tz if isinstance(tz, str) and tz else None,
            kind=kind if isinstance(kind, str) and kind else None,
        )
        return info if info.currency or info.timezone else None

    @property
    def late_close(self) -> bool | None:
        """Sulkeutuuko pörssi vasta Suomen illalla (ks. ``US_CLOSE_CUTOFF``)?
        None, jos tiedot eivät riitä päättelyyn.

        Amerikkojen pörssit päätellään aikavyöhykkeestä. Yahoo antaa osalle
        Pohjoismaiden indekseistä (^OMXHGI, ^OMXS30, ^OMXC25) New Yorkin
        vyöhykkeen, joten eurooppalaisessa valuutassa noteerattu indeksi ei
        ole myöhäinen vyöhykkeestä huolimatta. Valuuttaparit noteerataan
        ympäri vuorokauden."""
        if kinds.round_the_clock(self.kind):
            return False
        if self.currency in US_CLOSE_CURRENCIES:
            return True
        if self.timezone is None:
            return None
        if self.kind == kinds.INDEX and self.currency in _EUROPEAN_CURRENCIES:
            return False
        return self.timezone.startswith("America/")


def latest_complete_utc_day(now: datetime) -> date:
    """Kryptovaluutan viimeisin päättynyt kurssipäivä.

    Yahoon kryptorivi kattaa UTC-vuorokauden, ja kuluvan vuorokauden rivi on
    kesken (kurssi liikkuu yhä). Kauppaa käydään myös viikonloppuisin, joten
    arkipäiviä tai pörssin raja-aikaa ei huomioida. Naiivi ``now`` tulkitaan
    paikalliseksi ajaksi."""
    return now.astimezone(UTC).date() - timedelta(days=1)


def _quote_key(ticker: str) -> str:
    """Noteeraustietojen (:class:`QuoteInfo`) avain kurssivaraston meta-taulussa."""
    return f"quote:{ticker}"


def ticker_meta(yf_ticker) -> dict | None:
    """``history()``-kutsun jo hakema raaka meta ilman uutta verkkopyyntöä.

    Julkinen ``Ticker.history_metadata`` tekee lisäpyynnön, jos metasta
    puuttuu ``tradingPeriods`` (päivädatassa aina), joten ensin luetaan
    yfinancen sisäinen kenttä (testattu versiolla 1.5.1) ja vasta sen
    puuttuessa julkinen. Sisäisen kentän arvo None tarkoittaa, ettei Yahoo
    antanut metaa (lakannut tai tuntematon tunnus) — silloin julkinen reitti
    tekisi turhaan kolme pyyntöä."""
    try:
        meta = yf_ticker._lazy_load_price_history()._history_metadata
    except AttributeError:
        pass                          # yfinancen sisäinen rakenne muuttunut
    except Exception:  # noqa: BLE001
        return None
    else:
        return meta if isinstance(meta, dict) else None
    try:
        meta = yf_ticker.history_metadata
    except Exception:  # noqa: BLE001
        return None
    return meta if isinstance(meta, dict) else None


@limited
def _quote_probe(yf, ticker: str, timeout: float):
    """:func:`lookup_quote`in Yahoo-haku: (päätöskurssit, noteeraustiedot)."""
    t = yf.Ticker(ticker)
    df = t.history(period="5d", interval="1d", auto_adjust=False,
                   actions=False, raise_errors=False, timeout=timeout)
    return df, QuoteInfo.from_meta(ticker_meta(t))


def lookup_quote(yf, ticker: str, timeout: float = 10) -> tuple[QuoteInfo | None, bool]:
    """Hae käyttäjän syöttämän tunnuksen noteeraustiedot heti.

    Palauttaa (tiedot, Yahoo vastasi): (None, True) = tunnusta ei ole,
    (None, False) = verkko ei toimi eikä asiaa tiedetä."""
    try:
        df, info = _quote_probe(yf, ticker, timeout)
    except Exception:  # noqa: BLE001
        return None, False
    if info and info.currency:
        return info, True
    if df is not None and not df.empty:
        # Tunnus on olemassa, mutta valuuttaa ei saatu (esim. Yahoo ei
        # ilmoita sitä osalle indekseistä): kysytään käyttäjältä.
        return None, False
    # Tyhjä vastaus näyttää samalta tuntemattomalle tunnukselle ja verkkokatkolle.
    return None, yahoo_reachable(yf, timeout)


#: Aina dataa palauttava tunnus, jolla erotetaan "tunnusta ei ole" ja
#: "Yahoo ei vastaa" (ks. :func:`yahoo_reachable`).
PROBE_TICKER = "^GSPC"


@limited
def yahoo_reachable(yf, timeout: float = 10) -> bool:
    """Saako Yahoosta dataa juuri nyt?

    yfinance (``hide_exceptions=True``, oletus) nielee verkkovirheet ja
    palauttaa tyhjän taulukon — täsmälleen saman kuin aidosti tyhjälle
    tunnukselle. Tyhjä vastaus uskotaan siksi vasta, kun tämä koetus saa
    dataa."""
    try:
        df = yf.Ticker(PROBE_TICKER).history(
            period="5d", interval="1d", auto_adjust=False, actions=False,
            raise_errors=False, timeout=timeout)
    except Exception:  # noqa: BLE001
        return False
    return df is not None and not df.empty and "Close" in df


def latest_expected_close(now: datetime, cutoff: time) -> date:
    """Viimeisin päivä, jolta päätöskurssin *pitäisi* olla saatavilla."""
    d = now.date()
    if is_weekend(d):                        # la/su -> edellinen arkipäivä
        return last_weekday(d)
    if now.time() >= cutoff:                 # arkipäivä, raja-aika ylitetty
        return d
    return previous_business_day(d)


@dataclass
class FetchPlan:
    """Mitä pitää hakea ja mistä päivästä alkaen."""

    expected: date
    needed: dict[str, date]                  # ticker -> aloituspäivä
    skipped: list[str]
    #: Tunnukset, joiden odotettu päivä poikkeaa ``expected``istä (myöhemmin
    #: sulkeutuva pörssi, ks. :meth:`MarketData.plan`). Puuttuvalla
    #: tunnuksella odotettu päivä on ``expected``.
    expected_by_ticker: dict[str, date] = field(default_factory=dict)
    #: Ympäri vuorokauden noteeratut tunnukset (krypto), joiden päivärivi
    #: kattaa UTC-vuorokauden (ks. :meth:`MarketData._utc_rows_unverified`).
    round_the_clock: frozenset[str] = frozenset()

    @property
    def needs_network(self) -> bool:
        return bool(self.needed)

    def expected_for(self, ticker: str) -> date:
        """Tunnuksen oma odotettu päätöskurssipäivä."""
        return self.expected_by_ticker.get(ticker, self.expected)


#: Monenko eri odotetun päivän tyhjä vastaus (Yahoon vastatessa muille)
#: tulkitaan pysyväksi: tunnus on poistunut Yahoosta (ks. MarketData.fetch).
#: Onnistunut haku nollaa laskurin.
_EMPTY_STREAK_LIMIT = 3


def valid_price(value) -> bool:
    """Onko Yahoon kenttä kelvollinen positiivinen luku (ei bool, ei NaN)?"""
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and value == value and value > 0)


def session_day(ts: datetime, tz_name: str | None, offset_seconds: float | None) -> date:
    """Aikaleiman päivä pörssin aikavyöhykkeessä (tz-tietokanta, muuten
    Yahoon ilmoittama UTC-ero, viimeisenä UTC) — päivänsisäisten kurssien
    (:mod:`salkku.live`) kaupankäyntipäivä."""
    if tz_name:
        try:
            from zoneinfo import ZoneInfo
            return ts.astimezone(ZoneInfo(tz_name)).date()
        except Exception:  # noqa: BLE001
            pass
    if isinstance(offset_seconds, (int, float)):
        return (ts + timedelta(seconds=offset_seconds)).date()
    return ts.date()


@dataclass
class _TickerFetch:
    """Yhden tunnuksen hakutulos — työsäikeen ja kutsujan välinen raja.

    Kantaa vain dataa, ei tee tietokantakirjoituksia (ks. :meth:`MarketData.fetch`).
    """

    ticker: str
    start: date
    prices: list[tuple[date, float]] = field(default_factory=list)
    splits: list[tuple[date, float]] = field(default_factory=list)
    dividends: list[tuple[date, float]] = field(default_factory=list)
    narrow_prices: list[tuple[date, float]] = field(default_factory=list)
    warning: str | None = None
    #: Verkko/parsinta epäonnistui kokonaan — ei merkitä "yritetyksi".
    failed: bool = False
    #: Yahoo vastasi mutta ilman dataa (esim. pörssi kiinni) — merkitään
    #: "yritetyksi", ettei samaa odotettua päivää yritetä joka käynnistyksellä.
    no_data: bool = False
    #: Yahoon ilmoittama valuutta, pörssin aikavyöhyke ja laji.
    info: QuoteInfo | None = None


class MarketData:
    def __init__(self, store: PriceStore, settings: Settings, exchange=None):
        self.store = store
        self.settings = settings
        #: Pörssin päätöskurssien lähde (:class:`salkku.nasdaq.NasdaqShares`);
        #: None = vain Yahoo (testit).
        self.exchange = exchange

    @property
    def marks(self) -> Marks:
        """Hakujen muistimerkinnät (:mod:`salkku.marks`)."""
        return Marks(self.store)

    # ------------------------------------------------------------ suunnittelu

    @property
    def cutoff(self) -> time:
        return time(self.settings.close_cutoff_hour, self.settings.close_cutoff_minute)

    def plan(
        self, tickers: dict[str, date], now: datetime | None = None,
        retry_stale: bool = False,
        late_close: set[str] | None = None,
        round_the_clock: set[str] | None = None,
    ) -> FetchPlan:
        """``tickers``: tunnus -> päivä josta alkaen dataa tarvitaan.

        Jokaisella tunnuksella on oma aloituspäivä (esim. instrumentin oma
        ostopäivä), koska dataa ei tarvita ajalta jolloin instrumentti ei
        vielä ollut salkussa.

        ``retry_stale``: ohita "tälle odotetulle päivälle on jo yritetty"
        -esto (ks. alla) — käytetään käyttäjän eksplisiittisestä "Päivitä
        kurssit" (F5) -painalluksesta, jonka README lupaa "pakottavan
        kurssien haun". Ilman tätä painike ei toimisi kuten luvattu:
        yksittäinen instrumentti voi jäädä jumiin koko päiväksi, jos Yahoo
        ei ole vielä julkaissut juuri sen kurssia (ero todelliseen
        pyhäpäivään ei näy dataan asti, ks. kommentti alla) vaikka data
        ilmestyisi Yahooon tuntia myöhemmin.

        ``late_close``: Yhdysvalloissa noteeratut tunnukset, joille päivän
        päätöskurssia odotetaan vasta :data:`~salkku.config.US_CLOSE_CUTOFF`in
        jälkeen. Yleisen raja-ajan (19:00) ja New Yorkin sulkemisen (23:00
        Suomen aikaa) välillä Yahoon päivärivi on vielä kesken päivän kurssi;
        jos se haettaisiin, se jäisi kantaan päätöskurssina eikä korjautuisi
        ennen seuraavaa odotettua päivää (``last >= expected`` ohittaa
        tunnuksen, F5:lläkin).
        """
        now = now or datetime.now()
        expected = latest_expected_close(now, self.cutoff)
        late_expected = latest_expected_close(now, max(self.cutoff, US_CLOSE_CUTOFF))
        late_close = late_close or set()
        needed: dict[str, date] = {}
        skipped: list[str] = []
        by_ticker: dict[str, date] = {}

        crypto_expected = latest_complete_utc_day(now)
        overlap = timedelta(days=max(1, self.settings.refresh_overlap_days))
        rtc = frozenset(round_the_clock or ())
        for t, history_start in sorted(tickers.items()):
            if t in rtc:
                if crypto_expected != expected:
                    by_ticker[t] = crypto_expected
            elif t in late_close and late_expected != expected:
                by_ticker[t] = late_expected
            t_expected = by_ticker.get(t, expected)
            last = self.store.last_day(t)
            if last is None:
                needed[t] = history_start
                continue
            first = self.store.first_day(t)
            if (first is not None and first > history_start
                    and not self.probed_back_to(t, history_start)):
                # Välimuistissa on jo dataa, mutta ei tarpeeksi taaksepäin
                # (esim. tunnus lisättiin myöhemmin) — haetaan koko väli
                # uudestaan alusta asti, jotta varhaisempi historia täyttyy.
                # Jos tätä samaa aloituspäivää on jo koetettu, listaus ei
                # yksinkertaisesti ulotu niin kauas (esim. pörssiin listautuminen
                # on aloituspäivän jälkeen) — ei yritetä joka käynnistyksellä.
                needed[t] = history_start
                continue
            if last >= t_expected:
                if t in rtc and last == t_expected and self._utc_rows_unverified(t):
                    # Ennen UTC-päivän rajausta talletettu kryptorivi voi olla
                    # kesken päivän tilannekuva: haetaan kerran uudelleen.
                    # Epäonnistunutta hakua ei toisteta joka latauksella vaan
                    # kerran päivässä (F5 yrittää aina); seuraavan päivän
                    # limittäinen haku korvaa rivin joka tapauksessa.
                    if retry_stale or not self.marks.done_for(UTC_TRIED, t, t_expected):
                        needed[t] = max(history_start, last - overlap)
                    else:
                        skipped.append(t)
                elif self._fx_row_open(t, last, now):
                    # Valuuttaparin uusin rivi talletettiin kesken päivän (ks.
                    # _mark_open_row): haetaan uudelleen, kunnes päivä on
                    # päättynyt ja rivi on lopullinen päätöskurssi.
                    needed[t] = max(history_start, last - overlap)
                else:
                    skipped.append(t)
                continue
            # Onko tälle odotetulle päivälle jo yritetty (pörssi kiinni)?
            # Sama merkintä syntyy myös silloin kun pörssi oli auki mutta
            # Yahoo ei ollut vielä julkaissut juuri tämän tunnuksen kurssia
            # (havaittu käytännössä: vertailuindeksillä oli jo maanantain
            # arvo, yksittäisellä osakkeella ei vielä) — näiden kahden
            # tilanteen erottaminen vaatisi tietoa oikeasta pörssikalenterista,
            # jota ei ole saatavilla. ``retry_stale`` antaa käyttäjän
            # eksplisiittisen pyynnön ohittaa tämän eston.
            if not retry_stale and self.marks.done_for(TRIED, t, t_expected):
                skipped.append(t)
                continue
            needed[t] = max(history_start, last - overlap)

        return FetchPlan(expected=expected, needed=needed, skipped=skipped,
                         expected_by_ticker=by_ticker, round_the_clock=rtc)

    def _utc_rows_unverified(self, ticker: str) -> bool:
        """Onko kryptotunnuksen uusin rivi talletettu ennen kuin haku rajattiin
        päättyneisiin UTC-vuorokausiin? Aiempi versio haki kryptot yleisen
        odotetun päivän mukaan, joten kuluvan vuorokauden keskeneräinen rivi
        saattoi jäädä kantaan päätöskurssina, eikä ``last >= expected``
        hakenut sitä enää uudelleen. Merkintä ``utc_rows:`` syntyy, kun
        haku on kattanut uusimman rivin (:meth:`fetch`)."""
        return self.marks.get(UTC_ROWS, ticker) is None

    def _fx_row_open(self, ticker: str, last: date, now: datetime) -> bool:
        """Onko valuuttaparin uusin talletettu rivi vielä kesken päivän arvo?

        Valuutoilla käydään kauppaa ympäri vuorokauden, mutta niiden odotettu
        päivä seuraa yleistä raja-aikaa (klo 19), jotta ulkomaisen omistuksen
        saman päivän päätöskurssi saa saman päivän valuuttakurssin. Rivi on
        silloin hetken tilannekuva: mitattu 13.11.2026, klo 19 jälkeen
        talletettu rivi poikkesi klo 22.46 Yahoon arvosta 0,10 % (EURSEK,
        EURNOK, EURUSD), ja ``last >= expected`` esti korjauksen seuraavan
        arkipäivän iltaan asti (perjantain rivi maanantai-iltaan).

        Rivi on kesken, jos sen päivä (UTC) ei ole vielä päättynyt tai se on
        merkitty kesken talletetuksi (:meth:`_mark_open_row`) — jälkimmäinen
        hakee lopullisen arvon kerran päivän päätyttyä."""
        if not kinds.is_fx_ticker(ticker):
            return False
        if last > latest_complete_utc_day(now):
            return True
        return self.marks.day(OPEN_ROW, ticker) == last

    def _mark_open_row(self, ticker: str, now: datetime) -> None:
        """Muista, jos valuuttaparin uusin rivi talletettiin kesken päivän
        (ks. :meth:`_fx_row_open`); päättyneen päivän rivi poistaa merkinnän."""
        if not kinds.is_fx_ticker(ticker):
            return
        last = self.store.last_day(ticker)
        if last is not None and last > latest_complete_utc_day(now):
            self.marks.mark(OPEN_ROW, ticker, last)
        else:
            self.marks.clear(OPEN_ROW, ticker)

    def probed_back_to(self, ticker: str, start: date) -> bool:
        """Onko tunnusta jo koetettu hakea päivästä ``start`` (tai aiemmasta)
        alkaen? Silloin välimuistin myöhempi alku ei ole puute: Yahoon data
        ei ulotu kauemmas (listautuminen, viikonloppu tai pyhä alussa)."""
        probed = self.marks.day(PROBED_FROM, ticker)
        return probed is not None and probed <= start

    def _mark_probed(self, ticker: str, start: date) -> None:
        """Merkitse, mistä päivästä alkaen tunnusta on jo koetettu hakea.

        Vain *aikaisin* koetettu alku jää muistiin. Rutiininomainen etuhaku
        alkaa vain muutaman päivän takaa, ja jos se ylikirjoittaisi merkinnän,
        :meth:`plan` luulisi ettei taaksepäin ole vielä koetettu — ja hakisi
        koko historian uudelleen joka toisella käynnistyksellä niillä
        tunnuksilla, joiden data Yahoossa alkaa vasta myöhemmin kuin salkussa.
        """
        self.marks.keep_earliest(PROBED_FROM, ticker, start)

    # ------------------------------------------------------------ haku

    def fetch(self, plan: FetchPlan, progress=None,
              now: datetime | None = None,
              exchange_ids: dict[str, tuple[str, str]] | None = None,
              ) -> tuple[int, list[str]]:
        """Hae puuttuvat kurssit rinnakkain. Palauttaa (rivimäärä, varoitukset).

        Itse verkkohaku ja vastauksen jäsennys (:meth:`_fetch_one`) on
        rinnakkaistettu säikeillä, koska se on I/O-sidonnaista (GIL
        vapautuu HTTP-odotuksen ajaksi) — empiirisesti mitattuna ~9x
        nopeampi kuin peräkkäin 20 tunnuksella. SQLite-kirjoitukset sen
        sijaan tehdään tässä, kutsuvassa säikeessä, sitä mukaa kun tulokset
        valmistuvat: ``self.store``in yhteinen yhteys ei ole turvallinen
        rinnakkaiselle kirjoitukselle useasta säikeestä.
        """
        warnings: list[str] = []
        if self.settings.is_offline:
            return 0, ["Offline-tila päällä — käytetään vain välimuistia."]
        if not plan.needs_network:
            return 0, []
        now = now or datetime.now()

        try:
            import yfinance as yf
        except ImportError:
            return 0, ["yfinance puuttuu — asenna: pip install yfinance"]

        # Jokaisella tunnuksella oma odotettu päivä (ks. FetchPlan.expected_for):
        # haku päättyy siihen, joten vielä auki olevan pörssin kesken päivän
        # kurssi ei päädy kantaan päätöskurssina.
        items = sorted(plan.needed.items())
        total = 0
        done = 0
        #: Yahoo vastasi ainakin yhteen tunnukseen datalla — verkko toimii.
        yahoo_answered = False
        #: Yahoo-tunnukset, joista tuli tyhjä vastaus. Niitä ei merkitä
        #: "yritetyiksi" ennen kuin tiedetään, oliko kyse oikeasti puuttuvasta
        #: datasta vai verkkokatkosta (ks. alla).
        empty: list[tuple[str, date]] = []

        # Odotettu päivä luetaan tässä säikeessä; taustasäikeet vain hakevat.
        ends = {ticker: plan.expected_for(ticker) for ticker, _ in items}

        def get(item):
            ticker, start = item
            return self._fetch_one(yf, ticker, start,
                                   ends[ticker] + timedelta(days=1), ends[ticker])

        marks = self.marks
        for (ticker, start), outcome in background.completed(
                items, get, FETCH_WORKERS, name="kurssihaku"):
            tried = plan.expected_for(ticker)
            if ticker in plan.round_the_clock:
                # Onnistui tai ei: varmistamattoman kryptorivin
                # uudelleenhakua yritetään vain kerran päivässä (ks. plan).
                marks.mark(UTC_TRIED, ticker, tried)
            done += 1
            if progress:
                progress(done, len(items), ticker)
            result = outcome.result()
            if result.info is not None:
                self.save_quote_info(ticker, result.info)
                if result.info.currency and is_minor_unit(result.info.currency):
                    # Aiempi versio tallensi pennikurssit puntina (×100).
                    # Ilman niitä arvo johdetaan omista kaupoista.
                    self.store.delete_prices(ticker)
            if result.failed:
                if result.warning:
                    warnings.append(result.warning)
                continue
            if result.no_data:
                if ticker in NASDAQ_INDEXES:
                    # Nasdaq-haku nostaa verkkovirheestä poikkeuksen
                    # (failed), joten tyhjä vastaus on aito "ei dataa".
                    warnings.append(result.warning)
                    marks.mark(TRIED, ticker, tried)
                    self._mark_probed(ticker, start)
                else:
                    empty.append((ticker, start))
                continue
            if ticker not in NASDAQ_INDEXES:
                yahoo_answered = True
            if result.warning:
                warnings.append(result.warning)
            total += self._store_result(ticker, result, warnings)

            marks.mark(TRIED, ticker, tried)
            self._mark_probed(ticker, start)
            self._mark_open_row(ticker, now)
            if ticker in plan.round_the_clock:
                last_now = self.store.last_day(ticker)
                if last_now is not None and last_now <= tried:
                    marks.set(UTC_ROWS, ticker, "1")
            marks.clear(EMPTY_STREAK, ticker)

        reachable = self._judge_empty(yf, plan, empty, yahoo_answered, warnings)

        if self.exchange is not None and exchange_ids:
            total += self._fetch_exchange_closes(plan, exchange_ids, warnings)

        if total or yahoo_answered or reachable:
            self.store.set_meta("last_fetch", datetime.now().isoformat(timespec="seconds"))
        return total, warnings

    def _store_result(self, ticker: str, result, warnings: list[str]) -> int:
        """Talleta yhden tunnuksen haun kurssit, splitit ja osingot; palauttaa
        talletettujen kurssirivien määrän.

        Talletetaan toteutuneet kurssit (ks. salkku.splits): Yahoo
        taannehtii Close-kurssin spliteillä, joten haun sisällä splittiä
        edeltävät rivit kerrotaan splitin suhteella. Jo talletettuihin
        vanhempiin riveihin uusi splitti ei koske, joten historiaa ei
        tarvitse hakea uudelleen."""
        if result.prices:
            prev = self.store.row_before(ticker, result.prices[0][0])
            result.prices, kept = realize_rows(result.prices, result.splits, prev)
            result.narrow_prices = [(d, v * split_factor(kept, d))
                                    for d, v in result.narrow_prices]
            known = {d for d, _ in self.store.splits(ticker)}
            fresh = [(d, r) for d, r in kept if d not in known]
            if fresh:
                warnings.append(
                    ", ".join(f"{ticker}: splitti {d:%d.%m.%Y} (suhde {r:g})"
                              for d, r in fresh)
                    + " — kurssit talletettu toteutuneina.")
            # Kirjanpidoksi talletetaan vain kurssissa näkyneet splitit.
            self.store.upsert_splits(ticker, kept)
        rows = self.store.upsert(ticker, result.prices)
        if result.dividends:
            self.store.upsert_dividends(ticker, result.dividends)
        if result.narrow_prices:
            rows += self.store.upsert(ticker, result.narrow_prices)
        return rows

    def _judge_empty(self, yf, plan: FetchPlan, empty: list[tuple[str, date]],
                     yahoo_answered: bool, warnings: list[str]) -> bool:
        """Ratkaise, mitkä tyhjät Yahoo-vastaukset ovat aitoja; palauttaa,
        tavoitettiinko Yahoo.

        yfinance (hide_exceptions=True, oletus) nielee verkkovirheet ja
        palauttaa tyhjän taulukon — täsmälleen saman kuin aidosti tyhjälle
        tunnukselle. Jos tyhjä vastaus merkittäisiin "yritetyksi", yksikin
        käynnistys ilman verkkoa estäisi vanhan historian taannehaun
        pysyvästi (probed_from) ja tämän päivän haun (tried). Siksi tyhjä
        vastaus uskotaan vain, kun Yahoo tavoitettiin: joko joku toinen
        tunnus sai samassa haussa dataa, tai erillinen koetus onnistuu.

        Yksittäinen pyyntö voi silti katketa kesken muuten onnistuneen haun
        (aikakatkaisu, Yahoon 5xx), ja sekin näkyy tyhjänä. Jos välimuistissa
        on jo kursseja pyydetyltä väliltä, tyhjä vastaus ei voi olla aito —
        juuri tämä tapaus (vanhan historian taannehaku jo tunnetulle
        tunnukselle) on se, jonka väärä probed_from-merkintä estäisi
        pysyvästi."""
        marks = self.marks
        genuine: list[tuple[str, date]] = []
        transient: list[str] = []
        for ticker, start in empty:
            first, last = self.store.first_day(ticker), self.store.last_day(ticker)
            if first is not None and first <= plan.expected_for(ticker) and last >= start:
                transient.append(ticker)
            else:
                genuine.append((ticker, start))
        reachable = bool(genuine) and (yahoo_answered or self._yahoo_reachable(yf))
        if not reachable:
            transient.extend(t for t, _ in genuine)
            genuine = []
        # Tunnus, jolla on kursseja välimuistissa, voi silti poistua Yahoosta
        # pysyvästi. Kun se palaa tyhjänä usean eri odotetun päivän haulla,
        # vaikka Yahoo samalla vastasi muille, tyhjä vastaus uskotaan: muuten
        # sitä haettaisiin jokaisella latauksella ja ajastetulla päivityksellä.
        # Vain "yritetty tälle päivälle" merkitään (ei probed_from), joten
        # tunnusta koetetaan yhä kerran per odotettu päivä.
        gone: list[str] = []
        if yahoo_answered:
            for ticker in list(transient):
                expected = plan.expected_for(ticker)
                if marks.bump_streak(EMPTY_STREAK, ticker, expected) >= _EMPTY_STREAK_LIMIT:
                    transient.remove(ticker)
                    gone.append(ticker)
                    marks.mark(TRIED, ticker, expected)
        if gone:
            warnings.append(
                f"{', '.join(sorted(gone))}: ei dataa Yahoo Financesta "
                f"{_EMPTY_STREAK_LIMIT} peräkkäisenä päivänä, vaikka muut tunnukset "
                f"saivat kurssinsa — tunnus on ilmeisesti poistunut Yahoosta. "
                f"Haku yritetään enää kerran päivässä; vaihda tunnus "
                f"kaksoisnapsauttamalla omistusta.")
        if transient:
            warnings.append(
                f"Yahoo Finance ei vastannut ({', '.join(sorted(transient))}) "
                f"— verkkoyhteys poikki, tai tunnus poistunut Yahoosta? Haku "
                f"yritetään uudelleen seuraavalla päivityksellä."
            )
        for ticker, start in genuine:
            warnings.append(f"{ticker}: ei dataa Yahoo Financesta")
            marks.mark(TRIED, ticker, plan.expected_for(ticker))
            self._mark_probed(ticker, start)
        return reachable

    def _fetch_exchange_closes(
        self, plan: FetchPlan, exchange_ids: dict[str, tuple[str, str]],
        warnings: list[str],
    ) -> int:
        """Uusimmat päätöskurssit pörssistä (Nasdaq Nordic) Yahoon päälle.

        ``exchange_ids``: tunnus -> (ISIN, valuutta) Nasdaq Nordicin osakkeille.
        Haetaan vain suunnitelman tunnuksille, ja vain lyhyt ikkuna
        odotettuun päivään asti: Nasdaq oikaisee vanhaa historiaansa
        yhtiötapahtumilla (esim. Kesko 6.11.2026 merkintäoikeusanti, kerroin
        0,9731), joten vanhoja päiviä ei kirjoiteta sen pohjalta.

        Oikaisun tunnistus: *ankkuripäivä* on uusin jo pörssistä talletettu
        päivä (muuten ikkunan vanhin talletettu päivä). Jos Nasdaq antaa sille
        saman kurssin kuin kannassa on (±0,1 %), välissä ei ole oikaisua, ja
        ankkurista eteenpäin kirjoitetaan pörssin kurssit (Yahoon virheet
        korvautuvat). Muuten kirjoitetaan vain uusin rivi: se on
        yhtiötapahtuman jälkeen ja siksi toteutunut kurssi. Ankkuria
        vanhempia päiviä ei kirjoiteta koskaan."""
        items = sorted(t for t in plan.needed if t in exchange_ids)
        if not items:
            return 0
        window = timedelta(days=max(self.settings.refresh_overlap_days, 5) + 10)
        jobs: dict[str, tuple[str, date, date]] = {}
        missing: list[str] = []
        failed: list[str] = []
        for ticker in items:
            expected = plan.expected_for(ticker)
            ob = self._exchange_orderbook(ticker, *exchange_ids[ticker], expected,
                                          failed, missing)
            if ob is None:
                continue
            start = max(plan.needed[ticker], expected - window)
            jobs[ticker] = (ob, start, expected)

        def get(ticker):
            ob, start, end = jobs[ticker]
            return self.exchange.closes(ob, start, end)

        written = 0
        for ticker, outcome in background.completed(jobs, get, 4, name="nasdaq"):
            try:
                rows = outcome.result()
            except Exception:                         # verkko/parsinta  # noqa: BLE001
                failed.append(ticker)
                continue
            written += self._store_exchange_rows(ticker, rows, jobs[ticker][1])
        if failed:
            warnings.append(
                f"Nasdaq Nordic ei vastannut ({', '.join(sorted(failed))}) — "
                f"päätöskurssit Yahoosta, pörssin kurssit haetaan seuraavalla kerralla.")
        if missing:
            warnings.append(
                f"{', '.join(sorted(missing))}: ei löytynyt Nasdaq Nordicista — "
                f"päätöskurssit Yahoosta.")
        return written

    def _exchange_orderbook(self, ticker: str, isin: str, currency: str,
                            today: date, failed: list[str],
                            missing: list[str]) -> str | None:
        """Kirjan tunnus välimuistista tai haulla. Puuttuva yritetään
        uudelleen (ja siitä varoitetaan) kerran päivässä
        (:data:`salkku.marks.NASDAQ_ORDERBOOK`)."""
        cached = self.marks.get(NASDAQ_ORDERBOOK, ticker)
        if cached and not cached.startswith("-"):
            return cached
        if cached == f"-{today.isoformat()}":
            return None
        try:
            found = self.exchange.orderbook(isin, ticker, currency)
        except Exception:                             # verkko/parsinta  # noqa: BLE001
            failed.append(ticker)
            return None
        self.marks.set(NASDAQ_ORDERBOOK, ticker, found or f"-{today.isoformat()}")
        if found is None:
            missing.append(ticker)
        return found

    def _store_exchange_rows(self, ticker: str, rows: list[tuple[date, float]],
                             start: date) -> int:
        """Kirjoita pörssin rivit ankkurisäännöllä (ks. :meth:`_fetch_exchange_closes`)."""
        rows = sorted((d, v) for d, v in rows if v > 0)
        if not rows:
            return 0
        stored = dict(self.store.series(ticker, start))
        sources = self.store.sources(ticker, start)
        exchange_days = [d for d, _ in rows if sources.get(d) == EXCHANGE]
        anchor = max(exchange_days) if exchange_days else next((d for d, _ in rows if d in stored), None)
        nasdaq = dict(rows)
        if anchor is not None and abs(nasdaq[anchor] / stored[anchor] - 1) <= EXCHANGE_TOLERANCE:
            keep = [(d, v) for d, v in rows if d >= anchor]
        else:
            keep = rows[-1:]
        return self.store.upsert_exchange(ticker, keep)

    def _yahoo_reachable(self, yf) -> bool:
        """Kutsutaan vain, kun haun kaikki Yahoo-tunnukset palasivat
        tyhjinä — muuten vastaus on jo tiedossa."""
        return yahoo_reachable(yf)

    def _fetch_one(
        self, yf, ticker: str, start: date, end: date, expected: date
    ) -> _TickerFetch:
        """Hae yhden tunnuksen kurssit verkosta. Suoritetaan työsäikeessä.

        Puhdasta verkkohakua ja vastauksen jäsennystä — ei kosketa
        ``self.store``ia, jotta tätä voi turvallisesti ajaa rinnakkain
        monesta säikeestä. Kutsuja (:meth:`fetch`) tekee SQLite-kirjoitukset
        peräkkäin päätuloksen perusteella.
        """
        result = _TickerFetch(ticker, start)
        if ticker in NASDAQ_INDEXES:
            return self._fetch_nasdaq(result, end)      # ei Yahoo: ei kattoa
        return self._fetch_yahoo(yf, result, start, end, expected)

    @limited
    def _fetch_yahoo(self, yf, result: _TickerFetch, start: date, end: date,
                     expected: date) -> _TickerFetch:
        """:meth:`_fetch_one`in Yahoo-haku (yhteisen katon alla)."""
        ticker = result.ticker
        try:
            yt = yf.Ticker(ticker)
            df = yt.history(
                start=start.isoformat(),
                end=end.isoformat(),
                interval="1d",
                auto_adjust=False,
                actions=True,
                raise_errors=False,
            )
        except Exception as exc:                      # verkko/parsinta  # noqa: BLE001
            result.warning = f"{ticker}: haku epäonnistui ({exc.__class__.__name__})"
            result.failed = True
            return result

        meta = ticker_meta(yt)
        result.info = QuoteInfo.from_meta(meta)
        if result.info and result.info.currency and is_minor_unit(result.info.currency):
            # Pennihintoja ei saa tallentaa: ne luettaisiin puntina.
            result.warning = minor_unit_message(ticker, result.info.currency)
            result.failed = True
            return result

        if df is None or df.empty or "Close" not in df:
            result.warning = f"{ticker}: ei dataa Yahoo Financesta"
            result.no_data = True
            return result

        result.prices = [
            (ts.date(), float(v)) for ts, v in df["Close"].items() if v == v  # NaN pois
        ]
        if "Stock Splits" in df:
            result.splits = [
                (ts.date(), float(v))
                for ts, v in df["Stock Splits"].items()
                if v and v == v and v > 0
            ]
        if "Dividends" in df:
            result.dividends = [
                (ts.date(), float(v))
                for ts, v in df["Dividends"].items()
                if v and v == v and v > 0
            ]

        last_row = result.prices[-1][0] if result.prices else None
        # Rahasto julkaisee päivän arvonsa vasta yöllä tai seuraavana
        # aamuna, joten suppea haku odotetulle päivälle palaisi illalla aina
        # tyhjänä (ja yfinance tulostaisi konsoliin "possibly delisted").
        # Kärjen täydentää Nordnet-haku (nordnet_todo).
        kind = result.info.kind if result.info is not None else None
        is_fund = kinds.is_fund(ticker, kind)
        if (not is_fund and start <= expected
                and (last_row is None or last_row < expected)):
            result.narrow_prices = self._fetch_narrow_rows(yf, ticker, expected, end)
        is_crypto = kind == kinds.CRYPTO      # vain Yahoon ilmoittama laji
        if (is_crypto and start <= expected
                and expected not in {d for d, _ in result.prices + result.narrow_prices}):
            hourly = self._hourly_close(yf, ticker, expected)
            if hourly is not None:
                result.narrow_prices.append(hourly)
                result.warning = (
                    f"{ticker}: Yahoon päivärivi {expected:%d.%m.%Y} puuttuu — "
                    f"päätöskurssiksi otettu UTC-päivän viimeinen tuntikurssi "
                    f"(korvautuu päivärivillä, jos Yahoo täydentää sen).")
        return result

    @staticmethod
    def _hourly_close(yf, ticker: str, day: date) -> tuple[date, float] | None:
        """Kryptovaluutan UTC-päivän päätöskurssi tuntidatasta.

        Yahoon kryptojen päivähistoriasta puuttuu toisinaan kokonainen päivä,
        vaikka tuntidata on olemassa (havaittu 14.11.2026: BTC-EUR ja XRP-EUR
        13.11. puuttui sekä laajasta että yhden päivän kyselystä, 24
        tuntipalkkia löytyi). Päivärivin Close on kurssi UTC-keskiyöllä, ja
        viimeinen tuntipalkki (23–24 UTC) päättyy juuri siihen: mitattu
        5.–12.11.2026 ero päiväriviin −0,09…+0,22 % (BTC-EUR, XRP-EUR).

        Kelpaa vain päättynyt päivä: viimeisen palkin pitää alkaa klo 23 UTC.
        Limittäinen haku korvaa arvon päivärivillä, jos Yahoo täydentää sen
        ``refresh_overlap_days``in kuluessa."""
        try:
            df = yf.Ticker(ticker).history(
                start=day.isoformat(),
                end=(day + timedelta(days=1)).isoformat(),
                interval="1h",
                auto_adjust=False,
                actions=False,
                raise_errors=False,
            )
        except Exception:  # noqa: BLE001
            return None
        if df is None or df.empty or "Close" not in df:
            return None
        bars = [(ts, float(v)) for ts, v in df["Close"].items() if v == v and v > 0]
        if not bars:
            return None
        ts, close = bars[-1]
        try:
            ts = ts.to_pydatetime()
        except AttributeError:
            pass
        if ts.tzinfo is None:
            return None                       # UTC-päivää ei voi varmistaa
        utc = ts.astimezone(UTC)
        if utc.date() != day or utc.hour != 23:
            return None
        return day, close

    @staticmethod
    def _fetch_nasdaq(result: _TickerFetch, end: date) -> _TickerFetch:
        """Indeksi Nasdaq Nordicista (``config.NASDAQ_INDEXES``). Sama
        failed/no_data-jako kuin Yahoo-haussa."""
        from .nasdaq import fetch_index_history

        try:
            rows = fetch_index_history(
                NASDAQ_INDEXES[result.ticker], result.start, end - timedelta(days=1)
            )
        except Exception as exc:                      # verkko/parsinta  # noqa: BLE001
            result.warning = f"{result.ticker}: haku Nasdaqista epäonnistui ({exc.__class__.__name__})"
            result.failed = True
            return result
        result.prices = [(d, v) for d, v in rows if result.start <= d < end]
        if not result.prices:
            result.warning = f"{result.ticker}: ei dataa Nasdaqista"
            result.no_data = True
        return result

    def _fetch_narrow_rows(
        self, yf, ticker: str, expected: date, end: date
    ) -> list[tuple[date, float]]:
        """Yritä vielä kertaalleen suppealla aikavälillä.

        Havaittu käytännössä (empiirisesti, useaan kertaan toistettuna eri
        Helsingin pörssin osakkeilla): Yahoo palauttaa saman päivän kurssille
        eri tuoreuden riippuen kyselyn *pituudesta* — yhden päivän kysely
        antaa juuri julkaistun päätöskurssin, mutta sama päivämäärä osana
        laajempaa aikaväliä palauttaa ``NaN``, ilmeisesti eri välimuistin
        kautta Yahoon päässä. Tavallinen päivitys pyytää aina laajemman
        ikkunan (``refresh_overlap_days``, vanhojen korjausten varalta),
        joten se osuu juuri tähän hitaampaan polkuun.

        Raja on jyrkkä: mitattu 6.11.2026 Helsingin osakkeilla, joilta
        edellisen päivän päätöskurssi puuttui (esim. NOKIA.HE, UPM.HE,
        ELISA.HE) — kolmen ja kahden päivän kysely palautti kaikilla
        ``NaN``, tasan yhden päivän kysely oikean päätöskurssin
        (NOKIA.HE 6,846; sama arvo kuin minuuttidatan viimeinen kauppa
        klo 18:25 ja ``info["regularMarketTime"]``). Siksi *ensin* tasan
        odotettu päivä; kolmen päivän ikkuna jää vain vararatkaisuksi, jos
        yhden päivän kysely ei tuota mitään (se myös täydentää mahdolliset
        aukot kahdelta edelliseltä päivältä).

        Tämä on kierto tunnettuun, ei tähän sovellukseen liittyvään,
        Yahoo-kohtaiseen erikoisuuteen — ei toistaiseksi dokumentoitu
        yfinance/Yahoo-puolella, joten käytöstä ei voi olla täysin varma
        tulevaisuudessa.

        Täydentää vain kurssisarjan kärjen: palautetut rivit kirjoitetaan
        laajan haun rivien *lisäksi* (ks. :meth:`fetch`), eivät niiden
        tilalle, joten kehityshistoria tulee edelleen laajasta hausta.
        """
        rows = self._narrow_history(yf, ticker, expected, end)
        if any(d == expected for d, _ in rows):
            return rows
        return self._narrow_history(yf, ticker, expected - timedelta(days=2), end) or rows

    @staticmethod
    def _narrow_history(
        yf, ticker: str, start: date, end: date
    ) -> list[tuple[date, float]]:
        """Yksi ``history()``-kutsu ilman osinko/split-sarakkeita, NaN:t pois."""
        try:
            df = yf.Ticker(ticker).history(
                start=start.isoformat(),
                end=end.isoformat(),
                interval="1d",
                auto_adjust=False,
                actions=False,
                raise_errors=False,
            )
        except Exception:  # noqa: BLE001
            return []
        if df is None or df.empty or "Close" not in df:
            return []
        return [(ts.date(), float(v)) for ts, v in df["Close"].items() if v == v]

    # ------------------------------------------------------------ apurit

    def quote_info(self, ticker: str) -> QuoteInfo | None:
        """Viimeisimmässä haussa talletetut Yahoon noteeraustiedot."""
        return QuoteInfo.from_json(self.store.get_meta(_quote_key(ticker)))

    def save_quote_info(self, ticker: str, info: QuoteInfo) -> None:
        """Talleta Yahoon noteeraustiedot (:meth:`quote_info`); sama arvo
        ei kirjoita kantaan uudelleen."""
        raw = info.to_json()
        if self.store.get_meta(_quote_key(ticker)) != raw:
            self.store.set_meta(_quote_key(ticker), raw)

    def last_fetch(self) -> datetime | None:
        raw = self.store.get_meta("last_fetch")
        if not raw:
            return None
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            return None
