"""Arvostuskurssi: markkinakurssi vai oma kauppahinta."""

from __future__ import annotations

from datetime import date, timedelta

from fakes import DAY0, tx

from salkku.models import Kind


def _d(offset: int) -> date:
    return DAY0 + timedelta(days=offset)


def test_katkenneen_markkinasarjan_jalkeen_arvo_tulee_omasta_kaupasta(priced):
    """Ennen: kuukausia vanha viimeinen markkinakurssi (5 €) voitti aina,
    vaikka osaketta oli juuri ostettu 10 €:lla."""
    make, _store, _registry = priced
    txs = [tx(0, Kind.BUY, -500.0, qty=100, price=5.0, isin="ISIN1"),
           tx(60, Kind.BUY, -1000.0, qty=100, price=10.0, isin="ISIN1")]
    lookup = make({0: 5.0, 1: 5.0}, txs)

    assert lookup.price("ISIN1", _d(59)) == 5.0          # ennen kauppaa: markkina
    assert not lookup.is_estimated("ISIN1", _d(59))
    assert lookup.price("ISIN1", _d(60)) == 10.0
    assert lookup.price_date("ISIN1", _d(60)) == _d(60)
    assert lookup.is_estimated("ISIN1", _d(60))


def test_tuore_markkinakurssi_voittaa_yha_oman_kaupan(priced):
    """Viikon sisällä (viikonloppu, rahastoarvon viive) markkinakurssi
    pysyy voimassa, ja sarjan jatkuessa siihen palataan."""
    make, _store, _registry = priced
    txs = [tx(0, Kind.BUY, -500.0, qty=100, price=5.0, isin="ISIN1"),
           tx(5, Kind.BUY, -900.0, qty=100, price=9.0, isin="ISIN1"),
           tx(60, Kind.BUY, -1000.0, qty=100, price=10.0, isin="ISIN1")]
    lookup = make({0: 5.0, 1: 5.0, 61: 11.0}, txs)

    assert lookup.price("ISIN1", _d(5)) == 5.0
    assert not lookup.is_estimated("ISIN1", _d(5))
    assert lookup.price("ISIN1", _d(60)) == 10.0
    assert lookup.price("ISIN1", _d(61)) == 11.0
    assert lookup.price_date("ISIN1", _d(61)) == _d(61)
