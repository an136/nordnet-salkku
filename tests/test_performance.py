"""Jaksotuotot: tuoton identiteetti, jakson rajaus ja XIRR."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from fakes import DAY0, tx

from salkku.models import Kind
from salkku.performance import Performance, _minus_months, _xirr, period_start


def test_tuoton_identiteetti_patee_jokaisella_jaksolla(history):
    """Tuotto € = pääoma lopussa − (pääoma alussa + nettotalletukset).

    Tämä on koko Tuottojaksot-taulukon perusta ja pätee myös "Alusta"-
    riville, jossa pääoma alussa on nolla (tiliä ei ollut vielä olemassa).
    """
    transactions = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"),
        tx(20, Kind.DEPOSIT, 500.0),
        tx(40, Kind.WITHDRAWAL, -200.0),
    ]
    prices = {d: 100.0 + d for d in range(0, 61)}
    rows = history(prices, transactions, 60)
    perf = Performance(rows)

    for r in perf.all_periods():
        assert r.profit_eur == (
            r.end_equity - (r.start_equity + r.net_flow)
        ), f"identiteetti ei päde jaksolla {r.label}"


def test_alusta_jakso_lahtee_tyhjasta_tilista(history):
    """Ennen ensimmäistä tapahtumaa tiliä ei ollut, joten pääoma alussa on 0 €
    — myös ensimmäisen päivän omat kulut kuuluvat siis tuottoon."""
    transactions = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1005.0, qty=10, price=100, fees=5, isin="ISIN1"),
    ]
    rows = history({0: 100.0, 1: 100.0}, transactions, 1)
    alku = Performance(rows).period("ALKU", "Alusta")

    assert alku.start_equity == 0.0
    assert alku.simple is None            # nollalle ei lasketa suhdelukua
    assert alku.profit_eur == -5.0        # päivän 1 välityspalkkio on mukana


def test_yhden_paivan_historia_antaa_jakson(history):
    """Salkun ensimmäisenä päivänä historiassa on yksi rivi. Päivän muutos
    (engine.day_change) laskee kokonaissummansa tällä jaksolla, joten se ei
    saa olla None: lähtökohta on tyhjä tili, ja päivän kulut ovat tuottoa."""
    transactions = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1005.0, qty=10, price=100, fees=5, isin="ISIN1"),
    ]
    rows = history({0: 100.0}, transactions, 0)
    assert len(rows) == 1
    p = Performance(rows, anchor=rows[0].day).period("1PV", "1 pv")

    assert p is not None
    assert p.start_equity == 0.0
    assert p.net_flow == 1000.0
    assert p.profit_eur == -5.0


def test_yksinkertainen_prosentti_vaietaan_kun_alkupaaoma_on_mitaton(history):
    """Parinkymmenen euron nimittäjä tuottaa nelinumeroisia prosentteja, jotka
    näyttävät taulukossa oikeilta luvuilta mutta eivät kerro mitään."""
    transactions = [
        tx(0, Kind.DEPOSIT, 10_000.0),
        tx(0, Kind.BUY, -10_000.0, qty=100, price=100, isin="ISIN1"),
        tx(37, Kind.SELL, 10_000.0, qty=100, price=100, isin="ISIN1"),
        tx(37, Kind.WITHDRAWAL, -9_980.0),        # tilille jää 20 €
        tx(39, Kind.DEPOSIT, 10_000.0),
        tx(39, Kind.INTEREST, -5.0),
    ]
    prices = {d: 100.0 for d in range(0, 40)}
    rows = history(prices, transactions, 39)
    perf = Performance(rows)

    lyhyt = perf.period("1PV", "1 pv")             # alkaa lähes tyhjältä tililtä
    assert lyhyt.start_equity == 20.0
    assert lyhyt.profit_eur == -5.0
    # Ilman kynnystä tässä lukisi −25 %, mikä on tosi mutta merkityksetön.
    assert lyhyt.simple is None

    # Kynnys ei silti saa vaieta aidosta jaksosta.
    pitka = perf.period("1KK", "1 kk")
    assert pitka.start_equity == 10_000.0
    assert pitka.simple is not None


def test_jakso_paattyy_annettuun_kurssipaivaan(history):
    """Historia ulottuu aina tähän päivään, mutta viimeisin oikea päätöskurssi
    voi olla eilinen — jakso ei saa venyä sen yli."""
    transactions = [tx(0, Kind.DEPOSIT, 1000.0)]
    rows = history({0: 100.0}, transactions, 10)
    perf = Performance(rows, as_of=DAY0.replace(day=6))   # 6.1., ei 11.1.

    assert perf.period("ALKU", "Alusta").end == DAY0.replace(day=6)


def test_period_start_kuukausiaritmetiikka():
    assert period_start("1PV", date(2026, 3, 15), date(2020, 1, 1)) == date(2026, 3, 15)
    assert period_start("1VK", date(2026, 3, 15), date(2020, 1, 1)) == date(2026, 3, 9)
    assert period_start("YTD", date(2026, 3, 15), date(2020, 1, 1)) == date(2026, 1, 1)
    assert period_start("1V", date(2026, 3, 15), date(2020, 1, 1)) == date(2025, 3, 16)
    # Tuntematon tunnus = koko historia.
    assert period_start("XXX", date(2026, 3, 15), date(2020, 1, 1)) == date(2020, 1, 1)


def test_minus_months_ei_ylivuoda_lyhyeen_kuukauteen():
    assert _minus_months(date(2026, 3, 31), 1) == date(2026, 2, 28)
    assert _minus_months(date(2024, 3, 31), 1) == date(2024, 2, 29)   # karkausvuosi
    assert _minus_months(date(2026, 1, 15), 12) == date(2025, 1, 15)


def test_xirr_tunnetulla_kassavirralla():
    """1 000 € sisään, 1 100 € ulos vuoden päästä = 10 % vuodessa."""
    flows = [(date(2025, 1, 1), -1000.0), (date(2026, 1, 1), 1100.0)]
    assert abs(_xirr(flows) - 0.10) < 0.002


def test_xirr_vaatii_etumerkin_vaihdon(history):
    """Pelkistä talletuksista ilman arvoa ei voi laskea korkokantaa."""
    transactions = [tx(0, Kind.DEPOSIT, 1000.0)]
    rows = history({}, transactions, 5)
    for r in rows:
        r.cash = 0.0                                # keinotekoisesti nollattu
    assert Performance(rows).xirr() is None


def test_xirr_since_kasittelee_alkupaaoman_synteettisena_sijoituksena(history):
    """YTD-yhteenvedon XIRR: since-päivää edeltävä oma pääoma käsitellään
    kuin se olisi sijoitettu since-päivänä — sama periaate kuin period()in
    base_equityllä. Ei kassavirtoja since-päivän jälkeen, joten tulos on
    puhdas kahden pisteen XIRR (-1000 since-päivänä, +2000 lopussa)."""
    transactions = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"),
    ]
    rows = history({0: 100.0, 200: 100.0, 365: 200.0}, transactions, 365)
    perf = Performance(rows)
    since = DAY0 + timedelta(days=200)

    expected = _xirr([(since, -1000.0), (DAY0 + timedelta(days=365), 2000.0)])
    actual = perf.xirr(since)
    assert actual == pytest.approx(expected, abs=1e-6)


def test_xirr_since_alusta_tasmaa_ilman_since_parametria(history):
    """since=jakson oma alkupäivä antaa saman tuloksen kuin since=None, jos
    jakso kattaa koko historian (ei synteettistä alkusijoitusta kummassakaan,
    koska pääoma oli nolla ennen ensimmäistä tapahtumaa)."""
    transactions = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"),
        tx(100, Kind.DEPOSIT, 500.0),
    ]
    rows = history({0: 100.0, 100: 100.0, 200: 120.0}, transactions, 200)
    perf = Performance(rows)
    assert perf.xirr(DAY0) == pytest.approx(perf.xirr(), abs=1e-6)


def test_period_start_kaikki_koodit():
    as_of, alku = date(2024, 2, 29), date(2019, 5, 5)
    expect = {"1PV": date(2024, 2, 29), "1VK": date(2024, 2, 23),
              "2VK": date(2024, 2, 16), "1KK": date(2024, 1, 30),
              "3KK": date(2023, 11, 30), "6KK": date(2023, 8, 30),
              "YTD": date(2024, 1, 1), "1V": date(2023, 3, 1),
              "2V": date(2022, 3, 1), "5V": date(2019, 3, 1), "ALKU": alku}
    assert {c: period_start(c, as_of, alku) for c in expect} == expect
