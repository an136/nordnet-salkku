"""Lukujen muotoilu suomalaiseen tapaan (välilyönti tuhaterottimena, pilkku)."""

from __future__ import annotations

import math


def _group(s: str) -> str:
    neg = s.startswith("-")
    s = s.lstrip("-")
    whole, _, frac = s.partition(".")
    out = ""
    while len(whole) > 3:
        out = " " + whole[-3:] + out
        whole = whole[:-3]
    out = whole + out
    if frac:
        out += "," + frac
    # Pyöristyksessä nollaan kutistunut negatiivinen luku (-0.004) näyttäisi
    # muodossa "−0,00" — etumerkki on silloin harhaanjohtava.
    if neg and _rounds_to_zero(out):
        neg = False
    return ("−" if neg else "") + out


def _rounds_to_zero(formatted: str) -> bool:
    """Onko muotoiltu luku pelkkiä nollia?"""
    return not any(ch in "123456789" for ch in formatted)


def _signed(formatted: str, value: float, sign: bool) -> str:
    """Lisää '+' vain jos luku on aidosti positiivinen näytetyllä tarkkuudella."""
    if sign and value > 0 and not _rounds_to_zero(formatted):
        return "+" + formatted
    return formatted


def eur(x: float | None, decimals: int = 2, sign: bool = False) -> str:
    if x is None:
        return "–"
    return _signed(_group(f"{x:.{decimals}f}"), x, sign) + " €"


def num(x: float | None, decimals: int = 2, sign: bool = False) -> str:
    if x is None:
        return "–"
    return _signed(_group(f"{x:.{decimals}f}"), x, sign)


def pct(x: float | None, decimals: int = 2, sign: bool = True) -> str:
    """``x`` on osuus: 0.1234 -> '+12,34 %'."""
    if x is None:
        return "–"
    return _signed(_group(f"{x * 100:.{decimals}f}"), x, sign) + " %"


def qty(x: float) -> str:
    return _group(f"{x:.8f}".rstrip("0").rstrip(".")) if x % 1 else _group(f"{x:.0f}")


def decimals_needed(x: float, lo: int = 2, hi: int = 8) -> int:
    """Montako desimaalia luvun näyttämiseen tarvitaan, välillä ``lo``–``hi``:
    150 -> 2, 62,1848 -> 4, 0,00001234 -> 8. Hinnoille, joiden tarkkuus
    vaihtelee osakkeen sentistä kryptovaluutan kahdeksaan desimaaliin."""
    frac = f"{abs(x):.{hi}f}".rstrip("0").partition(".")[2]
    return max(lo, len(frac))


def price_decimals(price: float, crypto: bool = False) -> int:
    """Hinnan desimaalit (Omistukset-taulukko, tekstiraportin kryptot).
    Osakkeille 3 (alle 100 €) tai 2; kryptolle viisi merkitsevää numeroa (XRP 0,93240 €, ETH 2 345,67 €), koska
    pienen kolikon hinta ei erotu kolmella desimaalilla."""
    if not crypto:
        return 3 if price < 100 else 2
    if price <= 0:
        return 2
    return min(8, max(2, 4 - math.floor(math.log10(price))))
