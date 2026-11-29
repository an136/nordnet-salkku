"""Splittien hyväksyntä (salkku.splits)."""

from __future__ import annotations

from datetime import date

from salkku.splits import validate_splits

D1, D2 = date(2026, 3, 2), date(2026, 3, 3)


D1, D2 = date(2026, 3, 2), date(2026, 3, 3)


def test_oikaisematon_lisaosakesplitti_hylataan():
    # Raaka data hyppää suhteen verran (110 -> 100): Yahoo ei ole oikaissut.
    assert validate_splits(([D1, D2], [110.0, 100.0]), [(D2, 1.1)]) == []


def test_oikaistu_lisaosakesplitti_hyvaksytaan():
    assert validate_splits(([D1, D2], [101.0, 100.0]), [(D2, 1.1)]) == [(D2, 1.1)]


def test_tavallinen_splitti_ennallaan():
    assert validate_splits(([D1, D2], [102.0, 100.0]), [(D2, 2.0)]) == [(D2, 2.0)]
    # Väärin merkitty (hyppy siltä väliltä) hylätään kuten ennenkin.
    assert validate_splits(([D1, D2], [130.0, 100.0]), [(D2, 2.0)]) == []
