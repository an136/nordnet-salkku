"""Arkipäivät (salkku.weekdays)."""

from __future__ import annotations

from datetime import date, datetime

from salkku.weekdays import (
    is_weekend,
    last_weekday,
    next_weekday,
    previous_business_day,
    weekdays_between,
)

FRI, SAT, SUN, MON = date(2026, 7, 24), date(2026, 7, 25), date(2026, 7, 26), date(2026, 7, 27)


def test_viikonloppu():
    assert not is_weekend(FRI)
    assert is_weekend(SAT) and is_weekend(SUN)
    assert is_weekend(datetime(2026, 7, 25, 12, 0))


def test_viimeisin_ja_seuraava_arkipaiva():
    assert last_weekday(FRI) == FRI
    assert last_weekday(SAT) == FRI and last_weekday(SUN) == FRI
    assert next_weekday(SAT) == MON and next_weekday(MON) == MON


def test_edellinen_arkipaiva():
    assert previous_business_day(MON) == FRI
    assert previous_business_day(SUN) == FRI
    assert previous_business_day(FRI) == date(2026, 7, 23)


def test_arkipaivat_valilla():
    assert weekdays_between(FRI, MON) == [FRI, MON]
    assert weekdays_between(SAT, SUN) == []
