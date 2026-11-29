"""Omistusnäkymän jaksotuotto: siirrot, vaihdot ja lisäosakkeet."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from fakes import DAY0, tx

from salkku import holding
from salkku.engine import build_state
from salkku.instruments import Instrument, Registry, Source
from salkku.models import Kind, Transaction
from salkku.prices import PriceLookup
from salkku.service import performance_for


def _d(n: int):
    return DAY0 + timedelta(days=n)


def _tx(row_id, day, kind, key, qty=0.0, price=0.0, amount=0.0, raw="", text="",
        exchange=False):
    return Transaction(
        row_id=str(row_id), date=_d(day), booked=_d(day), kind=kind,
        raw_type=raw or kind.value, security=key, isin=key, qty=qty, price=price,
        fees=0.0, amount=amount, total_qty=0.0, saldo=0.0, text=text,
        exchange=exchange)


def _registry():
    return Registry(items={
        "OLD": Instrument("OLD", "Vanha Oyj", "OLD.HE", "EUR", Source.YAHOO),
        "NEW": Instrument("NEW", "Uusi Oyj", "NEW.HE", "EUR", Source.YAHOO),
    })


def _rows(store, txs, key, last_day):
    """(jaksorivit koodin mukaan, tila) arvopaperille ``key``."""
    registry = _registry()
    state = build_state(txs, registry, store, DAY0, _d(last_day))
    prices = PriceLookup(registry, store, txs)
    held = next((h for h in state.holdings if h.position.key == key), None)
    rows = holding.period_rows(state, performance_for(state), prices, key, held)
    return {r.code: r for r in rows}, state


def _registry_fi():
    return Registry(items={
        "FI1": Instrument("FI1", "Hel Oyj", "HEL.HE", "EUR", Source.YAHOO),
        "FI2": Instrument("FI2", "Uusi Oyj", "UUSI.HE", "EUR", Source.YAHOO),
    })


def _trade(day, kind, key, qty, price, n=0):
    sign = -1 if kind is Kind.BUY else 1
    return tx(day, kind, sign * qty * price, qty=qty, price=price, isin=key,
              security=key, row_id=f"{day:03d}{kind.name}{key}{n}")


def _rows_fi(store, txs, key, last_day):
    registry = _registry_fi()
    state = build_state(txs, registry, store, DAY0, _d(last_day))
    prices = PriceLookup(registry, store, txs)
    held = next((h for h in state.holdings if h.position.key == key), None)
    rows = holding.period_rows(state, performance_for(state), prices, key, held)
    return {r.code: r for r in rows}, state


def test_tilille_siirretty_arvopaperi_ei_ole_jakson_tuottoa(store):
    """AP PANO 1000 kpl kurssilla 10 €: salkun tuotto on 0 €, ja sama luku
    näkyy omistusnäkymän jaksoilla (siirron arvo on jakson osto)."""
    store.upsert("OLD.HE", [(_d(i), 10.0) for i in range(0, 21)])
    txs = [_tx(1, 1, Kind.DEPOSIT, "", amount=100.0),
           _tx(2, 10, Kind.SEC_IN, "OLD", qty=1000, raw="AP PANO")]
    rows, state = _rows(store, txs, "OLD", 20)

    assert state.profit == pytest.approx(0.0)
    assert state.transfer_flows == [("OLD", _d(10), pytest.approx(10000.0))]
    alku = rows["ALKU"]
    assert alku.buys == pytest.approx(10000.0)
    assert alku.profit == pytest.approx(0.0)
    assert alku.profit_pct == pytest.approx(0.0)


def test_tililta_siirretty_arvopaperi_nayttaa_vain_kurssimuutoksen(store):
    """Osto 100 kpl à 10 €, AP OTTO kurssilla 12 €: jakson tuotto on
    kurssinousu 200 €, ei koko arvon menetys."""
    store.upsert("OLD.HE", [(_d(i), 10.0 if i < 5 else 12.0) for i in range(0, 21)])
    txs = [_tx(1, 1, Kind.DEPOSIT, "", amount=1000.0),
           _tx(2, 1, Kind.BUY, "OLD", qty=100, price=10, amount=-1000.0),
           _tx(3, 10, Kind.SEC_OUT, "OLD", qty=100, raw="AP OTTO")]
    registry = _registry()
    state = build_state(txs, registry, store, DAY0, _d(20))
    prices = PriceLookup(registry, store, txs)
    rows = {r.code: r for r in holding.period_rows(
        state, performance_for(state), prices, "OLD", None)}

    alku = rows["ALKU"]
    assert alku.sells == pytest.approx(1200.0)
    assert alku.profit == pytest.approx(200.0)
    # Sama tulos kuin salkun laskennassa (Yhteenvedon Muut erät).
    assert sum(v for _day, v in state.transfer_events) == pytest.approx(200.0)


def test_arvopaperin_vaihto_jakaa_tuoton_vanhalle_ja_uudelle(store):
    """Vanha osake (osto 1000 €) vaihdetaan uuteen päivänä, jona vanhan arvo
    on 1200 €; uusi nousee 1500 €:oon. Vanhan jaksotuotto on +200 € ja uuden
    +300 € — yhteensä salkun tuotto 500 €."""
    store.upsert("OLD.HE", [(_d(i), 10.0 if i < 5 else 12.0) for i in range(0, 11)])
    store.upsert("NEW.HE", [(_d(i), 6.0 if i < 15 else 7.5) for i in range(10, 21)])
    txs = [_tx(1, 1, Kind.DEPOSIT, "", amount=1000.0),
           _tx(2, 1, Kind.BUY, "OLD", qty=100, price=10, amount=-1000.0),
           _tx(3, 10, Kind.SEC_OUT, "OLD", qty=100, raw="VAIHTO AP-OTTO",
               text="FUUSIO", exchange=True),
           _tx(4, 10, Kind.SEC_IN, "NEW", qty=200, raw="VAIHTO AP-JÄTTÖ",
               text="FUUSIO", exchange=True)]
    registry = _registry()
    state = build_state(txs, registry, store, DAY0, _d(20))
    prices = PriceLookup(registry, store, txs)
    perf = performance_for(state)
    new_holding = next(h for h in state.holdings if h.position.key == "NEW")
    # Vanha positio on poistunut vaihdossa (ei myyntiä eikä osinkoja), joten
    # sen rivit lasketaan tapahtumista ilman omistusriviä.
    old = {r.code: r for r in holding.period_rows(state, perf, prices, "OLD", None)}
    new = {r.code: r for r in holding.period_rows(state, perf, prices, "NEW", new_holding)}

    assert state.profit == pytest.approx(500.0)
    assert old["ALKU"].profit == pytest.approx(200.0)
    assert new["ALKU"].profit == pytest.approx(300.0)
    # Hankintameno siirtyy vaihdossa ennallaan: avoin tuotto on koko 500 €.
    assert new_holding.gain == pytest.approx(500.0)


def test_lisaosakkeet_ovat_yha_jakson_tuottoa(store):
    """Lisäosakejako (BONUS SHARE DELIVERY) ei ole siirto: sen arvo on
    omistuksen tuottoa eikä jakson osto."""
    store.upsert("OLD.HE", [(_d(i), 10.0) for i in range(0, 21)])
    txs = [_tx(1, 1, Kind.DEPOSIT, "", amount=1000.0),
           _tx(2, 1, Kind.BUY, "OLD", qty=100, price=10, amount=-1000.0),
           _tx(3, 10, Kind.SEC_IN, "OLD", qty=10, raw="JÄTTÖ SIIRTO",
               text="BONUS SHARE DELIVERY 10:1")]
    rows, state = _rows(store, txs, "OLD", 20)

    assert state.transfer_flows == []
    assert rows["ALKU"].buys == pytest.approx(1000.0)
    assert rows["ALKU"].profit == pytest.approx(100.0)


def test_vaihto_jaksotuotossa_kuten_paivan_muutoksessa(store):
    """FI1 nousee vaihtopäivänä 10 → 12 € ja vaihdetaan FI2:ksi: nousu
    (+200 €) on FI1:n tuottoa ja FI2 saa vaihdossa 1 200 €."""
    store.upsert("HEL.HE", [(_d(0), 10.0), (_d(1), 10.0), (_d(2), 12.0)])
    store.upsert("UUSI.HE", [(_d(0), 20.0), (_d(1), 20.0), (_d(2), 24.0)])

    def swap(kind, key, qty):
        return replace(tx(2, kind, 0.0, qty=qty, isin=key, security=key,
                          row_id=f"002{kind.name}{key}"), exchange=True, text="VAIHTO")

    txs = [tx(0, Kind.DEPOSIT, 1000.0), _trade(0, Kind.BUY, "FI1", 100, 10),
           swap(Kind.SEC_OUT, "FI1", 100), swap(Kind.SEC_IN, "FI2", 50)]
    old, state = _rows_fi(store, txs, "FI1", 2)
    new, _ = _rows_fi(store, txs, "FI2", 2)
    o, n = old["ALKU"], new["ALKU"]
    assert (o.start_value, o.buys, o.sells, o.end_value) == \
        (0.0, pytest.approx(1000.0), pytest.approx(1200.0), 0.0)
    assert o.profit == pytest.approx(200.0)
    assert (n.buys, n.sells, n.end_value) == \
        (pytest.approx(1200.0), 0.0, pytest.approx(1200.0))
    assert n.profit == pytest.approx(0.0)
    # Sama jako kuin päivän muutoksessa.
    assert state.day.by_key["FI1"] == pytest.approx(200.0)
    assert state.day.by_key["FI2"] == pytest.approx(0.0)


def test_jakson_alkuarvo_aikasarjan_tilasta(store):
    """1 vk -jakson alkuarvo on vertailupäivän tila aikasarjasta ja ostot
    jakson päivien kaupoista; vasta jaksolla ostetulla paperillakin on
    kurssimuutos."""
    store.upsert("HEL.HE", [(_d(i), 10.0 + i) for i in range(15)])
    store.upsert("UUSI.HE", [(_d(i), 20.0) for i in range(12)] + [(_d(12), 22.0),
                                                                    (_d(13), 22.0),
                                                                    (_d(14), 22.0)])
    txs = [tx(0, Kind.DEPOSIT, 5000.0), _trade(0, Kind.BUY, "FI1", 10, 10),
           _trade(10, Kind.BUY, "FI1", 5, 20), _trade(10, Kind.BUY, "FI2", 10, 20)]
    rows, state = _rows_fi(store, txs, "FI1", 14)
    w = rows["1VK"]
    assert w.base_day == _d(7)
    assert w.start_value == pytest.approx(10 * 17.0)
    assert w.buys == pytest.approx(100.0) and w.sells == 0.0
    assert w.end_value == pytest.approx(15 * 24.0)
    assert w.profit == pytest.approx(15 * 24.0 - 170.0 - 100.0)
    fi2, _ = _rows_fi(store, txs, "FI2", 14)
    assert fi2["1VK"].start_value == 0.0
    assert fi2["1VK"].price_change == pytest.approx(0.1)
    assert fi2["1VK"].profit == pytest.approx(20.0)


def test_osingot_brutto_ja_saman_paivan_kaupat_erikseen(store):
    """Päivän kaupat pitävät ostot, myynnit, osingot ja pidätykset erillään:
    jaksotuoton osingot ovat brutto, päivän muutos käyttää nettoa."""
    store.upsert("HEL.HE", [(_d(i), 10.0) for i in range(4)])
    txs = [tx(0, Kind.DEPOSIT, 2000.0), _trade(0, Kind.BUY, "FI1", 100, 10),
           _trade(2, Kind.BUY, "FI1", 10, 10, 1), _trade(2, Kind.SELL, "FI1", 20, 11, 2),
           tx(2, Kind.DIVIDEND, 50.0, qty=100, isin="FI1", security="FI1", row_id="d"),
           tx(2, Kind.TAX, -15.0, isin="FI1", security="FI1", row_id="t")]
    rows, state = _rows_fi(store, txs, "FI1", 3)
    day2 = next(s for s in state.history if s.day == _d(2)).trades["FI1"]
    assert day2 == (pytest.approx(100.0), pytest.approx(220.0),
                    pytest.approx(50.0), pytest.approx(-15.0))
    assert day2.net_buys == pytest.approx(-120.0)
    assert day2.income == pytest.approx(35.0)
    a = rows["ALKU"]
    assert (a.buys, a.sells, a.dividends) == \
        (pytest.approx(1100.0), pytest.approx(220.0), pytest.approx(50.0))
    assert a.profit == pytest.approx(90 * 10.0 - 1100.0 + 220.0 + 50.0)
