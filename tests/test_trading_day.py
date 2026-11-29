"""Kaupankäyntipäivä ja päätöskurssipäivä: pyhät, viikonloput ja kryptot."""

from __future__ import annotations

import pytest
from fakes import DAY0, basic_registry, buy_tx, check_day_invariants, crypto_close_state, day_at, tx

from salkku.engine import build_state
from salkku.models import Kind


def _holiday_state(store, round_the_clock):
    """Pörssi kiinni to–pe (päivät 3–4, kuten 24.–25.12.): osakkeen viimeinen
    päätös ke (2). Kryptolla on päätös myös to ja pe."""
    return crypto_close_state(store, (1, 2), range(1, 5), round_the_clock)


def _weekend_state(store, round_the_clock, stock=True):
    """Osakkeen viimeinen päätös pe (4), kryptolla päätökset myös la–su
    (5–6); tila sunnuntaina."""
    return crypto_close_state(store, (3, 4), range(3, 7), round_the_clock, stock=stock)


def test_paatoskurssipaiva_ei_tule_omasta_kaupasta(store):
    """Tänään ostettu johdetun hinnan rahasto ei siirrä päätöskurssipäivää."""
    store.upsert("HEL.HE", [(day_at(0), 10.0), (day_at(1), 11.0)])
    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(0, "FI1", 10, 10), buy_tx(3, "FUND", 2, 50)]
    st = build_state(txs, basic_registry(), store, DAY0, day_at(3))
    assert st.price_asof == day_at(1)


def test_paatoskurssipaiva_ilman_markkinadataa_omista_kaupoista(store):
    txs = [tx(0, Kind.DEPOSIT, 1000.0), buy_tx(2, "FUND", 2, 50)]
    st = build_state(txs, basic_registry(), store, DAY0, day_at(3))
    assert st.price_asof == day_at(2)


def test_kryptojen_paatospaiva_ei_siirra_kaupankayntipaivaa_pyhaan(store):
    st = _holiday_state(store, {"BTC"})
    assert st.day.day == day_at(2)                # osakkeen viimeinen pörssipäivä
    fi = next(h for h in st.holdings if h.position.key == "FI1")
    assert fi.day_change == pytest.approx(10.0)   # 10 kpl × (11 − 10)
    check_day_invariants(st)


def test_ilman_kryptotietoa_pyha_olisi_kaupankayntipaiva(store):
    """Korjausta edeltävä käytös: krypton perjantai siirsi päivän pyhään, ja
    osakkeen muutos oli nolla."""
    st = _holiday_state(store, None)
    assert st.day.day == day_at(4)
    fi = next(h for h in st.holdings if h.position.key == "FI1")
    assert fi.day_change == pytest.approx(0.0)


def test_kryptojen_viikonloppu_ei_siirra_paatoskurssipaivaa(store):
    st = _weekend_state(store, {"BTC"})
    assert st.price_asof == day_at(4)
    assert st.day.day == day_at(4)


def test_ilman_kryptotietoa_viikonloppu_siirtaisi_paivan(store):
    assert _weekend_state(store, None).price_asof == day_at(6)


def test_pelkka_krypto_kayttaa_kryptopaivaa(store):
    assert _weekend_state(store, {"BTC"}, stock=False).price_asof == day_at(6)
