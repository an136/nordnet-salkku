"""Yhden arvopaperin tiedot omistusnäkymään (ilman Qt:ta).

Kaikki luvut johdetaan samasta :class:`~salkku.models.PortfolioState`ista ja
:class:`~salkku.prices.PriceLookup`ista kuin Omistukset- ja Suljetut
positiot -taulukot, jotta näkymä ei voi laskea eri tavalla kuin ne:

* avoin tuotto = markkina-arvo − FIFO-hankinta-arvo (``Holding.gain``)
* toteutunut tuotto = myyntien FIFO-tulosten summa (``Position.realized``)
* osingot brutto, kaikki tälle arvopaperille koskaan maksetut
  (``Position.dividends``); lähdeverot erikseen (``Position.taxes``)
* kokonaistuotto = avoin + toteutunut + osingot (brutto, kuten muuallakin)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from .models import (
    CENT,
    Holding,
    Kind,
    PortfolioState,
    Position,
    Sale,
    Transaction,
    held_after,
    tx_sort_key,
)
from .performance import _xirr, period_start
from .prices import price_or_next

#: Kurssikäyrän jaksot (koodi, nimi). Koodit ovat samat kuin
#: :func:`salkku.performance.period_start`issa; "OMISTUS" alkaa nykyisen
#: omistuksen vanhimmasta erästä (suljetulla ensimmäisestä ostosta).
CHART_PERIODS = [
    ("1PV", "1 pv"), ("1VK", "1 vk"), ("1KK", "1 kk"), ("3KK", "3 kk"), ("6KK", "6 kk"),
    ("YTD", "YTD"), ("1V", "1 v"), ("3V", "3 v"), ("5V", "5 v"),
    ("OMISTUS", "Omistusaika"),
]

#: Lyhin aikaväli, jolta omistuksen XIRR näytetään: vuositettuna muutaman
#: päivän tuotto paisuu satoihin prosentteihin.
XIRR_MIN_DAYS = 30


@dataclass
class LotRow:
    """Yksi jäljellä oleva FIFO-hankintaerä."""

    date: date
    qty: float
    unit_cost: float
    cost: float
    value: float
    dividends: float
    days: int
    #: Omistettu vähintään 10 vuotta (hankintameno-olettama 40 %, muuten 20 %).
    long_held: bool = False
    #: Oston kulut €/kpl (sisältyy ``unit_cost``iin; siirretyllä erällä 0).
    unit_fee: float = 0.0

    @property
    def fees(self) -> float:
        """Erän jäljellä olevien kappaleiden osuus oston kuluista."""
        return self.qty * self.unit_fee

    @property
    def gain(self) -> float:
        return self.value - self.cost

    @property
    def gain_pct(self) -> float | None:
        return self.gain / self.cost if self.cost > 0 else None

    @property
    def deemed_rate(self) -> float:
        return 0.40 if self.long_held else 0.20

    @property
    def deemed_cost(self) -> float:
        """Hankintameno-olettama, jos erä myytäisiin nykykurssilla."""
        return self.value * self.deemed_rate

    @property
    def uses_deemed(self) -> bool:
        """Onko olettama todellista hankintamenoa edullisempi? Olettamalla
        ei voi tehdä tappiota, joten tappiollisella erällä ei koskaan."""
        return self.gain > 0 and self.deemed_cost > self.cost

    @property
    def taxable_gain(self) -> float:
        """Arvio verotettavasta luovutusvoitosta (tai tappiosta), jos erä
        myytäisiin nykykurssilla ilman myyntikuluja: edullisempi
        hankintameno vähennetään."""
        return self.value - (self.deemed_cost if self.uses_deemed else self.cost)


def held_ten_years(bought: date, as_of: date) -> bool:
    """Onko ostopäivästä kulunut vähintään 10 vuotta (karkauspäivä 1.3.)."""
    try:
        anniversary = bought.replace(year=bought.year + 10)
    except ValueError:                          # 29.2. → 1.3.
        anniversary = date(bought.year + 10, 3, 1)
    return as_of >= anniversary


@dataclass
class DividendYear:
    """Arvopaperin osingot yhdeltä vuodelta (irtoamispäivän mukaan)."""

    year: int
    gross: float
    tax: float
    #: Osakekohtaiset osingot yhteensä (€/kpl), kaikki vuoden maksut.
    per_share: float

    @property
    def net(self) -> float:
        return self.gross - self.tax


@dataclass
class Trade:
    """Osto tai myynti kurssikäyrän merkiksi: hinta euroina kuluineen."""

    date: date
    kind: Kind
    qty: float
    unit_eur: float


@dataclass
class HoldingDetail:
    key: str
    name: str
    isin: str
    ticker: str | None
    currency: str
    position: Position
    #: Avoimen omistuksen rivi; suljetulla None.
    holding: Holding | None
    as_of: date
    weight: float = 0.0
    lots: list[LotRow] = field(default_factory=list)
    sales: list[Sale] = field(default_factory=list)
    transactions: list[Transaction] = field(default_factory=list)
    #: Päätöskurssit euroina, vain päivät joilta on oma kurssi.
    prices: list[tuple[date, float]] = field(default_factory=list)
    trades: list[Trade] = field(default_factory=list)
    xirr: float | None = None
    #: Omistusajan alku: vanhin jäljellä oleva erä (suljetulla 1. osto).
    held_since: date | None = None
    periods: list[PeriodRow] = field(default_factory=list)
    dividend_years: list[DividendYear] = field(default_factory=list)
    #: Kuluvan vuoden vielä saamatta oleva osinko euroina (arvio, brutto).
    dividend_forward: float = 0.0
    #: Yahoon seuraava osinkotieto: (irtoamispäivä, maksupäivä,
    #: vuosiosinko €/kpl, viimeisin osinko €/kpl) tai None.
    forward_info: tuple | None = None
    #: Yhtiön tunnusluvut (:class:`salkku.fundamentals.Fundamentals`) tai None.
    company: object | None = None
    #: Euroa per noteerausvaluutan yksikkö (päivänsisäisen käyrän muunnos).
    eur_rate: float | None = None

    @property
    def prev_close(self) -> float | None:
        """Päivän muutoksen lähtökurssi euroina (edellinen päätös; kryptolla
        kurssi 24 h sitten) — sama kuin omistusrivin päivän muutoksessa."""
        h = self.holding
        if h is None or not h.price:
            return None
        prev = h.price - h.unit_change
        return prev if prev > 0 else None

    def week52(self) -> tuple[float, date, float, date] | None:
        """52 viikon ylin ja alin euroina päivineen: päätöskurssit viimeisen
        365 päivän ajalta sekä nykyinen kurssi (ylin, päivä, alin, päivä)."""
        since = self.as_of - timedelta(days=365)
        points = [(d, px) for d, px in self.prices if d > since]
        h = self.holding
        if h is not None and h.price:
            points.append((h.price_date or self.as_of, h.price))
        if not points:
            return None
        hi = max(points, key=lambda p: (p[1], p[0]))
        lo = min(points, key=lambda p: (p[1], -p[0].toordinal()))
        return hi[1], hi[0], lo[1], lo[0]

    def dividends_12m_per_share(self) -> float:
        """Viimeisen 365 päivän osingot €/kpl (irtoamispäivän mukaan)."""
        since = self.as_of - timedelta(days=365)
        return sum(t.amount / t.qty for t in self.transactions
                   if t.kind is Kind.DIVIDEND and t.qty > 0 and t.date > since)

    @property
    def yield_on_cost(self) -> float | None:
        """12 kk osingot nykyiselle määrälle / FIFO-hankinta-arvo."""
        if not self.is_open or self.fifo_cost <= 0:
            return None
        return self.dividends_12m_per_share() * self.position.qty / self.fifo_cost

    @property
    def yield_now(self) -> float | None:
        """12 kk osingot €/kpl / nykyinen kurssi."""
        price = self.holding.price if self.holding else None
        if not price:
            return None
        return self.dividends_12m_per_share() / price

    @property
    def is_open(self) -> bool:
        return self.holding is not None

    @property
    def market_value(self) -> float:
        return self.holding.market_value if self.holding else 0.0

    @property
    def fifo_cost(self) -> float:
        return self.position.fifo_cost if self.holding else 0.0

    @property
    def unrealized(self) -> float:
        return self.holding.gain if self.holding else 0.0

    @property
    def unrealized_pct(self) -> float | None:
        c = self.fifo_cost
        return self.unrealized / c if c > 0 else None

    @property
    def realized(self) -> float:
        return self.position.realized

    @property
    def dividends(self) -> float:
        return self.position.dividends

    @property
    def taxes(self) -> float:
        return self.position.taxes

    @property
    def total_return(self) -> float:
        return self.unrealized + self.realized + self.dividends

    @property
    def held_days(self) -> int | None:
        if self.held_since is None:
            return None
        end = self.as_of if self.is_open else (self.position.last_trade or self.as_of)
        return (end - self.held_since).days

    def chart_start(self, code: str) -> date | None:
        """Kurssikäyrän jakson ensimmäinen päivä (``None``: ei kursseja).
        "1 pv" piirretään päivänsisäisistä kursseista, ei päätöskursseista."""
        if not self.prices or code == "1PV":
            return None
        end = self.prices[-1][0]
        inception = self.held_since or self.prices[0][0]
        if code == "OMISTUS":
            return inception
        return period_start(code, end, self.prices[0][0])


def holding_detail(state: PortfolioState, prices, key: str,
                   ticker: str | None = None, currency: str = "EUR",
                   performance=None, dividend_forward: float = 0.0,
                   forward_info: tuple | None = None, company=None,
                   eur_rate: float | None = None,
                   ) -> HoldingDetail | None:
    """Kokoa arvopaperin ``key`` tiedot. ``prices``: latauksen
    :class:`~salkku.prices.PriceLookup` (vain luku, ei tietokantaa).
    Palauttaa None, jos avaimelle ei ole positiota."""
    holding = next((h for h in state.holdings if h.position.key == key), None)
    position = holding.position if holding else next(
        (p for p in state.closed if p.key == key), None)
    if position is None:
        return None
    txs = [t for t in state.transactions if t.key == key]
    as_of = state.as_of

    detail = HoldingDetail(
        key=key, name=position.name, isin=position.isin,
        ticker=ticker if ticker is not None else (holding.ticker if holding else None),
        currency=currency, position=position, holding=holding, as_of=as_of,
        sales=[s for s in state.sales if s.key == key],
        transactions=txs,
    )
    if holding is not None:
        total = state.market_value
        detail.weight = holding.market_value / total if total else 0.0
        price = holding.price or 0.0
        detail.lots = [
            LotRow(date=lot.date, qty=lot.qty, unit_cost=lot.unit_cost,
                   cost=lot.qty * lot.unit_cost, value=lot.qty * price,
                   dividends=lot.dividends, days=(as_of - lot.date).days,
                   long_held=held_ten_years(lot.date, as_of),
                   unit_fee=lot.unit_fee)
            for lot in position.lots
        ]
        detail.held_since = min((lot.date for lot in position.lots), default=None)
    else:
        detail.held_since = position.first_buy

    detail.trades = [
        Trade(t.date, t.kind, t.qty, abs(t.amount) / t.qty)
        for t in txs if t.kind in (Kind.BUY, Kind.SELL) and t.qty > 0
    ]
    detail.prices = price_series(prices, key, txs, state.price_asof or as_of)
    detail.xirr = holding_xirr(txs, detail.market_value, as_of)
    detail.periods = period_rows(state, performance, prices, key, holding)
    detail.dividend_years = dividend_years(txs)
    detail.dividend_forward = dividend_forward if holding is not None else 0.0
    detail.forward_info = forward_info if holding is not None else None
    detail.company = company
    detail.eur_rate = eur_rate
    return detail


def dividend_years(txs: list[Transaction]) -> list[DividendYear]:
    """Osingot ja ennakonpidätykset vuosittain, uusin ensin."""
    years: dict[int, DividendYear] = {}
    for t in txs:
        if t.kind not in (Kind.DIVIDEND, Kind.TAX):
            continue
        y = years.setdefault(t.date.year, DividendYear(t.date.year, 0.0, 0.0, 0.0))
        if t.kind is Kind.DIVIDEND:
            y.gross += t.amount
            if t.qty > 0:
                y.per_share += t.amount / t.qty
        else:
            y.tax += -t.amount
    return sorted(years.values(), key=lambda y: -y.year)


def price_series(prices, key: str, txs: list[Transaction], end: date
                 ) -> list[tuple[date, float]]:
    """Päätöskurssit euroina ensimmäisestä tapahtumasta päivään ``end``.
    Vain päivät, joilta on oma kurssi (ei viikonloppujen toistoa)."""
    if prices is None or not txs:
        return []
    day = min(t.date for t in txs)
    out: list[tuple[date, float]] = []
    while day <= end:
        if prices.price_date(key, day) == day:
            px = prices.price(key, day)
            if px is not None:
                out.append((day, px))
        day += timedelta(days=1)
    return out


def current_cycle(txs: list[Transaction]) -> list[Transaction]:
    """Nykyisen omistuksen tapahtumat: ne, jotka ovat viimeisimmän
    nollaan menon (kaikki myyty tai siirretty pois) jälkeen."""
    ordered = sorted(txs, key=tx_sort_key)
    qty_now = 0.0
    start = 0
    for i, t in enumerate(ordered):
        qty_now = held_after(qty_now, t)
        if t.kind in (Kind.SELL, Kind.SEC_OUT) and not qty_now:
            start = i + 1
    return ordered[start:]


def holding_xirr(txs: list[Transaction], market_value: float, as_of: date
                 ) -> float | None:
    """Nykyisen omistuksen rahapainotettu vuosituotto: ostot, myynnit ja
    osingot (brutto) kassavirtoina, nykyarvo loppuarvona.

    Vain nykyinen omistusjakso (:func:`current_cycle`): kokonaan myyty ja
    myöhemmin uudelleen ostettu arvopaperi antaisi muuten koko historiasta
    harhaanjohtavan luvun — esim. muutama aiempi lyhyt kauppa voi nostaa
    vuosituoton satoihin prosentteihin. Myydylle
    omistukselle ei lasketa (None). Arvopaperisiirroilla ei ole
    kassavirtaa, joten niiden kanssa tulos olisi väärä — silloin None."""
    if market_value <= 0:
        return None
    cycle = current_cycle(txs)
    if any(t.kind in (Kind.SEC_IN, Kind.SEC_OUT) for t in cycle):
        return None
    flows = sorted((t.date, t.amount) for t in cycle
                   if t.kind in (Kind.BUY, Kind.SELL, Kind.DIVIDEND) and t.amount)
    flows.append((as_of, market_value))
    if len(flows) < 2 or (flows[-1][0] - flows[0][0]).days < XIRR_MIN_DAYS:
        return None
    if not any(a < 0 for _, a in flows) or not any(a > 0 for _, a in flows):
        return None
    return _xirr(flows)


def window(points: list[tuple[date, float]], start: date
           ) -> tuple[list[tuple[date, float]], float | None]:
    """Jakson pisteet ja muutos: lähtökohta on jaksoa edeltävä viimeisin
    kurssi (sama periaate kuin tuottojaksoissa), sen puuttuessa jakson
    ensimmäinen. Palautetut pisteet alkavat lähtökohdasta."""
    before = [p for p in points if p[0] < start]
    inside = [p for p in points if p[0] >= start]
    shown = ([before[-1]] if before else []) + inside
    if len(shown) < 2 or shown[0][1] <= 0:
        return shown, None
    return shown, shown[-1][1] / shown[0][1] - 1.0


# ------------------------------------------------------------ jaksotuotot

@dataclass
class PeriodRow:
    """Arvopaperin tuotto yhdeltä Tuottojaksot-jaksolta.

    ``profit`` = loppuarvo − alkuarvo − ostot + myynnit + osingot (brutto):
    sama kuin salkun arvopapereiden tuotto (realisoitumattoman muutos +
    realisoitunut + osingot) tälle arvopaperille rajattuna.

    Arvopaperina tullut tai lähtenyt arvo (``PortfolioState.transfer_flows``:
    talletukseksi tai nostoksi tulkittu AP PANO / AP OTTO ja arvopaperin
    vaihto) on mukana ostoissa ja myynneissä siirtopäivän arvollaan, kuten
    salkun laskennassa — siirto ei ole tuottoa eikä tappiota. Lisäosakkeet ja
    yhtiötapahtumien rahattomat toimitukset ovat tuottoa (niistä ei makseta)."""

    code: str
    label: str
    #: Vertailukohdan päivä (jaksoa edeltävä päivä) ja loppupäivä.
    base_day: date | None
    end: date
    start_value: float
    buys: float
    sells: float
    dividends: float
    end_value: float
    #: Arvopaperin kurssimuutos jaksolla osuutena, euroina laskettuna (None: ei kurssia).
    price_change: float | None

    @property
    def profit(self) -> float:
        return self.end_value - self.start_value - self.buys + self.sells + self.dividends

    @property
    def capital(self) -> float:
        """Jaksolla sijoitettu pääoma: alkuarvo + ostot."""
        return self.start_value + self.buys

    @property
    def profit_pct(self) -> float | None:
        """Yksinkertainen tuotto-%: tuotto / (alkuarvo + ostot). Ei
        aikapainotettu — ostojen ajoitus vaikuttaa siihen."""
        return self.profit / self.capital if self.capital > CENT else None


def period_rows(state: PortfolioState, performance, prices, key: str,
                holding: Holding | None) -> list[PeriodRow]:
    """Arvopaperin tuotto Tuottojaksot-taulukon jaksoilla (ilman "1 pv",
    joka on omistusrivin päivän muutos). Jaksojen alku- ja loppupäivä
    tulevat salkun omasta :class:`~salkku.performance.Performance`sta, jotta
    ne ovat samat kuin Tuottojaksot-taulukossa.

    Luvut ovat salkun aikasarjasta (``performance.history``), kuten päivän
    muutos: alkuarvo on vertailupäivän tila
    (:attr:`~salkku.models.DaySnapshot.positions`) ja ostot, myynnit ja
    osingot jakson päivien kaupat (:attr:`~salkku.models.DaySnapshot.trades`)
    — kirjanpidon säännöt (siirrot, vaihdot, yhtiötapahtumat) tulevat siis
    sieltä eikä niitä toisteta tässä. Loppuarvo on omistusrivin arvo.
    Ennen aikasarjan alkua sattuneita tapahtumia ei ole aikasarjan kaupoissa;
    sovellus aloittaa aikasarjan ensimmäisestä tapahtumasta."""
    from .performance import PERIODS

    if performance is None or not performance.history \
            or not any(t.key == key for t in state.transactions):
        return []
    history = performance.history
    first_day = history[0].day
    end_value = holding.market_value if holding is not None else 0.0
    end_price = holding.price if holding is not None else None
    rows: list[PeriodRow] = []
    for code, label in PERIODS:
        if code == "1PV":
            continue
        pr = performance.period(code, label)
        if pr is None:
            continue
        base_day = pr.start - timedelta(days=1)
        if base_day < first_day:
            base_day = None
        start_value = 0.0
        base_price = None
        if base_day is not None:
            held = history[(base_day - first_day).days].positions.get(key)
            start_value = held.value if held is not None else 0.0
            # Kurssimuutos myös, kun paperia ei vielä omistettu jakson alussa.
            base_price = (price_or_next(prices, key, base_day)
                          if prices is not None else None)
        buys = sells = divs = 0.0
        for snap in history:
            if (base_day is not None and snap.day <= base_day) or snap.day > pr.end:
                continue
            tr = snap.trades.get(key)
            if tr is not None:
                buys += tr.bought
                sells += tr.sold
                divs += tr.dividends
        change = (end_price / base_price - 1.0
                  if end_price and base_price else None)
        rows.append(PeriodRow(code, label, base_day, pr.end, start_value, buys,
                              sells, divs, end_value, change))
    return rows
