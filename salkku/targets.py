"""Mitä lataus hakee: tunnukset, joille tarvitaan kursseja, ja
instrumenttien luokittelu hakuja varten (kryptot, rahastot, myöhään
sulkeutuvat pörssit).

Ei verkkoa eikä kirjoituksia: kaikki päätellään instrumenttikartasta,
asetuksista ja kurssivaraston talletetuista noteeraustiedoista
(:meth:`salkku.market.MarketData.quote_info`). Hakujen ajo ja tulosten
kirjaus on palvelussa (:mod:`salkku.service`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from . import kinds
from .config import BENCHMARK_CURRENCY, US_CLOSE_CURRENCIES, Settings
from .instruments import Registry, Source, is_placeholder
from .market import NASDAQ_INDEXES, MarketData, is_minor_unit
from .models import Kind, Transaction, held_after
from .nasdaq import is_exchange_ticker

#: Kuinka monta päivää ennen salkun aloitusta kursseja haetaan. Puskuri takaa
#: edellisen päätöskurssin ja indeksien lähtötason heti ensimmäisestä päivästä.
PRICE_LOOKBACK_DAYS = 10

#: Instrumentti -> (saantipäivä, luopumispäivä; None = yhä salkussa).
HeldSpan = dict[str, tuple[date, date | None]]


def held_span(transactions: list[Transaction]) -> HeldSpan:
    """Instrumentti -> (saantipäivä, luopumispäivä; None = yhä salkussa).

    Jos positio suljetaan ja avataan myöhemmin uudelleen, saantipäivä on
    aikaisin saanti ja luopumispäivä viimeisin nollaantuminen (tai None jos
    yhä auki) — riittää määrittämään ajan jolloin dataa tarvitaan.

    Mukaan lasketaan ostojen ja myyntien lisäksi arvopaperisiirrot
    (``AP PANO``/``AP OTTO``), joilla omistus voi tulla salkkuun ilman
    yhtäkään ostoa — ne kasvattavat kappalemäärää :class:`~salkku.engine.
    Ledger`issäkin. Ilman niitä pelkän siirron kautta saatu omistus jäisi
    kokonaan ilman kurssihakua ja arvostettaisiin omista kaupoista, joita
    sillä ei ole.
    """
    qty: dict[str, float] = {}
    since: dict[str, date] = {}
    until: dict[str, date | None] = {}
    for tx in transactions:
        if tx.kind in (Kind.SEC_IN, Kind.SEC_OUT) and is_placeholder(tx.security):
            continue                      # merkintäsitoumus tms., ei arvostettava
        out = tx.kind in (Kind.SELL, Kind.SEC_OUT)
        if not out and tx.kind not in (Kind.BUY, Kind.SEC_IN):
            continue
        if not out:
            since.setdefault(tx.key, tx.date)
        # Kuten Ledger: ylimyynti (puuttuva osto) jättää position
        # nollaan eikä miinukselle, joten se myös sulkeutuu.
        qty[tx.key] = held_after(qty.get(tx.key, 0.0), tx)
        until[tx.key] = tx.date if out and not qty[tx.key] else None
    return {k: (since[k], until.get(k)) for k in since}


def fund_targets(open_insts, funds: set[str]) -> dict[str, tuple[str, str]]:
    """Avoimet rahastot (``funds``, ks. :meth:`FetchTargets.fund_keys`)
    Nordnet-hakua varten: tunnus -> (ISIN, valuutta)."""
    return {inst.ticker: (inst.key, inst.currency)
            for inst in open_insts if inst.ticker and inst.key in funds}


def equity_tickers(yahoo_open, funds: set[str], crypto_keys: set[str]) -> list[str]:
    """Avointen Yahoo-osakkeiden tunnukset tunnuslukuja varten (ei
    rahastoja eikä kryptoja, ks. :meth:`FetchTargets.fund_keys`,
    :meth:`FetchTargets.crypto_keys`)."""
    return sorted({inst.ticker for inst in yahoo_open
                   if inst.key not in funds and inst.key not in crypto_keys})


@dataclass
class FetchTargets:
    """Haettavien tunnusten ja instrumenttiluokkien valinta yhden
    latauksen tilasta (instrumenttikartta, kurssivarasto, asetukset)."""

    registry: Registry
    market: MarketData
    settings: Settings

    # ------------------------------------------------------------ noteeraustiedot

    def kind(self, ticker: str) -> str | None:
        """Yahoon ilmoittama laji (talletettu haussa) tai None."""
        info = self.market.quote_info(ticker)
        return info.kind if info is not None else None

    def quote_currency(self, ticker: str) -> str | None:
        """Yahoon ilmoittama noteerausvaluutta (talletettu kurssihaussa), tai
        None jos tunnusta ei ole vielä haettu tämän version aikana tai valuutta
        on alayksikkö (pennit), jota ei tueta."""
        info = self.market.quote_info(ticker)
        if info is None or not info.currency or is_minor_unit(info.currency):
            return None
        return info.currency

    def benchmark_currency(self, code: str) -> str:
        """Vertailuindeksin noteerausvaluutta Yahoolta.

        Taulukko :data:`~salkku.config.BENCHMARK_CURRENCY` ja EUR-oletus ovat
        käytössä vain siihen asti, kun indeksi haetaan ensimmäisen kerran
        tällä versiolla — haku tallettaa Yahoon valuutan, ja uusi valuutta saa
        valuuttakurssinsa samassa latauksessa
        (:meth:`~salkku.service.PortfolioService._fetch_new_fx`)."""
        return self.quote_currency(code) or BENCHMARK_CURRENCY.get(code, "EUR")

    # ------------------------------------------------------------ luokittelu

    def crypto_tickers(self, tickers) -> set[str]:
        """Kryptotunnukset: niillä on kurssi myös viikonloppuisin
        (:meth:`MarketData.plan`). Yahoon ilmoittama laji ratkaisee; ennen
        ensimmäistä hakua päätellään tunnuksen muodosta (``BTC-EUR``)."""
        return {t for t in tickers if kinds.is_crypto(t, self.kind(t))}

    def crypto_keys(self) -> set[str]:
        """Kryptot instrumenttiavaimina (ks. :meth:`crypto_tickers`):
        niiden kurssipäivä ei määrää salkun kaupankäyntipäivää
        (:func:`salkku.engine.day_change`)."""
        by_ticker: dict[str, set[str]] = {}
        for key, inst in self.registry.items.items():
            if inst.yahoo_ticker:
                by_ticker.setdefault(inst.yahoo_ticker, set()).add(key)
        return {key for t in self.crypto_tickers(by_ticker) for key in by_ticker[t]}

    def fund_keys(self) -> set[str]:
        """Rahastot: Nordnet-lähteiset ja Yahoon
        rahastotunnukset (laji ``MUTUALFUND`` tai Morningstar-tunnus ``0P…``).
        Niiden päivän muutos on viimeisin oma muutos (``nav_lag``, ks.
        :func:`salkku.engine.day_change`)."""
        out: set[str] = set()
        for key, inst in self.registry.items.items():
            yahoo = inst.yahoo_ticker
            if inst.resolved_source == Source.NORDNET or (
                    yahoo and kinds.is_fund(yahoo, self.kind(yahoo))):
                out.add(key)
        return out

    def kind_names(self) -> dict[str, str]:
        """Instrumenttien lajit omistusnäkymään: Yahoon ilmoittama laji,
        rahastot ja kryptot samoin perustein kuin laskennassa."""
        funds, crypto = self.fund_keys(), self.crypto_keys()
        out: dict[str, str] = {}
        for key, inst in self.registry.items.items():
            if key in crypto:
                out[key] = kinds.NAMES[kinds.CRYPTO]
            elif key in funds:
                out[key] = kinds.NAMES[kinds.FUND]
            else:
                info = self.market.quote_info(inst.ticker) if inst.ticker else None
                out[key] = kinds.NAMES.get(info.kind if info else "", "Arvopaperi")
        return out

    def late_close_tickers(self, tickers) -> set[str]:
        """Amerikkojen pörsseissä noteeratut tunnukset, joiden päätöskurssia
        odotetaan vasta myöhäisemmän raja-ajan jälkeen (:meth:`MarketData.plan`).

        Ratkaisee Yahoon ilmoittama pörssin aikavyöhyke ja valuutta
        (:attr:`~salkku.market.QuoteInfo.late_close`). Ennen ensimmäistä hakua
        tällä versiolla tietoa ei ole, ja silloin päätellään valuutasta kuten
        ennenkin: omistuksille instrumenttikartasta, vertailuindekseille
        :meth:`benchmark_currency`stä. Valuuttaparit (``=X``) noteerataan
        ympäri vuorokauden ja pitävät yleisen raja-ajan.
        """
        # Instrumenttikartta voittaa: käyttäjän oma vertailuindeksi saa
        # tuntemattomana oletuksen EUR, eikä se saa peittää samalla tunnuksella
        # omistetun USD-osakkeen (esim. AAPL myös vertailuna) oikeaa valuuttaa
        # — muuten sen kesken päivän kurssi tallentuisi taas päätöskurssiksi.
        currency = {code: self.benchmark_currency(code)
                    for code in self.settings.benchmarks}
        currency.update({inst.ticker: inst.currency
                         for inst in self.registry.items.values()
                         if inst.ticker and inst.currency})
        late = set()
        for t in tickers:
            if kinds.is_fx_ticker(t):
                continue
            info = self.market.quote_info(t)
            verdict = info.late_close if info else None
            if verdict is None:
                verdict = currency.get(t) in US_CLOSE_CURRENCIES
            if verdict:
                late.add(t)
        return late

    # ------------------------------------------------------------ haettavat

    def needing_data(self, portfolio_start: date, as_of: date, force: bool,
                     held: HeldSpan) -> dict[str, date]:
        """Tunnukset joille dataa tarvitaan -> päivä josta alkaen.

        Kullekin instrumentille dataa tarvitaan vain siltä ajalta jolloin se
        oli salkussa (``held``, ks. :func:`held_span`) — ei koko salkun
        historian ajalta. Suljetut positiot eivät myöskään tarvitse päivitystä
        sen jälkeen kun välimuisti ulottuu positiosta luopumispäivään asti.
        Vertailuindeksit ja valuuttakurssit sen sijaan haetaan aina koko salkun
        historian ajalta, koska niitä verrataan salkun arvoon ensimmäisestä
        päivästä alkaen.
        """
        lookback = timedelta(days=PRICE_LOOKBACK_DAYS)
        store = self.market.store
        out: dict[str, date] = {}

        for key, (since, until) in held.items():
            inst = self.registry.get(key)
            ticker = inst.yahoo_ticker if inst else None
            if not ticker:
                continue
            wanted_start = since - lookback
            required_end = as_of if until is None else until
            cached_last = store.last_day(ticker)
            cached_first = store.first_day(ticker)
            # Pakotettu haku (F5) koskee vain yhä salkussa olevia: suljetun
            # position kurssit luopumispäivän jälkeen eivät vaikuta mihinkään,
            # ja niiden haku olisi turha pyyntö jokaiselle koskaan omistetulle
            # tunnukselle joka painalluksella.
            needs_forward = (cached_last is None or cached_last < required_end
                             or (force and until is None))
            # Välimuisti alkaa myöhemmin kuin toivottu alku — mutta vain jos
            # sitä alkua ei ole vielä koetettu. Sarja alkaa lähes aina
            # toivottua myöhemmin (alku osuu viikonloppuun tai pyhään, tai
            # osake merkittiin ennen listautumista); ilman tätä suljettu
            # positio päätyisi hakuun joka latauksella, ja market.plan
            # hakisi sille uudet päätöskurssit joka päivä.
            needs_backward = (cached_first is not None and cached_first > wanted_start
                              and not self.market.probed_back_to(ticker, wanted_start))
            if needs_forward or needs_backward:
                out[ticker] = wanted_start

        # Kaikki tunnetut vertailuindeksit haetaan, ei vain valittuja: näin
        # valinnan vaihtaminen näkyy heti ilman uutta verkkohakua. Ne kattavat
        # aina koko salkun historian, jotta kehityskaavio vertailukelpoinen.
        portfolio_wanted_start = portfolio_start - lookback
        for code in self.settings.benchmarks:
            out[code] = portfolio_wanted_start

        # Valuuttakurssit, jos salkussa on muuta kuin euroja — tai vertailu-
        # indeksi on muussa valuutassa (esim. S&P 500 dollareissa). Ilman
        # jälkimmäistä indeksin €-vertailu sekoittaisi dollarit euroihin 1:1.
        currencies = {
            inst.currency for k in held if (inst := self.registry.get(k))
        } | {self.benchmark_currency(code) for code in self.settings.benchmarks}
        for cur in currencies:
            if cur and cur != self.settings.base_currency:
                out[kinds.fx_ticker(self.settings.base_currency, cur)] = portfolio_wanted_start

        return out

    def live_tickers(self, open_insts) -> list[str]:
        """Tunnukset, joille haetaan päivänsisäinen kurssi: avoimet
        Yahoo-omistukset, vertailuindeksit (paitsi Nasdaqin omat) ja niiden
        valuuttakurssit."""
        base = self.settings.base_currency
        out: set[str] = set()
        currencies: set[str] = set()
        for inst in open_insts:
            if inst.yahoo_ticker:
                out.add(inst.yahoo_ticker)
                currencies.add(inst.currency)
        for code in self.settings.benchmarks:
            if code in NASDAQ_INDEXES:
                continue
            out.add(code)
            currencies.add(self.benchmark_currency(code))
        out.update(kinds.fx_ticker(base, cur) for cur in currencies if cur and cur != base)
        return sorted(out)

    def exchange_ids(self) -> dict[str, tuple[str, str]]:
        """Nasdaq Nordicin osakkeet: Yahoo-tunnus -> (ISIN, valuutta).

        Näiden uusimmat päätöskurssit haetaan pörssistä Yahoon lisäksi
        (:meth:`salkku.market.MarketData._fetch_exchange_closes`)."""
        return {
            inst.ticker: (inst.key, inst.currency or "EUR")
            for inst in self.registry.items.values()
            if inst.yahoo_ticker and is_exchange_ticker(inst.yahoo_ticker)
        }
