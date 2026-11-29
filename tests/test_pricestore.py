"""PriceStore: tulevan osingon (forward_dividends) kiertotesti.

Muu PriceStore-toiminnallisuus (prices/splits/dividends) on jo epäsuorasti
testattu conftest.py:n ``priced``/``history``-fixtureiden kautta muissa
testitiedostoissa; tämä keskittyy uuteen forward_dividends-tauluun.
"""

from __future__ import annotations

from datetime import date

from salkku.pricestore import PriceStore


def test_ei_koskaan_haettu_palauttaa_nonen(tmp_path):
    store = PriceStore(tmp_path / "test.db")
    assert store.forward_dividend("TEST.HE") is None
    store.close()


def test_haettu_mutta_tyhja_ei_sekoitu_ei_koskaan_haettuun(tmp_path):
    """Jos Yahoo ei tarjonnut mitään ennustetta, rivi kirjoitetaan silti
    (kaikki kentät None) — muuten samaa tunnusta yritettäisiin joka
    käynnistyksellä (ks. forward_dividends.due)."""
    store = PriceStore(tmp_path / "test.db")
    store.upsert_forward_dividend("TEST.HE", None, None, None, None)
    row = store.forward_dividend("TEST.HE")
    assert row is not None
    ex_date, pay_date, rate, last_value, fetched_at = row
    assert (ex_date, pay_date, rate, last_value) == (None, None, None, None)
    assert fetched_at
    store.close()


def test_kiertotesti_saa_kaikki_kentat_takaisin(tmp_path):
    store = PriceStore(tmp_path / "test.db")
    store.upsert_forward_dividend(
        "TEST.HE", date(2026, 9, 1), date(2026, 9, 10), 1.25, 1.20,
    )
    ex_date, pay_date, rate, last_value, _fetched_at = store.forward_dividend("TEST.HE")
    assert ex_date == date(2026, 9, 1)
    assert pay_date == date(2026, 9, 10)
    assert rate == 1.25
    assert last_value == 1.20
    store.close()


def test_uudelleenkirjoitus_ylikirjoittaa(tmp_path):
    store = PriceStore(tmp_path / "test.db")
    store.upsert_forward_dividend("TEST.HE", date(2026, 9, 1), None, 1.0, None)
    store.upsert_forward_dividend("TEST.HE", date(2026, 12, 1), date(2026, 12, 10), 2.0, 1.9)
    ex_date, pay_date, rate, last_value, _fetched_at = store.forward_dividend("TEST.HE")
    assert ex_date == date(2026, 12, 1)
    assert pay_date == date(2026, 12, 10)
    assert rate == 2.0
    assert last_value == 1.9
    store.close()


# ------------------------------------------------- upsertin paluuarvo = muuttuneet rivit

import pytest


def test_upsert_ei_laske_muuttumattomia_rivaja_uusiksi(store):
    """Tilapalkki väittää "N uutta kurssiriviä", joten luvun pitää kertoa
    uudet ja korjatut rivit. Rutiinipäivitys hakee aina
    ``refresh_overlap_days`` päivää uudelleen, ja aiemmin ne laskettiin
    joka kerta uusiksi."""
    rows = [(date(2026, 11, 3), 7.648), (date(2026, 11, 4), 7.402)]
    assert store.upsert("NOKIA.HE", rows) == 2        # tyhjä kanta
    assert store.upsert("NOKIA.HE", rows) == 0        # samat uudelleen


def test_upsert_laskee_perakkaiset_samat_paatoskurssit_normaalisti(store):
    """Ehto vertaa saman ``(ticker, day)``-rivin arvoa, ei naapuripäiviä:
    eri päivä on eri rivi eikä aiheuta ristiriitaa lainkaan. Kolme
    peräkkäistä päivää samalla kurssilla on siis kolme uutta riviä."""
    sama = 7.402
    rows = [(date(2026, 11, 3), sama), (date(2026, 11, 4), sama),
            (date(2026, 11, 5), sama)]

    assert store.upsert("NOKIA.HE", rows) == 3
    assert dict(store.series("NOKIA.HE")) == {d: pytest.approx(sama) for d, _ in rows}
    # Sarjan jatkaminen samalla kurssilla ei myöskään putoa laskuista.
    assert store.upsert("NOKIA.HE", [(date(2026, 11, 6), sama)]) == 1
    # Eikä toisen tunnuksen identtinen rivi.
    assert store.upsert("UPM.HE", [(date(2026, 11, 5), sama)]) == 1


def test_upsert_laskee_ja_kirjoittaa_aidon_korjauksen(store):
    """Tärkeä suunta: ehto ei saa koskaan ohittaa oikeaa muutosta."""
    store.upsert("NOKIA.HE", [(date(2026, 11, 5), 7.402)])

    assert store.upsert("NOKIA.HE", [(date(2026, 11, 5), 6.846)]) == 1

    assert dict(store.series("NOKIA.HE"))[date(2026, 11, 5)] == pytest.approx(6.846)


def test_upsert_ohittaa_nanit_eika_laske_niita(store):
    """NaN-kurssi ei päädy kantaan — eikä enää lukuun, kuten ennen kun
    paluuarvo oli ``len(rows)`` suodatuksesta huolimatta."""
    rows = [(date(2026, 11, 4), 7.402), (date(2026, 11, 5), float("nan"))]

    assert store.upsert("NOKIA.HE", rows) == 1

    assert [d for d, _ in store.series("NOKIA.HE")] == [date(2026, 11, 4)]


def test_splitit_ja_osingot_noudattavat_samaa_sopimusta(store):
    """Sama kuvio kolmessa taulussa — epäjohdonmukaisuus olisi ansa."""
    splits = [(date(2026, 5, 4), 2.0)]
    divs = [(date(2026, 10, 16), 0.42)]

    assert store.upsert_splits("NOKIA.HE", splits) == 1
    assert store.upsert_splits("NOKIA.HE", splits) == 0
    assert store.upsert_dividends("NOKIA.HE", divs) == 1
    assert store.upsert_dividends("NOKIA.HE", divs) == 0

    assert store.upsert_dividends("NOKIA.HE", [(date(2026, 10, 16), 0.45)]) == 1


def test_tyhja_syote_ei_kirjoita_eika_laske(store):
    assert store.upsert("NOKIA.HE", []) == 0
    assert store.upsert_splits("NOKIA.HE", []) == 0
    assert store.upsert_dividends("NOKIA.HE", []) == 0
