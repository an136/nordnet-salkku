"""Ajastettu päivitys (vaihe 4) ja osinkotaulukot taustasäikeessä (löydös 8)."""

from __future__ import annotations

import os
from datetime import datetime

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from fakes import FakeService
from PySide6.QtCore import QItemSelectionModel
from PySide6.QtWidgets import QApplication, QMessageBox

from salkku.ui import mainwindow
from salkku.ui.mainwindow import MainWindow, auto_refresh_due


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("now, due", [
    (datetime(2026, 11, 6, 10, 0), True),          # pe
    (datetime(2026, 11, 6, 9, 0), True),
    (datetime(2026, 11, 6, 8, 59), False),
    (datetime(2026, 11, 6, 23, 45), True),
    (datetime(2026, 11, 6, 23, 46), False),
    (datetime(2026, 11, 7, 12, 0), False),         # la
    (datetime(2026, 11, 8, 12, 0), False),         # su
])
def test_aikaikkuna(now, due):
    assert auto_refresh_due(now) is due


def _window(app, monkeypatch, svc=None):
    svc = svc or FakeService()
    svc.settings.offline = False
    w = MainWindow(svc)
    w.show()
    calls = []
    monkeypatch.setattr(mainwindow, "auto_refresh_due", lambda now: True)
    monkeypatch.setattr(w, "refresh", lambda **k: calls.append(k))
    return w, calls


def test_ajastettu_paivitys_kaynnistyy_hiljaisena(app, monkeypatch):
    w, calls = _window(app, monkeypatch)
    assert w._auto_timer.isActive()
    assert w._auto_timer.interval() == 15 * 60 * 1000
    w._auto_refresh()
    assert calls == [{"quiet": True}]
    w.close()


def test_ajastettu_paivitys_ohitetaan(app, monkeypatch):
    w, calls = _window(app, monkeypatch)
    w.service.settings.offline = True
    w._auto_refresh()
    w.service.settings.offline = False
    monkeypatch.setattr(w, "isMinimized", lambda: True)
    w._auto_refresh()
    monkeypatch.setattr(w, "isMinimized", lambda: False)
    monkeypatch.setattr(QApplication, "activeModalWidget", staticmethod(lambda: w))
    w._auto_refresh()
    monkeypatch.setattr(QApplication, "activeModalWidget", staticmethod(lambda: None))
    monkeypatch.setattr(mainwindow, "auto_refresh_due", lambda now: False)
    w._auto_refresh()
    assert calls == []
    w.close()


def test_hiljainen_virhe_ei_avaa_ikkunaa(app, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: shown.append(a))
    w = MainWindow(FakeService())
    w._quiet = True
    w.info.setPlainText("aiempi tieto")
    w._on_failed("verkko katkesi\nlisää", "jäljitys")
    assert shown == []
    assert "Automaattinen päivitys epäonnistui" in w.status.currentMessage()
    assert w.info.toPlainText() == "aiempi tieto"
    assert w._quiet is False
    w.close()


def test_hiljainen_paivitys_sailyttaa_valinnan(app, portfolio):
    svc, r = portfolio
    assert r.dividends is not None                    # laskettu latauksessa
    w = MainWindow(svc)
    w.resize(1400, 900)
    w.show()
    w._render(r)
    view = w.holdings_view
    if view.model().rowCount() < 2:
        pytest.skip("liian vähän omistuksia")
    idx = view.model().index(1, 3)
    view.selectionModel().select(idx, QItemSelectionModel.SelectionFlag.ClearAndSelect)
    w._quiet = True
    w._on_done(r)
    assert [(i.row(), i.column()) for i in view.selectionModel().selectedIndexes()] == [(1, 3)]
    assert "automaattisesti" in w.status.currentMessage()
    w.hide()                  # ei close(): se sulkisi jaetun palvelun tietokannan
    w._auto_timer.stop()
