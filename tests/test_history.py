"""Aikasarja: jatkaminen, nykyhetken historia, instrumenttikohtainen
tila ja vaihtopäivän arvostus."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from fakes import DAY0, tx

from salkku import ledger, series
from salkku.engine import build_history, build_state, ensure_instruments
from salkku.instruments import Instrument, Registry, Source
from salkku.live import LiveQuote
from salkku.models import DaySnapshot, Kind
from salkku.prices import NowPrices, PriceLookup
from salkku.pricestore import PriceStore


def _d(n: int) -> date:
    return DAY0 + timedelta(days=n)


def _registry():
    return Registry(items={
        "FI1": Instrument("FI1", "Hel Oyj", "HEL.HE", "EUR", Source.YAHOO),
        "US1": Instrument("US1", "Test Inc", "TEST", "USD", Source.YAHOO),
        "FUND": Instrument("FUND", "Rahasto", None, "EUR", Source.TRANSACTIONS),
    })


def _buy(day, key, qty, price):
    return tx(day, Kind.BUY, -qty * price, qty=qty, price=price, isin=key,
              security=key, row_id=f"{day:03d}B{key}")


def _sell(day, key, qty, price):
    return tx(day, Kind.SELL, qty * price, qty=qty, price=price, isin=key,
              security=key, row_id=f"{day:03d}S{key}")


def _quote(ticker, price, day, currency="EUR", kind="EQUITY"):
    t = datetime(day.year, day.month, day.day, 14, 0, tzinfo=UTC)
    return LiveQuote(ticker, price, t, day, currency, "REGULAR", kind)


def _scenario(store):
    store.upsert("HEL.HE", [(_d(i), 10.0 + i) for i in range(8)])
    store.upsert("TEST", [(_d(i), 100.0 + 2 * i) for i in range(8)])
    store.upsert("EURUSD=X", [(_d(i), 1.0 + 0.01 * i) for i in range(8)])
    return [
        tx(0, Kind.DEPOSIT, 5000.0),
        _buy(0, "FI1", 100, 10),
        _buy(1, "US1", 10, 101),
        _buy(2, "FUND", 5, 50),
        tx(3, Kind.WITHDRAWAL, -200.0, row_id="003W"),
        _sell(5, "FI1", 40, 15),
        _buy(6, "FUND", 2, 55),
        tx(7, Kind.DEPOSIT, 300.0, row_id="007D"),
    ]


def _registry_fi():
    return Registry(items={
        "FI1": Instrument("FI1", "Hel Oyj", "HEL.HE", "EUR", Source.YAHOO),
        "FI2": Instrument("FI2", "Uusi Oyj", "UUSI.HE", "EUR", Source.YAHOO),
    })


def _swap(day, kind, key, qty):
    return replace(tx(day, kind, 0.0, qty=qty, isin=key, security=key,
                      row_id=f"{day:03d}{kind.name}{key}"), exchange=True, text="VAIHTO")


def _swap_case(store):
    """FI1 nousee vaihtopäivänä 10 → 12 €, ja 100 × FI1 vaihdetaan 50 ×
    FI2:ksi (24 €)."""
    store.upsert("HEL.HE", [(_d(0), 10.0), (_d(1), 10.0), (_d(2), 12.0)])
    store.upsert("UUSI.HE", [(_d(0), 20.0), (_d(1), 20.0), (_d(2), 24.0)])
    return [tx(0, Kind.DEPOSIT, 1000.0), _buy(0, "FI1", 100, 10),
            _swap(2, Kind.SEC_OUT, "FI1", 100), _swap(2, Kind.SEC_IN, "FI2", 50)]


@pytest.mark.parametrize("split", [1, 3, 6])
def test_historia_jatkuu_prefixista_kuin_alusta(store, split):
    txs = _scenario(store)
    prices = PriceLookup(_registry(), store, txs)
    full = build_history(txs, prices, DAY0, _d(7))
    tail = build_history(txs, prices, _d(split), _d(7), prefix=full[:split])
    assert full[split:] == tail                    # täsmälleen, ei likiarvona


def test_historia_nyt_vain_hanta_lasketaan_uudelleen(store):
    """history_now = sama kuin koko historia päivänsisäisin kurssein."""
    txs = _scenario(store)
    quotes = {"HEL.HE": _quote("HEL.HE", 19.0, _d(7) + timedelta(days=1)),
              "TEST": _quote("TEST", 120.0, _d(8), "USD"),
              "EURUSD=X": _quote("EURUSD=X", 1.2, _d(8), "USD", "CURRENCY")}
    as_of = _d(8)
    st = build_state(txs, _registry(), store, DAY0, as_of, quotes=quotes)
    assert st.day.live_count == 2

    prices = PriceLookup(_registry(), store, txs)
    now = {h.position.key: h.price for h in st.holdings if h.price is not None}
    full = build_history(txs, NowPrices(prices, now,
                                         {"FI1": _d(8), "US1": _d(8)}, as_of),
                         DAY0, as_of)
    assert st.history_now == full
    assert st.history_now[:8] == st.history[:8]


def test_pelkalla_siirrolla_tullut_saa_rekisteririvin():
    reg = Registry(items={})
    siirto = tx(0, Kind.SEC_IN, 0.0, qty=10, isin="SE0000000001",
                security="Siirretty rahasto")
    ensure_instruments([siirto], reg)
    assert reg.get("SE0000000001") is not None


def test_vaihtopaivan_nousu_kuuluu_lahtevalle_paperille(store):
    """FI1:n nousu 10 → 12 € vaihtopäivänä on FI1:n muutosta: +200 €, ja FI2
    saa vaihdossa 1 200 € (sama arvo kuin kirjanpidossa ja omistusnäkymän
    jaksotuotossa), joten sen muutos on 0 €. Ennen: FI1 0 € ja FI2 +200 €,
    koska vaihto arvostettiin vertailupäivän kurssilla."""
    st = build_state(_swap_case(store), _registry_fi(), store, DAY0, _d(2))
    assert st.day.by_key["FI1"] == pytest.approx(200.0)
    assert st.day.by_key["FI2"] == pytest.approx(0.0)
    assert st.day.closed_today == pytest.approx(200.0)
    assert st.day.total == pytest.approx(200.0)
    flows = [(k, v) for k, dd, v in st.transfer_flows if dd == _d(2)]
    assert flows == [("FI1", pytest.approx(-1200.0)), ("FI2", pytest.approx(1200.0))]


def test_historia_tallettaa_instrumenttikohtaisen_tilan(store):
    st = build_state(_swap_case(store), _registry_fi(), store, DAY0, _d(2))
    for snap in st.history:
        assert sum(pd.value for pd in snap.positions.values()) == \
            pytest.approx(snap.market_value)
    by_day = {s.day: s for s in st.history}
    assert by_day[_d(1)].positions["FI1"].qty == pytest.approx(100.0)
    assert by_day[_d(1)].positions["FI1"].price == pytest.approx(10.0)
    assert set(by_day[_d(2)].positions) == {"FI2"}
    # Vaihto: vanha "myydään" ja uusi "ostetaan" vaihtopäivän arvolla.
    assert by_day[_d(2)].trades["FI1"].net_buys == pytest.approx(-1200.0)
    assert by_day[_d(2)].trades["FI2"].net_buys == pytest.approx(1200.0)
    assert by_day[_d(0)].trades["FI1"] == (pytest.approx(1000.0), 0.0, 0.0, 0.0)


def test_kirjanpito_kaydaan_lapi_kerran(store, monkeypatch):
    """Ilman päivänsisäisiä kursseja jokainen tapahtuma kirjataan kerran:
    historia ja nykytila samasta läpikäynnistä, päivän muutos historiasta."""
    calls = []
    real = ledger.Ledger.apply
    monkeypatch.setattr(ledger.Ledger, "apply",
                        lambda self, t: (calls.append(t), real(self, t))[1])
    txs = _swap_case(store)
    st = build_state(txs, _registry_fi(), store, DAY0, _d(2))
    assert len(calls) == len(txs)
    assert {h.position.key: h.position.qty for h in st.holdings} == \
        {k: pd.qty for k, pd in st.history[-1].positions.items()}


def test_tila_ilman_historiaa(store):
    """Aloitus as_of-päivän jälkeen: ei historiaa, mutta nykytila lasketaan."""
    txs = _swap_case(store)
    st = build_state(txs, _registry_fi(), store, _d(5), _d(0))
    assert st.history == [] and st.day is None
    assert [h.position.key for h in st.holdings] == ["FI1"]


def test_vaihdon_lahtoarvo_samalla_kurssilla_kuin_vertailuarvo(tmp_path):
    """FI1 tuli tilille päivänä 1 ilman kurssia (merkintä), listautui
    päivänä 2 ja vaihdettiin samana päivänä FI2:ksi. Vertailuarvo käyttää
    ensimmäistä tulevaa kurssia (price_or_next, 100 × 10 €); aiemmin lähtevän
    rivin arvo oli erän nollahankintameno, jolloin FI1 näytti −1 000 € ja FI2
    +1 000 €, vaikka mitään ei muuttunut."""
    store = PriceStore(tmp_path / "p.db")
    registry = Registry(items={
        "FI1": Instrument("FI1", "Vanha Oyj", "VANHA.HE", "EUR", Source.YAHOO),
        "FI2": Instrument("FI2", "Uusi Oyj", "UUSI.HE", "EUR", Source.YAHOO),
    })
    store.upsert("VANHA.HE", [(_d(2), 10.0)])
    store.upsert("UUSI.HE", [(_d(1), 20.0), (_d(2), 20.0)])

    def swap(kind, key, qty, rid):
        return replace(tx(2, kind, 0.0, qty=qty, isin=key, security=key, row_id=rid),
                       exchange=True, text="VAIHTO")

    txs = [tx(0, Kind.DEPOSIT, 100.0),
           tx(1, Kind.SEC_IN, 0.0, qty=100, isin="FI1", security="FI1", row_id="001IN"),
           swap(Kind.SEC_OUT, "FI1", 100, "002OUT"), swap(Kind.SEC_IN, "FI2", 50, "002IN")]
    try:
        st = build_state(txs, registry, store, DAY0, _d(2))
    finally:
        store.close()

    assert st.day.ref_day == _d(1)
    assert st.day.by_key == pytest.approx({"FI1": 0.0, "FI2": 0.0})
    assert st.day.total == pytest.approx(0.0)
    assert sum(st.day.by_key.values()) == pytest.approx(st.day.holdings)


def test_historian_hankinta_arvo_on_sama_kuin_tilannekuvan(portfolio):
    _service_, r = portfolio
    st = r.state
    assert st.history_now[-1].cost_basis == pytest.approx(st.cost_basis)
    assert st.history_now[-1].unrealized == pytest.approx(st.unrealized)


def test_valmis_indeksikayra_antaa_samat_luvut():
    hist = [DaySnapshot(day=DAY0 + timedelta(days=i), market_value=0.0,
                        cash=1000.0 + 10 * i, external_flow=1000.0 if i == 0 else 0.0,
                        cum_external=1000.0) for i in range(6)]
    data = [(DAY0 + timedelta(days=i), 100.0 + i) for i in range(6)]
    rows = hist[2:]
    for metric in ("EQUITY", "PROFIT"):
        curve = series.benchmark_curve(hist, data, metric)
        assert (series.benchmark_window(hist, data, rows, metric, curve)
                == series.benchmark_window(hist, data, rows, metric))
        assert (series.benchmark_window_change(hist, data, rows, metric, curve)
                == series.benchmark_window_change(hist, data, rows, metric))
