"""Toteutuneet kurssit kannassa ja pörssin (Nasdaq Nordic) päätöskurssit.

Taustaa (14.11.2026): Yahoon päivähistoriassa oli 2026 kokonaisia päiviä,
joilta pörssin päätöskurssi puuttui (esim. Aktia 29.5.: pörssi 12,24, Yahoo
12,14). Uusimmat päätöskurssit haetaan siksi Nasdaqista, eikä Yahoo saa
kirjoittaa niiden päälle. Nasdaq oikaisee kuitenkin vanhaa historiaansa
yhtiötapahtumilla (Kesko 6.11.2026 merkintäoikeusanti, kerroin 0,9731), joten
vanhoja päiviä ei kirjoiteta sen pohjalta.
"""

from __future__ import annotations

import sqlite3
import sys
import types
from datetime import date

import pytest
from fakes import FullHistoryYahoo

from salkku.config import Settings
from salkku.instruments import Instrument, Registry, Source
from salkku.market import FetchPlan, MarketData
from salkku.nasdaq import is_exchange_ticker, pick_orderbook, yahoo_symbol
from salkku.pricestore import EXCHANGE, REALIZED_KEY, PriceStore
from salkku.splits import realize_rows, split_factor, validate_splits

D = date


# ------------------------------------------------------------------ splitit


def test_haun_sisainen_splitti_kerrotaan_toteutuneeksi():
    rows = [(D(2026, 3, 25), 10.0), (D(2026, 3, 26), 10.2), (D(2026, 3, 27), 10.1)]
    got, kept = realize_rows(rows, [(D(2026, 3, 27), 3.0)])
    assert kept == [(D(2026, 3, 27), 3.0)]
    assert got == [(D(2026, 3, 25), pytest.approx(30.0)), (D(2026, 3, 26), pytest.approx(30.6)),
                   (D(2026, 3, 27), 10.1)]


def test_soveltamaton_splitti_jattaa_rivit():
    rows = [(D(2026, 3, 26), 12.0), (D(2026, 3, 27), 10.0)]
    assert realize_rows(rows, [(D(2026, 3, 27), 1.2)]) == (rows, [])


def test_splitti_haun_ensimmaisella_rivilla_tunnistetaan_talletetusta():
    """Haku alkaa splittipäivästä: vertailukohta on talletettu toteutunut
    rivi, joka on splitin verran korkeampi."""
    rows = [(D(2026, 3, 27), 10.1), (D(2026, 3, 30), 10.3)]
    got, kept = realize_rows(rows, [(D(2026, 3, 27), 3.0)], prev=(D(2026, 3, 26), 30.6))
    assert kept == [(D(2026, 3, 27), 3.0)]
    assert got == rows                       # kaikki rivit splitin jälkeen
    # Ilman hyppyä (väärin merkitty) splittiä ei kirjata.
    assert realize_rows(rows, [(D(2026, 3, 27), 3.0)], prev=(D(2026, 3, 26), 10.2))[1] == []


def test_split_factor_vain_myohemmat_splitit():
    splits = [(D(2024, 1, 2), 2.0), (D(2025, 1, 2), 3.0)]
    assert split_factor(splits, D(2023, 6, 1)) == 6.0
    assert split_factor(splits, D(2024, 1, 2)) == 3.0
    assert split_factor(splits, D(2025, 6, 1)) == 1.0


# ------------------------------------------------------------ kertamuunnos


def test_vanhat_oikaistut_kurssit_muunnetaan_kerran(tmp_path):
    """Kanta ennen muutosta: Yahoon splittioikaistut kurssit. Muunnos kertoo
    ne samoilla spliteillä, jotka laskenta ennen hyväksyi, ja vain kerran."""
    path = tmp_path / "salkku.db"
    store = PriceStore(path)
    store.upsert("KCR.HE", [(D(2026, 3, 25), 10.0), (D(2026, 3, 26), 10.2),
                            (D(2026, 3, 27), 10.1)])
    store.upsert_splits("KCR.HE", [(D(2026, 3, 27), 3.0)])
    store.upsert("KINV-B.ST", [(D(2024, 6, 6), 120.0), (D(2024, 6, 7), 100.0)])
    store.upsert_splits("KINV-B.ST", [(D(2024, 6, 7), 1.2)])   # väärin merkitty
    backup = tmp_path / "salkku.db.ennen"

    assert store.realize_split_history(backup=backup) == ["KCR.HE"]
    assert dict(store.series("KCR.HE")) == {D(2026, 3, 25): pytest.approx(30.0),
                                            D(2026, 3, 26): pytest.approx(30.6),
                                            D(2026, 3, 27): 10.1}
    assert dict(store.series("KINV-B.ST")) == {D(2024, 6, 6): 120.0, D(2024, 6, 7): 100.0}
    assert store.get_meta(REALIZED_KEY)
    old = sqlite3.connect(backup)
    assert old.execute("select close from prices where day='2026-03-25'").fetchone() == (10.0,)
    old.close()

    # Toinen ajo ei kerro uudelleen.
    assert store.realize_split_history(backup=backup) == []
    assert dict(store.series("KCR.HE"))[D(2026, 3, 25)] == pytest.approx(30.0)
    store.close()


def test_muunnos_vastaa_entista_laskentaa(tmp_path):
    """Muunnettu kurssi = entinen laskennan arvo (Close × myöhempien
    hyväksyttyjen splittien tulo), joten salkun luvut eivät muutu."""
    store = PriceStore(tmp_path / "s.db")
    rows = [(D(2026, 1, 2), 40.0), (D(2026, 2, 2), 41.0), (D(2026, 3, 26), 42.0),
            (D(2026, 3, 27), 42.5), (D(2026, 4, 1), 43.0)]
    splits = [(D(2026, 3, 27), 2.0)]
    store.upsert("X.HE", rows)
    store.upsert_splits("X.HE", splits)
    kept = validate_splits(([d for d, _ in rows], [v for _, v in rows]), splits)
    before = {d: v * split_factor(kept, d) for d, v in rows}
    store.realize_split_history()
    assert dict(store.series("X.HE")) == pytest.approx(before)
    store.close()


def test_vanha_kanta_saa_lahdesarakkeen(tmp_path):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE prices (ticker TEXT NOT NULL, day TEXT NOT NULL, "
                "close REAL NOT NULL, PRIMARY KEY (ticker, day))")
    con.execute("INSERT INTO prices VALUES ('A.HE', '2026-11-02', 10.0)")
    con.commit()
    con.close()
    store = PriceStore(path)
    assert store.sources("A.HE") == {D(2026, 11, 2): None}
    store.close()


# ------------------------------------------------------------ lähdesuoja


def test_yahoo_ei_kirjoita_porssin_kurssin_paalle(tmp_path):
    store = PriceStore(tmp_path / "s.db")
    store.upsert("AKTIA.HE", [(D(2026, 5, 29), 12.14)])
    assert store.upsert_exchange("AKTIA.HE", [(D(2026, 5, 29), 12.24)]) == 1
    assert store.upsert("AKTIA.HE", [(D(2026, 5, 29), 12.14), (D(2026, 6, 1), 12.1)]) == 1
    assert dict(store.series("AKTIA.HE")) == {D(2026, 5, 29): 12.24, D(2026, 6, 1): 12.1}
    assert store.sources("AKTIA.HE") == {D(2026, 5, 29): EXCHANGE, D(2026, 6, 1): None}
    # Sama pörssin kurssi uudelleen: ei muutosta.
    assert store.upsert_exchange("AKTIA.HE", [(D(2026, 5, 29), 12.24)]) == 0
    store.close()


# ------------------------------------------------------------ Nasdaq-haku


class _Exchange:
    """Jäljittelee :class:`salkku.nasdaq.NasdaqShares`ia."""

    def __init__(self, data: dict[str, dict[date, float]], books: dict[str, str] | None = None,
                 down: bool = False):
        self.data, self.down = data, down
        self.books = books if books is not None else {t: f"TX-{t}" for t in data}
        self.lookups: list[str] = []

    def orderbook(self, isin, ticker, currency):
        self.lookups.append(ticker)
        if self.down:
            raise OSError("verkko poikki")
        return self.books.get(ticker)

    def closes(self, ob, start, end):
        if self.down:
            raise OSError("verkko poikki")
        ticker = ob.removeprefix("TX-")
        return sorted((d, v) for d, v in self.data.get(ticker, {}).items() if start <= d <= end)


EXPECTED = D(2026, 11, 5)


@pytest.fixture
def market(tmp_path):
    store = PriceStore(tmp_path / "market.db")
    yield store
    store.close()


def _run(store, yahoo, exchange, needed, ids=None):
    market = MarketData(store, Settings(), exchange=exchange)
    ids = ids if ids is not None else {t: ("FI000", "EUR") for t in needed}
    plan = FetchPlan(expected=EXPECTED, needed=needed, skipped=[])
    sys.modules["yfinance"] = types.SimpleNamespace(Ticker=yahoo.Ticker)
    try:
        return market.fetch(plan, exchange_ids=ids)
    finally:
        del sys.modules["yfinance"]


def test_porssin_kurssi_korvaa_yahoon_virheen(market):
    market.upsert("AKTIA.HE", [(D(2026, 10, 30), 12.0)])
    yahoo = FullHistoryYahoo({"AKTIA.HE": {D(2026, 10, 30): 12.0, D(2026, 11, 2): 12.14,
                                           D(2026, 11, 3): 12.1, EXPECTED: 12.3}})
    exchange = _Exchange({"AKTIA.HE": {D(2026, 10, 30): 12.0, D(2026, 11, 2): 12.24,
                                       D(2026, 11, 3): 12.1, EXPECTED: 12.3}})

    _run(market, yahoo, exchange, {"AKTIA.HE": D(2026, 10, 28)})

    assert dict(market.series("AKTIA.HE"))[D(2026, 11, 2)] == 12.24
    assert market.sources("AKTIA.HE")[EXPECTED] == EXCHANGE

    # Seuraava Yahoo-haku ei palauta virhettä.
    _run(market, yahoo, None, {"AKTIA.HE": D(2026, 10, 28)})
    assert dict(market.series("AKTIA.HE"))[D(2026, 11, 2)] == 12.24


def test_porssin_oikaisema_historia_ei_kirjoitu(market):
    """Kesko: 6.11. antipäivän jälkeen Nasdaq antaa sitä edeltävät kurssit
    kerrottuina 0,9731:llä. Talletettu ankkuri (pörssin kurssi 5.11.) ei
    täsmää, joten vain uusin rivi kirjoitetaan."""
    real = {D(2026, 11, 3): 25.94, D(2026, 11, 4): 26.6, D(2026, 11, 5): 26.58}
    market.upsert_exchange("KESKOB.HE", list(real.items()))
    expected = D(2026, 11, 9)
    adjusted = {d: round(v * 0.9731, 4) for d, v in real.items()}
    exchange = _Exchange({"KESKOB.HE": {**adjusted, D(2026, 11, 6): 25.66, expected: 25.5}})
    yahoo = FullHistoryYahoo({"KESKOB.HE": {**real, D(2026, 11, 6): 25.66, expected: 25.5}})
    store_market = MarketData(market, Settings(), exchange=exchange)
    plan = FetchPlan(expected=expected, needed={"KESKOB.HE": D(2026, 11, 2)}, skipped=[])
    sys.modules["yfinance"] = types.SimpleNamespace(Ticker=yahoo.Ticker)
    try:
        store_market.fetch(plan, exchange_ids={"KESKOB.HE": ("FI0009000202", "EUR")})
    finally:
        del sys.modules["yfinance"]

    got = dict(market.series("KESKOB.HE"))
    assert {d: got[d] for d in real} == real                    # ei oikaistu
    assert got[expected] == 25.5
    assert market.sources("KESKOB.HE")[expected] == EXCHANGE
    assert market.sources("KESKOB.HE")[D(2026, 11, 6)] is None  # Yahoon toteutunut


def test_ankkuria_vanhempia_paivia_ei_kirjoiteta(market):
    """Antipäivä 4.11. on jo talletettu pörssistä (ankkuri 4.11. täsmää),
    mutta Nasdaq antaa nyt 3.11.:n oikaistuna: sitä ei kirjoiteta."""
    market.upsert_exchange("KESKOB.HE", [(D(2026, 11, 3), 26.0), (D(2026, 11, 4), 25.0)])
    exchange = _Exchange({"KESKOB.HE": {D(2026, 11, 3): 25.3, D(2026, 11, 4): 25.0,
                                        EXPECTED: 25.2}})
    yahoo = FullHistoryYahoo({"KESKOB.HE": {D(2026, 11, 3): 26.0, D(2026, 11, 4): 25.0, EXPECTED: 25.2}})

    _run(market, yahoo, exchange, {"KESKOB.HE": D(2026, 11, 2)})

    assert dict(market.series("KESKOB.HE")) == {D(2026, 11, 3): 26.0, D(2026, 11, 4): 25.0,
                                                EXPECTED: 25.2}
    assert market.sources("KESKOB.HE")[EXPECTED] == EXCHANGE


def test_keskeneraista_paivaa_ei_talleteta(market):
    market.upsert("NOKIA.HE", [(D(2026, 11, 4), 7.0)])
    exchange = _Exchange({"NOKIA.HE": {D(2026, 11, 4): 7.0, EXPECTED: 7.1,
                                       D(2026, 11, 6): 7.2}})
    _run(market, FullHistoryYahoo({}), exchange, {"NOKIA.HE": D(2026, 11, 2)})
    assert dict(market.series("NOKIA.HE")) == {D(2026, 11, 4): 7.0, EXPECTED: 7.1}


def test_yahoo_poikki_porssin_kurssi_silti(market):
    """Yahoo ei vastaa: pörssin rivit täydentävät (ankkuri täsmää)."""
    market.upsert("NOKIA.HE", [(D(2026, 11, 3), 7.0)])
    exchange = _Exchange({"NOKIA.HE": {D(2026, 11, 3): 7.0, D(2026, 11, 4): 7.05,
                                       EXPECTED: 7.1}})
    _run(market, FullHistoryYahoo({}, down=True), exchange, {"NOKIA.HE": D(2026, 11, 2)})
    assert dict(market.series("NOKIA.HE")) == {D(2026, 11, 3): 7.0, D(2026, 11, 4): 7.05,
                                               EXPECTED: 7.1}


def test_puuttuva_kirja_varoitetaan_kerran_paivassa(market):
    exchange = _Exchange({}, books={})
    yahoo = FullHistoryYahoo({"UUSI.HE": {EXPECTED: 5.0}})
    _, warnings = _run(market, yahoo, exchange, {"UUSI.HE": D(2026, 11, 2)})
    assert any("ei löytynyt Nasdaq Nordicista" in w for w in warnings)
    assert market.get_meta("nasdaq_ob:UUSI.HE") == f"-{EXPECTED.isoformat()}"
    _, warnings = _run(market, yahoo, exchange, {"UUSI.HE": D(2026, 11, 2)})
    assert not any("Nasdaq" in w for w in warnings)
    assert exchange.lookups == ["UUSI.HE"]


def test_nasdaq_poikki_varoitus_ja_yahoon_kurssit(market):
    exchange = _Exchange({"NOKIA.HE": {}}, down=True)
    yahoo = FullHistoryYahoo({"NOKIA.HE": {EXPECTED: 7.1}})
    _, warnings = _run(market, yahoo, exchange, {"NOKIA.HE": D(2026, 11, 2)})
    assert dict(market.series("NOKIA.HE")) == {EXPECTED: 7.1}
    assert any("Nasdaq Nordic ei vastannut" in w for w in warnings)
    assert market.get_meta("nasdaq_ob:NOKIA.HE") is None      # yritetään uudelleen


def test_ilman_tunnisteita_ei_porssihakua(market):
    exchange = _Exchange({"NOKIA.HE": {EXPECTED: 7.2}})
    _run(market, FullHistoryYahoo({"NOKIA.HE": {EXPECTED: 7.1}}), exchange,
         {"NOKIA.HE": D(2026, 11, 2)}, ids={})
    assert dict(market.series("NOKIA.HE")) == {EXPECTED: 7.1}
    assert exchange.lookups == []


# ------------------------------------------------------------ tunnukset


def test_kirjan_valinta_isin_ja_lyhenne():
    payload = {"data": [{"instruments": [
        {"orderbookId": "TX1", "isin": "FI4000603337", "symbol": "UPM", "currency": "EUR",
         "assetClass": "SHARES"},
        {"orderbookId": "TX2", "isin": "FI4000603337", "symbol": "UPM SEK", "currency": "SEK",
         "assetClass": "SHARES"},
        {"orderbookId": "TX3", "isin": "SE0030870176", "symbol": "UPM7A18.500",
         "currency": "EUR", "assetClass": "OPTIONS"}]}]}
    # Vanha ISIN (tapahtumaviennistä) ei täsmää: lyhenne ja valuutta ratkaisevat.
    assert pick_orderbook(payload, "FI0009005987", "UPM", "EUR") == "TX1"
    assert pick_orderbook(payload, "FI4000603337", "UPM", "SEK") == "TX2"
    assert pick_orderbook(payload, "X", "NOKIA", "EUR") is None


def test_tunnusmuunnokset():
    assert yahoo_symbol("KINV-B.ST") == "KINV B"
    assert yahoo_symbol("NDA-FI.HE") == "NDA FI"
    assert is_exchange_ticker("NOKIA.HE") and is_exchange_ticker("SAVE.ST")
    assert not is_exchange_ticker("0P0000J24W.ST")
    assert not is_exchange_ticker("SXR8.DE") and not is_exchange_ticker(None)


def test_palvelu_valitsee_porssin_osakkeet(tmp_path, monkeypatch):
    from salkku.targets import FetchTargets

    reg = Registry(path=tmp_path / "instruments.json")
    reg.items = {
        "FI0009000681": Instrument("FI0009000681", "Nokia", ticker="NOKIA.HE"),
        "SE0000148884": Instrument("SE0000148884", "Ruotsalainen", ticker="KINV-B.ST",
                                   currency="SEK"),
        "IE00B5BMR087": Instrument("IE00B5BMR087", "S&P 500", ticker="SXR8.DE"),
        "SE0000000001": Instrument("SE0000000001", "Rahasto", ticker="0P0000J24W.ST"),
        "FI0000000001": Instrument("FI0000000001", "Käsin", ticker="X.HE",
                                   source=Source.TRANSACTIONS),
    }
    assert FetchTargets(reg, None, None).exchange_ids() == {"NOKIA.HE": ("FI0009000681", "EUR"),
                                   "KINV-B.ST": ("SE0000148884", "SEK")}
