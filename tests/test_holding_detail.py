"""Omistusnäkymä (vaihe 1): luvut täsmäävät salkun lukuihin, XIRR vain
nykyiseltä omistusjaksolta, ja näkymä aukeaa avoimelle ja myydylle."""

from __future__ import annotations

import os
from datetime import date, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from fakes import DAY0, FakeService, tx
from PySide6.QtWidgets import QApplication

from salkku.holding import current_cycle, holding_xirr, window
from salkku.models import Kind
from salkku.ui.holding_dialog import HoldingDialog
from salkku.ui.mainwindow import MainWindow


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _all_details(r):
    keys = [h.position.key for h in r.state.holdings] + [p.key for p in r.state.closed]
    return [r.holding_detail(k) for k in keys]


# --- Täsmäytys salkun lukuihin --------------------------------------------

def test_omistusten_summat_ovat_salkun_summat(portfolio):
    _svc, r = portfolio
    st = r.state
    details = _all_details(r)
    assert sum(d.unrealized for d in details) == pytest.approx(st.unrealized, abs=0.01)
    assert sum(d.realized for d in details) == pytest.approx(st.realized_total, abs=0.01)
    assert sum(d.dividends for d in details) == pytest.approx(st.dividends_total, abs=0.01)
    assert sum(d.market_value for d in details) == pytest.approx(st.market_value, abs=0.01)


def test_myyntien_tulos_ja_erat_tasmaavat_positioon(portfolio):
    _svc, r = portfolio
    for d in _all_details(r):
        assert sum(s.realized for s in d.sales) == pytest.approx(d.realized, abs=0.005)
        if d.is_open:
            assert sum(lot.qty for lot in d.lots) == pytest.approx(d.position.qty)
            assert sum(lot.cost for lot in d.lots) == pytest.approx(d.fifo_cost)
            assert sum(lot.value for lot in d.lots) == pytest.approx(d.market_value)


def test_kurssihistoriassa_vain_omat_kurssipaivat(portfolio):
    _svc, r = portfolio
    for d in _all_details(r):
        days = [day for day, _ in d.prices]
        assert days == sorted(set(days))
        assert all(px > 0 for _, px in d.prices)


# --- XIRR nykyiseltä omistusjaksolta --------------------------------------

def _buy(day, q, eur):
    return tx(day, Kind.BUY, -eur, qty=q, isin="FI1", security="Oy")


def _sell(day, q, eur):
    return tx(day, Kind.SELL, eur, qty=q, isin="FI1", security="Oy")


def test_aiemmat_omistusjaksot_eivat_vaikuta_xirraan():
    """Aiemmat lyhyet kaupat voivat nostaa koko historian XIRR:n satoihin
    prosentteihin."""
    old = [_buy(0, 10, 100.0), _sell(1, 10, 150.0)]          # +50 % päivässä
    now = [_buy(100, 10, 100.0)]
    as_of = DAY0 + timedelta(days=465)
    assert [t.date for t in current_cycle(old + now)] == [now[0].date]
    x = holding_xirr(old + now, 110.0, as_of)
    assert x == pytest.approx(0.10, abs=0.002)               # 100 → 110 vuodessa


def test_myydylle_tai_siirretylle_ei_xirraa():
    assert holding_xirr([_buy(0, 10, 100.0), _sell(400, 10, 120.0)], 0.0,
                        DAY0 + timedelta(days=400)) is None
    moved = [_buy(0, 10, 100.0), tx(10, Kind.SEC_IN, 0.0, qty=1, isin="FI1", security="Oy")]
    assert holding_xirr(moved, 120.0, DAY0 + timedelta(days=400)) is None
    # Alle 30 päivää: vuositettu luku olisi harhaanjohtava.
    assert holding_xirr([_buy(0, 10, 100.0)], 101.0, DAY0 + timedelta(days=10)) is None


def test_jakson_lahtokohta_on_edeltava_kurssi():
    pts = [(date(2026, 1, 1), 10.0), (date(2026, 1, 5), 11.0), (date(2026, 1, 9), 12.1)]
    shown, change = window(pts, date(2026, 1, 3))
    assert shown[0] == pts[0] and change == pytest.approx(0.21)
    shown, change = window(pts, date(2025, 1, 1))          # ei edeltävää
    assert shown == pts and change == pytest.approx(0.21)


# --- Näkymä ---------------------------------------------------------------

def test_nakyma_aukeaa_avoimelle_ja_myydylle(app, portfolio):
    svc, r = portfolio
    w = MainWindow(FakeService())
    try:
        w.service = w.kpis.service = w.info.service = svc
        w.result = r
        open_key = r.state.holdings[0].position.key
        w.open_holding(open_key)
        dlg = w._holding_dialogs[open_key]
        assert dlg.isVisible()
        assert dlg.lots_table.rowCount() == len(dlg.detail.lots) > 0
        assert dlg.rows["value"].val.text().endswith("€")
        for code in ("1VK", "1KK", "OMISTUS", "5V"):
            dlg.chart.set_period(code)
        assert "Omistusaika" in dlg.chart.readout.text() or dlg.chart.readout.text()

        # Sama avain tuo saman ikkunan eteen, ei avaa uutta.
        w.open_holding(open_key)
        assert len(w._holding_dialogs) == 1

        if r.state.closed:
            closed = r.state.closed[0]
            w.open_holding(closed.key)
            cdlg = w._holding_dialogs[closed.key]
            assert not cdlg.detail.is_open
            assert cdlg.tabs.currentIndex() == 1            # Myynnit
            assert cdlg.rows["qty"].val.text() == "0 kpl"

        # Uusi lataus päivittää auki olevat näkymät.
        w._refresh_holding_dialogs()
        assert open_key in w._holding_dialogs
    finally:
        for dlg in list(w._holding_dialogs.values()):
            dlg.close()
        w.close()


def test_dialogi_ilman_kurssihistoriaa(app, portfolio):
    _svc, r = portfolio
    d = r.holding_detail(r.state.holdings[0].position.key)
    d.prices = []
    dlg = HoldingDialog(d)
    try:
        assert dlg.chart.readout.text() == "Ei kurssihistoriaa"
    finally:
        dlg.close()


def test_enter_avaa_valitun_rivin(app, portfolio):
    """Enter valitulla solulla avaa näkymän kuten kaksoisnapsautus."""
    from PySide6.QtCore import QItemSelectionModel, Qt
    from PySide6.QtTest import QTest

    svc, r = portfolio
    w = MainWindow(FakeService())
    try:
        w.service = w.kpis.service = w.info.service = svc
        w.result = r
        w._render(r)
        view = w.holdings_view
        index = w.holdings_proxy.index(0, 3)
        key = w.holdings_model.row_key(w.holdings_proxy.mapToSource(index).row())
        QTest.keyClick(view, Qt.Key.Key_Return)              # ei valintaa: ei mitään
        assert not w._holding_dialogs
        view.selectionModel().select(index, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        QTest.keyClick(view, Qt.Key.Key_Return)
        assert key in w._holding_dialogs
        if r.state.closed:
            cindex = w.closed_proxy.index(0, 0)
            ckey = w.closed_model.row_key(w.closed_proxy.mapToSource(cindex).row())
            w.closed_view.selectionModel().select(
                cindex, QItemSelectionModel.SelectionFlag.ClearAndSelect)
            QTest.keyClick(w.closed_view, Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier)
            assert ckey in w._holding_dialogs
    finally:
        for dlg in list(w._holding_dialogs.values()):
            dlg.close()
        w.close()
