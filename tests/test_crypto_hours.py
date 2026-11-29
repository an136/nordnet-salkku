"""Kryptovaluutoilla käydään kauppaa 24/7: päätöskurssien haku ei saa odottaa
arkipäivää eikä pörssin raja-aikaa, mutta kesken oleva UTC-vuorokausi ei kelpaa."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from salkku.config import Settings
from salkku.instruments import Registry
from salkku.kinds import looks_like_crypto
from salkku.market import MarketData, QuoteInfo, latest_complete_utc_day
from salkku.pricestore import PriceStore
from salkku.service import PortfolioService

# 2026-11-14 on lauantai, 2026-11-13 perjantai, 2026-11-15 sunnuntai.
FRI, SAT, SUN = date(2026, 11, 13), date(2026, 11, 14), date(2026, 11, 15)


@pytest.fixture
def market(tmp_path):
    store = PriceStore(tmp_path / "m.db")
    yield MarketData(store, Settings())
    store.close()


def _noon(day: date) -> datetime:
    """Paikallinen keskipäivä: UTC-päivä on sama kaikilla aikavyöhykkeillä."""
    return datetime(day.year, day.month, day.day, 12, 0)


def test_viimeisin_valmis_utc_paiva():
    assert latest_complete_utc_day(
        datetime(2026, 11, 15, 0, 30, tzinfo=UTC)) == SAT
    assert latest_complete_utc_day(
        datetime(2026, 11, 15, 23, 59, tzinfo=UTC)) == SAT


def test_kryptotunnuksen_muoto():
    assert looks_like_crypto("BTC-EUR") and looks_like_crypto("ETH-USD")
    assert not looks_like_crypto("NDA-FI.HE")
    assert not looks_like_crypto("BRK-B")
    assert not looks_like_crypto("NOKIA.HE")


def test_krypto_haetaan_viikonloppuna_osake_ei(market):
    market.store.upsert("BTC-EUR", [(FRI, 70000.0)])
    market.store.upsert("NOKIA.HE", [(FRI, 6.8)])

    plan = market.plan({"BTC-EUR": FRI, "NOKIA.HE": FRI}, now=_noon(SUN),
                       round_the_clock={"BTC-EUR"})

    assert plan.expected == FRI                       # pörssit: perjantai
    assert plan.expected_for("BTC-EUR") == SAT        # krypto: lauantai
    assert list(plan.needed) == ["BTC-EUR"]
    assert "NOKIA.HE" in plan.skipped


def test_krypto_ei_odota_rajaaikaa(market):
    """Arkipäivänä ennen klo 19: osakkeille odotettu päivä on edellinen
    arkipäivä, kryptolle eilinen kalenteripäivä."""
    market.store.upsert("ETH-EUR", [(date(2026, 11, 11), 2000.0)])

    plan = market.plan({"ETH-EUR": date(2026, 11, 1)}, now=datetime(2026, 11, 13, 9, 0),
                       round_the_clock={"ETH-EUR"})

    assert plan.expected_for("ETH-EUR") == date(2026, 11, 12)
    assert "ETH-EUR" in plan.needed


def test_krypto_voittaa_myohaisen_rajan(market):
    """BTC-USD noteerataan dollareissa, mutta ei sulkeudu New Yorkissa."""
    market.store.upsert("BTC-USD", [(FRI, 79000.0), (SAT, 80000.0)])
    market.store.set_meta("utc_rows:BTC-USD", "1")   # rivit jo UTC-rajatulla haulla

    plan = market.plan({"BTC-USD": FRI}, now=_noon(SUN),
                       late_close={"BTC-USD"}, round_the_clock={"BTC-USD"})

    assert plan.expected_for("BTC-USD") == SAT
    assert "BTC-USD" in plan.skipped                  # lauantai jo kannassa


def test_myohainen_raja_ei_koske_kryptoa():
    assert QuoteInfo(currency="USD", kind="CRYPTOCURRENCY",
                     timezone="UTC").late_close is False


def test_palvelu_tunnistaa_kryptotunnukset(tmp_path):
    svc = object.__new__(PortfolioService)
    svc.settings = Settings()
    svc.market = MarketData(PriceStore(tmp_path / "p.db"), svc.settings)
    svc.registry = Registry(items={})
    svc.market.store.set_meta("quote:ETH-EUR", QuoteInfo(
        currency="EUR", kind="CRYPTOCURRENCY", timezone="UTC").to_json())
    svc.market.store.set_meta("quote:NOKIA.HE", QuoteInfo(
        currency="EUR", kind="EQUITY", timezone="Europe/Helsinki").to_json())

    got = svc.fetch_targets.crypto_tickers(["ETH-EUR", "NOKIA.HE", "XRP-EUR", "NDA-FI.HE"])

    assert got == {"ETH-EUR", "XRP-EUR"}      # XRP: ei vielä lajia, muodosta
