"""Testien yhteiset apurit (fixturet ovat conftest.py:ssä).

* Palvelu ja ikkunat: :class:`FakeService` (kevyt PortfolioServicen
  korvike käyttöliittymätesteille) ja :func:`click_dialog_buttons`
  (modaaliset kysymysikkunat ilman käyttäjää).
* Kurssihaku: :class:`FakeYahoo`, :class:`FullHistoryYahoo`,
  :func:`fetch_with` ja :func:`fetch_nordnet`.
* Tapahtumat ja instrumentit: :data:`DAY0`, :func:`day_at`, :func:`tx`,
  :func:`buy_tx`, :func:`sell_tx`, :func:`basic_registry` ja
  :func:`crypto_registry`.
* Skenaariot ja tarkistukset: :func:`crypto_close_state` (osakkeen ja
  krypton päätöskurssit eri päivinä) ja :func:`check_day_invariants`.
"""

from __future__ import annotations

import sys
import threading
import types
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from salkku import storage
from salkku.config import Settings
from salkku.engine import build_state
from salkku.instruments import Instrument, Registry, Source
from salkku.models import Kind, Transaction
from salkku.service import performance_for

# ----------------------------------------------------------------- palvelu


class FakeService:
    """Kevyt PortfolioServicen korvike: lataus odottaa, kunnes testi päästää
    sen jatkamaan (kuin hidas verkkohaku)."""

    def __init__(self, fail: bool = False, storage_warning: str | None = None):
        self.settings = Settings.load()
        self.release = threading.Event()
        self.started = threading.Event()
        self.closed = False
        self.fail = fail
        self.storage_warning = storage_warning

    def load(self, progress=None, force_network=False, live=False):
        self.started.set()
        self.release.wait(10)
        if progress:
            progress("ladataan…")
        warnings = []
        if self.storage_warning:
            # Kuten oikea palvelu: rikkinäisen tiedoston varoitus jonossa;
            # onnistunut lataus noutaa sen tulokseen, kaatunut jättää jonoon.
            storage.warn(self.storage_warning)
            if not self.fail:
                warnings = storage.drain_warnings()
        if self.fail:
            raise ValueError("verkko katkesi")
        return SimpleNamespace(state=None, storage_warnings=warnings)

    def close(self):
        self.closed = True


def click_dialog_buttons(monkeypatch, *labels: str) -> list[str]:
    """Modaaliset QMessageBox-ikkunat ilman käyttäjää: kukin ``exec()``
    "napsauttaa" vuorollaan seuraavaa ``labels``-tekstin nappia. Puuttuva
    nappi tai loppunut vastauslista kaataa testin selkeällä viestillä eikä
    jää odottamaan ikkunaa. Palauttaa listan, johon kertyvät näytettyjen
    ikkunoiden tekstit."""
    from PySide6.QtWidgets import QMessageBox

    answers = iter(labels)
    texts_shown: list[str] = []

    def fake_exec(box):
        texts_shown.append(box.text())
        want = next(answers, None)
        assert want is not None, f"ylimääräinen ikkuna: {box.text()[:80]!r}"
        texts = [b.text() for b in box.buttons()]
        assert want in texts, f"nappia {want!r} ei ole; napit: {texts}"
        box._clicked = box.buttons()[texts.index(want)]

    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: box._clicked)
    return texts_shown


# ----------------------------------------------------------------- kurssihaku


class FakeYahoo:
    """Palauttaa pyydetyltä väliltä [start, end) päivät ``rows``ista ja
    kirjaa jokaisen pyynnön."""

    def __init__(self, rows: dict[str, dict[date, float]]):
        self.rows = rows
        self.calls: list[tuple[str, date, date]] = []

    def Ticker(self, ticker):
        yahoo = self

        class _T:
            def history(self, *, start, end, **kw):
                s, e = date.fromisoformat(start), date.fromisoformat(end)
                yahoo.calls.append((ticker, s, e))
                days = [d for d in sorted(yahoo.rows.get(ticker, {})) if s <= d < e]
                if not days:
                    return pd.DataFrame()
                return pd.DataFrame(
                    {"Close": [yahoo.rows[ticker][d] for d in days],
                     "Stock Splits": [0.0] * len(days),
                     "Dividends": [0.0] * len(days)},
                    index=pd.DatetimeIndex(days))
        return _T()


def fetch_with(market, yahoo, plan):
    """Aja ``market.fetch(plan)`` niin, että yfinance on ``yahoo``."""
    sys.modules["yfinance"] = types.SimpleNamespace(Ticker=yahoo.Ticker)
    try:
        return market.fetch(plan)
    finally:
        del sys.modules["yfinance"]


class FullHistoryYahoo:
    """Jäljittelee yfinancea: ``data`` = tunnus -> kurssit; muut tyhjiä.
    ``down=True``: kaikki tyhjiä, kuten yfinance verkon ollessa poikki."""

    def __init__(self, data: dict[str, dict[date, float]], down: bool = False,
                 meta: dict[str, dict] | None = None,
                 splits: dict[str, dict[date, float]] | None = None):
        """``meta``: tunnus -> Yahoon history-meta; ``splits``: tunnus ->
        {päivä: suhde}. Aikaväliä ei rajata: haku palauttaa kaikki rivit."""
        self.data, self.down = data, down
        self.meta, self.splits = meta or {}, splits or {}
        self.asked: list[str] = []

    def Ticker(self, ticker):
        yahoo = self

        class _T:
            history_metadata = yahoo.meta.get(ticker)

            def history(self, **kw):
                yahoo.asked.append(ticker)
                rows = {} if yahoo.down else yahoo.data.get(ticker, {})
                if not rows:
                    return pd.DataFrame()
                days = sorted(rows)
                split = yahoo.splits.get(ticker, {})
                return pd.DataFrame(
                    {"Close": [rows[d] for d in days],
                     "Stock Splits": [split.get(d, 0.0) for d in days],
                     "Dividends": [0.0] * len(days)},
                    index=pd.DatetimeIndex(days))
        return _T()


def fetch_nordnet(market, targets, expected, retry_stale=False, *, fetcher, now=None):
    """Nordnet-haku kuten latauksessa (PortfolioService.load): haettavat
    rahastot, verkkohaku, kirjaus. Palauttaa (kirjoitetut rivit, varoitukset)."""
    now = now or datetime.now()
    from salkku import fund_navs

    todo = fund_navs.todo(market.store, targets, expected, retry_stale, now)
    if not todo:
        return 0, []
    navs, warnings = fetcher({isin: cur for isin, cur in todo.values()})
    return fund_navs.save(market.store, todo, navs, expected, now), warnings


# ---------------------------------------------------- tapahtumat ja instrumentit
# DAY0 = ma 1.1.2024: päivä 4 = pe, 5 = la, 7 = ma.

DAY0 = date(2024, 1, 1)


def day_at(n: int):
    return DAY0 + timedelta(days=n)


def tx(
    day_offset: int,
    kind: Kind,
    amount: float,
    *,
    qty: float = 0.0,
    price: float = 0.0,
    fees: float = 0.0,
    isin: str = "",
    security: str = "",
    row_id: str = "",
) -> Transaction:
    """Yksi tapahtuma testiin. ``day_offset`` on päiviä :data:`DAY0`:sta."""
    day = day_at(day_offset)
    return Transaction(
        row_id=row_id or f"{day_offset:03d}{kind.value}",
        date=day,
        booked=day,
        kind=kind,
        raw_type=kind.value,
        security=security,
        isin=isin,
        qty=qty,
        price=price,
        fees=fees,
        amount=amount,
        total_qty=0.0,
        saldo=0.0,
        text="",
    )


def basic_registry():
    return Registry(items={
        "FI1": Instrument("FI1", "Hel Oyj", "HEL.HE", "EUR", Source.YAHOO),
        "US1": Instrument("US1", "Test Inc", "TEST", "USD", Source.YAHOO),
        "FUND": Instrument("FUND", "Rahasto", None, "EUR", Source.TRANSACTIONS),
    })


def crypto_registry():
    """:func:`basic_registry` ja BTC (Yahoo-tunnus BTC-EUR)."""
    registry = basic_registry()
    registry.items["BTC"] = Instrument("BTC", "Bitcoin", "BTC-EUR", "EUR", Source.YAHOO)
    return registry


def buy_tx(day, key, qty, price, eur=None):
    amount = -(eur if eur is not None else qty * price)
    return tx(day, Kind.BUY, amount, qty=qty, price=price, isin=key, security=key,
              row_id=f"{day:03d}B{key}")


def sell_tx(day, key, qty, price):
    return tx(day, Kind.SELL, qty * price, qty=qty, price=price, isin=key, security=key,
              row_id=f"{day:03d}S{key}")


# ------------------------------------------------- skenaariot ja tarkistukset


def crypto_close_state(store, stock_days, crypto_days, round_the_clock, *, stock=True):
    """Osakkeen FI1 päätökset ``stock_days`` = (edellinen, viimeinen):
    10 → 11. BTC:n päätös 100 joka ``crypto_days``-päivä. Talletus ja ostot
    (BTC 1 kpl, FI1 10 kpl, jos ``stock``) tehdään ensimmäisenä kryptopäivänä,
    ja tila lasketaan viimeisenä kryptopäivänä."""
    prev, last = stock_days
    store.upsert("HEL.HE", [(day_at(prev), 10.0), (day_at(last), 11.0)])
    store.upsert("BTC-EUR", [(day_at(d), 100.0) for d in crypto_days])
    first = crypto_days[0]
    txs = [tx(first, Kind.DEPOSIT, 1100.0), buy_tx(first, "BTC", 1, 100)]
    if stock:
        txs.append(buy_tx(first, "FI1", 10, 10))
    return build_state(txs, crypto_registry(), store, DAY0, day_at(crypto_days[-1]),
                       round_the_clock=round_the_clock)


def check_day_invariants(st):
    d = st.day
    rows = sum(h.day_change for h in st.holdings)
    assert rows + d.closed_today == pytest.approx(d.holdings)
    assert d.holdings + d.other == pytest.approx(d.total)
    p = performance_for(st).period("1PV", "1 pv")
    assert p.profit_eur == pytest.approx(d.total)
    assert p.start == d.day or p.start == d.ref_day + timedelta(days=1)
