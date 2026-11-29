"""Taulukoiden valintakäytös: valinta on solukohtainen (Ctrl+C kopioi
solun), sen saa pois, eikä se riko kaksoisnapsautusta (Omistuksissa
tunnuksen muokkaus)."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QStandardItem, QStandardItemModel
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractItemView, QApplication, QStyle, QStyleOptionViewItem

from salkku.ui.tables import FlatItemDelegate, TableView

LEFT = Qt.MouseButton.LeftButton
NOMOD = Qt.KeyboardModifier.NoModifier


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def view(app):
    model = QStandardItemModel(3, 2)
    for r in range(3):
        for c in range(2):
            model.setItem(r, c, QStandardItem(f"{r},{c}"))
    v = TableView()
    v.setModel(model)
    v.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
    v.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    v.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    v.resize(300, 300)               # tilaa rivien alla: "tyhjä kohta"
    v.show()
    QTest.qWaitForWindowExposed(v)
    yield v
    v.close()


def _center(v, row, col=0):
    return v.visualRect(v.model().index(row, col)).center()


def _selected(v):
    return [(i.row(), i.column()) for i in v.selectionModel().selectedIndexes()]


def _double_click(v, row):
    """Kuten Windows lähettää: painallus, vapautus, kaksoisnapsautus, vapautus."""
    pt = _center(v, row)
    QTest.mousePress(v.viewport(), LEFT, NOMOD, pt)
    QTest.mouseRelease(v.viewport(), LEFT, NOMOD, pt)
    QApplication.sendEvent(v.viewport(), QMouseEvent(
        QEvent.Type.MouseButtonDblClick, QPointF(pt),
        QPointF(v.viewport().mapToGlobal(pt)), LEFT, LEFT, NOMOD))
    QTest.mouseRelease(v.viewport(), LEFT, NOMOD, pt)


def test_valinnan_saa_pois_uudella_napsautuksella(view):
    QTest.mouseClick(view.viewport(), LEFT, NOMOD, _center(view, 1))
    assert _selected(view) == [(1, 0)]
    QTest.mouseClick(view.viewport(), LEFT, NOMOD, _center(view, 1))
    assert _selected(view) == []


def test_saman_rivin_toinen_solu_siirtaa_valinnan(view):
    QTest.mouseClick(view.viewport(), LEFT, NOMOD, _center(view, 1, 0))
    QTest.mouseClick(view.viewport(), LEFT, NOMOD, _center(view, 1, 1))
    assert _selected(view) == [(1, 1)]


def test_ctrl_c_kopioi_valitun_solun(view):
    QTest.mouseClick(view.viewport(), LEFT, NOMOD, _center(view, 2, 1))
    QApplication.clipboard().clear()
    QTest.keyClick(view, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert QApplication.clipboard().text() == "2,1"


def test_valinnan_saa_pois_tyhjasta_kohdasta_ja_escilla(view):
    QTest.mouseClick(view.viewport(), LEFT, NOMOD, _center(view, 0))
    QTest.mouseClick(view.viewport(), LEFT, NOMOD,
                     QPoint(10, view.viewport().height() - 5))
    assert _selected(view) == []
    QTest.mouseClick(view.viewport(), LEFT, NOMOD, _center(view, 2))
    QTest.keyClick(view, Qt.Key.Key_Escape)
    assert _selected(view) == []


@pytest.mark.parametrize("valmiiksi_valittu", [False, True])
def test_kaksoisnapsautus_toimii(view, valmiiksi_valittu):
    rows: list[int] = []
    view.doubleClicked.connect(lambda idx: rows.append(idx.row()))
    if valmiiksi_valittu:
        QTest.mouseClick(view.viewport(), LEFT, NOMOD, _center(view, 2))
    _double_click(view, 2)
    assert rows == [2]


def test_valintaa_ei_anneta_tyylille(app):
    """Windows 11 -tyyli piirtää valitulle solulle korostuspalkin; delegaatti
    piirtää valinnan itse eikä välitä valintatilaa tyylille."""
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QStyledItemDelegate

    seen = []
    orig = QStyledItemDelegate.paint

    def spy_paint(self, painter, option, index):
        seen.append(bool(option.state & QStyle.StateFlag.State_Selected))
    QStyledItemDelegate.paint = spy_paint
    try:
        img = QImage(50, 20, QImage.Format.Format_ARGB32)
        p = QPainter(img)
        opt = QStyleOptionViewItem()
        opt.state = QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_HasFocus
        opt.rect = img.rect()
        model = QStandardItemModel(1, 1)
        FlatItemDelegate().paint(p, opt, model.index(0, 0))
        p.end()
    finally:
        QStyledItemDelegate.paint = orig
    assert seen == [False]


def test_ajastettu_paivitys_pitaa_valinnan_samalla_omistuksella(app):
    """Ajastetun päivityksen jälkeen valinta palautetaan omistuksen avaimella.
    Ennen korjausta se palautettiin rivinumerolla, ja kun päivän kurssit
    vaihtoivat markkina-arvon mukaan lajiteltujen rivien järjestystä,
    valituksi tuli eri omistus."""
    import types
    from datetime import date

    from PySide6.QtCore import QSortFilterProxyModel

    from salkku.models import Holding, Lot, Position
    from salkku.ui.mainwindow import MainWindow
    from salkku.ui.tables import SORT_ROLE, HoldingsModel

    def holdings(prices):
        return [Holding(Position(key=k, name=k, isin=k, qty=10.0,
                                 lots=[Lot(date(2026, 1, 2), 10.0, 1.0)]), price=p)
                for k, p in prices.items()]

    model = HoldingsModel(holdings({"A": 30.0, "B": 20.0, "C": 10.0}))
    proxy = QSortFilterProxyModel()
    proxy.setSourceModel(model)
    proxy.setSortRole(SORT_ROLE)
    v = TableView()
    v.setModel(proxy)
    v.sortByColumn(8, Qt.SortOrder.DescendingOrder)
    v.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    row_b = next(r for r in range(3) if proxy.index(r, 0).data() == "B")
    v.setCurrentIndex(proxy.index(row_b, 8))

    fake = types.SimpleNamespace(_all_views=lambda: (v,))
    captured = MainWindow._capture_views(fake)
    model.set_holdings(holdings({"A": 30.0, "B": 5.0, "C": 10.0}))  # B putoaa viimeiseksi
    MainWindow._restore_views(captured)

    picked = v.selectionModel().selectedIndexes()
    assert [i.data() for i in picked] == [model.index(1, 8).data()]
    assert proxy.index(picked[0].row(), 0).data() == "B"
    assert v.currentIndex().column() == 8
    assert proxy.index(v.currentIndex().row(), 0).data() == "B"


def test_kryptokurssi_nayttaa_viisi_merkitsevaa_numeroa():
    from salkku.ui.tables import price_decimals

    assert price_decimals(0.9324, crypto=True) == 5      # XRP 0,93240
    assert price_decimals(1.0402, crypto=True) == 4
    assert price_decimals(2345.67, crypto=True) == 2     # ETH
    assert price_decimals(64718.47, crypto=True) == 2    # BTC
    assert price_decimals(0.00001234, crypto=True) == 8  # katto
    # Osakkeet ennallaan
    assert price_decimals(6.98) == 3 and price_decimals(250.0) == 2
