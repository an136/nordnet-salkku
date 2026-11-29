"""Omistusnäkymä: jaksotuotot täsmäävät salkun lukuihin,
hankintameno-olettama, osingot vuosittain ja yhtiötiedot."""

from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from fakes import tx
from PySide6.QtWidgets import QApplication

from salkku import fundamentals
from salkku.fundamentals import Fundamentals
from salkku.holding import LotRow, dividend_years, held_ten_years
from salkku.models import Kind
from salkku.performance import prior_index
from salkku.ui.company_panel import company_rows
from salkku.ui.holding_dialog import HoldingDialog


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


# --- Jaksotuotot ------------------------------------------------------------

def test_jaksotuottojen_summa_tasmaa_salkun_muutoksiin(portfolio):
    """Σ arvopapereiden jaksotuotto = realisoitumattoman muutos +
    toteutuneet myynnit + osingot + siirtojen rahamäärät jaksolla. Mukana
    myös myydyt arvopaperit, joilla on jaksolla tapahtumia."""
    _svc, r = portfolio
    st = r.state
    keys = sorted({t.key for t in st.transactions if t.key})
    details = [r.holding_detail(k) for k in keys]
    details = [d for d in details if d is not None]
    hist = r.performance.history
    assert any(d.periods for d in details)
    codes = {p.code for d in details for p in d.periods}
    for code in codes:
        rows = [p for d in details for p in d.periods if p.code == code]
        base, end = rows[0].base_day, rows[0].end
        assert all(p.base_day == base and p.end == end for p in rows)
        if base is None:
            base_unrealized = 0.0
        else:
            i = prior_index(hist, base + timedelta(days=1))
            assert hist[i].day == base
            base_unrealized = hist[i].unrealized
        inside = lambda d, base=base, end=end: (base is None or d > base) and d <= end   # noqa: E731
        realized = sum(s.realized for s in st.sales if inside(s.date))
        divs = sum(t.amount for t in st.transactions
                   if t.kind is Kind.DIVIDEND and t.key and inside(t.date))
        moves = sum(t.amount for t in st.transactions
                    if t.kind in (Kind.SEC_IN, Kind.SEC_OUT) and t.key and inside(t.date))
        expected = st.unrealized - base_unrealized + realized + divs + moves
        assert sum(p.profit for p in rows) == pytest.approx(expected, abs=0.05), code


def test_jakson_tuotto_kaava():
    from salkku.holding import PeriodRow

    p = PeriodRow("1KK", "1 kk", date(2026, 1, 1), date(2026, 2, 1),
                  start_value=1000.0, buys=500.0, sells=200.0, dividends=10.0,
                  end_value=1400.0, price_change=0.05)
    assert p.profit == pytest.approx(1400 - 1000 - 500 + 200 + 10)
    assert p.profit_pct == pytest.approx(110 / 1500)
    empty = PeriodRow("1KK", "1 kk", None, date(2026, 2, 1), 0.0, 0.0, 0.0, 0.0, 0.0, None)
    assert empty.profit_pct is None


# --- Hankintameno-olettama -------------------------------------------------

def test_kymmenen_vuoden_raja():
    assert not held_ten_years(date(2016, 11, 15), date(2026, 11, 14))
    assert held_ten_years(date(2016, 11, 14), date(2026, 11, 14))
    # Karkauspäivänä ostettu: vuosipäivä 1.3.
    assert not held_ten_years(date(2016, 2, 29), date(2026, 2, 28))
    assert held_ten_years(date(2016, 2, 29), date(2026, 3, 1))


def _lot(cost, value, long_held=False):
    return LotRow(date(2020, 1, 1), 10.0, cost / 10, cost, value, 0.0, 100, long_held)


def test_olettama_vain_kun_edullisempi():
    lot = _lot(cost=100.0, value=1000.0)                 # 20 % = 200 > 100
    assert lot.deemed_cost == pytest.approx(200.0)
    assert lot.uses_deemed and lot.taxable_gain == pytest.approx(800.0)
    lot = _lot(cost=500.0, value=1000.0)                 # 200 < 500
    assert not lot.uses_deemed and lot.taxable_gain == pytest.approx(500.0)
    lot = _lot(cost=500.0, value=1000.0, long_held=True)  # 40 % = 400 < 500
    assert lot.deemed_rate == 0.40 and not lot.uses_deemed
    lot = _lot(cost=300.0, value=1000.0, long_held=True)  # 400 > 300
    assert lot.uses_deemed and lot.taxable_gain == pytest.approx(600.0)
    # Tappiollisella erällä olettamaa ei käytetä (sillä ei voi tehdä tappiota).
    lot = _lot(cost=1000.0, value=100.0)
    assert not lot.uses_deemed and lot.taxable_gain == pytest.approx(-900.0)


# --- Osingot ------------------------------------------------------------------

def test_osingot_vuosittain():
    txs = [
        tx(10, Kind.DIVIDEND, 50.0, qty=100, isin="FI1", security="Oy"),
        tx(11, Kind.TAX, -12.5, isin="FI1", security="Oy"),
        tx(200, Kind.DIVIDEND, 60.0, qty=100, isin="FI1", security="Oy"),
        tx(400, Kind.DIVIDEND, 30.0, qty=50, isin="FI1", security="Oy"),
    ]
    years = dividend_years(txs)
    assert [y.year for y in years] == [2025, 2024]
    y2024 = years[1]
    assert y2024.gross == pytest.approx(110.0)
    assert y2024.tax == pytest.approx(12.5)
    assert y2024.net == pytest.approx(97.5)
    assert y2024.per_share == pytest.approx(0.5 + 0.6)
    assert years[0].per_share == pytest.approx(0.6)


def test_osinkotuotot_omistukselle(portfolio):
    _svc, r = portfolio
    for h in r.state.holdings:
        d = r.holding_detail(h.position.key)
        per12 = d.dividends_12m_per_share()
        if d.yield_now is not None:
            assert d.yield_now == pytest.approx(per12 / h.price)
        if d.yield_on_cost is not None:
            assert d.yield_on_cost == pytest.approx(per12 * h.position.qty / d.fifo_cost)


# --- Yhtiötiedot --------------------------------------------------------------

def _fund(**info):
    return Fundamentals(
        "TEST.HE", date(2026, 11, 14),
        info={"currency": "EUR", "currentPrice": 20.0, "dividendRate": 1.0,
              "dividendYield": 5.0, "marketCap": 2.5e9, "debtToEquity": 49.0,
              "payoutRatio": 0.6, **info},
        statements=[(2025, {"Liikevaihto": 1e9, "Liikevoitto": 1e8, "Nettotulos": 5e7})],
        earnings=[date(2026, 10, 29)])


def test_tunnusluvut_json_edestakaisin():
    f = _fund()
    g = Fundamentals.from_json("TEST.HE", f.to_json())
    assert g == f
    assert Fundamentals.from_json("TEST.HE", "{rikki") is None
    assert Fundamentals.from_json("TEST.HE", None) is None


def test_osinkotuotto_lasketaan_itse():
    """Yahoon ``dividendYield`` on prosentteina (5.0 = 5 %): ei käytetä."""
    assert _fund().dividend_yield == pytest.approx(0.05)
    assert _fund(dividendRate=None).dividend_yield is None


def test_raporttipaiva_vain_tulevana_seuraavaksi():
    f = _fund()
    assert f.next_report(date(2026, 11, 14)) is None
    assert f.last_report(date(2026, 11, 14)) == date(2026, 10, 29)
    assert f.next_report(date(2026, 10, 29)) == date(2026, 10, 29)
    groups = dict(company_rows(f, date(2026, 11, 14)))
    names = {name: value for name, value, _tip in groups["Arvostus"]}
    assert names["Viimeisin raportti"].startswith("29.10.2026")
    assert "seuraava ei vielä tiedossa" in names["Viimeisin raportti"]
    names = {n: v for n, v, _t in dict(company_rows(f, date(2026, 10, 1)))["Arvostus"]}
    assert names["Seuraava raportti"] == "29.10.2026"


def test_yhtiorivien_yksikot():
    f = _fund(exDividendDate=int(datetime(2026, 4, 2, tzinfo=UTC).timestamp()))
    groups = {t: {n: v for n, v, _ in rows} for t, rows in company_rows(f, date(2026, 11, 14))}
    assert groups["Arvostus"]["Markkina-arvo"] == "2,50 mrd €"
    assert groups["Tase"]["Velka / oma pääoma"] == "49 %"
    assert groups["Osinko"]["Osinkotuotto"] == "5,00 %"
    assert groups["Osinko"]["Osinkosuhde"] == "60,0 %"
    assert groups["Osinko"]["Irtoamispäivä"] == "02.04.2026"
    assert groups["Tilinpäätös 2025"]["Liikevoitto-%"] == "10,0 %"
    assert "P/E" not in groups["Arvostus"]                    # puuttuva pois


class _Store:
    def __init__(self):
        self.meta: dict[str, str] = {}

    def get_meta(self, key):
        return self.meta.get(key)

    def set_meta(self, key, value):
        self.meta[key] = value


def test_haku_kerran_paivassa():
    store = _Store()
    today = date(2026, 11, 14)
    assert fundamentals.due(store, ["A.HE", "B.HE"], today) == ["A.HE", "B.HE"]
    f = _fund()
    f.ticker, f.fetched = "A.HE", today
    store.set_meta("fundamentals:A.HE", f.to_json())
    assert fundamentals.due(store, ["A.HE", "B.HE"], today) == ["B.HE"]
    assert fundamentals.load(store, "A.HE").fetched == today


def test_epaonnistunutta_hakua_ei_toisteta_heti(monkeypatch):
    """Epäonnistunutta tunnusta ei haeta jokaisella latauksella, vaan
    aikaisintaan RETRY_AFTER-ajan päästä; onnistunut haetaan normaalisti."""
    import sys
    import types

    class Ticker:
        def __init__(self, symbol):
            if symbol == "B.HE":
                raise OSError("verkko poikki")
            self.info = {"quoteType": "EQUITY", "currency": "EUR"}
            self.income_stmt = self.calendar = self.recommendations = None

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=Ticker))
    store = _Store()
    today = date(2026, 11, 14)
    now = datetime(2026, 11, 14, 12, 0)
    assert fundamentals.save(store, fundamentals.download(["A.HE", "B.HE"], today),
                             now) == 1
    assert fundamentals.due(store, ["A.HE", "B.HE"], today, now=now + timedelta(minutes=59)) == []
    assert fundamentals.due(store, ["A.HE", "B.HE"], today, now=now + timedelta(hours=1)) == ["B.HE"]
    # Rikkinäinen merkintä ei estä hakua.
    store.set_meta("fundamentals-failed:B.HE", "rikki")
    assert fundamentals.due(store, ["B.HE"], today, now=now) == ["B.HE"]
    # Tulevaisuuden aikaleima (kello oli vuoden edellä) ei estä hakua.
    store.set_meta("fundamentals-failed:B.HE", "2027-11-14T11:30:00")
    assert fundamentals.due(store, ["B.HE"], today, now=now) == ["B.HE"]


# --- Näkymä --------------------------------------------------------------------

def test_valilehdet_tayttyvat(app, portfolio):
    _svc, r = portfolio
    d = r.holding_detail(r.state.holdings[0].position.key)
    d.company = _fund()
    dlg = HoldingDialog(d)
    try:
        titles = [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())]
        assert any(t.startswith("Tuotto jaksoittain") for t in titles)
        assert any(t.startswith("Osingot") for t in titles)
        assert "Yhtiö" in titles
        assert dlg.periods_table.rowCount() == len(d.periods)
        assert dlg.div_table.rowCount() == len(d.dividend_years)
        assert dlg.lots_table.columnCount() == 11
        d.company = None
        dlg.set_detail(d)                               # ei yhtiötietoja: ohje
    finally:
        dlg.close()
