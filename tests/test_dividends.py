"""Osingot-näytön kaksi taulua: aiemmat vuodet vs. kuluvan vuoden
Mennyt/Tuleva/Yhteensä, ja bonusosakkeen osinkojen yhdistäminen
(``dividends_with``)."""

from __future__ import annotations

from datetime import date

import pytest
from fakes import DAY0, tx

from salkku import dividends
from salkku.dividends import (
    _remaining_per_share,
    build_current_year_grid,
    build_history_grid,
)
from salkku.instruments import Instrument, Registry, Source
from salkku.models import Holding, Kind, PortfolioState, Position
from salkku.prices import PriceLookup
from salkku.pricestore import PriceStore
from salkku.service import PortfolioService

AS_OF = date(2026, 8, 2)

MAIN = "FI0000000101"           # tavallinen osake
BONUS = "FI0000000102"          # eri ISIN, sama "yhtiö" osinkonäytössä


def _bonus_registry(**extra: Instrument) -> Registry:
    """Kartta, jossa bonusosakkeen osingot näytetään tavallisen osakkeen
    rivillä."""
    return _registry(**{
        MAIN: Instrument(MAIN, "Yhtiö Oyj", "YHTIO.HE", "EUR", Source.YAHOO),
        BONUS: Instrument(BONUS, "YHTIÖ OYJ BONUSOSAKE", None, "EUR",
                          Source.TRANSACTIONS, dividends_with=MAIN),
        **extra,
    })


def _registry(**instruments: Instrument) -> Registry:
    return Registry(items=instruments)


def _store(tmp_path) -> PriceStore:
    return PriceStore(tmp_path / "test.db")


def _fx(registry: Registry, store: PriceStore, transactions: list) -> PriceLookup:
    return PriceLookup(registry, store, transactions, base_currency="EUR")


def _state(holdings: list[Holding]) -> PortfolioState:
    return PortfolioState(as_of=AS_OF, holdings=holdings)


def _position(key: str, name: str, qty: float = 10.0) -> Position:
    return Position(key=key, name=name, isin=key, qty=qty)


# ------------------------------------------------------------ ylempi grid

def test_ylempi_grid_ei_sisalla_kuluvaa_vuotta():
    transactions = [
        tx(0, Kind.DIVIDEND, 10.0, isin="ISIN1", security="Testi Oyj"),
        tx(400, Kind.DIVIDEND, 12.0, isin="ISIN1", security="Testi Oyj"),  # 2025
    ]
    grid = build_history_grid(transactions, AS_OF, Registry())
    assert str(AS_OF.year) not in grid.col_labels


def test_ylempi_grid_ei_kaadu_kun_kaikki_kuluvalta_vuodelta():
    """Jos koko osinkohistoria on kuluvalta vuodelta, ei ole aiempaa dataa
    — yksi tyhjä edellisvuosisarake, ei rivejä, ei kaadu."""
    transactions = [
        tx(0, Kind.DIVIDEND, 10.0, isin="ISIN1", security="Testi Oyj",
           row_id="d1"),
    ]
    # Siirretään tapahtuma kuluvalle vuodelle suoraan.
    from dataclasses import replace
    transactions = [replace(t, date=AS_OF, booked=AS_OF) for t in transactions]

    grid = build_history_grid(transactions, AS_OF, Registry())
    year_cols = grid.col_labels[: len(grid.col_labels) - grid.n_meta_cols]
    assert year_cols == [str(AS_OF.year - 1)]         # yksi tyhjä edellisvuosisarake
    assert len(grid.row_labels) == grid.n_meta_rows    # ei yhtiörivejä


# --------------------------------------------------------- alempi grid

def test_mennyt_tulee_kuluvan_vuoden_tapahtumasta(tmp_path):
    from dataclasses import replace
    d = tx(0, Kind.DIVIDEND, 42.0, isin="ISIN1", security="Testi Oyj")
    d = replace(d, date=AS_OF, booked=AS_OF)

    registry = _registry(ISIN1=Instrument("ISIN1", "Testi Oyj", None, "EUR", Source.NONE))
    store = _store(tmp_path)
    fx = _fx(registry, store, [d])
    state = _state([])

    grid = build_current_year_grid(state, store, registry, fx, [d], AS_OF)
    assert grid.col_labels == [
        "Mennyt brutto", "Ennakonpidätys", "Mennyt netto", "Tuleva (loppuvuosi)",
        "Vuosi yhteensä", "Kaikki vuodet brutto", "Kaikki vuodet netto",
    ]
    assert grid.row_labels == ["Testi Oyj", "Yhteensä"]
    assert grid.values[0] == [42.0, 0.0, 42.0, 0.0, 42.0, 42.0, 42.0]
    assert grid.values[1] == [42.0, 0.0, 42.0, 0.0, 42.0, 42.0, 42.0]
    store.close()


def test_tuleva_kaytta_last_dividend_valuea_ensisijaisesti(tmp_path):
    registry = _registry(ISIN1=Instrument("ISIN1", "Testi Oyj", "TEST.HE", "EUR", Source.YAHOO))
    store = _store(tmp_path)
    fx = _fx(registry, store, [])
    p = _position("ISIN1", "Testi Oyj", qty=10.0)
    state = _state([Holding(position=p, price=100.0)])

    pay_date = AS_OF.replace(month=12, day=1)
    store.upsert_forward_dividend("TEST.HE", None, pay_date, rate=2.0, last_value=1.5)

    grid = build_current_year_grid(state, store, registry, fx, [], AS_OF)
    # last_value (1.5) * qty (10) = 15.0, ei rate (2.0) * 10 = 20.0
    assert grid.row_labels == ["Testi Oyj", "Yhteensä"]
    # Tuleva mukana bruttosummissa, ei nettosarakkeissa.
    assert grid.values[0] == [0.0, 0.0, 0.0, 15.0, 15.0, 15.0, 0.0]
    store.close()


def test_tuleva_kayttaa_ratea_kun_last_value_puuttuu(tmp_path):
    registry = _registry(ISIN1=Instrument("ISIN1", "Testi Oyj", "TEST.HE", "EUR", Source.YAHOO))
    store = _store(tmp_path)
    fx = _fx(registry, store, [])
    p = _position("ISIN1", "Testi Oyj", qty=10.0)
    state = _state([Holding(position=p, price=100.0)])

    pay_date = AS_OF.replace(month=12, day=1)
    store.upsert_forward_dividend("TEST.HE", None, pay_date, rate=2.0, last_value=None)

    grid = build_current_year_grid(state, store, registry, fx, [], AS_OF)
    assert grid.values[0] == [0.0, 0.0, 0.0, 20.0, 20.0, 20.0, 0.0]
    store.close()


def test_tuleva_jaa_pois_kun_maksupaiva_on_jo_mennyt(tmp_path):
    registry = _registry(ISIN1=Instrument("ISIN1", "Testi Oyj", "TEST.HE", "EUR", Source.YAHOO))
    store = _store(tmp_path)
    fx = _fx(registry, store, [])
    p = _position("ISIN1", "Testi Oyj", qty=10.0)
    state = _state([Holding(position=p, price=100.0)])

    past = AS_OF.replace(month=3, day=1)
    store.upsert_forward_dividend("TEST.HE", None, past, rate=2.0, last_value=1.5)

    grid = build_current_year_grid(state, store, registry, fx, [], AS_OF)
    assert grid.row_labels == ["Yhteensä"]     # ei rivejä: mennyt=0, tuleva=0
    store.close()


def test_tuleva_jaa_pois_kun_maksupaiva_on_ensi_vuonna(tmp_path):
    registry = _registry(ISIN1=Instrument("ISIN1", "Testi Oyj", "TEST.HE", "EUR", Source.YAHOO))
    store = _store(tmp_path)
    fx = _fx(registry, store, [])
    p = _position("ISIN1", "Testi Oyj", qty=10.0)
    state = _state([Holding(position=p, price=100.0)])

    next_year = date(AS_OF.year + 1, 3, 1)
    store.upsert_forward_dividend("TEST.HE", None, next_year, rate=2.0, last_value=1.5)

    grid = build_current_year_grid(state, store, registry, fx, [], AS_OF)
    assert grid.row_labels == ["Yhteensä"]
    store.close()


def test_uusi_omistus_ilman_osinkotapahtumaa_saa_jarkevan_nimen(tmp_path):
    """Nykyinen omistus jolla on vain Tuleva-arvo (ei vielä yhtään
    toteutunutta osinkotapahtumaa) saa nimensä Position.namesta."""
    registry = _registry(ISIN1=Instrument("ISIN1", "Uusi Sijoitus Oyj", "NEW.HE", "EUR", Source.YAHOO))
    store = _store(tmp_path)
    fx = _fx(registry, store, [])
    p = _position("ISIN1", "Uusi Sijoitus Oyj", qty=5.0)
    state = _state([Holding(position=p, price=50.0)])

    pay_date = AS_OF.replace(month=12, day=1)
    store.upsert_forward_dividend("NEW.HE", None, pay_date, rate=1.0, last_value=1.0)

    grid = build_current_year_grid(state, store, registry, fx, [], AS_OF)
    assert grid.row_labels == ["Uusi Sijoitus Oyj", "Yhteensä"]
    store.close()


# -------------------------------------- loppuvuoden osinko per osake (arvio)

def _kesko(store: PriceStore, ex_days: list[tuple[date, float]]) -> None:
    """Kesko-tyylinen neljästi vuodessa maksava tunnus: kurssihistoria
    kattaa koko vuoden (first_day <= 1.1.), osingot annettuina."""
    store.upsert("KESKOB.HE", [(date(2025, 12, 30), 21.0), (AS_OF, 21.6)])
    store.upsert_dividends("KESKOB.HE", ex_days)


def test_loppuvuoden_arvio_vahentaa_jo_irronneet_osingot(tmp_path):
    """Neljästi vuodessa maksava: vuosiosinko 0,90, tänä vuonna irronnut jo
    0,67 -> loppuvuodelle jää 0,23. Aiempi toteutus käytti pelkkää
    lastDividendValueta (0,22) riippumatta siitä montako maksua on jäljellä."""
    store = _store(tmp_path)
    _kesko(store, [(date(AS_OF.year, 1, 12), 0.22),
                   (date(AS_OF.year, 3, 27), 0.23),
                   (date(AS_OF.year, 7, 15), 0.22)])

    jaljella = _remaining_per_share(store, "KESKOB.HE", 0.90, 0.22, AS_OF)
    assert jaljella == pytest.approx(0.23)
    store.close()


def test_alkuvuodesta_loppuvuoden_arvio_kattaa_kaikki_jaljella_olevat(tmp_path):
    """Juuri se tapaus jonka vanha toteutus laski väärin: tammikuussa Keskolla
    on kolme maksua jäljellä (~0,68), ei yksi (0,22)."""
    store = _store(tmp_path)
    tammikuu = date(AS_OF.year, 1, 15)
    _kesko(store, [(date(AS_OF.year, 1, 12), 0.22)])

    jaljella = _remaining_per_share(store, "KESKOB.HE", 0.90, 0.22, tammikuu)
    assert jaljella == pytest.approx(0.68)
    assert jaljella > 0.22                     # ei enää yhden maksun varassa
    store.close()


def test_kesken_vuotta_ostettu_palaa_yhden_maksun_arvioon(tmp_path):
    """Jos kurssihistoria (ja siten osinkohistoria) alkaa vasta kesken vuoden,
    alkuvuoden maksuja ei tiedetä — vähennys yliarvioisi loppuvuoden, joten
    palataan lastDividendValueen."""
    store = _store(tmp_path)
    store.upsert("KESKOB.HE", [(date(AS_OF.year, 6, 1), 21.0)])
    store.upsert_dividends("KESKOB.HE", [(date(AS_OF.year, 7, 15), 0.22)])

    assert _remaining_per_share(store, "KESKOB.HE", 0.90, 0.22, AS_OF) == pytest.approx(0.22)
    store.close()


def test_ilman_vuosiosinkoa_kaytetaan_viimeisinta_maksua(tmp_path):
    store = _store(tmp_path)
    assert _remaining_per_share(store, "X.HE", None, 0.55, AS_OF) == pytest.approx(0.55)
    store.close()


def test_jo_maksettu_koko_vuosiosinko_ei_tuota_negatiivista(tmp_path):
    store = _store(tmp_path)
    _kesko(store, [(date(AS_OF.year, 3, 1), 1.20)])       # enemmän kuin rate
    assert _remaining_per_share(store, "KESKOB.HE", 0.90, 0.22, AS_OF) == 0.0
    store.close()


def test_tuleva_sarake_kayttaa_loppuvuoden_arviota(tmp_path):
    """Päästä päähän: neljästi vuodessa maksava yhtiö, jolla on vielä kaksi
    maksua jäljellä, näkyy Tuleva-sarakkeessa täytenä jäännöksenä."""
    registry = _registry(ISIN1=Instrument("ISIN1", "Kesko B", "KESKOB.HE", "EUR", Source.YAHOO))
    store = _store(tmp_path)
    _kesko(store, [(date(AS_OF.year, 1, 12), 0.22)])
    store.upsert_forward_dividend(
        "KESKOB.HE", date(AS_OF.year, 10, 14), None, rate=0.90, last_value=0.22,
    )
    fx = _fx(registry, store, [])
    state = _state([Holding(position=_position("ISIN1", "Kesko B", qty=60.0), price=21.6)])

    grid = build_current_year_grid(state, store, registry, fx, [], AS_OF)
    # 0,90 − 0,22 = 0,68 €/kpl × 60 kpl = 40,80 € (ei 0,22 × 60 = 13,20 €).
    assert grid.values[0][3] == pytest.approx(40.80)
    store.close()


# ---------------------------------------------- bonusosakkeen yhdistäminen

def test_bonusosake_yhdistyy_yhdeksi_riviksi_ylemmassa_gridissa():
    transactions = [
        # Bonusosakkeen rivi ensin: kohteen nimi kartasta voittaa silti.
        tx(0, Kind.DIVIDEND, 5.0, isin=BONUS, security="YHTIÖ OYJ BONUSOSAKE"),
        tx(1, Kind.DIVIDEND, 10.0, isin=MAIN, security="Yhtiö Oyj"),
    ]
    grid = build_history_grid(transactions, AS_OF, _bonus_registry())
    rows = [n for n in grid.row_labels if "Yhtiö" in n or "YHTIÖ" in n]
    assert rows == ["Yhtiö Oyj"]
    idx = grid.row_labels.index("Yhtiö Oyj")
    assert grid.values[idx][0] == 15.0     # molemmat summattu samalle riville


def test_ilman_dividends_with_bonusosake_on_oma_rivinsa():
    transactions = [
        tx(0, Kind.DIVIDEND, 10.0, isin=MAIN, security="Yhtiö Oyj"),
        tx(1, Kind.DIVIDEND, 5.0, isin=BONUS, security="YHTIÖ OYJ BONUSOSAKE"),
    ]
    grid = build_history_grid(transactions, AS_OF, Registry())
    assert "Yhtiö Oyj" in grid.row_labels
    assert "YHTIÖ OYJ BONUSOSAKE" in grid.row_labels


def test_bonusosake_yhdistyy_yhdeksi_riviksi_mennyt_sarakkeessa(tmp_path):
    from dataclasses import replace
    d1 = replace(tx(0, Kind.DIVIDEND, 10.0, isin=MAIN, security="Yhtiö Oyj"),
                  date=AS_OF, booked=AS_OF)
    d2 = replace(tx(1, Kind.DIVIDEND, 5.0, isin=BONUS,
                     security="YHTIÖ OYJ BONUSOSAKE"),
                  date=AS_OF, booked=AS_OF)

    registry = _bonus_registry()
    store = _store(tmp_path)
    fx = _fx(registry, store, [d1, d2])
    state = _state([])

    grid = build_current_year_grid(state, store, registry, fx, [d1, d2], AS_OF)
    assert grid.row_labels == ["Yhtiö Oyj", "Yhteensä"]
    assert grid.values[0][0] == 15.0
    store.close()


# ------------------------------------- pidätys, netto ja koko historia

def test_kuluvan_vuoden_pidatys_netto_ja_koko_historia(tmp_path):
    """Mennyt saa pidätyksen ja neton, Tuleva ei (pidätystä ei tiedetä).
    Kaikki vuodet brutto = maksetut + Tuleva, netto = vain maksetut. Yhtiö,
    jolta ei tänä vuonna tule osinkoa, menee Muut-riville."""
    from dataclasses import replace

    def on(t, d):
        return replace(t, date=d, booked=d)

    viime = date(AS_OF.year - 1, 4, 1)
    tana = date(AS_OF.year, 4, 1)
    rows = [
        on(tx(0, Kind.DIVIDEND, 100.0, isin="ISIN1", security="Testi Oyj"), viime),
        on(tx(1, Kind.TAX, -25.50, isin="ISIN1", security="Testi Oyj"), viime),
        on(tx(2, Kind.DIVIDEND, 50.0, isin="ISIN1", security="Testi Oyj"), tana),
        on(tx(3, Kind.TAX, -12.75, isin="ISIN1", security="Testi Oyj"), tana),
        on(tx(4, Kind.DIVIDEND, 30.0, isin="ISIN2", security="Myyty Oyj"), viime),
        on(tx(5, Kind.TAX, -7.65, isin="ISIN2", security="Myyty Oyj"), viime),
    ]
    registry = _registry(ISIN1=Instrument("ISIN1", "Testi Oyj", "TEST.HE", "EUR", Source.YAHOO))
    store = _store(tmp_path)
    store.upsert_forward_dividend("TEST.HE", None, AS_OF.replace(month=12, day=1),
                                  rate=None, last_value=1.0)
    fx = _fx(registry, store, rows)
    state = _state([Holding(position=_position("ISIN1", "Testi Oyj", qty=10.0), price=20.0)])

    grid = build_current_year_grid(state, store, registry, fx, rows, AS_OF)
    assert grid.row_labels == ["Testi Oyj", "Muut yhtiöt (aiemmat vuodet)", "Yhteensä"]
    # Erotinviiva koko historian sarakkeiden eteen.
    assert [grid.col_labels[c] for c in grid.group_starts] == ["Kaikki vuodet brutto"]
    approx = pytest.approx
    assert grid.values[0] == approx([50.0, 12.75, 37.25, 10.0, 60.0, 160.0, 111.75])
    assert grid.values[1][:5] == [None] * 5
    assert grid.values[1][5:] == approx([30.0, 22.35])
    assert grid.values[2] == approx([50.0, 12.75, 37.25, 10.0, 60.0, 190.0, 134.10])
    store.close()


def test_ylempi_grid_ohittaa_vuodet_ilman_osinkoja():
    """Ei saraketta vuodelle, jolta ei tullut osinkoja; vuosi kerrotaan
    otsikossa (Grid.empty_years)."""
    y0 = DAY0.year
    transactions = [
        tx(0, Kind.DIVIDEND, 10.0, isin="ISIN1", security="Testi Oyj", row_id="a"),
        tx(800, Kind.DIVIDEND, 12.0, isin="ISIN1", security="Testi Oyj", row_id="b"),
    ]
    last = transactions[-1].date.year
    as_of = transactions[-1].date.replace(year=last + 1)
    grid = build_history_grid(transactions, as_of, Registry())
    year_cols = grid.col_labels[: len(grid.col_labels) - grid.n_meta_cols]
    assert year_cols == [str(y0), str(last)]
    assert grid.empty_years == tuple(range(y0 + 1, last))
    assert grid.values[-3][:2] == [10.0, 12.0]          # Yhteensä-rivi


def test_salkun_vuosi_ennen_ensimmaista_osinkoa_on_tyhja():
    """Salkku alkoi vuotta ennen ensimmäistä osinkoa: vuosi mainitaan."""
    transactions = [
        tx(0, Kind.DEPOSIT, 100.0, row_id="t"),
        tx(400, Kind.DIVIDEND, 12.0, isin="ISIN1", security="Testi Oyj", row_id="b"),
    ]
    y_div = transactions[-1].date.year
    grid = build_history_grid(transactions, transactions[-1].date.replace(year=y_div + 1), Registry())
    assert grid.col_labels[0] == str(y_div)
    assert grid.empty_years == tuple(range(DAY0.year, y_div))


def test_otsikko_mainitsee_tyhjat_vuodet():
    from salkku.ui.dividends_page import _no_dividend_years
    assert _no_dividend_years(()) == ""
    assert _no_dividend_years((2021,)) == " · ei osinkoja vuonna 2021"
    assert _no_dividend_years((2021, 2025)) == " · ei osinkoja vuosina 2021 ja 2025"
    assert _no_dividend_years((2019, 2021, 2025)) == (
        " · ei osinkoja vuosina 2019, 2021 ja 2025")


def test_osinkojen_kuluva_vuosi_on_kalenterivuosi(monkeypatch):
    seen = []
    monkeypatch.setattr(dividends, "build_history_grid",
                        lambda txs, as_of, reg: seen.append(("h", as_of)) or "H")
    monkeypatch.setattr(dividends, "build_current_year_grid",
                        lambda state, store, reg, fx, txs, as_of, forward:
                        seen.append(("c", as_of)) or "C")
    svc = object.__new__(PortfolioService)
    svc.transactions, svc.store, svc.registry = [], None, None

    class _State:
        as_of = date(2027, 1, 2)
        price_asof = date(2026, 12, 31)            # vuoden ensimmäistä päätöstä ei vielä

    assert svc._dividend_tables(_State(), object(), object()) == ("H", "C")
    assert seen == [("h", date(2027, 1, 2)), ("c", date(2027, 1, 2))]
