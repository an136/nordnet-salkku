"""Kirjanpito: arvopaperien vaihdot, fuusiot, jakautumiset ja
ylimyynti."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest
from fakes import DAY0, tx

from salkku.ledger import Ledger
from salkku.models import Kind, Transaction, held_after


def _d(n: int) -> date:
    return DAY0 + timedelta(days=n)


def _swap(kind: Kind, isin: str, qty: float, row_id: str):
    return replace(tx(10, kind, 0.0, qty=qty, isin=isin, security=isin, row_id=row_id),
                   exchange=True, text="A -> B YHDISTELY")


def _tx(row_id, day, kind, key, qty=0.0, price=0.0, amount=0.0, raw="", text="",
        exchange=False):
    return Transaction(
        row_id=str(row_id), date=_d(day), booked=_d(day), kind=kind,
        raw_type=raw or kind.value, security=key, isin=key, qty=qty, price=price,
        fees=0.0, amount=amount, total_qty=0.0, saldo=0.0, text=text,
        exchange=exchange)


@pytest.mark.parametrize("order", ["out_first", "in_first"])
def test_sama_vaihto_kahtena_rivina_sailyttaa_hankintamenon(order):
    """Ennen: toinen saman päivän ja tekstin puolikas korvasi ensimmäisen,
    ja sen erien hankintameno katosi."""
    outs = [_swap(Kind.SEC_OUT, "A", 50, "1"), _swap(Kind.SEC_OUT, "A", 50, "2")]
    ins = [_swap(Kind.SEC_IN, "B", 50, "3"), _swap(Kind.SEC_IN, "B", 50, "4")]
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=100, price=10.0, isin="A", security="A"))
    for t in (outs + ins if order == "out_first" else ins + outs):
        ledger.apply(t)

    b = ledger.positions["B"]
    assert b.qty == pytest.approx(100)
    assert b.fifo_cost == pytest.approx(1000.0)
    assert sum(lot.qty for lot in b.lots) == pytest.approx(100)
    assert ledger.unmatched_exchanges() == []


def test_kaksi_ulosottoa_yhdeksi_sailyttaa_hankintamenon():
    """Ennen: toinen ulosotto jäi parittomaksi ja sen hankintameno katosi.
    A 100 kpl (1 000 €) kahtena rivinä -> B 50 kpl: hankintameno 1 000 €."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=100, price=10.0, isin="A", security="A"))
    ledger.apply(_swap(Kind.SEC_OUT, "A", 50, "1"))
    ledger.apply(_swap(Kind.SEC_OUT, "A", 50, "2"))
    ledger.apply(_swap(Kind.SEC_IN, "B", 50, "3"))
    assert ledger.unmatched_exchanges() == []
    b = ledger.positions["B"]
    assert b.qty == pytest.approx(50)
    assert b.fifo_cost == pytest.approx(1000.0)
    assert sum(lot.qty for lot in b.lots) == pytest.approx(50)


def test_fuusio_ja_saman_paivan_myynti():
    """Fuusiossa saadun osakkeen myynti samana päivänä käyttää jo jaettuja
    eriä. A 100 kpl (1 000 €) + C 50 kpl (1 000 €) -> B 100 kpl (2 000 €);
    myynti 50 × 20 € = 1 000 €, hankintameno 1 000 €: realisoitunut 0 €."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=100, price=10.0, isin="A", security="A"))
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=50, price=20.0, isin="C", security="C"))
    ledger.apply(_swap(Kind.SEC_OUT, "A", 100, "1"))
    ledger.apply(_swap(Kind.SEC_IN, "B", 100, "2"))
    ledger.apply(_swap(Kind.SEC_OUT, "C", 50, "3"))
    ledger.apply(tx(10, Kind.SELL, 1000.0, qty=50, price=20.0, isin="B", security="B",
                    row_id="4"))
    assert ledger.unmatched_exchanges() == []
    b = ledger.positions["B"]
    assert b.qty == pytest.approx(50)
    assert sum(lot.qty for lot in b.lots) == pytest.approx(50)
    assert b.fifo_cost == pytest.approx(1000.0)
    assert b.realized == pytest.approx(0.0)


def test_jakautuminen_sama_paperi_kahtena_rivina():
    """A 100 × 10 € = 1 000 € -> B 30 + 20 kpl à 10 € (500 €) ja C 20 kpl
    à 25 € (500 €). Ennen: B oli sekä ensimmäinen vastaanottaja että toinen
    rivi, ja sen siirtoarvosta vähennettiin koko arvo kahdesti (B −500 €)."""

    class Prices:
        px = {"A": 10.0, "B": 10.0, "C": 25.0}

        def price(self, key, day):
            return self.px.get(key)

        def price_date(self, key, day):
            return day

        def is_estimated(self, key, day=None):
            return False

        def has_market(self, key):
            return True

        @property
        def closes(self):
            return self

    def split(kind, key, qty, row_id):
        return replace(tx(10, kind, 0.0, qty=qty, isin=key, security=key, row_id=row_id),
                       exchange=True, text="JAKAUTUMINEN")

    ledger = Ledger(Prices())
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=100, price=10.0, isin="A", security="A"))
    ledger.apply(split(Kind.SEC_OUT, "A", 100, "1"))
    ledger.apply(split(Kind.SEC_IN, "B", 30, "2"))
    ledger.apply(split(Kind.SEC_IN, "B", 20, "3"))
    ledger.apply(split(Kind.SEC_IN, "C", 20, "4"))
    assert ledger.unmatched_exchanges() == []
    flows: dict[str, float] = {}
    for key, _day, value in ledger.transfer_flows:
        flows[key] = flows.get(key, 0.0) + value
    assert flows == pytest.approx({"A": -1000.0, "B": 500.0, "C": 500.0})
    assert ledger.positions["B"].fifo_cost == pytest.approx(500.0)
    assert ledger.positions["C"].fifo_cost == pytest.approx(500.0)


def test_pariton_vaihto_varoittaa_yha():
    """Jakautumista (1 -> 2) ei jaeta ilman kursseja: osuutta ei arvata."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=100, price=10.0, isin="A", security="A"))
    ledger.apply(_swap(Kind.SEC_OUT, "A", 100, "1"))
    ledger.apply(_swap(Kind.SEC_IN, "B", 50, "2"))
    ledger.apply(_swap(Kind.SEC_IN, "C", 50, "3"))
    assert len(ledger.unmatched_exchanges()) == 1


@pytest.mark.parametrize("in_first", [False, True])
def test_saman_arvopaperin_vaihto_ei_vaarista_keskihintaa(in_first):
    """100 kpl à 10 € vaihdetaan 1000 kappaleeksi samalla ISINillä:
    hankintameno pysyy 1000 €:ssa ja keskihinta on 1,00 € riippumatta siitä,
    kumpi vaihdon riveistä on kirjattu ensin."""
    out = _tx(2, 5, Kind.SEC_OUT, "OLD", qty=100, raw="VAIHTO AP-OTTO",
              text="SPLIT", exchange=True)
    into = _tx(3, 5, Kind.SEC_IN, "OLD", qty=1000, raw="VAIHTO AP-JÄTTÖ",
               text="SPLIT", exchange=True)
    ledger = Ledger()
    ledger.apply(_tx(1, 1, Kind.BUY, "OLD", qty=100, price=10, amount=-1000))
    for t in ((into, out) if in_first else (out, into)):
        ledger.apply(t)

    p = ledger.positions["OLD"]
    assert p.qty == pytest.approx(1000)
    assert p.fifo_cost == pytest.approx(1000)
    assert p.cost == pytest.approx(1000)
    assert p.avg_price == pytest.approx(1.0)
    assert not ledger.shortfalls
    assert not ledger.unmatched_exchanges()


def test_saman_arvopaperin_osittainen_vaihto_sisaantulo_ensin():
    """Puolet (50 kpl) vaihdetaan 500 kappaleeksi: jäljelle jää 50 kpl à 10 €
    ja 500 kpl à 1 € eli hankintameno yhä 1000 €."""
    ledger = Ledger()
    ledger.apply(_tx(1, 1, Kind.BUY, "OLD", qty=100, price=10, amount=-1000))
    ledger.apply(_tx(2, 5, Kind.SEC_IN, "OLD", qty=500, raw="VAIHTO AP-JÄTTÖ",
                     text="X", exchange=True))
    ledger.apply(_tx(3, 5, Kind.SEC_OUT, "OLD", qty=50, raw="VAIHTO AP-OTTO",
                     text="X", exchange=True))

    p = ledger.positions["OLD"]
    assert p.qty == pytest.approx(550)
    assert p.fifo_cost == pytest.approx(1000)
    assert p.cost == pytest.approx(1000)


def test_ylimyyty_positio_sulkeutuu():
    from salkku.targets import held_span

    transactions = [
        tx(0, Kind.BUY, -100.0, qty=10, price=10, isin="X", security="X", row_id="1"),
        tx(2, Kind.SELL, 150.0, qty=15, price=10, isin="X", security="X", row_id="2"),
    ]
    assert held_span(transactions) == {"X": (_d(0), _d(2))}
    transactions.append(
        tx(5, Kind.BUY, -50.0, qty=5, price=10, isin="X", security="X", row_id="3"))
    assert held_span(transactions) == {"X": (_d(0), None)}


def test_held_after_noudattaa_ledgerin_saantoa():
    buy = tx(1, Kind.BUY, -100.0, qty=10, price=10)
    sell = tx(2, Kind.SELL, 60.0, qty=6, price=10)
    oversell = tx(3, Kind.SELL, 100.0, qty=10, price=10)
    dividend = tx(4, Kind.DIVIDEND, 5.0, qty=4)

    held = held_after(0.0, buy)
    assert held == 10
    held = held_after(held, sell)
    assert held == 4
    assert held_after(held, dividend) == 4          # ei muuta määrää
    assert held_after(held, oversell) == 0.0        # ei miinukselle
    assert held_after(1e-12, tx(5, Kind.SEC_OUT, 0.0, qty=0)) == 0.0   # pyöristysjäännös
