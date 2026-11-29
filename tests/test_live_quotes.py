"""Päivänsisäiset kurssit: varareitti ja kryptojen 24 h lähtöarvo."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta

import pandas as pd
import pytest

from salkku import live
from salkku.live import LiveQuote, LiveQuotes, fetch_live


def _quote(ticker, price, day, currency="EUR", kind="EQUITY"):
    t = datetime(day.year, day.month, day.day, 14, 0, tzinfo=UTC)
    return LiveQuote(ticker, price, t, day, currency, "REGULAR", kind)


class _HttpError(OSError):
    """Kuten requests.HTTPError: OSError, jonka mukana on vastaus."""

    def __init__(self, status):
        super().__init__(f"{status} Client Error")
        self.response = type("R", (), {"status_code": status})()


def _crypto_quote(ticker, t, prev=None):
    return LiveQuote(ticker=ticker, price=100.0, time=t, session_day=t.date(),
                     kind="CRYPTOCURRENCY", prev_24h=prev)


NOW = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)


def _crypto_quote_now(ticker):
    return LiveQuote(ticker=ticker, price=100.0, time=NOW, session_day=NOW.date(),
                     kind="CRYPTOCURRENCY")


class _FakeTicker:
    calls = 0

    def __init__(self, ticker):
        self.ticker = ticker

    def history(self, **kw):
        type(self).calls += 1
        idx = pd.date_range("2026-11-13 10:00", periods=12, freq="15min", tz="UTC")
        return pd.DataFrame({"Close": [float(i) for i in range(1, 13)]}, index=idx)


class _FakeYf:
    Ticker = _FakeTicker


def test_v7_http_virhe_kayttaa_varareittia():
    """401/429 v7-rajapinnalta ei ole verkkokatko: varareitti yritetään."""
    def torjuttu(symbols):
        raise _HttpError(401)

    asked = []

    def chart(yf, symbols):
        asked.extend(symbols)
        return {"AAPL": _quote("AAPL", 200.0, date(2026, 11, 6), "USD")}

    quotes, warnings = fetch_live(["AAPL"], v7=torjuttu, chart=chart)
    assert asked == ["AAPL"]
    assert quotes["AAPL"].price == 200.0 and warnings == []


def test_varareitti_kokoaa_kaikki_tunnukset(monkeypatch):
    monkeypatch.setattr(
        live, "_fetch_chart_one",
        lambda yf, s: None if s == "X" else _quote(s, 1.0, date(2026, 11, 6)))
    symbols = [f"T{i}" for i in range(20)] + ["X"]
    got = live._fetch_chart(None, symbols)
    assert set(got) == set(symbols) - {"X"}


@pytest.mark.parametrize("virhe", [
    ImportError("cannot import name '_QUERY1_URL_'"),
    AttributeError("'YfData' object has no attribute 'get_raw_json'"),
])
def test_yfinancen_sisaisen_rakenteen_muutos_siirtyy_varareittiin(virhe):
    """Ennen: muu kuin HTTP-virhe tulkittiin verkkokatkoksi, joten yfinancen
    päivitys olisi vienyt päivän kurssit kokonaan."""
    def v7(symbols):
        raise virhe

    q = live.LiveQuote("NOKIA.HE", 7.0, datetime(2026, 11, 6, 15, 0),
                       date(2026, 11, 6), "EUR")
    quotes, warnings = live.fetch_live(["NOKIA.HE"], v7=v7,
                                       chart=lambda yf, s: {"NOKIA.HE": q})
    assert quotes == {"NOKIA.HE": q} and not warnings


def test_hidas_24h_haku_ei_varoita_kursseista():
    now = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)

    def slow_refs(yf, quotes):
        time.sleep(1.0)
        return {}

    quotes, warnings = fetch_live(["BTC-EUR"], v7=lambda s: {"BTC-EUR": _crypto_quote("BTC-EUR", now)},
                                  chart=lambda yf, s: {}, deadline=0.2, refs=slow_refs)
    assert "BTC-EUR" in quotes
    assert warnings == []


def test_24h_lahtoarvo_sailyy_jos_haku_epaonnistuu(monkeypatch):
    from salkku import live
    t0 = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
    start = t0 - timedelta(hours=26)
    # Aiemman haun palkit: päättyvät 15 min välein, päätös = palkin numero.
    bars = [(start + timedelta(minutes=15 * (i + 1)), float(i + 1)) for i in range(16)]
    monkeypatch.setattr(live, "_bar_cache", {"BTC-EUR": bars})
    lq = LiveQuotes()
    lq.merge({"BTC-EUR": _crypto_quote("BTC-EUR", t0, prev=95.0)})
    # 15 min myöhemmin 24 h -haku epäonnistui: lähtöarvo uuden kurssin ajalle
    # (tavoite 13.11. 12.15 -> palkki, joka päättyy 12.15 = 9.), ei edellisen
    # kurssin lähtöarvo 95.
    lq.merge({"BTC-EUR": _crypto_quote("BTC-EUR", t0 + timedelta(minutes=15))})
    assert lq.get("BTC-EUR").prev_24h == 9.0
    # Palkit eivät kata tavoitetta: ei lähtöarvoa (muutos päätöksestä).
    lq.merge({"BTC-EUR": _crypto_quote("BTC-EUR", t0 + timedelta(hours=5))})
    assert lq.get("BTC-EUR").prev_24h is None


def test_varareitin_virhe_ei_ole_aikakatko():
    def broken_chart(yf, symbols):
        raise RuntimeError("yfinancen rakenne muuttui")

    quotes, warnings = fetch_live(
        ["BTC-EUR", "XYZ.HE"], v7=lambda s: {"BTC-EUR": _crypto_quote_now("BTC-EUR")},
        chart=broken_chart, deadline=2.0, refs=lambda yf, q: {})
    assert "BTC-EUR" in quotes
    assert len(warnings) == 1
    assert "keskeytyi virheeseen" in warnings[0] and "ajoissa" not in warnings[0]


def test_24h_lahtoarvo_valimuistista_saman_palkin_aikana(monkeypatch):
    monkeypatch.setattr(live, "_bar_cache", {})
    _FakeTicker.calls = 0
    q = _crypto_quote_now("ETH-EUR")
    # Tavoite 13.11. klo 12.00: viimeinen päättynyt palkki 11.45–12.00 (8.).
    assert live._fetch_ref_one(_FakeYf, q) == 8.0
    assert _FakeTicker.calls == 1
    # 10 min myöhemmin tavoite 12.10: sama palkki on yhä uusin -> ei hakua.
    later = LiveQuote(**{**q.__dict__, "time": NOW + timedelta(minutes=10)})
    assert live._fetch_ref_one(_FakeYf, later) == 8.0
    # 20 min myöhemmin tavoite 12.20: seuraava palkki löytyy muistissa
    # olevista palkeista -> ei hakua.
    later = LiveQuote(**{**q.__dict__, "time": NOW + timedelta(minutes=20)})
    assert live._fetch_ref_one(_FakeYf, later) == 9.0
    assert _FakeTicker.calls == 1
    # Tavoite palkkien ulkopuolella (viimeinen päättyy 13.00) -> haetaan.
    later = LiveQuote(**{**q.__dict__, "time": NOW + timedelta(hours=1, minutes=5)})
    live._fetch_ref_one(_FakeYf, later)
    assert _FakeTicker.calls == 2


def test_varareitti_palauttaa_loydetyt_kurssit(monkeypatch):
    def one(_yf, ticker):
        if ticker == "EI.HE":
            return None
        return live._quote_from(ticker, 10.0, 1_800_000_000, "EUR", "Europe/Helsinki", None)

    monkeypatch.setattr(live, "_fetch_chart_one", one)

    got = live._fetch_chart(None, ["A.HE", "EI.HE", "B.HE"])

    assert sorted(got) == ["A.HE", "B.HE"]
