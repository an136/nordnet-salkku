"""F5 liikuttaa kryptokurssia, vaikka tämän päivän (keskeneräinen) rivi olisi
jo kannassa, ja taulukoiden lajittelu säilyy käynnistysten yli."""

from __future__ import annotations

import os
from datetime import UTC, date, datetime

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from fakes import FakeService
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from salkku.config import Settings, _valid_fields
from salkku.instruments import Instrument, Registry, Source
from salkku.live import LiveQuote
from salkku.prices import LivePricer, PriceLookup
from salkku.pricestore import PriceStore
from salkku.ui.mainwindow import MainWindow

DAY = date(2026, 11, 12)


def _pricer(tmp_path, ticker, kind, key, stored_day, quote_price):
    reg = Registry(items={key: Instrument(key, "Testi", ticker, "EUR", Source.YAHOO)})
    store = PriceStore(tmp_path / "p.db")
    store.upsert(ticker, [(stored_day, 100.0)])
    prices = PriceLookup(reg, store, [])
    q = LiveQuote(ticker, quote_price, datetime(2026, 11, 12, 20, 0, tzinfo=UTC),
                  DAY, "EUR", "REGULAR", kind, "UTC")
    return LivePricer(prices, reg, {ticker: q}, DAY), store


def test_krypton_tamanpaivan_rivi_ei_estä_live_kurssia(tmp_path):
    """Oikea bugi: päivän keskeneräinen BTC-rivi oli tallessa päätöksenä, ja
    sama päivä voitti live-kurssin."""
    pricer, store = _pricer(tmp_path, "BTC-EUR", "CRYPTOCURRENCY", "BTC-EUR", DAY, 101.0)
    px, quote, _ = pricer.now("BTC-EUR")
    assert quote is not None and px == pytest.approx(101.0)
    store.close()


def test_osakkeen_tamanpaivan_paatos_voittaa_edelleen(tmp_path):
    pricer, store = _pricer(tmp_path, "NOKIA.HE", "EQUITY", "NOKIA.HE", DAY, 101.0)
    px, quote, _ = pricer.now("NOKIA.HE")
    assert quote is None and px == pytest.approx(100.0)
    store.close()


def test_krypton_uudempi_paatos_voittaa_live_kurssin(tmp_path):
    pricer, store = _pricer(tmp_path, "BTC-EUR", "CRYPTOCURRENCY", "BTC-EUR",
                            date(2026, 11, 13), 101.0)
    pricer.as_of = date(2026, 11, 13)
    assert pricer.quote("BTC-EUR") is None
    store.close()


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _sorts(w):
    h = w.holdings_view.horizontalHeader()
    return h.sortIndicatorSection(), h.sortIndicatorOrder()


def test_lajittelu_tallentuu_ja_palautuu(app):
    svc = FakeService()
    svc.settings.table_sorts = {}
    saved = []
    svc.settings.save = lambda: saved.append(dict(svc.settings.table_sorts))
    w = MainWindow(svc)
    try:
        assert _sorts(w) == (8, Qt.SortOrder.DescendingOrder)     # oletus
        w.holdings_view.sortByColumn(3, Qt.SortOrder.AscendingOrder)
        # Sarake tallennetaan otsikkonsa nimellä, ei numerolla.
        assert svc.settings.table_sorts["holdings2"] == "Kurssi\n€:asc"
        assert saved and saved[-1]["holdings2"] == "Kurssi\n€:asc"
    finally:
        w._close_pending = False
        w.close()
        w.deleteLater()

    svc2 = FakeService()
    # Vanha numeromuoto luetaan yhä; tuntematon nimi tai numero -> oletus.
    svc2.settings.table_sorts = {"holdings2": "3:asc", "closed": "Poistunut sarake:desc",
                                 "transactions": "roskaa"}
    w2 = MainWindow(svc2)
    try:
        assert _sorts(w2) == (3, Qt.SortOrder.AscendingOrder)
        # Kelvoton tallennus: oletus (suljetut) ei kaadu
        h = w2.closed_view.horizontalHeader()
        assert (h.sortIndicatorSection(), h.sortIndicatorOrder()) == (
            4, Qt.SortOrder.DescendingOrder)
    finally:
        w2._close_pending = False
        w2.close()
        w2.deleteLater()


def test_asetus_kulkee_levyn_kautta():
    s = Settings()
    s.table_sorts = {"holdings": "6:desc"}
    fields, rejected = _valid_fields(Settings, {"table_sorts": s.table_sorts},
                                     {"table_sorts"})
    assert fields == {"table_sorts": {"holdings": "6:desc"}} and not rejected
