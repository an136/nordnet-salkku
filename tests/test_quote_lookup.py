"""Yahoon noteeraustiedot: tunnuksen muokkaus ja haku, alayksikkövaluutat,
myöhään sulkeutuvat pörssit ja käsin muokatun kartan luku."""

from __future__ import annotations

import os
import time
import types
from datetime import date

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pandas as pd
import pytest
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

from salkku.config import Settings
from salkku.instruments import Instrument, Registry, Source
from salkku.market import (
    FetchPlan,
    MarketData,
    QuoteInfo,
    is_minor_unit,
    lookup_quote,
    ticker_meta,
)
from salkku.models import Holding, Position
from salkku.pricestore import PriceStore
from salkku.ui import journal_dialog, mainwindow, quote_lookup
from salkku.ui.journal_dialog import EntryDialog

DAY = date(2026, 11, 2)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def registry(tmp_path):
    reg = Registry(items={
        "FI0009000681": Instrument("FI0009000681", "Nokia", "NOKIA.HE", "EUR", Source.YAHOO),
        "FI4000297767": Instrument("FI4000297767", "Nordea", "NDA-FI.HE", "EUR", Source.YAHOO),
    }, path=tmp_path / "instruments.json")
    reg.save()
    return reg


# ------------------------------------------------------------ pääikkuna


def _fake_window(registry, called):
    holding = Holding(position=Position("FI0009000681", "Nokia", "FI0009000681", qty=1))
    service = types.SimpleNamespace(
        registry=registry,
        settings=types.SimpleNamespace(is_offline=False),
        reload_registry_if_changed=lambda: called.append("reload"),
    )
    window = types.SimpleNamespace(
        _thread=None,
        holdings_proxy=types.SimpleNamespace(
            mapToSource=lambda i: types.SimpleNamespace(row=lambda: 0)),
        holdings_model=types.SimpleNamespace(holding=lambda r: holding),
        service=service,
        refresh=lambda: called.append("refresh"),
    )
    window._loading = lambda action: mainwindow.MainWindow._loading(window, action)
    window._edit_ticker_for = (
        lambda *a: mainwindow.MainWindow._edit_ticker_for(window, *a))
    return window


def test_tunnuksen_muokkaus_toimii(app, registry, monkeypatch):
    """Ennen: NameError (resolve_quote_currency puuttui importeista)."""
    called = []
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("nok", True))
    monkeypatch.setattr(mainwindow, "resolve_quote_currency",
                        lambda parent, t, offline: called.append(t) or "USD")
    index = types.SimpleNamespace(isValid=lambda: True)
    mainwindow.MainWindow._edit_ticker(_fake_window(registry, called), index)
    inst = registry.get("FI0009000681")
    assert inst.ticker == "NOK" and inst.currency == "USD"      # isoin kirjaimin
    assert called == ["reload", "NOK", "refresh"]
    assert "NOK" in registry.path.read_text(encoding="utf-8")


def test_tunnuksen_muokkaus_kestaa_tallennusvirheen(app, registry, monkeypatch):
    called = []
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("NOK", True))
    monkeypatch.setattr(mainwindow, "resolve_quote_currency", lambda *a: "USD")
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: called.append("warn"))

    def locked():
        raise PermissionError("lukittu")
    monkeypatch.setattr(registry, "save", locked)
    index = types.SimpleNamespace(isValid=lambda: True)
    mainwindow.MainWindow._edit_ticker(_fake_window(registry, called), index)
    assert called == ["reload", "warn", "refresh"]


# ------------------------------------------------------------ kirjauslomake


def test_nimen_vaihto_vaihtaa_automaattisen_tunnuksen(app, registry):
    """Ennen: Nokia-kirjauksen nimen vaihto Nordeaksi vei NOKIA.HE:n Nordealle."""
    dlg = EntryDialog(None, registry)
    dlg.security.setCurrentText("Nokia")
    assert dlg.ticker.text() == "NOKIA.HE"
    dlg.security.setCurrentText("Nordea")
    assert dlg.ticker.text() == "NDA-FI.HE"
    dlg.security.setCurrentText("Tuntematon Oy")
    assert dlg.ticker.text() == ""


def test_kayttajan_kirjoittama_tunnus_sailyy(app, registry):
    dlg = EntryDialog(None, registry)
    dlg.ticker.setText("AAPL")
    dlg.security.setCurrentText("Nokia")
    assert dlg.ticker.text() == "AAPL"


def test_tunnus_loytyy_eri_nimella_ja_pienin_kirjaimin(app, registry, monkeypatch):
    monkeypatch.setattr(journal_dialog, "resolve_quote_currency",
                        lambda *a: pytest.fail("ei pidä kysyä"))
    dlg = EntryDialog(None, registry)
    dlg.ticker.setText("nokia.he")
    assert dlg._plan_instrument("Nokia Oyj") == ("FI0009000681", None)


def test_nimi_joka_on_avain_ei_korvaa_instrumenttia(app, registry):
    dlg = EntryDialog(None, registry)
    dlg.ticker.setText("")
    assert dlg._plan_instrument("FI0009000681") == ("FI0009000681", None)


def test_tunnuksen_vaihto_kysytaan(app, registry, monkeypatch):
    monkeypatch.setattr(journal_dialog, "resolve_quote_currency", lambda *a: "EUR")
    asked = []
    monkeypatch.setattr(journal_dialog.QMessageBox, "question",
                        lambda *a: asked.append(a[2]) or QMessageBox.StandardButton.No)
    dlg = EntryDialog(None, registry)
    dlg.security.setCurrentText("Nokia")
    dlg.ticker.setText("NOKIA.ST")
    assert dlg._plan_instrument("Nokia") is None
    assert "NOKIA.HE → NOKIA.ST" in asked[0]
    monkeypatch.setattr(journal_dialog.QMessageBox, "question",
                        lambda *a: QMessageBox.StandardButton.Yes)
    key, inst = dlg._plan_instrument("Nokia")
    assert key == "FI0009000681" and inst.ticker == "NOKIA.ST"
    assert registry.get(key).ticker == "NOKIA.HE"             # ei vielä


# ------------------------------------------------------------ valuutan kysely


def test_kasin_annettu_alayksikko_hylataan(app, monkeypatch):
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: warned.append(a[1]))
    monkeypatch.setattr(QInputDialog, "getItem", lambda *a, **k: ("gbx", True))
    assert quote_lookup.resolve_quote_currency(None, "X.L", offline=True) is None
    assert warned == ["Valuuttaa ei tueta"]
    monkeypatch.setattr(QInputDialog, "getItem", lambda *a, **k: ("gbp", True))
    assert quote_lookup.resolve_quote_currency(None, "X.L", offline=True) == "GBP"


def test_haku_ei_jaadyta_aikarajan_yli(app, monkeypatch):
    """Ennen: verkkokatkossa lomake jäätyi ~40 sekunniksi."""
    monkeypatch.setattr(quote_lookup, "DEADLINE", 0.3)
    monkeypatch.setattr(quote_lookup, "lookup_quote",
                        lambda yf, t: time.sleep(3) or (None, True))
    t0 = time.monotonic()
    assert quote_lookup._lookup(None, "AAPL") == (None, False)
    assert time.monotonic() - t0 < 2


def test_haku_palauttaa_tuloksen(app, monkeypatch):
    info = QuoteInfo("USD", "America/New_York", "EQUITY")
    monkeypatch.setattr(quote_lookup, "lookup_quote", lambda yf, t: (info, True))
    assert quote_lookup._lookup(None, "AAPL") == (info, True)


# ------------------------------------------------------------ Yahoo-tiedot


@pytest.mark.parametrize("meta, late", [
    (("CAD", "America/Toronto", "INDEX"), True),               # ^GSPTSE
    (("BRL", "America/Sao_Paulo", "INDEX"), True),             # ^BVSP
    (("SEK", "America/New_York", "INDEX"), False),             # ^OMXS30
    (("DKK", "America/New_York", "INDEX"), False),             # ^OMXC25
])
def test_amerikkojen_indeksit(meta, late):
    assert QuoteInfo(*meta).late_close is late


def test_kuwaitin_fils_on_alayksikko():
    assert is_minor_unit("KWF")


def test_meta_none_ei_tee_lisapyyntoa():
    class History:
        _history_metadata = None

    class T:
        def _lazy_load_price_history(self):
            return History()

        @property
        def history_metadata(self):
            pytest.fail("julkinen reitti tekee kolme pyyntöä")

    assert ticker_meta(T()) is None


def test_valuutaton_tunnus_ei_ole_tuntematon():
    class History:
        _history_metadata = {"exchangeTimezoneName": "America/New_York",
                             "instrumentType": "INDEX"}

    class T:
        def _lazy_load_price_history(self):
            return History()

        def history(self, **kw):
            return pd.DataFrame({"Close": [1.0]}, index=pd.DatetimeIndex([DAY]))

    yf = types.SimpleNamespace(Ticker=lambda t: T())
    assert lookup_quote(yf, "^990100-USD-STRD") == (None, False)


def test_vanhat_pennikurssit_poistetaan(tmp_path, monkeypatch):
    import sys

    market = MarketData(PriceStore(tmp_path / "p.db"), Settings())
    market.store.upsert("VOD.L", [(DAY, 72.5)])

    class History:
        _history_metadata = {"currency": "GBp", "exchangeTimezoneName": "Europe/London",
                             "instrumentType": "EQUITY"}

    class T:
        def _lazy_load_price_history(self):
            return History()

        def history(self, **kw):
            return pd.DataFrame({"Close": [72.5]}, index=pd.DatetimeIndex([DAY]))

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=lambda t: T()))
    market.fetch(FetchPlan(expected=DAY, needed={"VOD.L": DAY}, skipped=[]))
    assert market.store.last_day("VOD.L") is None


# ------------------------------------------------------------ kartan uudelleenluku


def test_kasin_muokattu_kartta_luetaan_ennen_muutosta(tmp_path):
    from salkku.service import PortfolioService

    path = tmp_path / "instruments.json"
    reg = Registry.load(path)
    reg.items["FI0009000681"] = Instrument("FI0009000681", "Nokia", "NOKIA.HE")
    reg.save()
    svc = object.__new__(PortfolioService)
    svc.registry = reg
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace('"Nokia"', '"Nokia (muokattu)"', 1), encoding="utf-8")
    svc.reload_registry_if_changed()
    assert svc.registry is not reg
    assert any(i.name == "Nokia (muokattu)" for i in svc.registry.items.values())
