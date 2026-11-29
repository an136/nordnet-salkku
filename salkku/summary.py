"""Tuoton erittely Yhteenveto-taulukkoon (ilman Qt:ta).

Käyttöliittymä vain näyttää :func:`profit_breakdown`in luvut, joten
erittelyn täsmäämisen tuottoon voi testata ilman ikkunaa
(:attr:`ProfitBreakdown.residual`).

Erittelyn rivit summautuvat tuottoon::

    tuotto = realisoitumaton + realisoitunut + osingot (brutto)
             + ennakonpidätys + korot + kulut + muut erät

Välityspalkkio ei ole oma rivinsä tässä summassa: se sisältyy kaupan
summaan ja siten jo hankinta-arvoon ja realisoituneeseen tulokseen.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from .models import Kind, PortfolioState, realized_gains_losses, sum_since
from .performance import prior_index


@dataclass
class ProfitBreakdown:
    # Tilannekuva nyt (sama molemmilla välilehdillä)
    cost: float
    value: float
    reserved: float
    #: Koko historia: markkina-arvo − hankinta-arvo. Jaksolla: muutos
    #: jaksoa edeltävästä päivästä.
    unrealized: float
    real_gain: float
    real_loss: float
    dividends: float
    #: Osinkoihin kohdistettu ennakonpidätys (negatiivinen).
    tax: float
    interest: float
    #: Erittely: kauppojen välityspalkkiot (sisältyvät jo hankinta-arvoon).
    commission: float
    trades: int
    buys: int
    paid_trades: int
    fees: float
    #: Tuotossa mutta ei muissa riveissä: tunnistamattomat tapahtumat,
    #: kohdistamaton ennakonpidätys ja arvopaperisiirroilla ulos viety tulos.
    unknown: float
    orphan_tax: float
    transferred: float
    net_flow: float
    profit: float
    twr: float | None = None
    xirr: float | None = None
    #: (arvo, selite) muiden erien osille, työkaluvihjettä varten.
    other_parts: list[tuple[float, str]] = field(default_factory=list)

    @property
    def realized(self) -> float:
        return self.real_gain + self.real_loss

    @property
    def dividends_net(self) -> float:
        return self.dividends + self.tax

    @property
    def other(self) -> float:
        return self.unknown + self.orphan_tax + self.transferred

    @property
    def components_total(self) -> float:
        """Erittelyrivien summa — pitäisi olla sama kuin :attr:`profit`."""
        return (self.unrealized + self.realized + self.dividends + self.tax
                + self.interest + self.fees + self.other)

    @property
    def residual(self) -> float:
        """Tuotto miinus erittelyrivien summa (täsmätessä 0)."""
        return self.profit - self.components_total


def dividend_summary(st: PortfolioState, since: date | None) -> tuple[float, float, float]:
    """Yhteenvedon (brutto, ennakonpidätys, netto) osingoista, pidätys
    negatiivisena kuten tapahtumissa.

    Brutto tulee ``dividend_events``istä, jotka ohittavat rivit ilman
    arvopaperia (ks. :class:`salkku.ledger.Ledger`) — samoin kuin
    Osingot-sivu. Pidätys rajataan samalla vartijalla ja samaan
    ajanjaksoon (``as_of`` mukaan lukien); muuten kohdistamaton verorivi
    olisi pidätyksessä mutta sen osinko ei bruttossa, eikä brutto −
    pidätys täsmäisi nettoon eikä Osingot-sivun lukuihin."""
    gross = sum_since(st.dividend_events, since)
    tax = sum(t.amount for t in st.transactions
              if t.kind is Kind.TAX and t.key and t.date <= st.as_of
              and (since is None or t.date >= since))
    return gross, tax, gross + tax


def profit_breakdown(st: PortfolioState, performance, since: date | None,
                     period=None) -> ProfitBreakdown:
    """Tuoton erittely koko historialle (``since=None``) tai jaksolle
    ``since``-päivästä alkaen. ``period`` on sama
    :class:`~salkku.performance.PeriodResult` kuin KPI-korteissa: nettotalletukset,
    tuotto ja TWR tulevat siitä, ei erillisestä laskennasta."""
    totals: dict[Kind, float] = defaultdict(float)
    for t in st.transactions:
        if since is None or t.date >= since:
            totals[t.kind] += t.amount

    # Realisoitumaton jaksolla: muutos jakson alusta. Lähtökohta on sama
    # jaksoa edeltävä päivä kuin tuotolla (Performance.period).
    unreal = st.unrealized
    if since is not None:
        hist = performance.history if performance is not None else []
        i0 = prior_index(hist, since) if hist else -1
        if 0 <= i0 < len(hist):
            unreal -= hist[i0].unrealized

    gains, losses = realized_gains_losses(st.realized_events, since)
    div, tax, _ = dividend_summary(st, since)

    trades = [t for t in st.transactions if t.kind in (Kind.BUY, Kind.SELL)
              and (since is None or t.date >= since)]
    unknown = totals[Kind.OTHER]
    orphan_tax = sum(t.amount for t in st.transactions
                     if t.kind is Kind.TAX and not t.key
                     and (since is None or t.date >= since))
    transferred = sum_since(st.transfer_events, since)

    net_flow = period.net_flow if period else (st.net_deposits if since is None else 0.0)
    profit = period.profit_eur if period else (st.profit if since is None else 0.0)
    return ProfitBreakdown(
        cost=st.cost_basis, value=st.market_value, reserved=st.reserved,
        unrealized=unreal, real_gain=gains, real_loss=losses,
        dividends=div, tax=tax, interest=totals[Kind.INTEREST],
        commission=sum(t.fees for t in trades), trades=len(trades),
        buys=sum(1 for t in trades if t.kind is Kind.BUY),
        paid_trades=sum(1 for t in trades if t.fees > 0),
        fees=totals[Kind.FEE] + totals[Kind.VAT] + totals[Kind.REBATE],
        unknown=unknown, orphan_tax=orphan_tax, transferred=transferred,
        net_flow=net_flow, profit=profit,
        twr=period.twr if period else None,
        xirr=performance.xirr(since) if performance is not None else None,
        other_parts=[
            (unknown, "Tunnistamattomat tapahtumatyypit (Tapahtumat-välilehden "
                      "laji \"Muu\")"),
            (orphan_tax, "Ennakonpidätys ilman arvopaperia (ei kohdistu osinkoon)"),
            (transferred, "Arvopaperisiirroilla ulos viedyn omistuksen tulos "
                          "(siirto ei ole myynti)"),
        ],
    )
