"""Löydökset 1 ja 4: käsin syötetyn kirjauksen tunnus saa valuuttansa
Yahoolta, eikä instrumenttikarttaa muuteta ennen kuin kirjaus on tallennettu."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QDialog

from salkku.instruments import Instrument, Registry, Source
from salkku.journal import Journal
from salkku.models import Kind
from salkku.ui import journal_dialog
from salkku.ui.journal_dialog import EntryDialog, JournalDialog


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def registry(tmp_path):
    reg = Registry(items={
        "FI0009000681": Instrument("FI0009000681", "Nokia", "NOKIA.HE", "EUR", Source.YAHOO),
    }, path=tmp_path / "instruments.json")
    reg.save()
    return reg


def _fill_buy(dlg: EntryDialog, name: str, ticker: str) -> None:
    dlg.kind.setCurrentIndex(dlg.kind.findData(Kind.BUY.value))
    dlg.security.setCurrentText(name)
    dlg.ticker.setText(ticker)
    dlg.qty.setValue(10)
    dlg.price.setValue(150)


def test_uusi_tunnus_saa_valuutan_eika_muuta_karttaa(app, registry, monkeypatch):
    asked = []
    monkeypatch.setattr(journal_dialog, "resolve_quote_currency",
                        lambda parent, t, offline: asked.append(t) or "USD")
    before = registry.path.read_text(encoding="utf-8")
    dlg = EntryDialog(None, registry)
    _fill_buy(dlg, "Apple", "AAPL")
    dlg._accept()
    assert dlg.result() == QDialog.DialogCode.Accepted
    assert asked == ["AAPL"]
    assert dlg.result_entry.isin == "AAPL"
    assert dlg.pending_instrument.currency == "USD"
    assert "AAPL" not in registry.items                       # ei vielä
    assert registry.path.read_text(encoding="utf-8") == before


def test_hylatty_tunnus_ei_hyvaksy_lomaketta(app, registry, monkeypatch):
    monkeypatch.setattr(journal_dialog, "resolve_quote_currency",
                        lambda parent, t, offline: None)
    dlg = EntryDialog(None, registry)
    _fill_buy(dlg, "Vodafone", "VOD.L")
    dlg._accept()
    assert dlg.result() != QDialog.DialogCode.Accepted
    assert "VOD.L" not in registry.items


def test_virheellinen_lomake_ei_kysy_eika_muuta(app, registry, monkeypatch):
    """Ennen: tunnus tallentui karttaan, vaikka lomake hylättiin."""
    monkeypatch.setattr(journal_dialog, "resolve_quote_currency",
                        lambda *a: pytest.fail("ei pidä kysyä"))
    monkeypatch.setattr(journal_dialog.QMessageBox, "warning", lambda *a: None)
    dlg = EntryDialog(None, registry)
    _fill_buy(dlg, "Nokia", "NOK")
    dlg.qty.setValue(0)                                       # virhe
    dlg._accept()
    assert registry.get("FI0009000681").ticker == "NOKIA.HE"


def test_piilotettu_arvopaperikentta_ei_luo_instrumenttia(app, registry):
    dlg = EntryDialog(None, registry)
    _fill_buy(dlg, "Roska", "")
    dlg.kind.setCurrentIndex(dlg.kind.findData(Kind.DEPOSIT.value))
    dlg.amount.setValue(100)
    dlg._accept()
    assert dlg.result_entry.security == "" and dlg.result_entry.isin == ""
    assert dlg.pending_instrument is None


def test_kartta_paivittyy_vasta_tallennuksen_jalkeen(app, registry, tmp_path, monkeypatch):
    journal = Journal(path=tmp_path / "journal.json")
    jd = JournalDialog(None, journal, registry, None, [])
    inst = Instrument("AAPL", "Apple", "AAPL", "USD", Source.YAHOO)

    class FakeEntryDialog:
        def __init__(self, *a, **k):
            from salkku.journal import Entry
            self.result_entry = Entry(date="2026-11-02", kind="BUY", security="Apple",
                                      isin="AAPL", qty=1, price=1)
            self.pending_instrument = inst

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(journal_dialog, "EntryDialog", FakeEntryDialog)
    monkeypatch.setattr(journal_dialog.QMessageBox, "critical", lambda *a: None)

    journal.broken = "rikki"                                  # tallennus epäonnistuu
    monkeypatch.setattr(jd, "_writable", lambda: True)
    jd._add()
    assert "AAPL" not in registry.items

    journal.broken = None
    jd._add()
    assert registry.get("AAPL").currency == "USD"
    assert "AAPL" in registry.path.read_text(encoding="utf-8")


def test_maarakentta_ottaa_kahdeksan_desimaalia(app, registry):
    """Kryptovaluutan määrä (0,02617731 BTC) pyöristyi neljään desimaaliin."""
    dlg = EntryDialog(None, registry)
    _fill_buy(dlg, "Nokia", "NOKIA.HE")
    dlg.qty.setValue(0.02617731)
    dlg.price.setValue(74260.8771)
    dlg._accept()
    assert dlg.result() == QDialog.DialogCode.Accepted
    assert dlg.result_entry.qty == 0.02617731
    # Vain tarvittavat desimaalit näkyvissä.
    point = dlg.qty.locale().decimalPoint()
    assert dlg.qty.text() == f"0{point}02617731"
    dlg.qty.setValue(100)
    assert dlg.qty.text() == "100"
    dlg.qty.setValue(12.5)
    assert dlg.qty.text() == f"12{point}5"


def test_hintakentta_ottaa_kahdeksan_desimaalia(app, registry):
    """Pienen kolikon hinta pyöristyi neljällä desimaalilla nollaan."""
    dlg = EntryDialog(None, registry)
    _fill_buy(dlg, "Nokia", "NOKIA.HE")
    dlg.qty.setValue(1000000)
    dlg.price.setValue(0.00001234)
    dlg._accept()
    assert dlg.result() == QDialog.DialogCode.Accepted
    assert dlg.result_entry.price == 0.00001234
    point = dlg.price.locale().decimalPoint()
    assert dlg.price.text() == f"0{point}00001234"
    dlg.price.setValue(150)
    assert dlg.price.text() == "150"
