"""Tekstiraportti (``--report``)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fakes import DAY0, basic_registry, buy_tx, crypto_registry, day_at, tx

from salkku import cli, config, service
from salkku.engine import build_state
from salkku.instruments import Instrument, Source
from salkku.models import Kind
from salkku.pricestore import PriceStore
from salkku.service import performance_for


@pytest.mark.parametrize("error", [
    FileNotFoundError("Nordnetin vientiä ei löytynyt."),
    ValueError("Vientitiedosto on tyhjä."),
])
def test_latausvirhe_tulostetaan_ilman_jaljitysta(monkeypatch, capsys, error):
    closed = []
    calls = []

    class _Service:
        def __init__(self, settings):
            pass

        def load(self, progress=None, force_network=False, live=False):
            calls.append((force_network, live))
            raise error

        def close(self):
            closed.append(True)

    monkeypatch.setattr(config.Settings, "load", classmethod(lambda cls: cls()))
    monkeypatch.setattr(service, "PortfolioService", _Service)

    assert cli._report(offline=True) == 1
    assert str(error) in capsys.readouterr().err
    assert closed == [True]
    # Sama pakotettu haku kuin käyttöliittymän käynnistyksessä ja F5:llä.
    assert calls == [(True, True)]


def test_odottamaton_virhe_sulkee_silti_palvelun(monkeypatch):
    closed = []

    class _Service:
        def __init__(self, settings):
            pass

        def load(self, progress=None, force_network=False, live=False):
            raise RuntimeError("bugi")

        def close(self):
            closed.append(True)

    monkeypatch.setattr(config.Settings, "load", classmethod(lambda cls: cls()))
    monkeypatch.setattr(service, "PortfolioService", _Service)

    with pytest.raises(RuntimeError):
        cli._report(offline=True)
    assert closed == [True]


def test_ikkunaton_virhe_naytetaan_ilmoitusikkunassa(monkeypatch):
    """Salkku.bat käynnistää pythonw:n suoraan (ei erillistä PySide6-
    tarkistusajoa): ilman konsolia (sys.stderr on None) puuttuvasta
    kirjastosta kerrotaan Windowsin ilmoitusikkunassa."""
    import ctypes
    import sys
    import types

    from salkku import cli

    shown = []
    fake = types.SimpleNamespace(user32=types.SimpleNamespace(
        MessageBoxW=lambda hwnd, text, title, flags: shown.append((text, title))))
    monkeypatch.setattr(ctypes, "windll", fake, raising=False)
    monkeypatch.setattr(sys, "stderr", None)
    cli._tell("PySide6 puuttuu.")
    assert shown == [("PySide6 puuttuu.", "Salkku")]


def test_konsolissa_virhe_tulostetaan(capsys):
    from salkku import cli

    cli._tell("PySide6 puuttuu.")
    assert "PySide6 puuttuu." in capsys.readouterr().err


@pytest.mark.parametrize(("saved_offline", "argv", "prewarmed"), [
    (False, ["main.py"], True),
    (True, ["main.py"], False),              # asetuksissa offline
    (False, ["main.py", "--offline"], False),
])
def test_yfinance_esiladataan_vain_verkkotilassa(monkeypatch, saved_offline, argv, prewarmed):
    import sys

    calls = []
    settings = config.Settings()
    settings.offline = saved_offline
    monkeypatch.setattr(config.Settings, "load", classmethod(lambda cls: settings))
    monkeypatch.setattr(cli, "_prewarm_yfinance", lambda: calls.append(True))
    monkeypatch.setattr(cli, "_tell", lambda m: None)
    # Asetukset luetaan vasta kun ikkunajärjestelmä, yhden ikkunan lukko ja
    # hätäkopioiden tarjous on käsitelty; pääikkunan tuonti lopettaa tähän.
    from salkku import instance
    from salkku.ui import recovery

    class _App:
        def __init__(self, argv):
            pass

        def setApplicationName(self, name):  # noqa: N802
            pass

        setApplicationDisplayName = setApplicationName  # noqa: N815

    import types

    qtw = types.SimpleNamespace(QApplication=_App, QMessageBox=object)
    monkeypatch.setitem(sys.modules, "PySide6.QtWidgets", qtw)
    monkeypatch.setattr(instance, "acquire", lambda d: True)
    monkeypatch.setattr(recovery, "offer_emergency_copies", lambda d: None)
    monkeypatch.setitem(sys.modules, "salkku.ui.mainwindow", None)
    monkeypatch.setattr(sys, "argv", argv)

    with pytest.raises(ImportError):
        cli.main()
    assert calls == ([True] if prewarmed else [])


def _report_line(st, capsys, name, crypto=frozenset()):
    result = SimpleNamespace(state=st, performance=performance_for(st),
                             crypto_tickers=frozenset(crypto))
    svc = SimpleNamespace(load=lambda **_: result)
    assert cli._print_report(svc) == 0
    out = capsys.readouterr().out
    return next(line for line in out.splitlines() if line.strip().startswith(name))


def test_raportti_nayttaa_murto_osaisen_maaran(store, capsys):
    store.upsert("BTC-EUR", [(day_at(1), 100.0)])
    txs = [tx(1, Kind.DEPOSIT, 100.0), buy_tx(1, "BTC", 0.025, 100)]
    st = build_state(txs, crypto_registry(), store, DAY0, day_at(1), round_the_clock={"BTC"})
    btc = _report_line(st, capsys, "BTC", crypto={"BTC-EUR"})
    assert "0,025" in btc


def test_raportin_kryptohinnassa_viisi_merkitsevaa_numeroa(tmp_path, capsys):
    """XRP 0,9041 € näkyi raportissa kolmella desimaalilla (0,904), kun
    Omistukset-taulukko näyttää viisi merkitsevää numeroa (0,90410)."""
    store = PriceStore(tmp_path / "x.db")
    try:
        registry = basic_registry()
        registry.items["XRP"] = Instrument("XRP", "XRP", "XRP-EUR", "EUR", Source.YAHOO)
        store.upsert("XRP-EUR", [(day_at(1), 1.0491), (day_at(2), 0.9041)])
        txs = [tx(1, Kind.DEPOSIT, 1100.0), buy_tx(1, "XRP", 100, 1.0491)]
        st = build_state(txs, registry, store, DAY0, day_at(2), round_the_clock={"XRP"})
        line = _report_line(st, capsys, "XRP", crypto={"XRP-EUR"})
        assert "1,0491" in line and "0,90410" in line
        # Ilman kryptotietoa kolme desimaalia kuten osakkeilla.
        assert "0,904 " in _report_line(st, capsys, "XRP")
    finally:
        store.close()
