"""Kryptojen puuttuva päivärivi tuntidatasta (havaittu 14.11.2026: Yahoon
BTC-EUR- ja XRP-EUR-päivähistoriasta puuttui 13.11., tuntidata oli olemassa)."""

from __future__ import annotations

import sys
import types
from datetime import UTC, date, datetime, timedelta

import pandas as pd
import pytest

from salkku.config import Settings
from salkku.market import FetchPlan, MarketData
from salkku.pricestore import PriceStore

DAY = date(2026, 11, 13)


@pytest.fixture
def market(tmp_path):
    store = PriceStore(tmp_path / "market.db")
    yield MarketData(store, Settings())
    store.close()


class _CryptoYahoo:
    """Päivärivit ``daily``-sanakirjasta, tuntipalkit ``hours``-listasta
    (palkkien alkutunnit UTC:nä päivältä ``DAY``)."""

    def __init__(self, daily, hours=range(24), kind="CRYPTOCURRENCY"):
        self.daily = dict(daily)
        self.hours = list(hours)
        self.history_metadata = {"currency": "EUR", "exchangeTimezoneName": "UTC",
                                 "instrumentType": kind}
        self.calls: list[str] = []

    def Ticker(self, ticker):
        return self

    def history(self, *, start, end, interval, auto_adjust, raise_errors, actions=False):
        self.calls.append(interval)
        start, end = date.fromisoformat(start), date.fromisoformat(end)
        if interval == "1h":
            if not start <= DAY < end or not self.hours:
                return pd.DataFrame()
            idx = [datetime(DAY.year, DAY.month, DAY.day, h, tzinfo=UTC)
                   for h in self.hours]
            return pd.DataFrame({"Close": [100.0 + h for h in self.hours]},
                                index=pd.DatetimeIndex(idx))
        days = [d for d in sorted(self.daily) if start <= d < end]
        if not days:
            return pd.DataFrame()
        idx = [datetime(d.year, d.month, d.day, tzinfo=UTC) for d in days]
        return pd.DataFrame({"Close": [self.daily[d] for d in days],
                             "Stock Splits": [0.0] * len(days),
                             "Dividends": [0.0] * len(days)},
                            index=pd.DatetimeIndex(idx))


def _fetch_one(market, yf):
    return market._fetch_one(yf, "BTC-EUR", DAY - timedelta(days=3),
                             DAY + timedelta(days=1), DAY)


def test_puuttuva_paivarivi_otetaan_viimeisesta_tuntipalkista(market):
    yf = _CryptoYahoo({DAY - timedelta(days=1): 90.0})
    r = _fetch_one(market, yf)
    assert dict(r.narrow_prices)[DAY] == pytest.approx(123.0)    # klo 23 palkki
    assert "puuttuu" in r.warning


def test_keskenerainen_tuntidata_ei_kelpaa(market):
    yf = _CryptoYahoo({DAY - timedelta(days=1): 90.0}, hours=range(16))
    r = _fetch_one(market, yf)
    assert DAY not in dict(r.narrow_prices)
    assert r.warning is None


def test_paivarivin_ollessa_tuntidataa_ei_haeta(market):
    yf = _CryptoYahoo({DAY - timedelta(days=1): 90.0, DAY: 95.0})
    r = _fetch_one(market, yf)
    assert "1h" not in yf.calls
    assert dict(r.prices)[DAY] == pytest.approx(95.0)


def test_muulle_kuin_kryptolle_ei_tehda_tuntihakua(market):
    yf = _CryptoYahoo({DAY - timedelta(days=1): 90.0}, kind="EQUITY")
    _fetch_one(market, yf)
    assert "1h" not in yf.calls


def _run_fetch(market, yf, expected):
    plan = FetchPlan(expected=expected, needed={"BTC-EUR": DAY - timedelta(days=3)},
                     skipped=[], round_the_clock=frozenset({"BTC-EUR"}))
    sys.modules["yfinance"] = types.SimpleNamespace(Ticker=yf.Ticker)
    try:
        return market.fetch(plan, now=datetime.combine(expected + timedelta(days=1),
                                                       datetime.min.time()))
    finally:
        del sys.modules["yfinance"]


def test_myohemmin_taydentyva_paivarivi_korvaa_tuntiarvon(market):
    _run_fetch(market, _CryptoYahoo({DAY - timedelta(days=1): 90.0}), DAY)
    assert dict(market.store.series("BTC-EUR"))[DAY] == pytest.approx(123.0)

    # Seuraavana päivänä Yahoo on täydentänyt rivin: limittäinen haku korvaa.
    nxt = DAY + timedelta(days=1)
    yf = _CryptoYahoo({DAY - timedelta(days=1): 90.0, DAY: 122.5, nxt: 130.0})
    _run_fetch(market, yf, nxt)
    series = dict(market.store.series("BTC-EUR"))
    assert series[DAY] == pytest.approx(122.5)
    assert series[nxt] == pytest.approx(130.0)
