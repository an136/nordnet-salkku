"""Kurssihaku päivämäärällä: markkinadata ensin, omat kauppahinnat varalla
(:class:`PriceLookup`), päivänsisäiset kurssit (:class:`LivePricer`) ja
vasta listautuvan paperin ensimmäinen kurssi (:func:`price_or_next`).

Kirjanpito (:mod:`salkku.ledger`) ja laskentaydin (:mod:`salkku.engine`)
arvostavat omistukset näillä; tämä moduuli ei tunne kirjanpitoa."""

from __future__ import annotations

import bisect
from collections import defaultdict
from datetime import date
from typing import Protocol

from . import kinds
from .instruments import Registry
from .models import Kind, Transaction
from .pricestore import PriceStore

#: Kuinka paljon uudempi oma kauppa saa olla kuin viimeisin markkinakurssi,
#: ennen kuin markkinasarja katsotaan katkenneeksi ja omistus arvostetaan
#: kauppahinnasta (ks. :meth:`PriceLookup._market_in_use`). Viikko kattaa viikonloput,
#: pyhät ja rahastoarvojen tavallisen julkaisuviiveen.
_STALE_MARKET_DAYS = 7
#: Vaihdossa (esim. jakautumisessa) saatu uusi paperi noteerataan usein vasta
#: vaihtoa seuraavana kaupankäyntipäivänä. Jos kurssia ei vielä ole, jakoon
#: (:meth:`salkku.ledger.Ledger._split_price`) ja arvostukseen (:func:`price_or_next`)
#: käytetään ensimmäistä kurssia enintään näin monen päivän päästä.
#: Kymmenen päivää kattaa viikonloput ja pyhät.
LISTING_LAG_DAYS = 10

#: Päiväjärjestyksessä oleva sarja binäärihakua varten: (päivät, arvot).
Series = tuple[list[date], list[float]]


def _columns(pairs) -> Series:
    """(päivä, arvo) -parit sarjaksi (päivät, arvot)."""
    pairs = list(pairs)
    return [d for d, _ in pairs], [v for _, v in pairs]


class PriceLookup:
    """Hintahaku päivämäärällä: markkinadata ensin, omat kauppahinnat varalla.

    Varasarjaa tarvitaan kahteen tilanteeseen:

    * instrumentilla ei ole lainkaan markkinadataa (rahastot, johdannaiset)
    * markkinadata alkaa vasta myöhemmin kuin omistus. Näin käy jokaisessa
      listautumisannissa: osakkeet merkitään päiviä ennen kuin kaupankäynti
      pörssissä alkaa. Ilman varasarjaa ne arvostettaisiin nollaan ja salkun
      arvo romahtaisi juuri niiksi päiviksi.

    Sarjat pidetään muistissa listoina ja haku tehdään binäärihaulla, koska
    aikasarjan rakentaminen tekee kymmeniä tuhansia hakuja.
    """

    def __init__(
        self,
        registry: Registry,
        store: PriceStore,
        transactions: list[Transaction],
        base_currency: str = "EUR",
        extra: dict[str, str] | None = None,
    ) -> None:
        """``extra``: instrumenttirekisterin ulkopuoliset tunnukset joille
        tarvitaan silti euroistus (vertailuindeksit) — tunnus -> valuutta.
        Avain toimii myös Yahoo-tunnuksena, koska vertailuindeksillä ei ole
        omaa instrumenttirekisterin merkintää."""
        self.registry = registry
        self.base_currency = base_currency
        self._market: dict[str, Series] = {}
        self._derived: dict[str, Series] = {}
        #: Instrumentin valuutta. Kurssit (markkina ja johdettu) ovat tässä
        #: valuutassa; euroon muunnetaan vasta :meth:`price`-haussa.
        self._currency: dict[str, str] = {}
        #: Valuutta -> (päivät, euroa per yksikkö). Yahoo antaa EURUSD=X eli
        #: dollaria per euro, joten talletetaan käänteisluku 1/kurssi.
        self._fx: dict[str, Series] = {}
        #: Instrumenttikohtainen varakurssi omista kaupoista (Vaihtokurssi on jo
        #: euroa per yksikkö). Käytetään jos päivittäistä FX-sarjaa ei ole.
        self._trade_fx: dict[str, Series] = {}

        for key, inst in registry.items.items():
            if inst.currency and inst.currency != base_currency:
                self._currency[key] = inst.currency
        for key, cur in (extra or {}).items():
            # Rekisterin oma rivi voittaa: sama haku arvostaa myös omistukset.
            if cur and cur != base_currency and key not in registry.items:
                self._currency[key] = cur

        # Kauppakohtainen vaihtokurssi euroksi varakonversiota varten. Omista
        # kaupoista johdettu hintasarja rakennetaan vasta valuuttasarjojen
        # jälkeen (alla), koska sen muunnos instrumentin valuuttaan tarvitsee
        # niitä.
        #
        # Markkinadatallisen instrumentin valuutta on sen noteerauksen valuutta,
        # ja se tulee rekisteristä — myös kun se on euro. Kaupan valuutta voi
        # olla eri: kartta voi arvostaa esim. SSAB B:n Helsingin
        # EUR-noteerauksella, vaikka osakkeet olisi ostettu Tukholmasta
        # kruunuilla. Jos kaupan valuutta täyttäisi puuttuvan (euro-)
        # valuutan, EUR-kurssi kerrottaisiin kruunun eurokurssilla (~1/11).
        # Kaupan valuutta ratkaisee vain omista kaupoista johdetun varasarjan
        # muunnoksen (:meth:`_trade_price_in_instrument_currency`).
        market = {key: inst.market_ticker for key, inst in registry.items.items()
                  if inst.market_ticker}
        trade_fx: dict[str, dict[date, float]] = defaultdict(dict)
        for tx in transactions:
            if tx.currency and tx.currency != base_currency and tx.fx_rate > 0:
                if tx.key not in market:
                    self._currency.setdefault(tx.key, tx.currency)
                # Kaupan vaihtokurssi kelpaa instrumentin varakurssiksi vain,
                # jos kauppa on instrumentin omassa valuutassa.
                if self._currency.get(tx.key) == tx.currency:
                    trade_fx[tx.key][tx.date] = tx.fx_rate
        for key, rates in trade_fx.items():
            self._trade_fx[key] = _columns(sorted(rates.items()))

        # Kannassa on toteutuneet päätöskurssit (ks. salkku.splits): ne
        # täsmäävät sen päivän kappalemäärään sellaisinaan. Vertailuindeksin
        # avain on myös sen tunnus; rekisterin rivi voittaa.
        for key in (extra or {}):
            market.setdefault(key, key)
        for key, ticker in market.items():
            rows = store.series(ticker)
            if rows:
                self._market[key] = _columns(rows)

        # Päivittäiset valuuttakurssit: EUR<valuutta>=X. Talletetaan euroa per
        # yksikkö (käänteisluku), jotta muunnos on pelkkä kertolasku.
        for cur in set(self._currency.values()):
            rows = store.series(kinds.fx_ticker(base_currency, cur))
            pairs = [(d, 1.0 / v) for d, v in rows if v > 0]
            if pairs:
                self._fx[cur] = _columns(pairs)

        # Omista kaupoista johdetut hinnat instrumentin omassa valuutassa —
        # sama valuutta kuin markkinadatalla, koska price() euroistaa kaikki
        # varasarjan pisteet instrumentin valuuttakurssilla.
        derived: dict[str, dict[date, float]] = defaultdict(dict)
        for tx in transactions:
            if tx.kind in (Kind.BUY, Kind.SELL) and tx.price > 0:
                derived[tx.key][tx.date] = self._trade_price_in_instrument_currency(tx)
        for key, prices in derived.items():
            self._derived[key] = _columns(sorted(prices.items()))

    def _trade_price_in_instrument_currency(self, tx: Transaction) -> float:
        """Kaupan kurssi instrumentin valuutassa.

        Nordnetin rivillä ``Kurssi`` on jo instrumentin valuutassa, mutta
        käsin kirjattu kauppa (:mod:`salkku.journal`) on aina euroissa
        (``currency='EUR'``), vaikka arvopaperi olisi dollarimääräinen. Jos
        euromääräinen kurssi tulkittaisiin dollareiksi, price() kertoisi sen
        vaihtokurssilla toiseen kertaan (100 € → 92,50 €). Siksi oman
        kirjauksen kurssi muunnetaan kaupan päivän kurssilla instrumentin
        valuuttaan — price() palauttaa saman päivän euroarvon täsmälleen.

        Samoin vientirivi, jonka valuutta (ja vaihtokurssi) eroaa
        instrumentin noteerausvaluutasta: Tukholmasta kruunuilla ostettu SSAB
        B, jota arvostetaan Helsingin EUR-noteerauksella. Kurssi muunnetaan
        ensin kaupan omalla vaihtokurssilla euroiksi ja siitä instrumentin
        valuuttaan.

        Euromääräiseksi merkittyä vientiriviä ei muunneta: Nordnetin rivin
        ``currency`` on "EUR" myös silloin, kun viennin Valuutta-sarakkeet
        ovat tyhjiä (ks. :func:`salkku.nordnet.load_transactions`), joten
        siitä ei voi päätellä, että kurssi olisi euroissa. Jos vaihtokurssia
        ei tunneta, kurssi jää sellaisekseen kuten ennenkin (silloin
        instrumenttia ei voi euroistaa muutenkaan, ks. :meth:`_to_eur`)."""
        base = self.base_currency
        if tx.manual:
            trade_cur, eur_per_trade_unit = base, 1.0
        elif tx.currency and tx.currency != base and tx.fx_rate > 0:
            trade_cur, eur_per_trade_unit = tx.currency, tx.fx_rate
        else:
            return tx.price
        inst_cur = self._currency.get(tx.key, base)
        if trade_cur == inst_cur:
            return tx.price
        eur = tx.price * eur_per_trade_unit
        if inst_cur == base:
            return eur
        rate = self.eur_per_unit(tx.key, tx.date)
        return eur / rate if rate else tx.price

    @staticmethod
    def _at(series: Series | None, day: date) -> float | None:
        """Sarjan viimeisin arvo päivälle ``day`` tai sitä ennen."""
        if not series:
            return None
        days, values = series
        i = bisect.bisect_right(days, day)
        return values[i - 1] if i else None

    def eur_per_unit(self, key: str, day: date) -> float | None:
        """Euroa per instrumentin valuutan yksikkö päivälle ``day``.

        Ensisijaisesti päivittäisestä FX-sarjasta, muuten kaupan omasta
        vaihtokurssista. Kotimaan valuutalle (base) palautetaan 1. Julkinen,
        koska myös :mod:`salkku.dividends` tarvitsee saman muunnoksen
        osinkojen euroistamiseen.
        """
        cur = self._currency.get(key)
        if not cur:
            return 1.0
        rate = self._at(self._fx.get(cur), day)
        if rate is None:
            rate = self._at(self._trade_fx.get(key), day)
        return rate

    def _to_eur(self, key: str, value: float, day: date) -> float | None:
        """Instrumentin valuutassa oleva kurssi euroiksi päivän ``day``
        vaihtokurssilla (None, jos vaihtokurssia ei tunneta)."""
        fx = self.eur_per_unit(key, day)
        return None if fx is None else value * fx

    @staticmethod
    def _date_at(series: Series | None, day: date) -> date | None:
        if not series:
            return None
        i = bisect.bisect_right(series[0], day)
        return series[0][i - 1] if i else None

    def _market_in_use(self, key: str, day: date) -> bool:
        """Arvostetaanko päivä ``day`` markkinadatalla (eikä omilla kaupoilla)?

        Markkinadata voittaa, paitsi kun se on jäänyt jälkeen: jos oma kauppa
        on yli :data:`_STALE_MARKET_DAYS` päivää uudempi kuin viimeisin
        markkinakurssi, sarja on katkennut (tunnus poistunut Yahoosta, väärä
        tunnus) ja tuoreempi kauppahinta on parempi tieto. Muuten omistus
        arvostettaisiin kuukausien takaiseen kurssiin ja uusi osto näyttäisi
        heti kurssieron verran voitolta tai tappiolta."""
        market = self._date_at(self._market.get(key), day)
        if market is None:
            return False
        derived = self._date_at(self._derived.get(key), day)
        return derived is None or (derived - market).days <= _STALE_MARKET_DAYS

    @property
    def closes(self) -> PriceLookup:
        """Tallennetut kurssit ilman päivänsisäisiä (ks. :class:`NowPrices`)."""
        return self

    def price(self, key: str, day: date) -> float | None:
        """Viimeisin päivälle ``day`` tai sitä ennen tunnettu kurssi euroina:
        markkinadata, kun se on käytössä (:meth:`_market_in_use`), muuten
        omista kaupoista johdettu. Kannan kurssit ovat toteutuneita (ks.
        :mod:`salkku.splits`), joten kumpikin vain euroistetaan."""
        series = self._market if self._market_in_use(key, day) else self._derived
        value = self._at(series.get(key), day)
        return None if value is None else self._to_eur(key, value, day)

    def currency(self, key: str) -> str:
        """Instrumentin (noteerauksen) valuutta."""
        return self._currency.get(key, self.base_currency)

    def next_date(self, key: str, day: date) -> date | None:
        """Seuraava päivä ``day``-päivän jälkeen, jolta paperilla on kurssi
        (markkinadata tai oma kauppahinta); None, jos ei ole. Ensimmäisen
        tulevan kurssin haku (:func:`price_or_next`, :meth:`salkku.ledger.Ledger._split_price`)
        hyppää suoraan sille eikä käy päiviä läpi yksitellen."""
        nexts = []
        for series in (self._market.get(key), self._derived.get(key)):
            if series:
                i = bisect.bisect_right(series[0], day)
                if i < len(series[0]):
                    nexts.append(series[0][i])
        return min(nexts) if nexts else None

    def has_market(self, key: str) -> bool:
        """Onko instrumentilla markkinadataa (ei pelkkiä omia kauppahintoja)?"""
        return key in self._market

    def market_date(self, key: str, day: date) -> date | None:
        """Viimeisin markkinadatan (ei omien kauppojen) päivä ``day``-päivään asti."""
        return self._date_at(self._market.get(key), day)

    def fx_date(self, currency: str, day: date) -> date | None:
        """Viimeisin talletettu valuuttakurssipäivä ``day``-päivään asti."""
        return self._date_at(self._fx.get(currency), day)

    def price_date(self, key: str, day: date) -> date | None:
        """Sen kurssin päivä, jonka :meth:`price` palauttaa."""
        if self._market_in_use(key, day):
            return self._date_at(self._market.get(key), day)
        return self._date_at(self._derived.get(key), day)

    def is_estimated(self, key: str, day: date) -> bool:
        """Perustuuko päivän ``day`` arvo omiin kauppahintoihin
        markkinadatan sijaan?"""
        return not self._market_in_use(key, day)


class LivePricer:
    """Nykyhinta euroina: päivänsisäinen kurssi, kun sellainen on saatu ja se
    kelpaa, muuten viimeisin päätöskurssi.

    Ei muuta :class:`PriceLookup`ia: päivänsisäiset kurssit eivät saa päätyä
    päätöskurssien historiaan (:func:`build_history`, Kehitys-kaavio) eivätkä
    ``price_asof``iin. ``quotes``: Yahoo-tunnus -> :class:`salkku.live.LiveQuote`."""

    def __init__(self, prices: PriceLookup, registry: Registry, quotes: dict,
                 as_of: date) -> None:
        self.prices = prices
        self.registry = registry
        self.quotes = quotes or {}
        self.as_of = as_of
        self.base = prices.base_currency
        #: Hylätyt kurssit (valuutta ei täsmää) käyttäjälle kerrottavaksi.
        self.rejected: list[str] = []

    def fx_now(self, currency: str) -> float | None:
        """Euroa per valuutan yksikkö päivänsisäisestä valuuttakurssista,
        tai None jos sellaista ei ole tai talletettu päätös on yhtä uusi.

        Vanhaa välimuistissa säilynyttä kurssia (esim. haku epäonnistui
        myöhemmin) ei käytetä uudemman talletetun päätöksen sijaan."""
        if currency == self.base:
            return 1.0
        q = self.quotes.get(kinds.fx_ticker(self.base, currency))
        if q is None or q.price <= 0 or (q.currency and q.currency != currency):
            return None
        if q.session_day > self.as_of:
            return None
        last = self.prices.fx_date(currency, self.as_of)
        if last is not None and q.session_day < last:
            return None
        return 1.0 / q.price

    def quote(self, key: str):
        """Instrumentin kelvollinen päivänsisäinen kurssi tai None."""
        inst = self.registry.get(key)
        if inst is None or not inst.yahoo_ticker:
            return None
        q = self.quotes.get(inst.yahoo_ticker)
        if q is None:
            return None
        cur = self.prices.currency(key)
        if q.currency and q.currency != cur:
            self.rejected.append(
                f"{inst.name}: päivänsisäinen kurssi on valuutassa {q.currency}, "
                f"instrumenttikartassa {cur} — käytetään päätöskurssia.")
            return None
        last = self.prices.market_date(key, self.as_of)
        # Ympäri vuorokauden noteerattavan (krypto, valuutta) saman päivän
        # rivi on kesken, kun päivä on vielä käynnissä: aiempi haku saattoi
        # tallentaa sen päätöskurssina (Yahoon rivi kattaa UTC-vuorokauden).
        # Silloin tuoreempi päivänsisäinen kurssi voittaa — muuten F5 ei
        # liikuttaisi sen hintaa ennen seuraavaa päivää.
        open_day = kinds.round_the_clock(q.kind)
        if last is not None and (q.session_day < last
                                 or (q.session_day == last and not open_day)):
            # Saman päivän virallinen päätöskurssi on jo talletettu (tai
            # uudempi): se voittaa, eikä nykytila eroa historiasta kohinan
            # (v7- ja historiahaun pyöristysero) verran.
            return None
        if q.session_day > self.as_of:
            return None
        return q

    def now(self, key: str):
        """(nykyhinta euroina tai None, käytetty päivänsisäinen kurssi tai
        None, euroistettiinko päivänsisäisellä valuuttakurssilla)."""
        q = self.quote(key)
        cur = self.prices.currency(key)
        fx_live = None if cur == self.base else self.fx_now(cur)
        if q is not None:
            fx = fx_live if fx_live is not None else self.prices.eur_per_unit(key, self.as_of)
            if fx is not None:
                return (q.price * fx,
                        q, fx_live is not None)
        close = self.prices.price(key, self.as_of)
        if close is None or fx_live is None:
            return close, None, False
        # Päätöskurssi, mutta valuuttakurssi nyt: ulkomaisen arvopaperin
        # euroarvo elää valuutan mukana myös silloin, kun sen pörssi on kiinni.
        fx_close = self.prices.eur_per_unit(key, self.as_of)
        if not fx_close:
            return close, None, False
        return close / fx_close * fx_live, None, True


class Valuation(Protocol):
    """Kurssihaun osa, jolla kirjanpito (:class:`~salkku.ledger.Ledger`) ja
    aikasarja (:func:`~salkku.engine.replay`) arvostavat omistukset.
    Toteutukset: :class:`PriceLookup` (päätöskurssit) ja :class:`NowPrices`
    (päätöskurssit + päivänsisäiset)."""

    @property
    def closes(self) -> PriceLookup:
        """Pelkät tallennetut päätöskurssit (ilman päivänsisäisiä)."""
        ...

    def price(self, key: str, day: date) -> float | None: ...

    def price_date(self, key: str, day: date) -> date | None: ...

    def next_date(self, key: str, day: date) -> date | None: ...


class NowPrices:
    """:class:`PriceLookup` päivänsisäisin hinnoin nykyhetken historiaa varten
    (:attr:`PortfolioState.history_now`).

    Päivänsisäisen kurssin saanut instrumentti arvostetaan sillä kurssin
    kaupankäyntipäivästä alkaen, ja ``as_of``-päivänä kaikki nykyhinnalla
    (myös päätöskurssi × päivänsisäinen valuuttakurssi). Muuten kuten
    alkuperäinen — siirtojen arvostus mukaan lukien, joten virrat kumoavat
    arvostuksen muutoksen kuten päätöskurssien historiassa."""

    def __init__(self, prices: PriceLookup, now_price: dict[str, float],
                 live_from: dict[str, date], as_of: date) -> None:
        self._prices = prices
        self._now = now_price
        self._from = live_from
        self._as_of = as_of

    @property
    def closes(self) -> PriceLookup:
        """Alla oleva päätöskurssien haku ilman päivänsisäisiä kursseja."""
        return self._prices

    def price(self, key: str, day: date) -> float | None:
        start = self._from.get(key)
        if (start is not None and day >= start) or (day >= self._as_of and key in self._now):
            return self._now[key]
        return self._prices.price(key, day)

    def next_date(self, key: str, day: date) -> date | None:
        """Kuten :meth:`PriceLookup.next_date`, mutta myös päivänsisäinen
        kurssi lasketaan: tänään listautunut paperi saa kurssin tänään."""
        nexts = [self._prices.next_date(key, day), self._from.get(key),
                 self._as_of if key in self._now else None]
        nexts = [d for d in nexts if d is not None and d > day]
        return min(nexts) if nexts else None

    def price_date(self, key: str, day: date) -> date | None:
        """Päätöskurssin päivä (:meth:`PriceLookup.price_date`) —
        päivänsisäinen kurssi ei muuta sitä. Siirron arvostus tarkistaa
        tällä vain, ettei paperin kurssi ole vanhentunut."""
        return self._prices.price_date(key, day)


def price_or_next(prices: Valuation, key: str, day: date) -> float | None:
    """Arvostuskurssi päivälle ``day``: :meth:`PriceLookup.price`, tai jos
    paperilla ei ole vielä yhtään kurssia, ensimmäinen kurssi enintään
    :data:`LISTING_LAG_DAYS` päivän päästä (esim. vaihdossa saatu paperi
    listautuu vasta seuraavana päivänä), kuten jakautumisessa
    (:meth:`salkku.ledger.Ledger._split_price`). Muuten markkina-arvo putoaisi
    vaihtopäivänä nollaan: TWR-indeksi jäisi pysyvästi nollaan, ja päivän
    muutoksen ja omistuksen jaksotuoton alkuarvo olisi 0 €.

    Yksi toteutus historialle, päivän muutoksen vertailuarvolle ja
    omistuksen jaksotuotolle, jotta ne arvostavat paperin samoin."""
    px = prices.price(key, day)
    if px is not None:
        return px
    # Seuraava kurssipäivä yhdellä haulla eikä päivä kerrallaan: historia
    # kysyy tätä joka päivälle myös pysyvästi kurssittomalle paperille.
    first = prices.next_date(key, day)
    if first is None or (first - day).days > LISTING_LAG_DAYS:
        return None
    return prices.price(key, first)


