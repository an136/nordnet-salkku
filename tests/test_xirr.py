"""XIRR: juurten haku, laajennus ja usean juuren tapaukset."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fakes import DAY0

from salkku.performance import _xirr


def _cubic_flows(rates: tuple[float, float, float], scale: float = 1000.0):
    """Vuosittaiset kassavirrat, joiden NPV:n juuret ovat ``rates``."""
    x1, x2, x3 = (1.0 / (1.0 + r) for r in rates)
    # (x - x1)(x - x2)(x - x3) = c0 + c1 x + c2 x² + c3 x³; vuosi k <-> x^k.
    coeffs = (-x1 * x2 * x3, x1 * x2 + x1 * x3 + x2 * x3, -(x1 + x2 + x3), 1.0)
    return [(DAY0 + timedelta(days=365 * k), scale * c) for k, c in enumerate(coeffs)]


def test_xirr_yli_tuhannen_prosentin():
    """+25 % 31 päivässä: vuositettuna ≈ 1 260 %. Aiemmin haku rajattiin
    1 000 %:iin ja tulos oli None."""
    flows = [(DAY0, -100.0), (DAY0 + timedelta(days=31), 125.0)]
    expected = 1.25 ** (365 / 31) - 1.0
    assert _xirr(flows) == pytest.approx(expected, rel=1e-6)


def test_xirr_tavallinen_ennallaan():
    flows = [(DAY0, -1000.0), (DAY0 + timedelta(days=365), 1100.0)]
    assert _xirr(flows) == pytest.approx(0.10, abs=1e-6)


def test_xirr_usea_juuri_ei_laajenna_kauas():
    """NPV vaihtaa merkkiä perusvälin sisällä kahdesti (≈11 % ja 25 %) mutta ei
    päissä; kolmas juuri on ≈1900 %. Tuottoa ei voi yksikäsitteisesti
    sanoa: None eikä 1900 %."""
    flows = [(DAY0 + timedelta(days=365 * i), a)
             for i, a in enumerate((-36.0, 805.0, -1750.0, 1000.0))]
    assert _xirr(flows) is None


def test_xirr_laajennus_toimii_yha():
    flows = [(DAY0, -100.0), (DAY0 + timedelta(days=31), 125.0)]
    assert _xirr(flows) == pytest.approx(1.25 ** (365 / 31) - 1.0, rel=1e-6)


def test_xirr_lahekkaiset_juuret_naytteiden_valissa():
    """Juuret 10 % ja 11 % osuvat samaan näyteväliin; kolmas on 1900 %.
    Aiemmin näytteet eivät vaihtaneet merkkiä ja haku laajeni 1900 %:iin."""
    assert _xirr(_cubic_flows((0.10, 0.11, 19.0))) is None


def test_xirr_hyvin_lahekkaiset_juuret_loytyvat_minimin_haulla():
    """Juuret 10 % ja 10,1 %: notko on niin kapea, ettei kultaisen leikkauksen
    haun kaksi ensimmäistä pistettä osu siihen, vaan haku joutuu kaventamaan
    väliä. Ilman kavennusta tulos olisi kolmas juuri, 1900 %."""
    assert _xirr(_cubic_flows((0.10, 0.101, 19.0))) is None


def test_minimin_haku_ei_keksi_juurta_positiiviselle_notkolle():
    """Notko ei käy nollassa: haku kaventaa väliä loppuun asti ja vastaa ei."""
    from salkku.performance import _dips_across

    def g(u):
        return (u - 0.5) ** 2 + 1e-4

    assert _dips_across(g, 0.0, 0.5, 1.0) is False
    assert _dips_across(lambda u: (u - 0.5) ** 2 - 1e-4, 0.0, 0.5, 1.0) is True


def test_xirr_kolme_juurta_perusvalilla():
    """Päiden merkit eroavat, mutta juuria on kolme (5 %, 40 %, 300 %):
    puolitushaku palautti aiemmin sattumanvaraisen."""
    assert _xirr(_cubic_flows((0.05, 0.40, 3.0))) is None


def test_xirr_tavallinen_tapaus_ennallaan():
    flows = [(DAY0, -1000.0), (DAY0 + timedelta(days=182), -500.0),
             (DAY0 + timedelta(days=365), 1650.0)]
    r = _xirr(flows)
    assert r is not None
    npv = sum(a / (1 + r) ** ((d - DAY0).days / 365.0) for d, a in flows)
    assert abs(npv) < 1e-6


def test_nollaan_osuva_nayte_lasketaan_juureksi():
    """Juuri osuu täsmälleen näytepisteeseen (npv == 0,0) ja toinen on 30 %:ssa:
    juuria on kaksi, ei yksi."""
    import math

    from salkku.performance import _XIRR_SCAN_POINTS, _root_count

    lo, hi = -0.9999, 10.0
    a, b = math.log1p(lo), math.log1p(hi)
    r_k = math.expm1(a + (b - a) / _XIRR_SCAN_POINTS * 300)   # sama laskutapa

    def npv(r):
        return (r - r_k) * (r - 0.3)

    assert npv(r_k) == 0.0
    assert _root_count(npv, lo, hi, npv(lo), npv(hi)) == 2
