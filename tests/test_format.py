"""Lukujen muotoilu suomalaiseen tapaan."""

from __future__ import annotations

import pytest

from salkku.format import eur, num, pct, qty

#: Tuhaterottimena on sitova välilyönti (U+00A0), jottei luku katkea riviltä
#: toiselle. Kirjoitetaan pakomerkkinä, ettei sitä sekoita tavalliseen väliin.
NB = "\u00a0"


@pytest.mark.parametrize("value, expected", [
    (1234.5, f"1{NB}234,50 €"),
    (1234567.0, f"1{NB}234{NB}567,00 €"),
    (-42.5, "−42,50 €"),            # oikea miinusmerkki, ei tavuviiva
    (0.0, "0,00 €"),
    (None, "–"),
])
def test_eur(value, expected):
    assert eur(value) == expected


def test_etumerkki_vain_pyydettaessa_ja_aidosti_positiiviselle():
    assert eur(5.0, sign=True) == "+5,00 €"
    assert eur(5.0) == "5,00 €"
    assert eur(0.0, sign=True) == "0,00 €"


def test_nollaan_pyoristyva_negatiivinen_ei_saa_miinusmerkkia():
    """−0,004 € näyttäisi muodossa '−0,00 €', mikä on harhaanjohtava."""
    assert eur(-0.004) == "0,00 €"
    assert num(-0.0001, 2) == "0,00"
    assert pct(-0.00001) == "0,00 %"


def test_pct_ottaa_osuuden_ei_prosenttia():
    assert pct(0.1234) == "+12,34 %"
    assert pct(-0.05) == "−5,00 %"
    assert pct(0.1234, 1) == "+12,3 %"
    assert pct(0.1234, sign=False) == "12,34 %"
    assert pct(None) == "–"


def test_qty_pudottaa_turhat_desimaalit():
    assert qty(100.0) == "100"
    assert qty(1500.0) == f"1{NB}500"
    assert qty(12.5) == "12,5"
    assert qty(0.3333) == "0,3333"
    # Kryptovaluutan määrä kahdeksalla desimaalilla (aiemmin 0,0262).
    assert qty(0.02617731) == "0,02617731"
    assert qty(953.7264) == "953,7264"
    assert qty(13.044600000000001) == "13,0446"      # liukulukukohina pois


def test_decimals_needed_hinnan_tarkkuuden_mukaan():
    from salkku.format import decimals_needed
    assert decimals_needed(150.0) == 2
    assert decimals_needed(62.1848) == 4
    assert decimals_needed(0.00001234) == 8
    assert decimals_needed(74260.87707254871) == 8      # ei yli ylärajan
    assert eur(1.0401935, decimals_needed(1.0401935)) == "1,0401935 €"
