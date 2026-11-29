"""Tapahtumaviennin luku: lukumuoto, päivämäärät ja tapahtumien luokittelu."""

from __future__ import annotations

from datetime import date

import pytest

from salkku.config import Settings
from salkku.models import Kind
from salkku.nordnet import _date, _dedupe_key, _num, classify, timing_date

PATTERN = Settings().internal_flow_pattern


@pytest.mark.parametrize("raw, expected", [
    ("1 234,56", 1234.56),          # tavallinen välilyönti tuhaterottimena
    ("1\xa0234,56", 1234.56),       # sitova välilyönti
    ("-42,50", -42.5),
    ("1.234,56", 1234.56),          # piste tuhaterottimena
    ("1,234.56", 1234.56),          # englantilainen muoto
    ("", 0.0),
    ("-", 0.0),
    ("roskaa", 0.0),
])
def test_lukumuotojen_luku(raw, expected):
    assert _num(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("2026-07-24", date(2026, 7, 24)),
    ("24.07.2026", date(2026, 7, 24)),
    ("2026/07/24", date(2026, 7, 24)),
    ("ei päivä", None),
])
def test_paivamaaramuotojen_luku(raw, expected):
    assert _date(raw) == expected


@pytest.mark.parametrize("raw_type, expected", [
    ("OSTO", Kind.BUY),
    ("MYYNTI", Kind.SELL),
    ("OSINKO", Kind.DIVIDEND),
    ("ENNAKKOPIDÄTYS", Kind.TAX),
    ("LÄHDEVERO", Kind.TAX),
    ("LAINAKORKO", Kind.INTEREST),
    ("YLIYÖKORKO", Kind.INTEREST),
    ("TALLETUS", Kind.DEPOSIT),
    ("REAALIAIKAINEN TALLE", Kind.DEPOSIT),     # vienti katkaisee pitkän tyypin
    ("NOSTO", Kind.WITHDRAWAL),
    ("AP OTTO", Kind.SEC_OUT),
    ("AP PANO", Kind.SEC_IN),
    ("JÄTTÖ SIIRTO", Kind.SEC_IN),
    # Bonusosakkeiden yhdistely pääsarjaan — jäi aiemmin
    # tunnistamatta, jolloin bonuserä arvostettiin yhä merkintähintaan.
    ("VAIHTO AP-OTTO", Kind.SEC_OUT),
    ("VAIHTO AP-JÄTTÖ", Kind.SEC_IN),
    # Nämä kolme jäivät aiemmin luokittelematta ja katosivat kuluerittelystä.
    ("PÄÄOMIT YLIT.KORKO", Kind.INTEREST),
    ("PER MAKSU", Kind.FEE),
    ("KORJ ALV", Kind.VAT),
])
def test_tapahtumatyyppien_luokittelu(raw_type, expected):
    assert classify(raw_type, "", PATTERN) is expected


def test_tuntematon_tyyppi_paatyy_muihin():
    """Turvaverkko: tuntematon tyyppi on mukana kassassa mutta näkyy
    Yhteenvedon 'Muut erät' -rivillä eikä katoa hiljaisesti."""
    assert classify("JOKIN AIVAN UUSI", "", PATTERN) is Kind.OTHER


def test_merkintasitoumuksen_varaus_ei_ole_ulkoista_rahaa():
    """Listautumisannin merkintämaksu näkyy viennissä nostona ja talletuksena,
    vaikka raha ei liiku salkun ulkopuolelle."""
    assert classify("NOSTO", "YHTIÖ MERKINTÄSITOUMUS", PATTERN) is Kind.INTERNAL
    assert classify("TALLETUS", "MERK. MAKSUN PALAUTUS", PATTERN) is Kind.INTERNAL
    # Aito talletus ei saa mennä samaan kategoriaan.
    assert classify("TALLETUS", "Tilisiirto", PATTERN) is Kind.DEPOSIT


def test_dedupe_kayttaa_nordnetin_pysyvaa_tunnusta():
    """Sama kauppa saa saman Id:n joka viennissä, joten päällekkäisyys karsiutuu
    vaikka rivit tulisivat eri tiedostoista."""
    from fakes import tx

    a = tx(0, Kind.BUY, -100.0, qty=1, price=100, isin="ISIN1", row_id="42")
    b = tx(0, Kind.BUY, -100.0, qty=1, price=100, isin="ISIN1", row_id="42")
    c = tx(0, Kind.BUY, -100.0, qty=1, price=100, isin="ISIN1", row_id="43")
    assert _dedupe_key(a) == _dedupe_key(b)
    assert _dedupe_key(a) != _dedupe_key(c)


@pytest.mark.parametrize("kind, trade, booked, amount, expected", [
    # Lisäosakkeet: kauppapäivä merkintäpäivä, tilille vuotta myöhemmin.
    (Kind.SEC_IN, date(2025, 5, 10), date(2026, 5, 12), 0.0, date(2026, 5, 12)),
    # Tavallinen siirto, kirjaus muutaman päivän viiveellä: kauppapäivä.
    (Kind.SEC_IN, date(2026, 1, 1), date(2026, 1, 5), 0.0, date(2026, 1, 1)),
    # Osingon kirjaus ~12 pv irtoamisen jälkeen on normaali: kauppapäivä.
    (Kind.DIVIDEND, date(2026, 4, 1), date(2026, 4, 13), 41.44, date(2026, 4, 1)),
    # Rahaa liikkuu: ei ajoiteta uudelleen.
    (Kind.SEC_OUT, date(2025, 1, 1), date(2025, 6, 1), 100.0, date(2025, 1, 1)),
])
def test_myohassa_kirjattu_rahaton_siirto_ajoitetaan_kirjauspaivaan(
        kind, trade, booked, amount, expected):
    assert timing_date(kind, trade, booked, amount) == expected
