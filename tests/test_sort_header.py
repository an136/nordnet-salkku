"""Lajitteluväkänen piirtyy sarakeotsikon tekstin viereen, ei sarakkeen
yläreunan keskelle; otsikon tasaus on sama kuin solujen."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QRect, QSortFilterProxyModel, Qt
from PySide6.QtWidgets import QApplication

from salkku.ui.tables import SORT_ROLE, ClosedModel, TableView, TransactionsModel
from salkku.ui.theme import stylesheet


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    a.setStyleSheet(stylesheet())
    return a


def _view(model):
    proxy = QSortFilterProxyModel()
    proxy.setSourceModel(model)
    proxy.setSortRole(SORT_ROLE)
    v = TableView()
    v.setModel(proxy)
    v.setSortingEnabled(True)
    v._proxy = proxy
    return v


def _text_width(header, text: str) -> int:
    from PySide6.QtGui import QFontMetrics

    return QFontMetrics(header._font()[0]).horizontalAdvance(text)


def test_vaakanen_oikealle_tasatun_tekstin_vasemmalla(app):
    v = _view(ClosedModel())
    h = v.horizontalHeader()
    h.setSortIndicator(1, Qt.SortOrder.AscendingOrder)             # Realisoitunut
    rect = QRect(100, 0, 300, 36)
    box = h.indicator_rect(rect, 1)
    assert box is not None
    # Oikealle tasattu: väkänen heti tekstin vasemmalla puolella, ei
    # keskellä sarakkeen yläreunassa eikä tekstin päällä.
    width = _text_width(h, "Realisoitunut")
    text_left = rect.right() - 8 - width
    assert box.right() < text_left
    assert text_left - box.right() <= 6
    assert abs(box.center().y() - rect.center().y()) < 1
    assert h.indicator_rect(rect, 2) is None                      # ei lajittelusarake


def test_vaakanen_vasemmalle_tasatun_tekstin_oikealla(app):
    v = _view(TransactionsModel())
    h = v.horizontalHeader()
    h.setSortIndicator(2, Qt.SortOrder.DescendingOrder)            # Arvopaperi
    rect = QRect(300, 0, 300, 36)
    box = h.indicator_rect(rect, 2)
    text_right = rect.left() + 8 + _text_width(h, "Arvopaperi")
    assert text_right < box.left() <= text_right + 6


def test_kapea_sarake_pitaa_vaakasen_sarakkeen_sisalla(app):
    v = _view(ClosedModel())
    h = v.horizontalHeader()
    h.setSortIndicator(1, Qt.SortOrder.AscendingOrder)
    rect = QRect(100, 0, 40, 36)
    box = h.indicator_rect(rect, 1)
    assert rect.left() <= box.left() and box.right() <= rect.right()


def test_tapahtumien_otsikko_tasataan_kuten_solut(app):
    m = TransactionsModel()
    role = Qt.ItemDataRole.TextAlignmentRole
    for col in range(len(m.headers)):
        expected = int(Qt.AlignmentFlag.AlignRight) if col in m._NUMERIC else int(
            Qt.AlignmentFlag.AlignLeft)
        assert int(m.headerData(col, Qt.Orientation.Horizontal, role)) & expected


def test_otsikon_napsautus_lajittelee_yha(app):
    """Tyylin väkäsen piilotus ei saa estää lajittelua napsauttamalla."""
    from PySide6.QtTest import QTest

    v = _view(ClosedModel())
    v.resize(900, 300)
    v.show()
    h = v.horizontalHeader()
    pos = h.sectionViewportPosition(1) + h.sectionSize(1) // 2
    QTest.mouseClick(h.viewport(), Qt.MouseButton.LeftButton,
                     pos=h.rect().center().__class__(pos, h.height() // 2))
    assert h.sortIndicatorSection() == 1
    first = h.sortIndicatorOrder()
    QTest.mouseClick(h.viewport(), Qt.MouseButton.LeftButton,
                     pos=h.rect().center().__class__(pos, h.height() // 2))
    assert h.sortIndicatorOrder() != first
    v.close()
