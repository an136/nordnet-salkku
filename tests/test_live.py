"""Kesken päivän kurssit (vaihe 2): vain muistiin, pennikurssit pois,
kaupankäyntipäivä pörssin aikavyöhykkeessä, vanha hyvä kurssi säilyy."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from salkku import live
from salkku.live import LiveQuote, LiveQuotes, _parse_v7, fetch_live, session_day


def _epoch(*args) -> int:
    return int(datetime(*args, tzinfo=UTC).timestamp())


def _row(symbol, price, epoch, currency="EUR", tz="Europe/Helsinki", offset=7200000):
    return {"symbol": symbol, "regularMarketPrice": price, "regularMarketTime": epoch,
            "currency": currency, "exchangeTimezoneName": tz,
            "gmtOffSetMilliseconds": offset, "marketState": "REGULAR", "quoteType": "EQUITY"}


def test_v7_jasennys_ja_karsinta():
    t = _epoch(2026, 11, 6, 15, 0)
    quotes = _parse_v7([
        _row("NOKIA.HE", 6.98, t),
        _row("VOD.L", 72.5, t, "GBp", "Europe/London", 0),      # pennit
        _row("NAN", float("nan"), t),
        _row("NOLLA", 0, t),
        _row("EIAIKAA", 5.0, None),
        {"symbol": 5},
        "roskaa",
    ])
    assert set(quotes) == {"NOKIA.HE"}
    q = quotes["NOKIA.HE"]
    assert q.price == 6.98 and q.session_day == date(2026, 11, 6) and q.currency == "EUR"


def test_kaupankayntipaiva_porssin_aikavyohykkeessa():
    # 21:30 UTC on Helsingissä pe 23:30 ja New Yorkissa pe 16:30.
    ts = datetime(2026, 11, 6, 21, 30, tzinfo=UTC)
    assert session_day(ts, "America/New_York", None) == date(2026, 11, 6)
    # Tokion perjantain kurssi on UTC:ssä vielä torstaita.
    ts = datetime(2026, 11, 5, 23, 0, tzinfo=UTC)
    assert session_day(ts, "Asia/Tokyo", None) == date(2026, 11, 6)
    # Tuntematon vyöhyke: Yahoon UTC-ero.
    assert session_day(ts, "Ei/Ole", 9 * 3600) == date(2026, 11, 6)
    assert session_day(ts, None, None) == date(2026, 11, 5)


def test_v7_virhe_siirtyy_varareittiin():
    t = _epoch(2026, 11, 6, 15, 0)

    def rikki(symbols):
        raise ValueError("odottamaton v7-vastaus")

    asked = []

    def chart(yf, symbols):
        asked.extend(symbols)
        return {"AAPL": LiveQuote("AAPL", 200.0, datetime.fromtimestamp(t, UTC),
                                  date(2026, 11, 6), "USD")}

    quotes, warnings = fetch_live(["AAPL", "AAPL", ""], v7=rikki, chart=chart)
    assert asked == ["AAPL"]                     # tyhjät ja kaksoiskappaleet pois
    assert quotes["AAPL"].price == 200.0 and warnings == []


def test_varareitti_vain_puuttuville():
    t = _epoch(2026, 11, 6, 15, 0)
    asked = []

    def v7(symbols):
        return _parse_v7([_row("NOKIA.HE", 6.98, t)])

    def chart(yf, symbols):
        asked.extend(symbols)
        return {}

    quotes, warnings = fetch_live(["NOKIA.HE", "0P000134K9.F"], v7=v7, chart=chart)
    assert asked == ["0P000134K9.F"]
    assert set(quotes) == {"NOKIA.HE"} and warnings == []


def test_ei_mitaan_kerrotaan():
    quotes, warnings = fetch_live(["X"], v7=lambda s: {}, chart=lambda yf, s: {})
    assert quotes == {} and warnings


def test_vanha_hyva_kurssi_sailyy():
    t1 = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
    t2 = datetime(2026, 11, 6, 13, 0, tzinfo=UTC)
    cache = LiveQuotes()
    cache.merge({"A": LiveQuote("A", 1.0, t2, t2.date()),
                 "B": LiveQuote("B", 2.0, t1, t1.date())})
    cache.merge({"A": LiveQuote("A", 9.0, t1, t1.date())})        # vanhempi: ei
    cache.merge({})                                              # epäonnistunut haku
    assert cache.get("A").price == 1.0 and cache.get("B").price == 2.0
    cache.merge({"B": LiveQuote("B", 3.0, t2, t2.date())})
    assert cache.get("B").price == 3.0


def test_ei_kirjoita_kurssivarastoon(tmp_path, monkeypatch):
    """Live-kurssit eivät saa päätyä päätöskurssien tauluun."""
    from salkku.pricestore import PriceStore

    store = PriceStore(tmp_path / "p.db")
    calls = []
    monkeypatch.setattr(PriceStore, "upsert", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(PriceStore, "set_meta", lambda *a, **k: calls.append(a))
    t = _epoch(2026, 11, 6, 15, 0)
    fetch_live(["NOKIA.HE"], v7=lambda s: _parse_v7([_row("NOKIA.HE", 6.98, t)]))
    assert calls == []
    store.close()


def test_verkko_poikki_ei_yrita_jokaista_erikseen():
    """Ennen: yhteysvirheen jälkeen varareitti haki jokaisen tunnuksen
    erikseen, ja lataus kesti minuutteja."""
    def poikki(symbols):
        raise ConnectionError("ei yhteyttä")

    quotes, warnings = fetch_live(["A", "B"], v7=poikki,
                                  chart=lambda yf, s: pytest.fail("ei varareittiä"))
    assert quotes == {} and warnings


def test_aikaraja(monkeypatch):
    import time as _time

    t = _epoch(2026, 11, 6, 15, 0)

    def hidas_varareitti(yf, symbols):
        _time.sleep(3)
        return {}

    t0 = _time.monotonic()
    quotes, warnings = fetch_live(
        ["NOKIA.HE", "HIDAS"], v7=lambda s: _parse_v7([_row("NOKIA.HE", 6.98, t)]),
        chart=hidas_varareitti, deadline=0.3)
    assert _time.monotonic() - t0 < 2
    assert set(quotes) == {"NOKIA.HE"}                # v7:n tulos säilyy
    assert any("ajoissa" in w for w in warnings)


def test_mahdoton_aikaleima_ei_kaada():
    assert live._quote_from("X", 10.0, 1e13, "EUR", "Europe/Helsinki", None) is None
    assert live._quote_from("X", 10.0, 1.7e9, "EUR", None, 1e12) is None
