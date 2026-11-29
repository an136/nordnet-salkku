"""Arkipäivät (ma–pe) — yksi paikka viikonloppusäännölle.

Pörssien pyhäpäiviä ei tunneta: ne näkyvät datassa puuttuvina päätöskursseina
(ks. :mod:`salkku.market`). Kryptojen ja valuuttojen viikonloppurivit
käsitellään kutsujassa erikseen.
"""

from __future__ import annotations

from datetime import date, timedelta

_DAY = timedelta(days=1)


def is_weekend(d: date) -> bool:
    """Lauantai tai sunnuntai. ``datetime`` käy myös."""
    return d.weekday() >= 5


def last_weekday(d: date) -> date:
    """``d`` itse, tai viikonloppuna sitä edeltävä perjantai."""
    while is_weekend(d):
        d -= _DAY
    return d


def previous_business_day(d: date) -> date:
    """``d``:tä edeltävä arkipäivä (maanantaista perjantai)."""
    return last_weekday(d - _DAY)


def next_weekday(d: date) -> date:
    """``d`` itse, tai viikonloppuna sitä seuraava maanantai."""
    while is_weekend(d):
        d += _DAY
    return d


def weekdays_between(a: date, b: date) -> list[date]:
    """Arkipäivät välillä [a, b]."""
    out, d = [], a
    while d <= b:
        if not is_weekend(d):
            out.append(d)
        d += _DAY
    return out
