"""Noteerausvaluutta Yahoolta (vaihe 1): valuuttaa ei arvata tunnuksen
päätteestä, alayksiköt (GBp) hylätään, myöhään sulkeutuvat pörssit päätellään
Yahoon aikavyöhykkeestä ja instrumenttikartta tallennetaan vain muuttuneena."""

from __future__ import annotations

import sys
import types
from datetime import date

import pandas as pd
import pytest

from salkku.config import Settings
from salkku.instruments import Instrument, Registry, Source
from salkku.market import (
    PROBE_TICKER,
    FetchPlan,
    MarketData,
    QuoteInfo,
    is_minor_unit,
    lookup_quote,
)
from salkku.pricestore import PriceStore

DAY = date(2026, 11, 2)


# ------------------------------------------------------------ Yahoo-jäljitelmä


class _Yahoo:
    """Yahoo-jäljitelmä: tunnus -> (meta, {päivä: kurssi}). Meta on siinä
    muodossa kuin yfinance sen tallettaa history()-kutsun jälkeen."""

    def __init__(self, data: dict[str, tuple[dict | None, dict[date, float]]]):
        self.data = data

    def Ticker(self, ticker):
        meta, rows = self.data.get(ticker, (None, {}))

        class _History:
            _history_metadata = meta

        class _T:
            def _lazy_load_price_history(self):
                return _History()

            def history(self, **kw):
                if not rows:
                    return pd.DataFrame()
                days = sorted(rows)
                return pd.DataFrame(
                    {"Close": [rows[d] for d in days], "Low": [rows[d] for d in days],
                     "High": [rows[d] for d in days],
                     "Stock Splits": [0.0] * len(days), "Dividends": [0.0] * len(days)},
                    index=pd.DatetimeIndex(days))
        return _T()


def _meta(currency, tz="Europe/Helsinki", kind="EQUITY"):
    return {"currency": currency, "exchangeTimezoneName": tz, "instrumentType": kind}


@pytest.fixture
def market(tmp_path):
    return MarketData(PriceStore(tmp_path / "p.db"), Settings())


# ------------------------------------------------------------ QuoteInfo


@pytest.mark.parametrize("meta, late", [
    (_meta("EUR", "Europe/Helsinki"), False),                  # NOKIA.HE
    (_meta("USD", "America/New_York"), True),                  # AAPL
    (_meta("CAD", "America/Toronto"), True),                   # Toronto
    (_meta("EUR", "America/New_York", "INDEX"), False),        # ^OMXHGI (Yahoo!)
    (_meta("USD", "America/New_York", "INDEX"), True),         # ^GSPC
    (_meta("USD", "Europe/London", "CURRENCY"), False),        # EURUSD=X
    ({"currency": "EUR"}, None),                               # ei vyöhykettä
])
def test_myohainen_sulkeutuminen_aikavyohykkeesta(meta, late):
    assert QuoteInfo.from_meta(meta).late_close is late


@pytest.mark.parametrize("cur, minor", [
    ("GBp", True), ("GBX", True), ("ZAc", True), ("ILA", True), ("ILa", True),
    ("GBP", False), ("EUR", False), ("CHF", False),
])
def test_alayksikko(cur, minor):
    assert is_minor_unit(cur) is minor


def test_meta_tallentuu_ja_luetaan(market):
    info = QuoteInfo("SEK", "Europe/Stockholm", "EQUITY")
    market.store.set_meta("quote:VOLV-B.ST", info.to_json())
    assert market.quote_info("VOLV-B.ST") == info
    market.store.set_meta("quote:RIKKI", "{ei jsonia")
    assert market.quote_info("RIKKI") is None
    assert market.quote_info("PUUTTUU") is None


# ------------------------------------------------------------ kurssihaku


def _fetch(market, yahoo, plan, monkeypatch):
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=yahoo.Ticker))
    return market.fetch(plan)


def test_haku_tallettaa_yahoon_valuutan(market, monkeypatch):
    yahoo = _Yahoo({"AAPL": (_meta("USD", "America/New_York"), {DAY: 200.0})})
    plan = FetchPlan(expected=DAY, needed={"AAPL": DAY}, skipped=[])
    n, warns = _fetch(market, yahoo, plan, monkeypatch)
    assert n == 1
    assert market.quote_info("AAPL") == QuoteInfo("USD", "America/New_York", "EQUITY")


def test_pennikurssia_ei_tallenneta(market, monkeypatch):
    """Lontoon GBp-kurssit luettaisiin puntina (×100) — ei tueta."""
    yahoo = _Yahoo({"VOD.L": (_meta("GBp", "Europe/London"), {DAY: 72.5})})
    plan = FetchPlan(expected=DAY, needed={"VOD.L": DAY}, skipped=[])
    n, warns = _fetch(market, yahoo, plan, monkeypatch)
    assert n == 0
    assert market.store.last_day("VOD.L") is None
    assert any("alayksikössä" in w and "GBp" in w for w in warns)
    # Ei merkitä yritetyksi: tunnus pitää korjata, ei ohittaa hiljaa.
    assert market.store.get_meta("tried:VOD.L") is None


# ------------------------------------------------------------ välitön tarkistus


def test_lookup_loytyy():
    yahoo = _Yahoo({"NESN.SW": (_meta("CHF", "Europe/Zurich"), {DAY: 80.0})})
    info, answered = lookup_quote(yahoo, "NESN.SW")
    assert answered and info.currency == "CHF"


def test_lookup_tuntematon_tunnus_kun_yahoo_vastaa():
    yahoo = _Yahoo({PROBE_TICKER: (_meta("USD", "America/New_York", "INDEX"),
                                               {DAY: 6000.0})})
    assert lookup_quote(yahoo, "EIOLE.XX") == (None, True)


def test_lookup_ilman_verkkoa():
    assert lookup_quote(_Yahoo({}), "NOKIA.HE") == (None, False)


def test_lookup_poikkeus_on_verkkovirhe():
    class Rikki:
        def Ticker(self, t):
            raise ConnectionError("dns")
    assert lookup_quote(Rikki(), "NOKIA.HE") == (None, False)


# ------------------------------------------------------------ palvelu


def _service(tmp_path, items):
    from salkku.service import PortfolioService

    svc = object.__new__(PortfolioService)
    svc.settings = Settings()
    svc.market = MarketData(PriceStore(tmp_path / "p.db"), svc.settings)
    svc.store = svc.market.store
    svc.registry = Registry(items=items, path=tmp_path / "instruments.json")
    return svc


def test_valuutta_korjataan_yahoon_mukaan(tmp_path):
    """Löydös 1: käsin syötetyn kirjauksen AAPL jäi valuutaksi EUR, jolloin
    dollarikurssit luettiin euroina."""
    svc = _service(tmp_path, {
        "AAPL": Instrument("AAPL", "Apple", "AAPL", "EUR", Source.YAHOO),
        "VOD": Instrument("VOD", "Vodafone", "VOD.L", "EUR", Source.YAHOO),
        "OMA": Instrument("OMA", "Oma", None, "EUR", Source.TRANSACTIONS),
    })
    svc.store.set_meta("quote:AAPL", QuoteInfo("USD", "America/New_York", "EQUITY").to_json())
    svc.store.set_meta("quote:VOD.L", QuoteInfo("GBp", "Europe/London", "EQUITY").to_json())
    messages = svc._sync_currencies()
    assert svc.registry.get("AAPL").currency == "USD"
    assert svc.registry.get("VOD").currency == "EUR"          # pennejä ei hyväksytä
    assert len(messages) == 1 and "EUR → USD" in messages[0]
    assert svc._sync_currencies() == []                       # toisella kerralla hiljaa


def test_vertailuindeksin_valuutta_yahoolta(tmp_path):
    svc = _service(tmp_path, {})
    assert svc.fetch_targets.benchmark_currency("^N225") == "EUR"          # ei vielä haettu
    svc.store.set_meta("quote:^N225", QuoteInfo("JPY", "Asia/Tokyo", "INDEX").to_json())
    assert svc.fetch_targets.benchmark_currency("^N225") == "JPY"


def test_uusi_valuutta_saa_valuuttakurssin_samassa_latauksessa(tmp_path, monkeypatch):
    svc = _service(tmp_path, {
        "AAPL": Instrument("AAPL", "Apple", "AAPL", "USD", Source.YAHOO),
    })
    svc.settings.benchmarks = {"^N225": "Nikkei"}
    svc.store.set_meta("quote:^N225", QuoteInfo("JPY", "Asia/Tokyo", "INDEX").to_json())
    held = {"AAPL": (DAY, None)}
    planned = {"AAPL": DAY, "^N225": DAY, "EURUSD=X": DAY}
    fetched = {}

    def fake_fetch(plan, progress=None):
        fetched.update(plan.needed)
        return len(plan.needed), []

    monkeypatch.setattr(svc.market, "fetch", fake_fetch)
    n, _ = svc._fetch_new_fx(DAY, DAY, False, held, planned)
    assert set(fetched) == {"EURJPY=X"}
    assert n == 1


def test_myohainen_sulkeutuminen_yahoon_tiedoista(tmp_path):
    svc = _service(tmp_path, {})
    svc.settings.benchmarks = {"^OMXHGI": "OMXH GI", "SHOP.TO": "Shopify"}
    svc.store.set_meta("quote:^OMXHGI",
                       QuoteInfo("EUR", "America/New_York", "INDEX").to_json())
    svc.store.set_meta("quote:SHOP.TO",
                       QuoteInfo("CAD", "America/Toronto", "EQUITY").to_json())
    assert svc.fetch_targets.late_close_tickers(["^OMXHGI", "SHOP.TO", "EURCAD=X"]) == {"SHOP.TO"}


# ------------------------------------------------------------ instrumenttikartta


def test_kartta_tallennetaan_vain_muuttuneena(tmp_path):
    path = tmp_path / "instruments.json"
    reg = Registry.load(path)
    reg.items["X1"] = Instrument("X1", "Yhtiö", "X.HE")
    reg.save()                                    # ensimmäinen: kartta levylle
    first = path.stat().st_mtime_ns
    reg2 = Registry.load(path)
    reg2.save()
    assert path.stat().st_mtime_ns == first       # ei muutoksia -> ei kirjoitusta
    assert not reg2.changed_on_disk()
    next(iter(reg2.items.values())).note = "muutettu"
    reg2.save()
    assert "muutettu" in path.read_text(encoding="utf-8")


def test_kasin_muokkaus_havaitaan(tmp_path):
    path = tmp_path / "instruments.json"
    reg = Registry.load(path)
    reg.save()
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("[", "[ ", 1), encoding="utf-8")
    assert reg.changed_on_disk()
    reg.save()                                    # ei omia muutoksia: ei päälle
    assert path.read_text(encoding="utf-8").startswith("[ ")


# ------------------------------------------------------------ automaattinen tunnus


def test_automaattinen_tunnus_ei_hyvaksy_pennikurssia(monkeypatch):
    """GBp.upper() == "GBP": aiempi vertailu hyväksyi Lontoon pennikurssin
    punnissa tehdyille kaupoille."""
    from salkku import autoticker

    yahoo = _Yahoo({
        "VOD.L": (_meta("GBp", "Europe/London"), {DAY: 0.72}),
        "VOD.XX": (_meta("GBP", "Europe/London"), {DAY: 0.72}),
    })
    search = types.SimpleNamespace(quotes=[{"symbol": "VOD.L"}, {"symbol": "VOD.XX"}])
    fake = types.SimpleNamespace(Ticker=yahoo.Ticker, Search=lambda *a, **k: search)
    monkeypatch.setitem(sys.modules, "yfinance", fake)
    found = autoticker.yahoo_lookup("GB00BH4HKS39", "GBP", [(DAY, 0.72)])
    assert found == ("VOD.XX", 1)
