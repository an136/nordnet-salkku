"""Omien tapahtumien syöttöikkuna: tunnushaku ja tallennettavat kentät."""

from __future__ import annotations

import os
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from salkku.instruments import Instrument, Registry, Source
from salkku.journal import Entry
from salkku.models import Kind


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_tunnushaku_ajetaan_daemon_saikeessa(app, monkeypatch):
    """Ennen: ThreadPoolExecutorin säie liitettiin tulkin sulkeutuessa, ja
    jumiin jäänyt haku piti prosessin hengissä ikkunan sulkemisen jälkeen."""
    from salkku.ui import quote_lookup

    seen = []
    monkeypatch.setattr(
        quote_lookup, "lookup_quote",
        lambda yf, t: seen.append(threading.current_thread().daemon) or (None, True))
    assert quote_lookup._lookup(None, "AAPL") == (None, True)
    assert seen == [True]


def test_tunnushaun_poikkeus_ei_kaada_lomaketta(app, monkeypatch):
    from salkku.ui import quote_lookup

    def boom(yf, t):
        raise RuntimeError("x")

    monkeypatch.setattr(quote_lookup, "lookup_quote", boom)
    assert quote_lookup._lookup(None, "AAPL") == (None, False)


def test_piilotetut_kentat_eivat_tallennu_kirjaukseen(app, tmp_path):
    """Ennen: ostolle syötetty määrä, hinta ja kulut jäivät kirjaukseen,
    kun laji vaihdettiin talletukseksi tai osingoksi."""
    from salkku.ui.journal_dialog import EntryDialog

    registry = Registry(items={
        "FI0009000681": Instrument("FI0009000681", "Nokia", "NOKIA.HE", "EUR", Source.YAHOO),
    }, path=tmp_path / "instruments.json")

    dlg = EntryDialog(None, registry)
    dlg.kind.setCurrentIndex(dlg.kind.findData(Kind.BUY.value))
    dlg.security.setCurrentText("Nokia")
    dlg.qty.setValue(100)
    dlg.price.setValue(5)
    dlg.fees.setValue(7)
    dlg.kind.setCurrentIndex(dlg.kind.findData(Kind.DEPOSIT.value))
    dlg.amount.setValue(250)
    dlg._accept()
    e = dlg.result_entry
    assert (e.kind, e.qty, e.price, e.fees, e.amount) == ("DEPOSIT", 0.0, 0.0, 0.0, 250.0)

    dlg = EntryDialog(None, registry)
    dlg.kind.setCurrentIndex(dlg.kind.findData(Kind.BUY.value))
    dlg.security.setCurrentText("Nokia")
    dlg.qty.setValue(100)
    dlg.price.setValue(5)
    dlg.fees.setValue(7)
    dlg.kind.setCurrentIndex(dlg.kind.findData(Kind.DIVIDEND.value))
    dlg.amount.setValue(14)
    dlg._accept()
    e = dlg.result_entry
    assert (e.kind, e.qty, e.price, e.fees, e.amount) == ("DIVIDEND", 100.0, 0.0, 0.0, 14.0)


def test_muokkaus_ei_leikkaa_suurta_maaraa_eika_tarkkaa_hintaa(app, tmp_path):
    """Ennen: lomakkeen rajat (1 000 000 kpl, 4 desimaalia) leikkasivat
    tiedostosta luetun kirjauksen arvot, kun vain selitettä korjattiin."""
    from salkku.ui.journal_dialog import EntryDialog

    registry = Registry(items={
        "FI0009000681": Instrument("FI0009000681", "Nokia", "NOKIA.HE", "EUR",
                                   Source.YAHOO),
    }, path=tmp_path / "instruments.json")
    entry = Entry(date="2026-03-02", kind=Kind.BUY.value, security="Nokia",
                  isin="FI0009000681", qty=2_500_000.0, price=0.00005, fees=1.0)
    dlg = EntryDialog(None, registry, entry, ["Nokia"])
    assert dlg.qty.value() == 2_500_000.0               # ei leikattu
    dlg.note.setText("korjattu selite")
    dlg._accept()
    saved = dlg.result_entry
    assert (saved.qty, saved.price, saved.fees) == (2_500_000.0, 0.00005, 1.0)
    assert saved.note == "korjattu selite" and saved.id == entry.id

    # Käyttäjän muuttama kenttä tallentuu sellaisenaan.
    dlg = EntryDialog(None, registry, entry, ["Nokia"])
    dlg.price.setValue(0.5)
    dlg._accept()
    assert dlg.result_entry.price == 0.5
