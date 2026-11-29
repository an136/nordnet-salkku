"""Pääikkunan toiminnot: omien kirjausten poisto, Osingot-sivun
korkeus ja kryptolista taulukossa."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from fakes import FakeService, tx
from PySide6.QtWidgets import QApplication, QMessageBox, QStyle

from salkku.dividends import Grid
from salkku.journal import Entry, Journal
from salkku.models import Holding, Kind, Position
from salkku.ui.mainwindow import MainWindow


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _wide_grid(rows: int, cols: int) -> Grid:
    return Grid(row_labels=[f"Osake {i}" for i in range(rows)],
                col_labels=[f"Vuosi {2000 + c}" for c in range(cols)],
                values=[[1.0] * cols for _ in range(rows)],
                n_meta_rows=0, n_meta_cols=0)


def test_tapahtumat_valilehdelta_poistetaan_vain_oma_kirjaus(app, tmp_path, monkeypatch):
    journal = Journal(path=tmp_path / "journal.json")
    journal.add(Entry(date="2026-10-01", kind="DEPOSIT", amount=500.0, id="dep"))
    journal.add(Entry(date="2026-10-02", kind="DEPOSIT", amount=200.0, id="keep"))
    svc = FakeService()
    svc.journal = journal
    w = MainWindow(svc)
    refreshed = []
    monkeypatch.setattr(w, "refresh", lambda **kw: refreshed.append(kw))
    asked = []
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: asked.append(a) or QMessageBox.StandardButton.Yes)
    infos = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: infos.append(a))
    try:
        export_row = tx(0, Kind.DEPOSIT, 500.0, row_id="9001")
        own = journal.entries[0].to_transaction()
        w.tx_model.set_rows([export_row, own])

        def index_of(row_id):
            for r in range(w.tx_proxy.rowCount()):
                i = w.tx_proxy.index(r, 0)
                if w._tx_at(i).row_id == row_id:
                    return i
            raise AssertionError(row_id)

        # Vientiriviä ei poisteta: kerrotaan miksi, päiväkirja ennallaan.
        w._delete_tx(index_of("9001"))
        assert infos and not asked and not refreshed
        assert {e.id for e in Journal.load(journal.path).entries} == {"dep", "keep"}

        # Oma kirjaus poistetaan vahvistuksen jälkeen ja salkku lasketaan uudelleen.
        w._delete_tx(index_of(own.row_id))
        assert len(asked) == 1
        assert {e.id for e in Journal.load(journal.path).entries} == {"keep"}
        assert refreshed == [{"live": False}]
    finally:
        w._close_pending = False
        w.close()
        w.deleteLater()


def test_peruttu_poisto_ei_muuta_mitaan(app, tmp_path, monkeypatch):
    journal = Journal(path=tmp_path / "journal.json")
    journal.add(Entry(date="2026-10-01", kind="DEPOSIT", amount=500.0, id="dep"))
    svc = FakeService()
    svc.journal = journal
    w = MainWindow(svc)
    monkeypatch.setattr(w, "refresh", lambda **kw: pytest.fail("ei uudelleenlaskentaa"))
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.No)
    try:
        w.tx_model.set_rows([journal.entries[0].to_transaction()])
        w._delete_tx(w.tx_proxy.index(0, 0))
        assert [e.id for e in Journal.load(journal.path).entries] == ["dep"]
    finally:
        w._close_pending = False
        w.close()
        w.deleteLater()


def test_epaonnistunut_poisto_kertoo_syyn_eika_laske_uudelleen(app, tmp_path, monkeypatch):
    # Lukukelvoton journal.json: poisto ei kirjoita sen päälle, ja käyttäjälle
    # näytetään sama syy kuin Omat tapahtumat -ikkunassa (journal_dialog.write_journal).
    journal = Journal([Entry(date="2026-10-01", kind="DEPOSIT", amount=500.0, id="dep")],
                      path=tmp_path / "journal.json", broken="Tiedosto on rikki.")
    svc = FakeService()
    svc.journal = journal
    w = MainWindow(svc)
    monkeypatch.setattr(w, "refresh", lambda **kw: pytest.fail("ei uudelleenlaskentaa"))
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    errors = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: errors.append(a))
    try:
        w.tx_model.set_rows([journal.entries[0].to_transaction()])
        w._delete_tx(w.tx_proxy.index(0, 0))
        assert [e.id for e in journal.entries] == ["dep"]
        assert len(errors) == 1 and errors[0][2] == "Tiedosto on rikki."
        assert not journal.path.exists()
    finally:
        w._close_pending = False
        w.close()
        w.deleteLater()


def test_kirjaus_tapahtumarivista():
    journal = Journal([Entry(date="2026-10-01", kind="DEPOSIT", amount=5.0, id="abc")])
    own = journal.entries[0].to_transaction()
    assert journal.entry_for(own.row_id) is journal.entries[0]
    assert journal.entry_for("abc") is None           # vientirivin tunniste
    assert journal.entry_for(own.row_id + "x") is None


def test_poisto_latauksen_aikana_kertoo_syyn(app, monkeypatch):
    w = MainWindow(FakeService())
    try:
        entry = Entry(date="2026-01-02", kind="DEPOSIT", amount=10.0)
        w.tx_model.set_rows([entry.to_transaction()])
        asked = []
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a))
        w._thread = object()                          # lataus käynnissä
        w._delete_tx(w.tx_proxy.index(0, 0))
        assert asked == []
        assert "Päivitys on kesken" in w.status.currentMessage()
    finally:
        w._thread = None
        w.close()


def test_leveä_historia_varaa_tilan_vaakapalkille(app):
    w = MainWindow(FakeService())
    try:
        w.resize(900, 900)
        w.show()
        w._show_dividends()
        v = w.dividends_page.history_view
        w.dividends_page.history_model.set_grid(_wide_grid(3, 150))
        v.resizeColumnsToContents()                   # Qt ei ole vielä päivittänyt palkkia
        w.dividends_page.fit_history()
        bar = v.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, None, v)
        rows = sum(v.rowHeight(r) for r in range(3))
        assert v.horizontalHeader().length() > v.width()
        assert v.height() >= rows + bar + v.horizontalHeader().height()

        # Kapea historia: ei turhaa palkin tilaa.
        w.dividends_page.history_model.set_grid(_wide_grid(3, 1))
        v.resizeColumnsToContents()
        w.dividends_page.fit_history()
        assert v.height() < rows + bar + v.horizontalHeader().height() + 2 * v.frameWidth()
    finally:
        w._hide_dividends()
        w.close()


def test_taulukko_kayttaa_annettua_kryptolistaa():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from PySide6.QtCore import Qt

    from salkku.ui.tables import HoldingsModel

    pos = Position(key="X", name="Kolikko", isin="")
    pos.qty = 1000.0
    h = Holding(position=pos, price=0.0012345, ticker="ABC-USDX")
    m = HoldingsModel()
    m.set_holdings([h], crypto={"ABC-USDX"})
    shown = m.data(m.index(0, 3), Qt.ItemDataRole.DisplayRole)
    assert shown.replace(" ", "").startswith("0,0012345")
    m.set_holdings([h], crypto=set())
    assert m.data(m.index(0, 3), Qt.ItemDataRole.DisplayRole) == "0,001"


@pytest.mark.parametrize("action", ["open_journal", "import_export"])
def test_pikanappain_latauksen_aikana_kertoo_syyn(app, monkeypatch, action):
    """Ctrl+N ja Ctrl+I latauksen aikana: ei avata mitään, mutta tilarivi
    kertoo syyn kuten poistossa ja hintalähteen vaihdossa."""
    from PySide6.QtWidgets import QFileDialog

    w = MainWindow(FakeService())
    monkeypatch.setattr(QFileDialog, "getOpenFileNames",
                        lambda *a, **k: pytest.fail("ei tiedostovalintaa"))
    try:
        w._thread = object()                          # lataus käynnissä
        getattr(w, action)()
        assert "Päivitys on kesken" in w.status.currentMessage()
    finally:
        w._thread = None
        w.close()
