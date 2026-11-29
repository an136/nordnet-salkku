"""Päivän muutos ja salkun nykytila: viimeisen kaupankäyntipäivän
muutos, päivänsisäiset kurssit vain nykyhetkeen, rivit summautuvat korttiin."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fakes import (
    DAY0,
    basic_registry,
    buy_tx,
    check_day_invariants,
    crypto_close_state,
    crypto_registry,
    day_at,
    sell_tx,
    tx,
)

from salkku.engine import build_state
from salkku.instruments import Instrument, Source
from salkku.live import LiveQuote
from salkku.models import Kind
from salkku.performance import Performance
from salkku.service import performance_for

# DAY0 = ma 1.1.2024: päivä 4 = pe, 5 = la, 7 = ma.


def _quote(ticker, price, day, currency="EUR", kind="EQUITY"):
    t = datetime(day.year, day.month, day.day, 14, 0, tzinfo=UTC)
    return LiveQuote(ticker, price, t, day, currency, "REGULAR", kind)


def _crypto_quote(price, day, prev_24h):
    """BTC-EUR:n live-kurssi ``day`` klo 14 UTC, 24 h sitten ``prev_24h``."""
    return replace(_quote("BTC-EUR", price, day, "EUR", "CRYPTOCURRENCY"), prev_24h=prev_24h)


def _state(store, txs, as_of, quotes=None):
    return build_state(txs, basic_registry(), store, DAY0, as_of, quotes=quotes)


# ------------------------------------------------------------ päätöskurssein


def test_valuuttakurssin_muutos_on_paivan_muutosta(store):
    """Dollarikurssi pysyy 100 $:ssa, dollari heikkenee 1,00 → 1,25 USD/EUR:
    euroarvo 1000 € → 800 €."""
    store.upsert("TEST", [(day_at(0), 100.0), (day_at(1), 100.0)])
    store.upsert("EURUSD=X", [(day_at(0), 1.00), (day_at(1), 1.25)])
    st = _state(store, [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "US1", 10, 100)], day_at(1))
    h = st.holdings[0]
    assert h.day_change == pytest.approx(-200.0)
    assert h.day_change_pct == pytest.approx(-0.20)
    assert st.day.total == pytest.approx(-200.0)
    assert (st.day.day, st.day.ref_day) == (day_at(1), day_at(0))
    check_day_invariants(st)


def test_viikonloppuna_perjantain_muutos(store):
    store.upsert("HEL.HE", [(day_at(3), 10.0), (day_at(4), 11.0)])
    txs = [tx(3, Kind.DEPOSIT, 100.0), buy_tx(3, "FI1", 10, 10)]
    for as_of in (day_at(5), day_at(6), day_at(7)):  # la, su, ma ennen avausta
        st = _state(store, txs, as_of)
        assert st.day.day == day_at(4)
        assert st.day.total == pytest.approx(10.0)
        assert st.holdings[0].day_change == pytest.approx(10.0)
        check_day_invariants(st)


def test_tanaan_ostettu_mitataan_ostohinnasta(store):
    store.upsert("HEL.HE", [(day_at(0), 100.0), (day_at(1), 105.0)])
    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(1, "FI1", 2, 102)]
    st = _state(store, txs, day_at(1))
    assert st.holdings[0].day_change == pytest.approx(6.0)
    assert st.holdings[0].day_change_pct == pytest.approx(6.0 / 204)
    check_day_invariants(st)


def test_tanaan_myyty_on_suljettu_rivi(store):
    store.upsert("HEL.HE", [(day_at(0), 100.0), (day_at(1), 105.0)])
    store.upsert("TEST", [(day_at(0), 50.0), (day_at(1), 50.0)])
    store.upsert("EURUSD=X", [(day_at(0), 1.0), (day_at(1), 1.0)])
    txs = [tx(0, Kind.DEPOSIT, 2000.0), buy_tx(0, "FI1", 10, 100), buy_tx(0, "US1", 10, 50),
           sell_tx(1, "FI1", 10, 104)]
    st = _state(store, txs, day_at(1))
    assert [h.position.key for h in st.holdings] == ["US1"]
    assert st.day.closed_today == pytest.approx(40.0)
    assert st.day.total == pytest.approx(40.0)
    check_day_invariants(st)


def test_osinko_kuuluu_riville(store):
    store.upsert("HEL.HE", [(day_at(0), 100.0), (day_at(1), 100.0)])
    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "FI1", 10, 100),
           tx(1, Kind.DIVIDEND, 20.0, isin="FI1", security="FI1"),
           tx(1, Kind.TAX, -5.0, isin="FI1", security="FI1"),
           tx(1, Kind.INTEREST, -3.0)]
    st = _state(store, txs, day_at(1))
    assert st.holdings[0].day_change == pytest.approx(15.0)
    assert st.day.other == pytest.approx(-3.0)
    assert st.day.total == pytest.approx(12.0)
    check_day_invariants(st)


def test_talletus_ei_ole_muutosta(store):
    store.upsert("HEL.HE", [(day_at(0), 100.0), (day_at(1), 100.0)])
    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "FI1", 10, 100), tx(1, Kind.DEPOSIT, 500.0)]
    st = _state(store, txs, day_at(1))
    assert st.day.total == pytest.approx(0.0) and st.day.flows == pytest.approx(500.0)
    check_day_invariants(st)


# ------------------------------------------------- kauppahinnoista johdettu


def test_johdetun_hinnan_kauppa_nakyy_kauppapaivana(store):
    """Kauppa päivittää rahaston arvon: se on muutosta sinä päivänä (sama kuin
    Tuottojaksot-taulukon "1 pv"), ei enää myöhempinä päivinä."""
    txs = [buy_tx(3, "FUND", 1, 10), buy_tx(4, "FUND", 1, 11)]
    st = _state(store, txs, day_at(4))
    assert st.day.total == pytest.approx(1.0)
    check_day_invariants(st)
    st = _state(store, txs, day_at(6))              # sunnuntai: perjantain muutos
    assert st.day.total == pytest.approx(1.0)
    st = _state(store, txs, day_at(30))
    assert st.day.total == 0.0 and st.holdings[0].day_change == 0.0
    check_day_invariants(st)


# ------------------------------------------------------------ päivänsisäiset


def test_paivansisainen_kurssi_ja_valuutta(store):
    store.upsert("TEST", [(day_at(0), 100.0), (day_at(1), 100.0)])
    store.upsert("EURUSD=X", [(day_at(0), 1.00), (day_at(1), 1.25)])
    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "US1", 10, 100)]
    closed = _state(store, txs, day_at(2))
    quotes = {"TEST": _quote("TEST", 110.0, day_at(2), "USD"),
              "EURUSD=X": _quote("EURUSD=X", 1.10, day_at(2), "USD", "CURRENCY")}
    st = _state(store, txs, day_at(2), quotes)
    h = st.holdings[0]
    assert h.live and h.price == pytest.approx(100.0)
    assert st.day.day == day_at(2) and st.day.live_count == 1
    assert st.day.total == pytest.approx(1000.0 - 800.0)
    assert st.now.market_value == pytest.approx(1000.0)
    # Historia ja price_asof eivät muutu.
    assert [s.equity for s in st.history] == [s.equity for s in closed.history]
    assert st.price_asof == closed.price_asof
    check_day_invariants(st)


def test_usa_illalla_rivit_ja_kortti_samalta_paivalta(store):
    """Muistissa ollut vika: klo 19–23.30 USA-osakkeen rivi näytti eilisen
    muutoksen, kortti tämän päivän. Nyt kaupankäyntipäivä on yhteinen."""
    store.upsert("HEL.HE", [(day_at(0), 100.0), (day_at(1), 102.0)])
    store.upsert("TEST", [(day_at(0), 50.0)])       # USA:n päätös puuttuu vielä
    store.upsert("EURUSD=X", [(day_at(0), 1.0), (day_at(1), 1.0)])
    txs = [tx(0, Kind.DEPOSIT, 2000.0), buy_tx(0, "FI1", 10, 100), buy_tx(0, "US1", 10, 50)]
    st = _state(store, txs, day_at(1), {"TEST": _quote("TEST", 55.0, day_at(1), "USD")})
    rows = {h.position.key: h.day_change for h in st.holdings}
    assert rows == pytest.approx({"FI1": 20.0, "US1": 50.0})
    assert st.day.total == pytest.approx(70.0)
    check_day_invariants(st)
    # Ilman päivänsisäistä kurssia USA:n rivi on 0 (ei eilistä muutosta).
    st = _state(store, txs, day_at(1))
    rows = {h.position.key: h.day_change for h in st.holdings}
    assert rows == pytest.approx({"FI1": 20.0, "US1": 0.0})
    check_day_invariants(st)


def test_vanhempi_paivansisainen_kurssi_ohitetaan(store):
    store.upsert("HEL.HE", [(day_at(0), 100.0), (day_at(1), 104.0)])
    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "FI1", 10, 100)]
    st = _state(store, txs, day_at(1), {"HEL.HE": _quote("HEL.HE", 101.0, day_at(0))})
    assert st.holdings[0].price == pytest.approx(104.0) and not st.holdings[0].live


def test_vaaran_valuutan_kurssi_hylataan(store):
    store.upsert("HEL.HE", [(day_at(0), 100.0), (day_at(1), 104.0)])
    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "FI1", 10, 100)]
    st = _state(store, txs, day_at(2), {"HEL.HE": _quote("HEL.HE", 99.0, day_at(2), "SEK")})
    assert st.holdings[0].price == pytest.approx(104.0)
    assert any("SEK" in w for w in st.warnings)


def test_valuuttakurssi_ei_siirra_kaupankayntipaivaa(store):
    """Valuuttoja noteerataan sunnuntainakin; salkun päivä on silti perjantai."""
    store.upsert("TEST", [(day_at(3), 100.0), (day_at(4), 100.0)])
    store.upsert("EURUSD=X", [(day_at(3), 1.0), (day_at(4), 1.0)])
    txs = [tx(3, Kind.DEPOSIT, 1000.0), buy_tx(3, "US1", 10, 100)]
    st = _state(store, txs, day_at(6),
                {"EURUSD=X": _quote("EURUSD=X", 1.25, day_at(6), "USD", "CURRENCY")})
    assert st.day.day == day_at(4)
    assert st.holdings[0].price == pytest.approx(80.0)   # euroarvo elää valuutan mukana
    check_day_invariants(st)


def test_ilman_kursseja_nykytila_on_historian_viimeinen(store):
    store.upsert("HEL.HE", [(day_at(0), 100.0), (day_at(1), 104.0)])
    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "FI1", 10, 100)]
    st = _state(store, txs, day_at(1))
    assert st.now == st.history[-1]


def test_suorituskyky_ilman_ankkuria_ennallaan(store):
    store.upsert("HEL.HE", [(day_at(0), 100.0), (day_at(1), 104.0)])
    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "FI1", 10, 100)]
    st = _state(store, txs, day_at(1))
    a = Performance(st.history, as_of=st.price_asof).period("1PV", "1 pv")
    b = performance_for(st).period("1PV", "1 pv")
    assert (a.start, a.end, a.profit_eur) == (b.start, b.end, b.profit_eur)


# ------------------------------------------- vaiheen 3 katselmoinnin löydökset


def test_twr_oikein_kun_tanaan_ostetaan(store):
    """Ennen: nykytilan indeksi skaalattiin päätöspäivästä, ja saman päivän
    osto kääntyi salkku-%:ssa miinukselle (−1 % oikean +10 %:n sijaan)."""
    store.upsert("HEL.HE", [(day_at(0), 10.0)])
    txs = [tx(0, Kind.DEPOSIT, 3000.0), buy_tx(0, "FI1", 100, 10), buy_tx(1, "FI1", 100, 11)]
    st = _state(store, txs, day_at(1), {"HEL.HE": _quote("HEL.HE", 11.0, day_at(1))})
    p = performance_for(st).period("1PV", "1 pv")
    assert st.day.total == pytest.approx(100.0)
    assert p.holdings_twr == pytest.approx(0.10)
    check_day_invariants(st)


def test_twr_oikein_kun_tanaan_talletetaan(store):
    store.upsert("HEL.HE", [(day_at(0), 10.0)])
    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "FI1", 100, 10), tx(1, Kind.DEPOSIT, 1000.0)]
    st = _state(store, txs, day_at(1), {"HEL.HE": _quote("HEL.HE", 11.0, day_at(1))})
    p = performance_for(st).period("1PV", "1 pv")
    assert p.twr == pytest.approx(0.10)
    assert p.holdings_twr == pytest.approx(0.10)
    check_day_invariants(st)


def test_twr_oikein_kun_tanaan_myydaan(store):
    store.upsert("HEL.HE", [(day_at(0), 10.0)])
    store.upsert("TEST", [(day_at(0), 10.0)])
    store.upsert("EURUSD=X", [(day_at(0), 1.0)])
    txs = [tx(0, Kind.DEPOSIT, 2000.0), buy_tx(0, "FI1", 100, 10), buy_tx(0, "US1", 100, 10),
           sell_tx(1, "FI1", 100, 10.5)]
    quotes = {"TEST": _quote("TEST", 12.0, day_at(1), "USD"),
              "EURUSD=X": _quote("EURUSD=X", 1.0, day_at(1), "USD", "CURRENCY")}
    st = _state(store, txs, day_at(1), quotes)
    p = performance_for(st).period("1PV", "1 pv")
    assert p.holdings_twr == pytest.approx((1200 + 1050 - 2000) / 2000)
    check_day_invariants(st)


def test_puuttuva_vertailupaivan_paatos_ei_tule_paivan_muutokseksi(store):
    """USA:n tiistain päätös puuttuu; tiistain päivänsisäinen kurssi on
    keskiviikkona vertailukohta, ei keskiviikon muutosta."""
    store.upsert("HEL.HE", [(day_at(0), 100.0), (day_at(1), 100.0)])
    store.upsert("TEST", [(day_at(0), 100.0)])
    store.upsert("EURUSD=X", [(day_at(0), 1.0), (day_at(1), 1.0)])
    txs = [tx(0, Kind.DEPOSIT, 2000.0), buy_tx(0, "FI1", 10, 100), buy_tx(0, "US1", 10, 100)]
    quotes = {"HEL.HE": _quote("HEL.HE", 101.0, day_at(2)),
              "TEST": _quote("TEST", 120.0, day_at(1), "USD")}
    st = _state(store, txs, day_at(2), quotes)
    rows = {h.position.key: h.day_change for h in st.holdings}
    assert st.day.day == day_at(2)
    assert rows == pytest.approx({"FI1": 10.0, "US1": 0.0})
    check_day_invariants(st)


def test_vaihto_ei_nay_koko_arvona(store):

    registry = basic_registry()
    registry.items["FI2"] = Instrument("FI2", "Uusi Oyj", "UUSI.HE", "EUR", Source.YAHOO)
    store.upsert("HEL.HE", [(day_at(0), 10.0), (day_at(1), 10.0)])
    store.upsert("UUSI.HE", [(day_at(0), 20.0), (day_at(1), 20.0)])
    out = replace(tx(1, Kind.SEC_OUT, 0.0, qty=100, isin="FI1", security="FI1",
                      row_id="001OUT"), exchange=True, text="VAIHTO 1")
    inn = replace(tx(1, Kind.SEC_IN, 0.0, qty=50, isin="FI2", security="FI2",
                      row_id="001IN"), exchange=True, text="VAIHTO 1")
    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "FI1", 100, 10), out, inn]
    st = build_state(txs, registry, store, DAY0, day_at(1))
    rows = {h.position.key: h.day_change for h in st.holdings}
    assert rows == pytest.approx({"FI2": 0.0})
    assert st.day.closed_today == pytest.approx(0.0) and st.day.total == pytest.approx(0.0)
    check_day_invariants(st)


def test_kahden_paperin_vaihto_yhdeksi(store):
    """Kaksi yhtiötä yhdistyy: molempien lähtevä arvo siirtyy uudelle
    riville, eikä kumpikaan näy suljettuna tappiona. FI1 100 × 10 € ja
    FI3 50 × 20 € = 2 000 € -> FI2 100 × 20 € = 2 000 €: muutos 0 €."""

    registry = basic_registry()
    registry.items["FI2"] = Instrument("FI2", "Uusi Oyj", "UUSI.HE", "EUR", Source.YAHOO)
    registry.items["FI3"] = Instrument("FI3", "Toinen Oyj", "TOINEN.HE", "EUR", Source.YAHOO)
    store.upsert("HEL.HE", [(day_at(0), 10.0), (day_at(1), 10.0)])
    store.upsert("TOINEN.HE", [(day_at(0), 20.0), (day_at(1), 20.0)])
    store.upsert("UUSI.HE", [(day_at(0), 20.0), (day_at(1), 20.0)])

    def swap(kind, key, qty, rid):
        return replace(tx(1, kind, 0.0, qty=qty, isin=key, security=key, row_id=rid),
                        exchange=True, text="FUUSIO")

    txs = [tx(0, Kind.DEPOSIT, 2000.0), buy_tx(0, "FI1", 100, 10), buy_tx(0, "FI3", 50, 20),
           swap(Kind.SEC_OUT, "FI1", 100, "001OUT1"), swap(Kind.SEC_OUT, "FI3", 50, "001OUT3"),
           swap(Kind.SEC_IN, "FI2", 100, "001IN")]
    st = build_state(txs, registry, store, DAY0, day_at(1))
    rows = {h.position.key: h.day_change for h in st.holdings}
    assert rows == pytest.approx({"FI2": 0.0})
    assert st.day.closed_today == pytest.approx(0.0) and st.day.total == pytest.approx(0.0)
    # Kirjanpito samoin: molempien hankintameno siirtyy, ei varoitusta.
    fi2 = next(h for h in st.holdings if h.position.key == "FI2")
    assert fi2.position.fifo_cost == pytest.approx(2000.0)
    assert fi2.gain == pytest.approx(0.0)
    assert not [w for w in st.warnings if "vaihto" in w.lower()]
    check_day_invariants(st)


def test_yhden_paperin_jakautuminen_kahdeksi(store):
    """FI1 100 × 10 € = 1 000 € -> FI2 50 × 12 € (600 €) + FI3 20 × 20 €
    (400 €): hankintameno ja vertailuarvo jakautuvat 60/40 vaihtopäivän
    arvon mukaan, joten tuotto ja päivän muutos ovat 0 €."""

    registry = basic_registry()
    registry.items["FI2"] = Instrument("FI2", "Uusi Oyj", "UUSI.HE", "EUR", Source.YAHOO)
    registry.items["FI3"] = Instrument("FI3", "Toinen Oyj", "TOINEN.HE", "EUR", Source.YAHOO)
    store.upsert("HEL.HE", [(day_at(0), 10.0), (day_at(1), 10.0)])
    store.upsert("UUSI.HE", [(day_at(0), 12.0), (day_at(1), 12.0)])
    store.upsert("TOINEN.HE", [(day_at(0), 20.0), (day_at(1), 20.0)])

    def swap(kind, key, qty, rid):
        return replace(tx(1, kind, 0.0, qty=qty, isin=key, security=key, row_id=rid),
                        exchange=True, text="JAKAUTUMINEN")

    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "FI1", 100, 10),
           swap(Kind.SEC_OUT, "FI1", 100, "001OUT"), swap(Kind.SEC_IN, "FI2", 50, "001IN2"),
           swap(Kind.SEC_IN, "FI3", 20, "001IN3")]
    st = build_state(txs, registry, store, DAY0, day_at(1))
    by = {h.position.key: h for h in st.holdings}
    assert by["FI2"].position.fifo_cost == pytest.approx(600.0)
    assert by["FI3"].position.fifo_cost == pytest.approx(400.0)
    assert by["FI2"].gain == pytest.approx(0.0) and by["FI3"].gain == pytest.approx(0.0)
    assert {k: h.day_change for k, h in by.items()} == pytest.approx({"FI2": 0.0, "FI3": 0.0})
    assert st.day.total == pytest.approx(0.0)
    assert not [w for w in st.warnings if "vaihto" in w.lower()]
    # Siirtoarvot (omistusnäkymän jaksotuotto): FI1 lähtee 1 000 €:lla,
    # FI2 saa 600 € ja FI3 400 €; yhteensä 0.
    flows = {}
    for key, _day, value in st.transfer_flows:
        flows[key] = flows.get(key, 0.0) + value
    assert flows == pytest.approx({"FI1": -1000.0, "FI2": 600.0, "FI3": 400.0})
    check_day_invariants(st)


def test_jakautuminen_uudet_paperit_listautuvat_seuraavana_paivana(store):
    """Uusilla papereilla on kurssi vasta vaihtoa seuraavana päivänä: jako
    tehdään niiden ensimmäisillä kursseilla (12 € ja 20 €). FI1 1 000 € ->
    FI2 50 × 12 € = 600 € ja FI3 20 × 20 € = 400 €. Ennen: ei jakoa, FI2
    1 000 € ja FI3 0 € sekä varoitus."""

    registry = basic_registry()
    registry.items["FI2"] = Instrument("FI2", "Uusi Oyj", "UUSI.HE", "EUR", Source.YAHOO)
    registry.items["FI3"] = Instrument("FI3", "Toinen Oyj", "TOINEN.HE", "EUR", Source.YAHOO)
    store.upsert("HEL.HE", [(day_at(0), 10.0), (day_at(1), 10.0)])
    store.upsert("UUSI.HE", [(day_at(2), 12.0)])
    store.upsert("TOINEN.HE", [(day_at(2), 20.0)])

    def swap(kind, key, qty, rid):
        return replace(tx(1, kind, 0.0, qty=qty, isin=key, security=key, row_id=rid),
                        exchange=True, text="JAKAUTUMINEN")

    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "FI1", 100, 10),
           swap(Kind.SEC_OUT, "FI1", 100, "001OUT"), swap(Kind.SEC_IN, "FI2", 50, "001IN2"),
           swap(Kind.SEC_IN, "FI3", 20, "001IN3")]
    st = build_state(txs, registry, store, DAY0, day_at(2))
    by = {h.position.key: h for h in st.holdings}
    assert by["FI2"].position.fifo_cost == pytest.approx(600.0)
    assert by["FI3"].position.fifo_cost == pytest.approx(400.0)
    assert by["FI2"].gain == pytest.approx(0.0) and by["FI3"].gain == pytest.approx(0.0)
    assert not [w for w in st.warnings if "vaihto" in w.lower()]
    check_day_invariants(st)


def _split_case(store, swap_day, uusi=(), toinen=()):
    """FI1 100 kpl (1 000 €) jakautuu päivänä ``swap_day``: FI2 50 kpl ja FI3
    20 kpl. ``uusi``/``toinen`` = uusien papereiden päätöskurssit."""

    registry = basic_registry()
    registry.items["FI2"] = Instrument("FI2", "Uusi Oyj", "UUSI.HE", "EUR", Source.YAHOO)
    registry.items["FI3"] = Instrument("FI3", "Toinen Oyj", "TOINEN.HE", "EUR", Source.YAHOO)
    store.upsert("HEL.HE", [(day_at(0), 10.0), (day_at(1), 10.0)])
    if uusi:
        store.upsert("UUSI.HE", list(uusi))
    if toinen:
        store.upsert("TOINEN.HE", list(toinen))

    def swap(kind, key, qty, rid):
        return replace(tx(swap_day, kind, 0.0, qty=qty, isin=key, security=key, row_id=rid),
                        exchange=True, text="JAKAUTUMINEN")

    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "FI1", 100, 10),
           swap(Kind.SEC_OUT, "FI1", 100, "001OUT"), swap(Kind.SEC_IN, "FI2", 50, "001IN2"),
           swap(Kind.SEC_IN, "FI3", 20, "001IN3")]
    return registry, txs


def test_jakautuminen_ei_kayta_yli_ikkunan_olevaa_kurssia(store):
    """Ensimmäinen kurssi 12 päivää vaihdon jälkeen (ikkuna 10): jakoa ei
    arvata, vaan FI2 saa koko 1 000 € ja ohjelma varoittaa."""
    registry, txs = _split_case(store, 1, uusi=[(day_at(13), 12.0)], toinen=[(day_at(13), 20.0)])
    st = build_state(txs, registry, store, DAY0, day_at(13))
    by = {h.position.key: h for h in st.holdings}
    assert by["FI2"].position.fifo_cost == pytest.approx(1000.0)
    assert by["FI3"].position.fifo_cost == pytest.approx(0.0)
    assert [w for w in st.warnings if "vastaanotto ilman ulosottoa" in w]


def test_jakautuminen_ohittaa_vanhentuneen_kurssin(store):
    """FI2:lla on vanha kurssi 100 € kuukautta ennen vaihtoa ja uusi 12 €
    vaihtoa seuraavana päivänä. Jako tehdään uudella: 50 × 12 € = 600 € ja
    20 × 20 € = 400 €. Vanhalla jako olisi 5 000 / 400 → FI2 925,93 €."""
    registry, txs = _split_case(store, 1, uusi=[(day_at(-30), 100.0), (day_at(2), 12.0)],
                                toinen=[(day_at(2), 20.0)])
    st = build_state(txs, registry, store, DAY0, day_at(2))
    by = {h.position.key: h for h in st.holdings}
    assert by["FI2"].position.fifo_cost == pytest.approx(600.0)
    assert by["FI3"].position.fifo_cost == pytest.approx(400.0)


def test_jakautuminen_live_kurssilla_sama_kuin_taulukossa(store):
    """Jakautuminen tänään, uusilla papereilla vain päivänsisäinen kurssi
    (12 € ja 20 €). Taulukko ei jaa (ei päätöskurssia): FI2 1 000 €, FI3
    0 €. Päivän muutoksen pitää käsitellä vaihto samoin: FI2 −400 €
    (600 − 1 000) ja FI3 +400 €, eli sama kuin rivien tuotto."""
    registry, txs = _split_case(store, 2)
    quotes = {t: _quote(t, px, day_at(2))
              for t, px in (("UUSI.HE", 12.0), ("TOINEN.HE", 20.0), ("HEL.HE", 10.0))}
    st = build_state(txs, registry, store, DAY0, day_at(2), quotes=quotes)
    by = {h.position.key: h for h in st.holdings}
    assert by["FI2"].position.fifo_cost == pytest.approx(1000.0)
    assert by["FI2"].day_change == pytest.approx(by["FI2"].gain)
    assert by["FI3"].day_change == pytest.approx(by["FI3"].gain)
    check_day_invariants(st)


def test_jakautuminen_tanaan_paatoskurssi_ohittaa_live_kurssin(store):
    """Jakautuminen tänään, ja päivän päätöskurssit (12 € ja 20 €) on jo
    tallennettu. Saman päivän live-kursseja (15 € ja 18 €) ei silloin käytetä
    lainkaan (live_count 0), joten jako on kaikkialla 600 € / 400 € ja päivän
    muutos täsmää rivien tuottoon. Live-kurssin ja jaon eroa testaa
    :func:`test_jakautuminen_live_kurssilla_sama_kuin_taulukossa`."""
    registry, txs = _split_case(store, 2, uusi=[(day_at(2), 12.0)], toinen=[(day_at(2), 20.0)])
    quotes = {t: _quote(t, px, day_at(2))
              for t, px in (("UUSI.HE", 15.0), ("TOINEN.HE", 18.0), ("HEL.HE", 10.0))}
    st = build_state(txs, registry, store, DAY0, day_at(2), quotes=quotes)
    by = {h.position.key: h for h in st.holdings}
    assert st.day.live_count == 0
    assert by["FI2"].position.fifo_cost == pytest.approx(600.0)
    assert by["FI3"].position.fifo_cost == pytest.approx(400.0)
    assert by["FI2"].day_change == pytest.approx(by["FI2"].gain)
    assert by["FI3"].day_change == pytest.approx(by["FI3"].gain)
    check_day_invariants(st)


def test_jakautuminen_odottaa_markkinakurssia_vanhan_oman_hinnan_sijaan(store):
    """FI2 on ostettu itse 10 × 30 € = 300 €, mutta sen pörssikurssi alkaa vasta
    vaihtoa seuraavana päivänä (12 €). Jako tehdään pörssikurssilla:
    FI2 50 × 12 € = 600 € ja FI3 20 × 20 € = 400 €, joten FI2:n hankintameno
    on 300 + 600 = 900 €. Vanhalla omalla hinnalla FI2 olisi saanut
    1 000 × 1 500 / 1 900 = 789,47 € (yhteensä 1 089,47 €)."""
    registry, txs = _split_case(store, 21, uusi=[(day_at(22), 12.0)], toinen=[(day_at(22), 20.0)])
    txs = [tx(0, Kind.DEPOSIT, 300.0), buy_tx(0, "FI2", 10, 30)] + txs
    st = build_state(txs, registry, store, DAY0, day_at(22))
    by = {h.position.key: h for h in st.holdings}
    assert by["FI2"].position.fifo_cost == pytest.approx(900.0)
    assert by["FI3"].position.fifo_cost == pytest.approx(400.0)


def test_jakautuminen_omalla_kauppahinnalla(store):
    """FI3:lla ei ole markkinadataa, vain oma osto 10 × 20 € kolme viikkoa
    ennen vaihtoa. Se kelpaa jakoon: FI2 50 × 12 € = 600 €, FI3 20 × 20 € =
    400 €. FI3:n hankintameno 200 + 400 = 600 €. Ennen: FI2 1 000 €,
    FI3 200 € ja varoitus."""

    registry = basic_registry()
    registry.items["FI2"] = Instrument("FI2", "Uusi Oyj", "UUSI.HE", "EUR", Source.YAHOO)
    registry.items["FI3"] = Instrument("FI3", "Oma Oy", None, "EUR", Source.TRANSACTIONS)
    store.upsert("HEL.HE", [(day_at(0), 10.0), (day_at(1), 10.0)])
    store.upsert("UUSI.HE", [(day_at(21), 12.0)])

    def swap(kind, key, qty, rid):
        return replace(tx(21, kind, 0.0, qty=qty, isin=key, security=key, row_id=rid),
                        exchange=True, text="JAKAUTUMINEN")

    txs = [tx(0, Kind.DEPOSIT, 1200.0), buy_tx(0, "FI1", 100, 10), buy_tx(0, "FI3", 10, 20),
           swap(Kind.SEC_OUT, "FI1", 100, "021OUT"), swap(Kind.SEC_IN, "FI2", 50, "021IN2"),
           swap(Kind.SEC_IN, "FI3", 20, "021IN3")]
    st = build_state(txs, registry, store, DAY0, day_at(21))
    by = {h.position.key: h for h in st.holdings}
    assert by["FI2"].position.fifo_cost == pytest.approx(600.0)
    assert by["FI3"].position.fifo_cost == pytest.approx(600.0)
    assert not [w for w in st.warnings if "vaihto" in w.lower() or "ulosottoa" in w]


def test_jakautuminen_tuoreella_omalla_hinnalla_kun_markkinadata_vanhaa(store):
    """FI2:n Yahoo-data loppui lähes vuosi sitten (50 €), mutta se on ostettu
    itse 6 päivää ennen vaihtoa 10 × 12 €. Jako tuoreella omalla hinnalla:
    FI2 50 × 12 € = 600 €, FI3 20 × 20 € = 400 €; FI2 yhteensä 120 + 600 =
    720 €. Ennen: jako ei ratkennut (FI2 1 120 €, FI3 0 €, varoitus)."""
    registry, txs = _split_case(store, 21, uusi=[(day_at(-300), 50.0)], toinen=[(day_at(21), 20.0)])
    txs = [tx(15, Kind.DEPOSIT, 120.0), buy_tx(15, "FI2", 10, 12)] + txs
    txs.sort(key=lambda t: t.date)
    st = build_state(txs, registry, store, DAY0, day_at(21))
    by = {h.position.key: h for h in st.holdings}
    assert by["FI2"].position.fifo_cost == pytest.approx(720.0)
    assert by["FI3"].position.fifo_cost == pytest.approx(400.0)


def test_saman_paivan_osto_ja_vaihto_paivan_muutoksessa(store):
    """FUND (ei kurssia) ostetaan tänään 100 × 10 € ja vaihdetaan heti FI2:ksi
    (50 kpl, kurssi 20 €). Vaihto siirtää ostoarvon 1 000 € FI2:lle, joten
    kummankin rivin päivän muutos on 0 €. Ennen: FI2 +1 000 € ja FUND
    −1 000 € suljettuna, koska siirron arvo oli 0 €."""

    registry = basic_registry()
    registry.items["FI2"] = Instrument("FI2", "Uusi Oyj", "UUSI.HE", "EUR", Source.YAHOO)
    store.upsert("HEL.HE", [(day_at(0), 10.0), (day_at(1), 10.0), (day_at(2), 10.0)])
    store.upsert("UUSI.HE", [(day_at(1), 20.0), (day_at(2), 20.0)])

    def swap(kind, key, qty, rid):
        return replace(tx(2, kind, 0.0, qty=qty, isin=key, security=key, row_id=rid),
                        exchange=True, text="VAIHTO")

    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(2, "FUND", 100, 10),
           swap(Kind.SEC_OUT, "FUND", 100, "002OUT"), swap(Kind.SEC_IN, "FI2", 50, "002IN")]
    st = build_state(txs, registry, store, DAY0, day_at(2))
    assert st.day.by_key["FI2"] == pytest.approx(0.0)
    assert st.day.by_key["FUND"] == pytest.approx(0.0)
    assert st.day.closed_today == pytest.approx(0.0)
    check_day_invariants(st)


def test_historia_arvostaa_vaihtopaivan_seuraavan_paivan_kurssilla(store):
    """Jakautuminen 2.1., uudet paperit noteerataan vasta 3.1. (12 € ja 20 €).
    Vaihtopäivän arvo: 50 × 12 € + 20 × 20 € = 1 000 €, kuten edellisenä
    päivänä, joten TWR-indeksi pysyy 1,0:ssa. Ennen: arvo 0 € ja TWR-indeksi
    pysyvästi 0 (−100 %)."""
    registry, txs = _split_case(store, 1, uusi=[(day_at(2), 12.0), (day_at(3), 12.0)],
                                toinen=[(day_at(2), 20.0), (day_at(3), 20.0)])
    st = build_state(txs, registry, store, DAY0, day_at(3))
    days = {s.day: s for s in st.history}
    assert days[day_at(1)].market_value == pytest.approx(1000.0)
    for s in st.history:
        assert s.twr_index == pytest.approx(1.0)
        assert s.holdings_index == pytest.approx(1.0)


def test_paivan_muutos_vaihdon_jalkeen_listautuneilla_papereilla(store):
    """Jakautuminen eilen (2.1.), uudet paperit noteerataan tänään 12 € ja
    20 €. Vertailuarvo on sama ensimmäinen kurssi kuin historiassa, joten
    rivit ovat FI2 0 € ja FI3 0 € ja kortin kokonaismuutos 0 €. Ennen:
    rivit +600 € ja +400 €, ja "muut" −1 000 €."""
    registry, txs = _split_case(store, 1, uusi=[(day_at(2), 12.0)], toinen=[(day_at(2), 20.0)])
    st = build_state(txs, registry, store, DAY0, day_at(2))
    assert st.day.by_key["FI2"] == pytest.approx(0.0)
    assert st.day.by_key["FI3"] == pytest.approx(0.0)
    assert st.day.total == pytest.approx(0.0)
    assert st.day.other == pytest.approx(0.0)
    check_day_invariants(st)


def test_paivan_muutos_kun_uusilla_papereilla_vain_live_kurssi(store):
    """Jakautuminen eilen, uusilla papereilla tänään vain päivänsisäinen
    kurssi (12 € ja 20 €), ei päätöskurssia. Eilinen arvo on sama live-kurssi
    sekä riveillä että kortin pääomassa: 50 × 12 € + 20 × 20 € = 1 000 €,
    joten rivit, kokonaismuutos ja "muut" ovat 0 €. Ennen: kokonaismuutos
    +1 000 € ja "muut" +1 000 € (pääoma historiasta 0 €); ilman
    NowPrices.next_date rivit +600 € ja +400 €."""
    registry, txs = _split_case(store, 1)
    quotes = {t: _quote(t, px, day_at(2))
              for t, px in (("UUSI.HE", 12.0), ("TOINEN.HE", 20.0), ("HEL.HE", 10.0))}
    st = build_state(txs, registry, store, DAY0, day_at(2), quotes=quotes)
    assert st.day.live_count == 2
    assert st.day.ref_equity == pytest.approx(1000.0)
    assert st.day.by_key["FI2"] == pytest.approx(0.0)
    assert st.day.by_key["FI3"] == pytest.approx(0.0)
    assert st.day.total == pytest.approx(0.0)
    assert st.day.other == pytest.approx(0.0)
    check_day_invariants(st)


def test_omistuksen_jaksotuotto_vaihdon_jalkeen_listautuneella(store):
    """Jakautuminen 2.1., FI2 noteerataan 3.1. alkaen 12 €. 1 vk -jakson
    vertailupäivä on vaihtopäivä: alkuarvo 50 × 12 € = 600 €, loppuarvo
    600 €, tuotto 0 €. Ennen: alkuarvo 0 € ja tuotto +600 €."""
    from salkku import holding
    from salkku.prices import PriceLookup

    registry, txs = _split_case(store, 1, uusi=[(day_at(i), 12.0) for i in range(2, 9)],
                                toinen=[(day_at(i), 20.0) for i in range(2, 9)])
    store.upsert("HEL.HE", [(day_at(i), 10.0) for i in range(2, 9)])
    st = build_state(txs, registry, store, DAY0, day_at(8))
    prices = PriceLookup(registry, store, txs)
    held = next(h for h in st.holdings if h.position.key == "FI2")
    rows = {r.code: r for r in holding.period_rows(
        st, performance_for(st), prices, "FI2", held)}
    week = rows["1VK"]
    assert week.base_day == day_at(1)
    assert week.start_value == pytest.approx(600.0)
    assert week.profit == pytest.approx(0.0)


def test_jakautuminen_ja_saman_paivan_myynti(store):
    """Kuten yllä, mutta FI2:sta myydään 25 kpl × 12 € = 300 € samana
    päivänä: myynti käyttää jaettuja eriä (600 € / 50 kpl = 12 €/kpl), joten
    realisoitunut on 0 € ja jäljelle jää 25 kpl hankintamenoltaan 300 €."""

    registry = basic_registry()
    registry.items["FI2"] = Instrument("FI2", "Uusi Oyj", "UUSI.HE", "EUR", Source.YAHOO)
    registry.items["FI3"] = Instrument("FI3", "Toinen Oyj", "TOINEN.HE", "EUR", Source.YAHOO)
    store.upsert("HEL.HE", [(day_at(0), 10.0), (day_at(1), 10.0)])
    store.upsert("UUSI.HE", [(day_at(0), 12.0), (day_at(1), 12.0)])
    store.upsert("TOINEN.HE", [(day_at(0), 20.0), (day_at(1), 20.0)])

    def swap(kind, key, qty, rid):
        return replace(tx(1, kind, 0.0, qty=qty, isin=key, security=key, row_id=rid),
                        exchange=True, text="JAKAUTUMINEN")

    sell = tx(1, Kind.SELL, 300.0, qty=25, price=12.0, isin="FI2", security="FI2",
              row_id="001SELL")
    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "FI1", 100, 10),
           swap(Kind.SEC_OUT, "FI1", 100, "001OUT"), swap(Kind.SEC_IN, "FI2", 50, "001IN2"),
           swap(Kind.SEC_IN, "FI3", 20, "001IN3"), sell]
    st = build_state(txs, registry, store, DAY0, day_at(1))
    by = {h.position.key: h for h in st.holdings}
    assert by["FI2"].position.qty == pytest.approx(25)
    assert by["FI2"].position.fifo_cost == pytest.approx(300.0)
    assert by["FI2"].position.realized == pytest.approx(0.0)
    assert by["FI3"].position.fifo_cost == pytest.approx(400.0)
    assert not [w for w in st.warnings if "vaihto" in w.lower()]
    check_day_invariants(st)


def test_viikonlopun_kryptopaatos_ei_siirra_paivaa(store):
    st = crypto_close_state(store, (3, 4), range(3, 7), None)
    assert st.day.day == day_at(4)
    assert st.day.total == pytest.approx(10.0)


def _btc_state(store, prev_24h):
    """BTC 1 kpl, päätös to 100, live-kurssi la 130 (24 h sitten ``prev_24h``)."""
    registry = crypto_registry()
    store.upsert("HEL.HE", [(day_at(3), 10.0), (day_at(4), 11.0)])
    store.upsert("BTC-EUR", [(day_at(3), 100.0)])
    q = _crypto_quote(130.0, day_at(5), prev_24h)
    txs = [tx(3, Kind.DEPOSIT, 1100.0), buy_tx(3, "FI1", 10, 10), buy_tx(3, "BTC", 1, 100)]
    return build_state(txs, registry, store, DAY0, day_at(5), quotes={"BTC-EUR": q})


def test_krypton_muutos_on_liukuva_24h(store):
    """Ilman 24 h kurssia muutos mitattaisiin torstain päätöksestä (+30);
    24 h kurssilla se on 130 − 120 = +10, ja kortti, rivit ja "1 pv" täsmäävät."""
    st = _btc_state(store, 120.0)
    btc = next(h for h in st.holdings if h.position.key == "BTC")
    assert btc.change_24h
    assert btc.day_change == pytest.approx(10.0)
    assert btc.day_change_pct == pytest.approx(10.0 / 120.0)
    assert btc.unit_change == pytest.approx(10.0)  # 130 − 120, sama jakso kuin %
    assert st.day.day == day_at(4)                # kaupankäyntipäivä ei siirry
    check_day_invariants(st)


def test_instrumentin_muutos_rahana_on_hinnanmuutos_kappaletta_kohti(store):
    """Osake: kurssi − edellisen päivän päätös (11 − 10); omistuksen muutos
    on määrä × tämä (10 kpl → +10). Krypto ilman 24 h kurssia: päätöksestä."""
    st = _btc_state(store, None)
    fi = next(h for h in st.holdings if h.position.key == "FI1")
    assert fi.unit_change == pytest.approx(1.0)
    assert fi.day_change == pytest.approx(fi.position.qty * fi.unit_change)
    btc = next(h for h in st.holdings if h.position.key == "BTC")
    assert btc.unit_change == pytest.approx(30.0)


def test_krypto_ilman_24h_kurssia_mitataan_paatoksesta(store):
    st = _btc_state(store, None)
    btc = next(h for h in st.holdings if h.position.key == "BTC")
    assert not btc.change_24h
    assert btc.day_change == pytest.approx(30.0)
    check_day_invariants(st)


def _btc_window_state(store, btc_txs):
    """Ti klo 14 UTC, BTC nyt 100 ja 24 h sitten 90. Ikkuna alkaa ma klo 14,
    joten ma:n kaupat ovat ikkunassa (kellonaikaa ei tiedetä)."""
    registry = crypto_registry()
    store.upsert("HEL.HE", [(day_at(0), 10.0), (day_at(1), 10.0)])
    store.upsert("BTC-EUR", [(day_at(0), 97.0)])
    q = _crypto_quote(100.0, day_at(1), 90.0)
    txs = [tx(0, Kind.DEPOSIT, 1100.0), buy_tx(0, "FI1", 10, 10), *btc_txs]
    st = build_state(txs, registry, store, DAY0, day_at(1), quotes={"BTC-EUR": q})
    return st, next(h for h in st.holdings if h.position.key == "BTC")


def test_24h_ikkunassa_ostettu_krypto_mitataan_ostohinnasta(store):
    """Katselmoinnin löydös 14.11.: ma ostettu BTC arvostettiin 24 h takaiseen
    hintaan 90, vaikka sitä ei silloin vielä omistettu (+10). Päivän R
    päätöksestä (97, UTC-keskiyö) mitattuna oston ja keskiyön välinen liike
    jäisi pois (+3). Oikein: ostohinnasta 95 -> +5."""
    st, btc = _btc_window_state(store, [buy_tx(0, "BTC", 1, 95)])
    assert btc.change_24h
    assert btc.day_change == pytest.approx(5.0)
    assert btc.day_change_pct == pytest.approx(5.0 / 95.0)
    assert btc.unit_change == pytest.approx(10.0)   # kurssin oma 24 h liike
    check_day_invariants(st)


def test_24h_ikkunassa_myyty_osa_mitataan_myyntihinnasta(store):
    """2 kpl ostettu 95:llä ja 1 myyty 98:lla ikkunan aikana, nyt 100:
    jäljellä oleva +5 ja myyty +3 eli +8."""
    st, btc = _btc_window_state(store, [buy_tx(0, "BTC", 2, 95), sell_tx(0, "BTC", 1, 98)])
    assert btc.position.qty == pytest.approx(1.0)
    assert btc.day_change == pytest.approx(8.0)
    check_day_invariants(st)


def test_24h_vertailukurssi_poimitaan_tavoiteajan_kohdalta():
    import pandas as pd

    from salkku.live import _price_24h_before
    idx = pd.date_range("2026-11-12 16:00", periods=8, freq="15min", tz="UTC")
    df = pd.DataFrame({"Close": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0]}, index=idx)
    now = datetime(2026, 11, 13, 17, 43, tzinfo=UTC)
    # Tavoite 12.11. 17.43: 17.30 alkava palkki päättyy vasta 17.45, joten
    # viimeinen päättynyt on 17.15 alkava (6. palkki).
    assert _price_24h_before(df, now) == 6.0
    # Aukko datassa (lähin palkki yli 2 h päässä) -> None
    assert _price_24h_before(df, now + timedelta(hours=5)) is None


def test_vuoden_alusta_tammikuussa(store):
    """Ennen: 1.1. (pyhäpäivä) vuoden alusta -jakso kattoi koko edellisen vuoden."""
    new_year = DAY0.replace(year=2025)
    last = new_year - timedelta(days=1)
    store.upsert("HEL.HE", [(DAY0, 10.0), (last, 20.0)])
    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "FI1", 100, 10)]
    st = _state(store, txs, new_year)
    assert st.day.day == last
    ytd = performance_for(st).period("YTD", "Vuoden alusta")
    assert ytd.start == new_year
    assert ytd.profit_eur == pytest.approx(0.0)


def test_vanha_valuuttakurssi_ei_ohita_uudempaa_paatosta(store):
    store.upsert("TEST", [(day_at(0), 100.0), (day_at(1), 100.0)])
    store.upsert("EURUSD=X", [(day_at(0), 1.00), (day_at(1), 1.25)])
    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "US1", 10, 100)]
    old = {"EURUSD=X": _quote("EURUSD=X", 1.00, day_at(0), "USD", "CURRENCY")}
    st = _state(store, txs, day_at(1), old)
    assert st.holdings[0].price == pytest.approx(80.0) and not st.holdings[0].live_fx


def test_kaikki_myyty_perjantaina_maanantaiaamuna(store):
    store.upsert("HEL.HE", [(day_at(3), 10.0), (day_at(4), 10.0)])
    txs = [tx(3, Kind.DEPOSIT, 100.0), buy_tx(3, "FI1", 10, 10), sell_tx(4, "FI1", 10, 11)]
    st = build_state(txs, basic_registry(), store, DAY0, day_at(7), expected_close=day_at(4))
    assert st.holdings == []
    assert st.day.day == day_at(4) and st.day.total == pytest.approx(10.0)
    check_day_invariants(st)


def test_kellonaika_vain_kaupankayntipaivan_kursseista(store):
    store.upsert("HEL.HE", [(day_at(0), 100.0)])
    store.upsert("TEST", [(day_at(0), 100.0)])
    store.upsert("EURUSD=X", [(day_at(0), 1.0)])
    txs = [tx(0, Kind.DEPOSIT, 2000.0), buy_tx(0, "FI1", 10, 100), buy_tx(0, "US1", 10, 100)]
    hel = _quote("HEL.HE", 101.0, day_at(1))
    st = _state(store, txs, day_at(1), {"HEL.HE": hel,
                                    "EURUSD=X": _quote("EURUSD=X", 1.0, day_at(1), "USD",
                                                       "CURRENCY")})
    assert st.day.quote_time == hel.time


# ------------------------------------------------------------ 24 h raja viikonloppuna

def _btc_sunday_state(store, btc_txs, base_txs=None):
    """Su klo 14 UTC: BTC nyt 96 ja 24 h sitten (la) 95. Osakkeiden
    kaupankäyntipäivä on pe ja vertailupäivä R to, mutta 24 h ikkuna alkaa
    vasta lauantaina (W). Torstain ja lauantain väliset kaupat kuuluvat
    lähtöpositioon, eivät päivän muutokseen kauppahinnasta.
    ``base_txs``: talletus ja alkuomistus (oletus: BTC 1 kpl 80:llä ma)."""
    registry = crypto_registry()
    store.upsert("HEL.HE", [(day_at(i), 10.0) for i in range(0, 5)])
    store.upsert("BTC-EUR", [(day_at(i), 92.0) for i in range(0, 6)])
    q = _crypto_quote(96.0, day_at(6), 95.0)
    if base_txs is None:
        base_txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "BTC", 1, 80)]
    txs = [*base_txs, *btc_txs]
    st = build_state(txs, registry, store, DAY0, day_at(6), quotes={"BTC-EUR": q})
    assert st.day.day == day_at(4) and st.day.ref_day == day_at(3)
    return st, next(h for h in st.holdings if h.position.key == "BTC")


def test_perjantaina_ostettu_krypto_sunnuntaina_24h_kurssista(store):
    """Katselmoinnin löydös: pe ostettu 90:llä mitattiin ostohinnasta
    (2 · 96 − 95 − 90 = +7). Oikein: molemmat 24 h takaisesta 95:stä, +2."""
    st, btc = _btc_sunday_state(store, [buy_tx(4, "BTC", 1, 90)])
    assert btc.change_24h
    assert btc.position.qty == pytest.approx(2.0)
    assert btc.day_change == pytest.approx(2.0)
    assert btc.day_change_pct == pytest.approx(2.0 / 190.0)
    check_day_invariants(st)


def test_perjantaina_myyty_krypto_ei_nay_sunnuntain_muutoksessa(store):
    """1 kpl lisää ostettu to ja myyty pe 90:llä: myytyä ei omistettu 24 h
    ikkunassa, joten muutos on vain jäljellä olevan +1 (ei 90 − 95 = −5)."""
    st, btc = _btc_sunday_state(store, [buy_tx(3, "BTC", 1, 85), sell_tx(4, "BTC", 1, 90)])
    assert btc.position.qty == pytest.approx(1.0)
    assert btc.day_change == pytest.approx(1.0)
    check_day_invariants(st)


def test_ikkunan_paivana_ostettu_mitataan_ostohinnasta(store):
    """La (ikkunan alkupäivä) ostettu 94:llä: kellonaikaa ei tiedetä, joten
    ostohinnasta: vanha +1 ja uusi 96 − 94 = +2."""
    st, btc = _btc_sunday_state(store, [buy_tx(5, "BTC", 1, 94)])
    assert btc.day_change == pytest.approx(3.0)
    check_day_invariants(st)


def test_vasta_perjantaina_hankittu_krypto_24h_kurssista(store):
    """Torstaina ei vielä omistettu: pe ostettu silti 24 h takaisesta, +1."""
    st, btc = _btc_sunday_state(store, [buy_tx(4, "BTC", 1, 90)],
                                base_txs=[tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "FI1", 10, 10)])
    assert btc.change_24h
    assert btc.day_change == pytest.approx(1.0)
    check_day_invariants(st)


def test_salkun_ensimmaisena_paivana_krypto_ostohinnasta(store):
    """Katselmoinnin löydös 22.11.: salkku alkaa pe, BTC ostettu pe 100:lla,
    katsotaan su (nyt 130, 24 h sitten 120). Vertailupäivä to on ennen
    historiaa, joten kortti mittaa tyhjältä tililtä (+40). Rivi mitattiin
    silti 24 h takaa (+10), ja erotus +20 näkyi aiheettomasti Muissa erissä.
    Oikein: rivi ostohinnasta (+30), Muut 0."""
    registry = crypto_registry()
    store.upsert("HEL.HE", [(day_at(4), 11.0)])
    store.upsert("BTC-EUR", [(day_at(4), 100.0), (day_at(5), 105.0)])
    q = _crypto_quote(130.0, day_at(6), 120.0)
    txs = [tx(4, Kind.DEPOSIT, 1100.0), buy_tx(4, "FI1", 10, 10), buy_tx(4, "BTC", 1, 100)]
    st = build_state(txs, registry, store, day_at(4), day_at(6), quotes={"BTC-EUR": q})
    btc = next(h for h in st.holdings if h.position.key == "BTC")
    assert st.day.total == pytest.approx(40.0)
    assert btc.day_change == pytest.approx(30.0)
    assert st.day.other == pytest.approx(0.0)
    check_day_invariants(st)
