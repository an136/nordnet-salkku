"""Omistusnäkymän kulut: myyntien kulut omana sarakkeenaan ja erän
ostokulut eriteltyinä (kurssi + kulut = hinta kuluineen)."""

from __future__ import annotations

import os
from dataclasses import replace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from fakes import tx
from PySide6.QtWidgets import QApplication

from salkku.ledger import Ledger
from salkku.models import Kind
from salkku.ui.holding_dialog import HoldingDialog


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_myynnin_ja_eran_kulut():
    ledger = Ledger()
    # 10 kpl × 100 € + 5 € kuluja = 1005 €; myynti 4 kpl × 120 € − 3 € = 477 €.
    ledger.apply(tx(0, Kind.BUY, -1005.0, qty=10, price=100, fees=5, isin="I1"))
    ledger.apply(tx(1, Kind.SELL, 477.0, qty=4, price=120, fees=3, isin="I1"))
    sale = ledger.sales[0]
    assert sale.fees == 3.0 and sale.gross == pytest.approx(480.0)
    assert sale.proceeds == 477.0
    lot = ledger.positions["I1"].lots[0]
    assert lot.qty == 6 and lot.unit_fee == pytest.approx(0.5)
    # Kurssi + kulut = hinta kuluineen.
    assert lot.unit_cost - lot.unit_fee == pytest.approx(100.0)


def test_kulut_siirtyvat_vaihdossa():
    """Arvopaperin vaihto (esim. bonusosakkeet pääsarjaan) siirtää erät
    ostopäivineen; kulut €/kpl skaalautuvat määrän suhteessa."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1005.0, qty=10, price=100, fees=5, isin="A"))
    out = tx(5, Kind.SEC_OUT, 0.0, qty=10, isin="A", security="Oy", row_id="o")
    into = tx(5, Kind.SEC_IN, 0.0, qty=20, isin="B", security="Oy", row_id="i")
    out = replace(out, exchange=True, text="vaihto")
    into = replace(into, exchange=True, text="vaihto")
    ledger.apply(out)
    ledger.apply(into)
    lots = ledger.positions["B"].lots
    assert sum(lot.qty for lot in lots) == pytest.approx(20.0)
    assert sum(lot.qty * lot.unit_fee for lot in lots) == pytest.approx(5.0)


def test_myyntien_kulut_tasmaavat_tapahtumiin(portfolio):
    _svc, r = portfolio
    st = r.state
    fees = sum(t.fees for t in st.transactions if t.kind is Kind.SELL)
    assert sum(s.fees for s in st.sales) == pytest.approx(fees)
    for s in st.sales:
        assert s.gross - s.fees == pytest.approx(s.proceeds)


def test_nakyman_kulusarakkeet(app, portfolio):
    _svc, r = portfolio
    keys = [h.position.key for h in r.state.holdings] + [p.key for p in r.state.closed]
    d = next((d for d in map(r.holding_detail, keys) if d.sales), None)
    if d is None:
        pytest.skip("ei myyntejä")
    dlg = HoldingDialog(d)
    try:
        t = dlg.sales_table
        headers = [t.horizontalHeaderItem(i).text() for i in range(t.columnCount())]
        assert headers[2:5] == ["Myyntihinta €", "Kulut €", "Luovutushinta €"]
        assert t.rowCount() == len(d.sales)
        for row in range(dlg.lots_table.rowCount()):
            assert dlg.lots_table.item(row, 2).toolTip()
    finally:
        dlg.close()
