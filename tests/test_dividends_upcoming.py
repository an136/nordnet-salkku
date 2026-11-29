"""Kuluvan vuoden Tuleva-sarake: osinko kohdistetaan vuoteen
irtoamispäivän mukaan kuten Mennyt.

* Irtoamis- ja maksupäivän välissä osinko ei saa kadota (ei Mennyt-riviä
  vielä, ja vuosiosingosta vähennetty jo irronnut osuus).
* Joulukuussa irtoava, tammikuussa maksettava osinko kuuluu irtoamisvuoden
  Tulevaan — maksun jälkeen se on saman vuoden Mennyt-sarakkeessa.
* Ei kahdesti: kun Nordnetin osinkorivi on olemassa, osinko on vain Mennyt.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest
from fakes import tx

from salkku.dividends import build_current_year_grid
from salkku.instruments import Instrument, Registry, Source
from salkku.models import Holding, Kind, Lot, PortfolioState, Position
from salkku.prices import PriceLookup
from salkku.pricestore import PriceStore

TICKER = "TEST.HE"
TULEVA = 3          # sarakeindeksi CURRENT_YEAR_COLS:ssa
MENNYT = 0
VUOSI = 4


def _setup(tmp_path, qty: float = 1000.0, lots: list[Lot] | None = None):
    registry = Registry(items={
        "ISIN1": Instrument("ISIN1", "Testi Oyj", TICKER, "EUR", Source.YAHOO),
    })
    store = PriceStore(tmp_path / "test.db")
    p = Position(key="ISIN1", name="Testi Oyj", isin="ISIN1", qty=qty,
                 lots=lots or [])
    return registry, store, p


def _grid(registry, store, p, transactions, as_of):
    fx = PriceLookup(registry, store, transactions, base_currency="EUR")
    state = PortfolioState(as_of=as_of, holdings=[Holding(position=p, price=20.0)])
    return build_current_year_grid(state, store, registry, fx, transactions, as_of)


def _dividend(day: date, amount: float):
    d = tx(0, Kind.DIVIDEND, amount, isin="ISIN1", security="Testi Oyj")
    return replace(d, date=day, booked=day)


# ------------------------------------- irtoamis- ja maksupäivän väli

def _irronnut_maksamatta(store):
    """Kerran vuodessa maksava: vuosiosinko 0,94 irtosi 20.3., maksu 27.3.
    Kurssihistoria kattaa koko vuoden, joten vähennys on käytössä."""
    store.upsert(TICKER, [(date(2025, 12, 30), 20.0), (date(2026, 3, 23), 20.0)])
    store.upsert_dividends(TICKER, [(date(2026, 3, 20), 0.94)])
    store.upsert_forward_dividend(
        TICKER, date(2026, 3, 20), date(2026, 3, 27), rate=0.94, last_value=None,
    )


def test_irronnut_maksamaton_osinko_on_tulevassa(tmp_path):
    """Ennen korjausta taulukko oli nollaa: Mennyt-riviä ei vielä ollut, ja
    loppuvuoden arvio vähensi jo irronneen osingon vuosiosingosta."""
    registry, store, p = _setup(tmp_path)
    _irronnut_maksamatta(store)

    grid = _grid(registry, store, p, [], date(2026, 3, 23))
    assert grid.row_labels == ["Testi Oyj", "Yhteensä"]
    assert grid.values[0][MENNYT] == 0.0
    assert grid.values[0][TULEVA] == pytest.approx(940.0)
    assert grid.values[0][VUOSI] == pytest.approx(940.0)
    store.close()


def test_maksettu_osinko_on_vain_mennyt(tmp_path):
    """Kun Nordnetin osinkorivi (kauppapäivä = irtoamispäivä) on tuotu,
    sama osinko ei saa enää näkyä Tulevassa."""
    registry, store, p = _setup(tmp_path)
    _irronnut_maksamatta(store)
    rows = [_dividend(date(2026, 3, 20), 940.0)]

    grid = _grid(registry, store, p, rows, date(2026, 3, 30))
    assert grid.values[0][MENNYT] == pytest.approx(940.0)
    assert grid.values[0][TULEVA] == 0.0
    assert grid.values[0][VUOSI] == pytest.approx(940.0)
    store.close()


def test_maksamaton_osinko_vain_irtoamispaivana_omistetuille(tmp_path):
    """Kuten Ledgerin eräkohdistus: irtoamispäivänä tai sen jälkeen ostettu
    erä ei ole oikeutettu osinkoon."""
    lots = [Lot(date(2025, 6, 1), 600.0, 15.0), Lot(date(2026, 3, 20), 400.0, 20.0)]
    registry, store, p = _setup(tmp_path, qty=1000.0, lots=lots)
    _irronnut_maksamatta(store)

    grid = _grid(registry, store, p, [], date(2026, 3, 23))
    assert grid.values[0][TULEVA] == pytest.approx(0.94 * 600)
    store.close()


def test_irronneen_maaraa_ei_arvata_vuosiosingosta(tmp_path):
    """Neljästi vuodessa maksava, jonka osinkohistoria ei vielä sisällä
    juuri irronnutta eikä Yahoo kerro lastDividendValueta: vuosiosinko 0,90
    ei ole yhden maksun määrä (~0,23). Ennen korjausta Tuleva oli 0,90 × kpl
    ja loppuvuoden arvio nollautui — nyt arviota ei tehdä."""
    registry, store, p = _setup(tmp_path, qty=100.0)
    store.upsert(TICKER, [(date(2025, 12, 30), 20.0), (date(2026, 3, 30), 20.0)])
    store.upsert_dividends(TICKER, [(date(2026, 1, 12), 0.22)])
    store.upsert_forward_dividend(
        TICKER, date(2026, 3, 27), date(2026, 4, 3), rate=0.90, last_value=None,
    )

    grid = _grid(registry, store, p, [], date(2026, 3, 30))
    assert grid.row_labels == ["Yhteensä"]
    assert grid.values[-1][TULEVA] == 0.0
    store.close()


def test_useasti_maksava_saa_seka_maksamattoman_etta_loppuvuoden(tmp_path):
    """Neljästi vuodessa maksava (0,90/v) irtoamis- ja maksupäivän välissä:
    juuri irronnut 0,23 on maksamatta, loput 0,90 − 0,22 − 0,23 = 0,45
    irtoavat myöhemmin. Ei kahdesti: loppuvuoden arvio vähentää irronneen."""
    registry, store, p = _setup(tmp_path, qty=100.0)
    store.upsert(TICKER, [(date(2025, 12, 30), 20.0), (date(2026, 3, 30), 20.0)])
    store.upsert_dividends(TICKER, [(date(2026, 1, 12), 0.22),
                                    (date(2026, 3, 27), 0.23)])
    store.upsert_forward_dividend(
        TICKER, date(2026, 3, 27), date(2026, 4, 3), rate=0.90, last_value=0.23,
    )
    rows = [_dividend(date(2026, 1, 12), 22.0)]

    grid = _grid(registry, store, p, rows, date(2026, 3, 30))
    assert grid.values[0][MENNYT] == pytest.approx(22.0)
    assert grid.values[0][TULEVA] == pytest.approx(23.0 + 45.0)
    assert grid.values[0][VUOSI] == pytest.approx(90.0)
    store.close()


# ------------------------------------- joulukuun irtoaminen, tammikuun maksu

def _joulukuu(store):
    store.upsert_forward_dividend(
        TICKER, date(2026, 12, 28), date(2027, 1, 8), rate=1.0, last_value=1.0,
    )


def test_joulukuussa_irtoava_tammikuussa_maksettava_on_irtoamisvuoden_tulevassa(tmp_path):
    """Ennen korjausta Tuleva katsoi maksupäivää (ensi vuonna) ja pudotti
    osingon, vaikka maksun jälkeen se on tämän vuoden Mennyt-sarakkeessa."""
    registry, store, p = _setup(tmp_path, qty=100.0)
    _joulukuu(store)

    grid = _grid(registry, store, p, [], date(2026, 11, 6))
    assert grid.row_labels == ["Testi Oyj", "Yhteensä"]
    assert grid.values[0][TULEVA] == pytest.approx(100.0)
    store.close()


def test_joulukuun_osinko_irtoamisen_jalkeen_ennen_maksua(tmp_path):
    registry, store, p = _setup(tmp_path, qty=100.0)
    _joulukuu(store)
    store.upsert_dividends(TICKER, [(date(2026, 12, 28), 1.0)])

    grid = _grid(registry, store, p, [], date(2026, 12, 30))
    assert grid.values[0][TULEVA] == pytest.approx(100.0)
    store.close()


def test_edellisen_vuoden_osinko_ei_siirry_tammikuun_maksulla_uuteen_vuoteen(tmp_path):
    """Tammikuussa maksettava, joulukuussa irronnut osinko kuuluu edelliseen
    vuoteen — ennen korjausta maksupäivä nosti sen uuden vuoden Tulevaan."""
    registry, store, p = _setup(tmp_path, qty=100.0)
    _joulukuu(store)

    grid = _grid(registry, store, p, [], date(2027, 1, 5))
    assert grid.row_labels == ["Yhteensä"]
    store.close()


# ------------------------------------- ei kahdesti: loppuvuoden arvion varapolku

def test_kesken_vuotta_ostettu_maksamaton_osinko_ei_tuplaannu(tmp_path):
    """Kesken vuotta ostettu: kurssihistoria vasta ostopäivästä, joten
    loppuvuoden arvio ei voi vähentää vuosiosingosta vaan palaisi
    "seuraavaan maksuun" — joka on juuri irronnut ja jo kohdassa (1).
    Ennen korjausta Tuleva oli 1880."""
    lots = [Lot(date(2026, 2, 10), 1000.0, 20.0)]
    registry, store, p = _setup(tmp_path, qty=1000.0, lots=lots)
    store.upsert(TICKER, [(date(2026, 2, 3), 20.0), (date(2026, 3, 23), 20.0)])
    store.upsert_dividends(TICKER, [(date(2026, 3, 20), 0.94)])
    store.upsert_forward_dividend(
        TICKER, date(2026, 3, 20), date(2026, 3, 27), rate=0.94, last_value=0.94,
    )

    grid = _grid(registry, store, p, [], date(2026, 3, 23))
    assert grid.values[0][TULEVA] == pytest.approx(940.0)
    store.close()


def test_ilman_vuosiosinkoa_maksamaton_osinko_ei_tuplaannu(tmp_path):
    """Yahoo tietää vain lastDividendValuen (ei dividendRatea): varapolku
    palauttaisi saman juuri irronneen osingon toiseen kertaan."""
    registry, store, p = _setup(tmp_path)
    store.upsert(TICKER, [(date(2025, 12, 30), 20.0), (date(2026, 3, 23), 20.0)])
    store.upsert_dividends(TICKER, [(date(2026, 3, 20), 0.94)])
    store.upsert_forward_dividend(
        TICKER, date(2026, 3, 20), date(2026, 3, 27), rate=None, last_value=0.94,
    )

    grid = _grid(registry, store, p, [], date(2026, 3, 23))
    assert grid.values[0][TULEVA] == pytest.approx(940.0)
    store.close()


def test_osinkohistoria_jaljessa_ennusteesta_ei_tuplaannu(tmp_path):
    """Ennuste ja historia haetaan erikseen: ennuste kertoo jo irronneesta
    osingosta, mutta paikallisessa osinkohistoriassa sitä ei vielä ole.
    Vähennyksen pitää silti ottaa se huomioon."""
    registry, store, p = _setup(tmp_path)
    store.upsert(TICKER, [(date(2025, 12, 30), 20.0), (date(2026, 3, 19), 20.0)])
    store.upsert_forward_dividend(
        TICKER, date(2026, 3, 20), date(2026, 3, 27), rate=0.94, last_value=0.94,
    )

    grid = _grid(registry, store, p, [], date(2026, 3, 23))
    assert grid.values[0][TULEVA] == pytest.approx(940.0)
    store.close()


def test_maksettu_osinko_ei_palaa_tulevaan_varapolulla(tmp_path):
    """Nordnet-rivi on jo (Mennyt), mutta Yahoon maksupäivä on vielä edessä
    ja historia ei kata koko vuotta: varapolku ei saa lisätä samaa osinkoa
    Tulevaan."""
    lots = [Lot(date(2026, 2, 10), 1000.0, 20.0)]
    registry, store, p = _setup(tmp_path, qty=1000.0, lots=lots)
    store.upsert(TICKER, [(date(2026, 2, 3), 20.0), (date(2026, 3, 23), 20.0)])
    store.upsert_forward_dividend(
        TICKER, date(2026, 3, 20), date(2026, 3, 27), rate=0.94, last_value=0.94,
    )
    rows = [_dividend(date(2026, 3, 20), 940.0)]

    grid = _grid(registry, store, p, rows, date(2026, 3, 23))
    assert grid.values[0][MENNYT] == pytest.approx(940.0)
    assert grid.values[0][TULEVA] == 0.0
    store.close()


def test_useasti_maksava_historia_jaljessa(tmp_path):
    """Neljästi vuodessa maksava, juuri irronnut 0,23 puuttuu vielä
    historiasta: loppuvuosi = 0,90 − 0,22 − 0,23, ei 0,90 − 0,22."""
    registry, store, p = _setup(tmp_path, qty=100.0)
    store.upsert(TICKER, [(date(2025, 12, 30), 20.0), (date(2026, 3, 26), 20.0)])
    store.upsert_dividends(TICKER, [(date(2026, 1, 12), 0.22)])
    store.upsert_forward_dividend(
        TICKER, date(2026, 3, 27), date(2026, 4, 3), rate=0.90, last_value=0.23,
    )
    rows = [_dividend(date(2026, 1, 12), 22.0)]

    grid = _grid(registry, store, p, rows, date(2026, 3, 30))
    assert grid.values[0][TULEVA] == pytest.approx(23.0 + 45.0)
    assert grid.values[0][VUOSI] == pytest.approx(90.0)
    store.close()
