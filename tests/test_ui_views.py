"""Käyttöliittymän näkymät: päiväsarakkeiden lajittelu,
ikkunan sulku latauksen aikana, Jakauma-kaavion kuvateksti tyhjällä
salkulla ja yhteenvedon osinkoluvut (brutto − pidätys = netto)."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from fakes import DAY0, FakeService, tx
from PySide6.QtCore import QSortFilterProxyModel, Qt
from PySide6.QtWidgets import QApplication

from salkku import storage
from salkku.format import eur
from salkku.models import Holding, Kind, PortfolioState, Position
from salkku.summary import dividend_summary
from salkku.ui import mainwindow
from salkku.ui.charts import AllocationPanel
from salkku.ui.mainwindow import MainWindow
from salkku.ui.tables import SORT_ROLE, ClosedModel, TransactionsModel


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _sorted_names(model, column: int, order: Qt.SortOrder, name_col: int):
    proxy = QSortFilterProxyModel()
    proxy.setSourceModel(model)
    proxy.setSortRole(SORT_ROLE)
    proxy.sort(column, order)
    return [proxy.index(r, name_col).data() for r in range(proxy.rowCount())]


# ------------------------------------------------- päiväsarakkeiden lajittelu

def test_suljetut_lajittuvat_viimeisen_kaupan_mukaan(app):
    rows = [
        Position("a", "A", "", last_trade=date(2024, 5, 1)),
        Position("b", "B", "", last_trade=None),
        Position("c", "C", "", last_trade=date(2023, 1, 1)),
        Position("d", "D", "", last_trade=date(2025, 1, 1)),
    ]
    model = ClosedModel(rows)
    assert _sorted_names(model, 5, Qt.SortOrder.AscendingOrder, 0) == ["B", "C", "A", "D"]
    assert _sorted_names(model, 5, Qt.SortOrder.DescendingOrder, 0) == ["D", "A", "C", "B"]


def test_tapahtumat_lajittuvat_paivan_mukaan(app):
    rows = [
        tx(10, Kind.DEPOSIT, 100.0, security="X10"),
        tx(3, Kind.DEPOSIT, 100.0, security="X3"),
        tx(400, Kind.DEPOSIT, 100.0, security="X400"),
        tx(50, Kind.DEPOSIT, 100.0, security="X50"),
    ]
    model = TransactionsModel()
    model.set_rows(rows)
    assert _sorted_names(model, 0, Qt.SortOrder.AscendingOrder, 2) == [
        "X3", "X10", "X50", "X400"]
    assert _sorted_names(model, 0, Qt.SortOrder.DescendingOrder, 2) == [
        "X400", "X50", "X10", "X3"]


# ------------------------------------------------- Jakauma-kaavio

def test_jakauman_kuvateksti_tyhjenee_kun_omistukset_loppuvat(app):
    panel = AllocationPanel()
    pos = Position("ISIN1", "Testi Oyj", "ISIN1", qty=10.0)
    panel.set_holdings([Holding(pos, price=5.0)])
    assert "Testi Oyj" in panel.caption.text()
    panel.set_holdings([])
    assert "Testi Oyj" not in panel.caption.text()
    assert "yhtiötä" not in panel.caption.text()



def test_jakauman_kuvateksti_palaa_hoverin_jalkeen(app):
    """Ennen korjausta kuvateksti jäi näyttämään viimeksi osoitettua siivua."""
    panel = AllocationPanel()
    a = Holding(Position("A", "Alfa Oyj", "A", qty=10.0), price=5.0)
    b = Holding(Position("B", "Beta Oyj", "B", qty=10.0), price=3.0)
    panel.set_holdings([a, b])
    summary = panel.caption.text()
    sl = panel._series.slices()[1]
    panel._on_slice_hover(sl, True)
    assert panel.caption.text().startswith("Beta Oyj:")
    panel._on_slice_hover(sl, False)
    assert panel.caption.text() == summary


def test_kaavion_puuttuva_vertailuindeksi_sailyy_valintana(app):
    """Latauksella puuttuva indeksi ei piirry, mutta ei myöskään katoa
    valinnasta: ennen korjausta seuraava valikkomuutos tallensi kavennetun
    listan asetuksiin."""
    from salkku.models import DaySnapshot
    from salkku.ui.charts import PerformancePanel

    hist = [DaySnapshot(day=DAY0 + timedelta(days=i), market_value=100.0 + i,
                        cash=0.0, external_flow=0.0, cum_external=100.0)
            for i in range(5)]
    bench = {"^GSPC": [(s.day, 5000.0 + s.day.day) for s in hist]}
    panel = PerformancePanel()
    emitted = []
    panel.benchmarks_changed.connect(emitted.append)
    panel.set_data(hist, bench, {"^GSPC": "S&P 500"},
                   selected=["^OMXHGI", "^GSPC"], as_of=hist[-1].day)
    assert panel._shown() == ["^GSPC"]
    assert panel._bench_button.text() == "Vertailuindeksit (1) ▾"

    panel._toggle_benchmark("^GSPC", False)
    assert emitted[-1] == ["^OMXHGI"]
    panel._toggle_benchmark("^GSPC", True)
    assert sorted(emitted[-1]) == ["^GSPC", "^OMXHGI"]
    panel._set_selection([])                        # "Tyhjennä valinta"
    assert emitted[-1] == []


def test_akselin_desimaalit_seuraavat_vaihteluvalia():
    """Lyhyen jakson TWR (−0,5…+1,5 %) näytti kokonaisluvuin samat nimiöt
    useaan kertaan ("−0 %, 0 %, 1 %, 1 %")."""
    from salkku.ui.charts import axis_decimals

    assert axis_decimals(-0.5, 1.5, 5) == 1          # askel 0,5
    assert axis_decimals(0.0, 0.2, 5) == 2           # askel 0,05
    assert axis_decimals(-10.0, 30.0, 5) == 0        # askel 10
    assert axis_decimals(0.0, 50_000.0, 6) == 0
    assert axis_decimals(1.0, 1.0, 6) == 0


# ------------------------------------------------- yhteenvedon osingot

def _state(transactions):
    st = PortfolioState(as_of=DAY0 + timedelta(days=30))
    st.transactions = transactions
    st.dividend_events = [(t.date, t.amount) for t in transactions
                          if t.kind is Kind.DIVIDEND and t.key]
    return st


def test_osinkojen_netto_on_brutto_miinus_kohdistettu_pidatys():
    st = _state([
        tx(1, Kind.DIVIDEND, 100.0, isin="ISIN1", security="Testi Oyj"),
        tx(1, Kind.TAX, -25.5, isin="ISIN1", security="Testi Oyj"),
        # Kohdistamaton pari: ei osinkoerittelyssä (Ledger ja Osingot-sivu
        # ohittavat sen), joten sen vero ei saa sotkea pidätystä.
        tx(2, Kind.DIVIDEND, 40.0),
        tx(2, Kind.TAX, -10.0),
    ])
    gross, tax, net = dividend_summary(st, None)
    assert gross == pytest.approx(100.0)
    assert tax == pytest.approx(-25.5)
    assert net == pytest.approx(gross + tax)


def test_osinkojen_jaksorajaus_koskee_myos_pidatysta():
    st = _state([
        tx(1, Kind.DIVIDEND, 100.0, isin="ISIN1", security="Testi Oyj"),
        tx(1, Kind.TAX, -25.0, isin="ISIN1", security="Testi Oyj"),
        tx(20, Kind.DIVIDEND, 60.0, isin="ISIN1", security="Testi Oyj"),
        tx(20, Kind.TAX, -15.0, isin="ISIN1", security="Testi Oyj"),
    ])
    gross, tax, net = dividend_summary(st, DAY0 + timedelta(days=10))
    assert (gross, tax, net) == pytest.approx((60.0, -15.0, 45.0))


# ------------------------------------------------- ikkuna: yhteenveto ja sulku

def _wait_until(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def test_yhteenvedon_osinkorivit_tasmaavat(app):
    svc = FakeService()
    w = MainWindow(svc)
    try:
        st = _state([
            tx(1, Kind.DIVIDEND, 100.0, isin="ISIN1", security="Testi Oyj"),
            tx(1, Kind.TAX, -25.5, isin="ISIN1", security="Testi Oyj"),
            tx(2, Kind.TAX, -10.0),
        ])
        r = SimpleNamespace(state=st, performance=SimpleNamespace(xirr=lambda since: None))
        w.summary.fill(w.summary.stats, r, None, None)
        assert w.summary.stats["div"].val.text() == eur(100.0)
        assert w.summary.stats["tax"].val.text() == eur(-25.5)
        assert w.summary.stats["div_net"].val.text() == eur(74.5)
        # Kokonaistarkastuksen löydös: kohdistamaton pidätys on tuotossa,
        # joten se näkyy Muut erät -rivillä eikä putoa erittelystä.
        assert w.summary.stats["other"].val.text() == eur(-10.0, sign=True)
        assert "Ennakonpidätys ilman arvopaperia" in w.summary.stats["other"].toolTip()
    finally:
        w._close_pending = False
        w.close()
        w.deleteLater()


@pytest.mark.parametrize("fail", [False, True])
def test_sulku_latauksen_aikana_odottaa_latauksen_loppuun(app, monkeypatch, fail):
    shown = []
    monkeypatch.setattr(mainwindow.QMessageBox, "critical",
                        lambda *a, **k: shown.append(a))
    # Modaalinen ikkuna jäisi offscreen-ajossa odottamaan ikuisesti.
    monkeypatch.setattr(mainwindow.QMessageBox, "warning",
                        lambda *a, **k: shown.append(a))
    svc = FakeService(fail=fail)
    w = MainWindow(svc)
    w.show()
    try:
        w.refresh()
        assert svc.started.wait(5)
        thread = w._thread

        # Sulku kesken latauksen: ikkuna jää auki, palvelu auki, säie elää
        # — ja käyttäjä näkee miksi.
        w.close()
        assert w.isVisible()
        assert not svc.closed
        assert thread.isRunning()
        assert "Odotetaan" in w.status.currentMessage()

        svc.release.set()
        assert _wait_until(lambda: not w.isVisible())
        assert svc.closed
        assert w._thread is None
        assert not thread.isRunning()
        assert shown == []              # ei virheikkunaa sulkeutuvalle ikkunalle
    finally:
        svc.release.set()
        if w._thread is not None:
            w._thread.quit()
            w._thread.wait(5000)
        w.deleteLater()


@pytest.mark.parametrize("fail", [False, True])
def test_sulku_latauksen_aikana_kertoo_silti_varmuuskopion(app, monkeypatch, fail):
    """Lataus voi tallentaa rikkinäisen tiedoston tilalle ehjän, joten
    varmuuskopion sijainti on kerrottava, vaikka ikkuna on sulkeutumassa —
    seuraava käynnistys ei enää huomaisi mitään."""
    storage.drain_warnings()
    warned, critical = [], []
    monkeypatch.setattr(mainwindow.QMessageBox, "warning",
                        lambda *a, **k: warned.append(a))
    monkeypatch.setattr(mainwindow.QMessageBox, "critical",
                        lambda *a, **k: critical.append(a))
    msg = "instruments.json oli rikki; varmuuskopio: instruments.rikki-1.json"
    svc = FakeService(fail=fail, storage_warning=msg)
    w = MainWindow(svc)
    w.show()
    try:
        w.refresh()
        assert svc.started.wait(5)
        w.close()
        assert w.isVisible()

        svc.release.set()
        assert _wait_until(lambda: not w.isVisible())
        assert svc.closed
        assert len(warned) == 1 and msg in warned[0][2]
        assert critical == []           # latausvirhettä ei silti näytetä
    finally:
        svc.release.set()
        if w._thread is not None:
            w._thread.quit()
            w._thread.wait(5000)
        w.deleteLater()
        storage.drain_warnings()
