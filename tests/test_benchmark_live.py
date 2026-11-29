"""Vertailuindeksin päivänsisäinen arvo (:func:`salkku.benchmarks.attach`).

Live-kurssi euroistetaan ja tallennetaan ``state.benchmark_now``iin vain,
kun se on päätöskurssia uudempi, ei tulevaisuudesta ja oikeassa
valuutassa. Luvut on valittu niin, että oikean arvon voi laskea päässä:
S&P 500 = 5 200 USD, EURUSD = 1,25 → 4 160 €.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fakes import DAY0

from salkku import benchmarks
from salkku.instruments import Registry
from salkku.live import LiveQuote, LiveQuotes
from salkku.models import PortfolioState
from salkku.prices import PriceLookup

D1, D2, D3 = DAY0, DAY0 + timedelta(days=1), DAY0 + timedelta(days=2)
SPX, OMXH = "^GSPC", "^OMXH25"


def _quote(ticker, price, day, currency):
    return LiveQuote(ticker, price, datetime(day.year, day.month, day.day, 15, tzinfo=UTC),
                     day, currency)


def _attach(store, quotes, as_of=D3, fx_rows=True):
    """Päätöskurssit D1–D2 (USD-indeksi ja EUR-indeksi, EURUSD 1,10, jos
    ``fx_rows``) ja annetut live-kurssit; palauttaa tilan."""
    store.upsert(SPX, [(D1, 5000.0), (D2, 5100.0)])
    store.upsert(OMXH, [(D1, 4000.0), (D2, 4040.0)])
    if fx_rows:
        store.upsert("EURUSD=X", [(D1, 1.10), (D2, 1.10)])
    registry = Registry()
    prices = PriceLookup(registry, store, [], extra={SPX: "USD", OMXH: "EUR"})
    live = LiveQuotes()
    live.quotes = {q.ticker: q for q in quotes}
    state = PortfolioState(as_of=as_of)
    benchmarks.attach(state, [SPX, OMXH], store, registry, live, D1, prices)
    return state


def test_live_arvo_euroistetaan_paivansisaisella_valuuttakurssilla(store):
    st = _attach(store, [_quote(SPX, 5200.0, D3, "USD"),
                         _quote("EURUSD=X", 1.25, D3, "USD")])
    assert st.benchmark_now[SPX] == (D3, pytest.approx(5200.0 / 1.25))   # 4160 €
    # Päätöskurssisarjaan (Kehitys-kaavio) live-arvo ei päädy.
    assert [d for d, _ in st.benchmarks[SPX]] == [D1, D2]


def test_ilman_live_valuuttakurssia_kaytetaan_talletettua(store):
    st = _attach(store, [_quote(SPX, 5200.0, D3, "USD")])
    assert st.benchmark_now[SPX] == (D3, pytest.approx(5200.0 / 1.10))


def test_ilman_mitaan_valuuttakurssia_live_arvoa_ei_tallenneta(store):
    """Dollareita ei saa tallentaa euroina 1:1 (aiempi virhe vertailussa)."""
    st = _attach(store, [_quote(SPX, 5200.0, D3, "USD")], fx_rows=False)
    assert SPX not in st.benchmark_now


def test_euroindeksi_ilman_muunnosta(store):
    st = _attach(store, [_quote(OMXH, 4100.0, D3, "EUR")])
    assert st.benchmark_now[OMXH] == (D3, pytest.approx(4100.0))


def test_vaaran_valuutan_kurssia_ei_kayteta(store):
    """Euroina tullut kurssi dollari-indeksille kertautuisi väärällä
    kurssilla: se ohitetaan, ja vertailu jää päätöskurssiin."""
    st = _attach(store, [_quote(SPX, 5200.0, D3, "EUR")])
    assert SPX not in st.benchmark_now


def test_paatoskurssin_paivan_live_arvo_ohitetaan(store):
    """Sama päivä on jo päätöskurssina kannassa: päätös on parempi tieto."""
    st = _attach(store, [_quote(SPX, 5150.0, D2, "USD")])
    assert SPX not in st.benchmark_now


def test_tulevan_paivan_kurssia_ei_kayteta(store):
    st = _attach(store, [_quote(SPX, 5200.0, D3, "USD")], as_of=D2)
    assert SPX not in st.benchmark_now


def test_paivan_muutos_lasketaan_live_arvosta(store):
    """KPI-kortin vertailurivi: (5200/1,25) / (5100/1,10) − 1."""
    st = _attach(store, [_quote(SPX, 5200.0, D3, "USD"),
                         _quote("EURUSD=X", 1.25, D3, "USD")])
    change, day = benchmarks.day_change(st, SPX)
    assert day == D3
    assert change == pytest.approx((5200.0 / 1.25) / (5100.0 / 1.10) - 1.0)
