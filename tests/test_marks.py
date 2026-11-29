"""Hakujen yritysmerkinnät (salkku.marks)."""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path

from salkku import marks
from salkku.marks import Marks

D1, D2, D3 = date(2026, 11, 18), date(2026, 11, 19), date(2026, 11, 20)


D1, D2, D3 = date(2026, 11, 18), date(2026, 11, 19), date(2026, 11, 20)


D1, D2, D3 = date(2026, 11, 18), date(2026, 11, 19), date(2026, 11, 20)


def test_avainmuoto_ennallaan(store):
    """Vanhat kannat jatkavat toimintaansa: avain on ``<laji>:<tunnus>``."""
    m = Marks(store)
    m.mark(marks.TRIED, "NOKIA.HE", D1)
    m.mark(marks.AUTOTICKER, "FI0009000681", D1)
    assert store.get_meta("tried:NOKIA.HE") == "2026-11-18"
    assert store.get_meta("autoticker_tried:FI0009000681") == "2026-11-18"
    assert {marks.TRIED, marks.UTC_TRIED, marks.AUTOTICKER, marks.NORDNET_NONE,
            marks.PROBED_FROM, marks.OPEN_ROW, marks.EMPTY_STREAK,
            marks.NORDNET_TRIED, marks.UTC_ROWS, marks.NASDAQ_ORDERBOOK,
            marks.FUNDAMENTALS_FAILED} == {
        "tried", "utc_tried", "autoticker_tried", "nordnet_none", "probed_from",
        "open_row", "empty_streak", "nordnet_tried", "utc_rows", "nasdaq_ob",
        "fundamentals-failed"}


def test_kerran_per_odotettu_paiva(store):
    m = Marks(store)
    assert not m.done_for(marks.TRIED, "X", D1)
    m.mark(marks.TRIED, "X", D1)
    assert m.done_for(marks.TRIED, "X", D1)
    assert not m.done_for(marks.TRIED, "X", D2)
    m.clear(marks.TRIED, "X")
    m.clear(marks.TRIED, "X")                 # puuttuvan poisto ei kaadu
    assert m.get(marks.TRIED, "X") is None


def test_aikaisin_paiva_sailyy_ja_rikkinainen_korvataan(store):
    m = Marks(store)
    m.keep_earliest(marks.PROBED_FROM, "X", D2)
    m.keep_earliest(marks.PROBED_FROM, "X", D3)
    assert m.day(marks.PROBED_FROM, "X") == D2
    m.keep_earliest(marks.PROBED_FROM, "X", D1)
    assert m.day(marks.PROBED_FROM, "X") == D1
    store.set_meta("probed_from:Y", "rikki")
    assert m.day(marks.PROBED_FROM, "Y") is None
    m.keep_earliest(marks.PROBED_FROM, "Y", D3)
    assert m.day(marks.PROBED_FROM, "Y") == D3


def test_perakkaiset_kerrat_eri_paivina(store):
    m = Marks(store)
    assert m.bump_streak(marks.EMPTY_STREAK, "X", D1) == 1
    assert m.bump_streak(marks.EMPTY_STREAK, "X", D1) == 1    # sama päivä
    assert m.bump_streak(marks.EMPTY_STREAK, "X", D2) == 2
    assert store.get_meta("empty_streak:X") == "2|2026-11-19"
    store.set_meta("empty_streak:Y", "rikki")
    assert m.bump_streak(marks.EMPTY_STREAK, "Y", D1) == 1


def test_paiva_aikaleimasta(store):
    m = Marks(store)
    m.set(marks.FUNDAMENTALS_FAILED, "X",
          datetime(2026, 11, 20, 8, 30).isoformat(timespec="seconds"))
    assert m.day(marks.FUNDAMENTALS_FAILED, "X") == D3


def test_merkintoja_ei_kasitella_raakoina_muualla():
    """Yritysmerkintöjen avaimia ei kirjoiteta käsin muualle kuin
    salkku.marksiin: muuten sama sääntö hajoaa taas eri muotoihin."""
    kinds = ("tried", "utc_tried", "autoticker_tried", "nordnet_none", "probed_from",
             "open_row", "empty_streak", "nordnet_tried", "utc_rows", "nasdaq_ob",
             "fundamentals-failed")
    alternatives = "|".join(re.escape(k) for k in kinds)
    pattern = re.compile(r"""f?["'](""" + alternatives + "):")
    root = Path(__file__).resolve().parent.parent / "salkku"
    offenders = [f"{p.name}:{i}" for p in root.rglob("*.py") if p.name != "marks.py"
                 for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
                 if pattern.search(line)]
    assert offenders == []
