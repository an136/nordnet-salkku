"""Tuoton erittely (Yhteenveto) ja Oma pääoma -kortin kryptojako."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

import pytest
from fakes import DAY0, tx

from salkku.models import Holding, Kind, Lot, PortfolioState, Position, realized_gains_losses, sum_since
from salkku.performance import prior_index
from salkku.service import LoadResult, performance_for
from salkku.summary import profit_breakdown


def _result(holdings, closed, crypto_keys, cash=0.0):
    st = PortfolioState(as_of=date(2026, 11, 15), holdings=holdings, closed=closed, cash=cash)
    return LoadResult(state=st, performance=performance_for(st), fetched_rows=0,
                      used_network=False, expected_close=st.as_of, last_fetch=None,
                      crypto_keys=frozenset(crypto_keys))


def _holding(key, qty, unit_cost, price, realized=0.0):
    p = Position(key=key, name=key, isin=key, qty=qty, cost=qty * unit_cost, realized=realized)
    p.lots.append(Lot(date(2026, 1, 1), qty, unit_cost))
    return Holding(position=p, price=price)


@pytest.mark.parametrize(("code", "label"), [("ALKU", "Alusta"), ("YTD", "Vuoden alusta")])
def test_erittely_summautuu_tuottoon(portfolio, code, label):
    """Samat jaksot kuin Yhteenveto-välilehdillä (Alusta, YTD)."""
    _, r = portfolio
    p = r.performance.period(code, label)
    since = None if code == "ALKU" else (p.start if p else None)
    b = profit_breakdown(r.state, r.performance, since, p)
    assert b.residual == pytest.approx(0.0, abs=0.01)
    if code == "ALKU":
        assert b.profit == pytest.approx(r.state.profit, abs=0.01)


def test_alusta_ilman_jaksoa_kayttaa_tilan_tuottoa(portfolio):
    _, r = portfolio
    b = profit_breakdown(r.state, r.performance, None, None)
    assert b.profit == pytest.approx(r.state.profit)
    assert b.net_flow == pytest.approx(r.state.net_deposits)
    assert b.residual == pytest.approx(0.0, abs=0.01)


def test_muut_erat_keraavat_luokittelemattomat():
    """Tunnistamaton tapahtuma ja kohdistamaton pidätys ovat tuotossa, joten
    ne näkyvät Muut erät -rivillä eivätkä putoa erittelystä."""
    st = PortfolioState(as_of=DAY0 + timedelta(days=30))
    st.transactions = [
        tx(1, Kind.DIVIDEND, 100.0, isin="ISIN1", security="Testi Oyj"),
        tx(1, Kind.TAX, -25.5, isin="ISIN1", security="Testi Oyj"),
        tx(2, Kind.TAX, -10.0),
        tx(3, Kind.OTHER, 4.0),
    ]
    st.dividend_events = [(DAY0 + timedelta(days=1), 100.0)]
    b = profit_breakdown(st, None, None, None)
    assert (b.dividends, b.tax, b.dividends_net) == pytest.approx((100.0, -25.5, 74.5))
    assert (b.orphan_tax, b.unknown) == pytest.approx((-10.0, 4.0))
    assert b.other == pytest.approx(-6.0)
    shown = [label for v, label in b.other_parts if abs(v) > 0.005]
    assert len(shown) == 2 and "Ennakonpidätys ilman arvopaperia" in shown[1]


def test_palkkio_ei_ole_erillinen_kuluera():
    """Välityspalkkio sisältyy kaupan summaan: se on erittelyssä, mutta ei
    erittelyrivien summassa (muuten se vähennettäisiin kahdesti)."""
    st = PortfolioState(as_of=DAY0 + timedelta(days=30))
    st.transactions = [
        tx(1, Kind.BUY, -1009.0, qty=10, price=100, fees=9.0, isin="I", security="S"),
        tx(2, Kind.BUY, -500.0, qty=5, price=100, isin="I", security="S"),
    ]
    b = profit_breakdown(st, None, None, None)
    assert (b.commission, b.trades, b.buys, b.paid_trades) == (9.0, 2, 2, 1)
    assert b.components_total == pytest.approx(0.0)


@pytest.mark.parametrize("code", ["YTD", "1V", "3KK", "ALKU"])
def test_jakson_erat_ja_realisoitumattoman_muutos_summautuvat_tuottoon(portfolio, code):
    """Yhteenvedon YTD-välilehti: realisoitumaton on muutos jakson alusta,
    jolloin erittely summautuu jakson tuottoon kuten Alusta-välilehdellä."""
    _service_, r = portfolio
    st = r.state
    p = r.performance.period(code, code)
    if p is None:
        pytest.skip("jaksoa ei ole")
    since = p.start
    totals: dict[Kind, float] = defaultdict(float)
    for t in st.transactions:
        if t.date >= since:
            totals[t.kind] += t.amount
    gains, losses = realized_gains_losses(st.realized_events, since)
    parts = (gains + losses + sum_since(st.dividend_events, since)
             + sum(totals[k] for k in (Kind.TAX, Kind.INTEREST, Kind.FEE, Kind.VAT,
                                       Kind.REBATE, Kind.OTHER))
             + sum_since(st.transfer_events, since))
    # Osinko ilman arvopaperia on kassassa mutta ei dividend_eventsissä.
    parts += sum(t.amount for t in st.transactions
                 if t.kind is Kind.DIVIDEND and not t.key and t.date >= since)
    hist = r.performance.history
    i0 = prior_index(hist, since)
    change = st.unrealized - (hist[i0].unrealized if i0 >= 0 else 0.0)
    assert parts + change == pytest.approx(p.profit_eur, abs=0.01)


def test_kryptojen_arvo_ja_voitto():
    """Avoin krypto: arvo 1 500, hankinta 2 000 → −500; lisäksi samasta
    kryptosta aiemmin realisoitunut +100 ja suljetusta kryptosta +40.
    Osake ei kuulu kryptoihin."""
    btc = _holding("BTC-EUR", 0.02, 100_000, 75_000, realized=100.0)
    osake = _holding("FI0001", 10, 10, 12)
    xrp = Position(key="XRP-EUR", name="XRP", isin="XRP-EUR", realized=40.0)
    r = _result([btc, osake], [xrp], {"BTC-EUR", "XRP-EUR"})
    value, profit = r.crypto_split()
    assert value == 1500.0
    assert profit == -500.0 + 100.0 + 40.0


def test_ei_kryptoja():
    r = _result([_holding("FI0001", 10, 10, 12)], [], set())
    assert r.crypto_split() == (0.0, 0.0)
