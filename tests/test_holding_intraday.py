"""Omistusnäkymä: "1 pv" -käyrä päivänsisäisistä kursseista ja
52 viikon ylin ja alin."""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pandas as pd
import pytest
from PySide6.QtWidgets import QApplication

from salkku.live import fetch_intraday
from salkku.ui.holding_dialog import HoldingDialog


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


# --- Haku -------------------------------------------------------------------

class _Ticker:
    def __init__(self, df, currency="EUR"):
        self._df, self._currency = df, currency

    def history(self, **kw):
        return self._df

    @property
    def history_metadata(self):
        return {"currency": self._currency}


class _YF:
    def __init__(self, df, currency="EUR"):
        self.t = _Ticker(df, currency)

    def Ticker(self, _symbol):  # noqa: N802
        return self.t


def _df(times, closes, tz="Europe/Helsinki"):
    idx = pd.DatetimeIndex(times).tz_localize(tz)
    return pd.DataFrame({"Close": closes}, index=idx)


def test_vain_viimeisin_kaupankayntipaiva():
    df = _df(["2026-11-12 17:00", "2026-11-13 10:00", "2026-11-13 18:25"],
             [10.0, 11.0, float("nan")])
    df.iloc[2, 0] = 12.0
    bars = fetch_intraday("X.HE", yf=_YF(df))
    assert [px for _, px in bars] == [11.0, 12.0]
    assert bars[0][0] == datetime(2026, 11, 13, 8, 0, tzinfo=UTC)


def test_pennit_punniksi():
    df = _df(["2026-11-13 09:00"], [250.0], tz="Europe/London")
    assert fetch_intraday("X.L", yf=_YF(df, "GBp"))[0][1] == pytest.approx(2.5)


def test_krypto_viimeiset_24h():
    df = _df(["2026-11-12 08:00", "2026-11-13 09:00", "2026-11-14 09:00"],
             [1.0, 2.0, 3.0], tz="UTC")
    assert [px for _, px in fetch_intraday("BTC-EUR", True, yf=_YF(df))] == [2.0, 3.0]


def test_virhe_antaa_tyhjan():
    class Broken:
        def Ticker(self, _s):  # noqa: N802
            raise ConnectionError

    assert fetch_intraday("X.HE", yf=Broken()) == []
    assert fetch_intraday("X.HE", yf=_YF(pd.DataFrame())) == []


def test_offline_ei_hae(portfolio):
    svc, r = portfolio
    key = r.state.holdings[0].position.key
    assert svc.settings.is_offline
    assert svc.intraday(key) is None


# --- 52 viikkoa ------------------------------------------------------------

def test_52_viikon_ylin_ja_alin(portfolio):
    _svc, r = portfolio
    for h in r.state.holdings:
        d = r.holding_detail(h.position.key)
        w = d.week52()
        if w is None:
            continue
        hi, hi_day, lo, lo_day = w
        since = d.as_of - timedelta(days=365)
        year = [px for day, px in d.prices if day > since] + [h.price]
        assert hi == pytest.approx(max(year)) and lo == pytest.approx(min(year))
        assert lo <= h.price <= hi
        assert since < lo_day <= d.as_of and since < hi_day <= d.as_of


def test_edellinen_paatos_on_rivin_muutoksen_lahtokohta(portfolio):
    _svc, r = portfolio
    for h in r.state.holdings:
        d = r.holding_detail(h.position.key)
        if d.prev_close:
            assert (h.price - d.prev_close) * h.position.qty == pytest.approx(
                h.unit_change * h.position.qty)


# --- Näkymä ----------------------------------------------------------------

def _wait(app, chart, timeout=5.0):
    t0 = time.time()
    while chart._intraday_pending and time.time() - t0 < timeout:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()


def test_paivakayra_piirretaan_taustahausta(app, portfolio):
    _svc, r = portfolio
    h = r.state.holdings[0]
    d = r.holding_detail(h.position.key)
    d.eur_rate = 1.0
    day = h.price_date or d.as_of
    t0 = datetime(day.year, day.month, day.day, 8, tzinfo=UTC)
    bars = [(t0 + timedelta(minutes=5 * i), h.price * (1 + 0.001 * i)) for i in range(5)]
    calls = []

    def loader(key, crypto):
        calls.append(key)
        return bars

    dlg = HoldingDialog(d, period="1PV", intraday_loader=loader)
    try:
        _wait(app, dlg.chart)
        assert calls == [d.key]
        assert len(dlg.chart._intraday_shown) >= 5
        assert dlg.chart.readout.text().startswith("1 pv:")
        # Välimuisti: uusi piirto ei hae uudelleen.
        dlg.chart.set_period("1V")
        dlg.chart.set_period("1PV")
        _wait(app, dlg.chart)
        assert calls == [d.key]
        assert dlg.rows["hi52"].val.text() != "–"
    finally:
        dlg.close()


def test_paivakayra_offline(app, portfolio):
    _svc, r = portfolio
    d = r.holding_detail(r.state.holdings[0].position.key)
    dlg = HoldingDialog(d, period="1PV", intraday_loader=lambda k, c: None)
    try:
        _wait(app, dlg.chart)
        assert "offline" in dlg.chart.readout.text()
    finally:
        dlg.close()
    dlg = HoldingDialog(d, period="1PV")                    # ei hakijaa
    try:
        assert dlg.chart.readout.text() == "Päivän käyrää ei ole saatavilla"
    finally:
        dlg.close()
