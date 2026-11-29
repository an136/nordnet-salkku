"""Instrumenttilajit (salkku.kinds)."""

from __future__ import annotations

from salkku import kinds


def test_krypto_lajista_tai_tunnuksen_muodosta():
    assert kinds.is_crypto("BTC-EUR", kinds.CRYPTO)
    # Ilmoitettu laji voittaa tunnuksen muodon.
    assert not kinds.is_crypto("BTC-EUR", kinds.EQUITY)
    # Ennen ensimmäistä hakua laji on tuntematon: päätellään muodosta.
    assert kinds.is_crypto("ETH-USD", None)
    assert not kinds.is_crypto("BRK-B", None)
    assert not kinds.is_crypto("NDA-FI.HE", None)


def test_rahasto_morningstar_tunnuksesta_tai_lajista():
    assert kinds.is_fund("0P0000ABCD.F", None)
    assert kinds.is_fund("0P0000ABCD.F", kinds.EQUITY)
    assert kinds.is_fund("FUND.X", kinds.FUND)
    assert not kinds.is_fund("NOKIA.HE", kinds.EQUITY)
    assert not kinds.is_fund("NOKIA.HE", None)


def test_ympari_vuorokauden():
    assert kinds.round_the_clock(kinds.CRYPTO) and kinds.round_the_clock(kinds.CURRENCY)
    assert not kinds.round_the_clock(kinds.EQUITY)
    assert not kinds.round_the_clock(None)
