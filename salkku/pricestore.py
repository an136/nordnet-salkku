"""Päätöskurssien pysyvä välimuisti (SQLite).

Välimuisti on ainoa asia, joka tekee "ei turhaa verkkohakua" -säännön
mahdolliseksi: ohjelma tietää mihin päivään asti kunkin tunnuksen data ulottuu
ja hakee vain puuttuvan hännän.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime
from pathlib import Path

from .config import DB_PATH

#: ``prices.source`` pörssin (Nasdaq Nordic) virallisille päätöskursseille.
#: NULL = Yahoo tai vanha rivi.
EXCHANGE = "nasdaq"

#: ``meta``-avain: splittioikaistut kurssit on muunnettu toteutuneiksi.
REALIZED_KEY = "prices_realized_v1"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS prices (
    ticker TEXT NOT NULL,
    day    TEXT NOT NULL,
    close  REAL NOT NULL,
    source TEXT,
    PRIMARY KEY (ticker, day)              -- kattaa myös haut pelkällä tunnuksella
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS splits (
    ticker TEXT NOT NULL,
    day    TEXT NOT NULL,
    ratio  REAL NOT NULL,
    PRIMARY KEY (ticker, day)
);

CREATE TABLE IF NOT EXISTS dividends (
    ticker TEXT NOT NULL,
    day    TEXT NOT NULL,
    amount REAL NOT NULL,
    PRIMARY KEY (ticker, day)
);

CREATE TABLE IF NOT EXISTS forward_dividends (
    ticker      TEXT PRIMARY KEY,
    ex_date     TEXT,
    pay_date    TEXT,
    rate        REAL,
    last_value  REAL,
    fetched_at  TEXT NOT NULL
);
"""


class PriceStore:
    def __init__(self, path: Path = DB_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.executescript(_SCHEMA)
        cols = {row[1] for row in self.conn.execute("PRAGMA table_info(prices)")}
        if "source" not in cols:
            # Vanha kanta: lähdesarake puuttuu. NULL = Yahoo (tai vanha rivi).
            self.conn.execute("ALTER TABLE prices ADD COLUMN source TEXT")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------ kirjoitus

    def _write(self, sql: str, params: list[tuple]) -> int:
        """Yksi ``executemany`` + commit. Palauttaa *muuttuneiden* rivien määrän.

        ``rowcount`` summaa parametrijoukot (varmistettu empiirisesti SQLite
        3.50:llä); ``max(..., 0)`` suojaa siltä varalta, että ajuri palauttaa
        ``-1``.
        """
        if not params:
            return 0
        cur = self.conn.executemany(sql, params)
        self.conn.commit()
        return max(cur.rowcount, 0)

    def upsert(self, ticker: str, rows: list[tuple[date, float]]) -> int:
        """Kirjoita päätöskurssit. Palauttaa muuttuneiden rivien määrän.

        ``WHERE close IS NOT excluded.close`` ohittaa päivityksen, jossa arvo
        on jo sama, jotta paluuarvo kertoo oikeasti uudet ja korjatut rivit —
        se näkyy käyttäjälle tilapalkin tekstinä "N uutta kurssiriviä". Ilman
        ehtoa luku oli aina ``len(rows)``, eli rutiinipäivitys raportoi joka
        kerta ``refresh_overlap_days`` riviä "uutena" vaikka mikään ei
        muuttunut, ja kärjen täydennys (``MarketData._fetch_narrow_rows``)
        laski päällekkäiset päivät kahdesti.

        Vertailu tapahtuu aina saman ``(ticker, day)``-rivin sisällä, ei
        naapuripäivien välillä: eri päivä on eri rivi eikä aiheuta
        ristiriitaa lainkaan. Peräkkäiset päivät samalla päätöskurssilla
        kirjautuvat ja lasketaan siis normaalisti.

        Jos sama hinta tulee eri liukulukuesityksenä (Yahoo palauttaa
        float32-arvoja), ``IS NOT`` näkee ne eri arvoina ja rivi lasketaan
        muuttuneeksi. Virhe on tarkoituksella tähän suuntaan: luku voi
        yliarvioida yhdellä, mutta aito korjaus ei voi jäädä kirjoittamatta.
        Pyöristystoleranssi vaihtaisi tämän kosmeettisen epätarkkuuden
        datavirheeseen, joten sitä ei käytetä.
        """
        return self._write(
            "INSERT INTO prices(ticker, day, close) VALUES(?,?,?) "
            "ON CONFLICT(ticker, day) DO UPDATE SET close=excluded.close "
            f"WHERE close IS NOT excluded.close AND source IS NOT '{EXCHANGE}'",
            [(ticker, d.isoformat(), float(c)) for d, c in rows if c == c],
        )

    def upsert_exchange(self, ticker: str, rows: list[tuple[date, float]]) -> int:
        """Kirjoita pörssin (Nasdaq Nordic) viralliset päätöskurssit.

        Pörssin kurssi voittaa: se korvaa samalle päivälle talletetun Yahoon
        kurssin, ja :meth:`upsert` (Yahoo) ohittaa pörssin rivit, joten
        Yahoon myöhempi limittäinen haku ei kirjoita virhettä takaisin.
        Palauttaa muuttuneiden rivien määrän (kuten :meth:`upsert`)."""
        return self._write(
            "INSERT INTO prices(ticker, day, close, source) VALUES(?,?,?,?) "
            "ON CONFLICT(ticker, day) DO UPDATE SET close=excluded.close, "
            "source=excluded.source "
            "WHERE close IS NOT excluded.close OR source IS NOT excluded.source",
            [(ticker, d.isoformat(), float(c), EXCHANGE) for d, c in rows if c == c],
        )

    def sources(self, ticker: str, start: date | None = None) -> dict[date, str | None]:
        """Päivä -> rivin lähde (``EXCHANGE`` tai None = Yahoo/vanha)."""
        cur = self.conn.execute(
            "SELECT day, source FROM prices WHERE ticker=? AND day>=? ORDER BY day",
            (ticker, (start or date.min).isoformat()),
        )
        return {date.fromisoformat(d): s for d, s in cur.fetchall()}

    def realize_split_history(self, backup: Path | None = None) -> list[str]:
        """Kertamuunnos: splittioikaistut talletetut kurssit toteutuneiksi.

        Aiemmin kantaan talletettiin Yahoon splittioikaistu Close, ja laskenta
        kertoi sen päivän jälkeisten splittien tulolla. Nyt kanta sisältää
        toteutuneet kurssit, joten vanhat rivit kerrotaan kerran samoilla
        spliteillä, jotka laskenta hyväksyi (:func:`salkku.splits.validate_splits`
        talletettua sarjaa vasten). Laskettu arvo ei siis muutu.

        Tehdään vain kerran (``meta``: :data:`REALIZED_KEY`). Jos muutettavaa
        on, kanta kopioidaan ensin tiedostoon ``backup`` (jos annettu eikä
        vielä olemassa). Palauttaa muunnettujen tunnusten listan.
        """
        from .splits import split_factor, validate_splits

        if self.get_meta(REALIZED_KEY):
            return []
        todo: list[tuple[str, list[tuple[date, float]]]] = []
        for (ticker,) in self.conn.execute("SELECT DISTINCT ticker FROM splits").fetchall():
            rows = self.series(ticker)
            if not rows:
                continue
            kept = validate_splits(([d for d, _ in rows], [v for _, v in rows]),
                                   self.splits(ticker))
            if kept:
                todo.append((ticker, [(d, v * split_factor(kept, d)) for d, v in rows
                                      if split_factor(kept, d) != 1.0]))
        if todo and backup is not None and not backup.exists():
            self.conn.commit()
            dst = sqlite3.connect(str(backup))
            try:
                self.conn.backup(dst)
            finally:
                dst.close()
        with self.conn:
            for ticker, rows in todo:
                self.conn.executemany(
                    "UPDATE prices SET close=? WHERE ticker=? AND day=?",
                    [(v, ticker, d.isoformat()) for d, v in rows])
            self.conn.execute(
                "INSERT INTO meta(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (REALIZED_KEY, datetime.now().isoformat(timespec="seconds")))
        return [t for t, _ in todo]

    def delete_prices(self, ticker: str) -> int:
        """Poista tunnuksen kaikki päätöskurssit (kelvottomiksi todetut,
        esim. alayksikössä noteeratut). Palauttaa poistettujen rivien määrän."""
        return self._write("DELETE FROM prices WHERE ticker = ?", [(ticker,)])

    def _upsert_positive(self, table: str, column: str, ticker: str,
                         rows: list[tuple[date, float]]) -> int:
        """Kirjoita päiväkohtaiset positiiviset arvot tauluun ``table``
        sarakkeeseen ``column`` (kiinteät nimet tästä moduulista, ei
        käyttäjän syötettä). Sama ehdollinen kuvio kuin :meth:`upsert` — ks.
        sen selitys; palauttaa muuttuneiden rivien määrän."""
        return self._write(
            f"INSERT INTO {table}(ticker, day, {column}) VALUES(?,?,?) "
            f"ON CONFLICT(ticker, day) DO UPDATE SET {column}=excluded.{column} "
            f"WHERE {column} IS NOT excluded.{column}",
            [(ticker, d.isoformat(), float(v)) for d, v in rows if v and v > 0],
        )

    def upsert_splits(self, ticker: str, rows: list[tuple[date, float]]) -> int:
        return self._upsert_positive("splits", "ratio", ticker, rows)

    def upsert_dividends(self, ticker: str, rows: list[tuple[date, float]]) -> int:
        return self._upsert_positive("dividends", "amount", ticker, rows)

    def upsert_forward_dividend(
        self, ticker: str, ex_date: date | None, pay_date: date | None,
        rate: float | None, last_value: float | None,
    ) -> None:
        self.conn.execute(
            "INSERT INTO forward_dividends(ticker, ex_date, pay_date, rate, last_value, fetched_at) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(ticker) DO UPDATE SET "
            "ex_date=excluded.ex_date, pay_date=excluded.pay_date, "
            "rate=excluded.rate, last_value=excluded.last_value, "
            "fetched_at=excluded.fetched_at",
            (ticker, ex_date.isoformat() if ex_date else None,
             pay_date.isoformat() if pay_date else None, rate, last_value,
             datetime.now().isoformat(timespec="seconds")),
        )
        self.conn.commit()

    # ------------------------------------------------------------ luku

    def splits(self, ticker: str) -> list[tuple[date, float]]:
        cur = self.conn.execute(
            "SELECT day, ratio FROM splits WHERE ticker=? ORDER BY day", (ticker,)
        )
        return [(date.fromisoformat(d), r) for d, r in cur.fetchall()]

    def dividends(self, ticker: str) -> list[tuple[date, float]]:
        cur = self.conn.execute(
            "SELECT day, amount FROM dividends WHERE ticker=? ORDER BY day", (ticker,)
        )
        return [(date.fromisoformat(d), a) for d, a in cur.fetchall()]

    def forward_dividend(
        self, ticker: str,
    ) -> tuple[date | None, date | None, float | None, float | None, str] | None:
        """(ex_date, pay_date, rate, last_value, fetched_at) — None jos ei
        koskaan haettu. Rivi jossa kentät ovat None mutta fetched_at on
        asetettu tarkoittaa "haku yritetty, ei ennustetietoa saatavilla" —
        eri asia kuin "ei koskaan haettu" (ks. forward_dividends.due)."""
        row = self.conn.execute(
            "SELECT ex_date, pay_date, rate, last_value, fetched_at "
            "FROM forward_dividends WHERE ticker=?",
            (ticker,),
        ).fetchone()
        if row is None:
            return None
        ex_date, pay_date, rate, last_value, fetched_at = row
        return (
            date.fromisoformat(ex_date) if ex_date else None,
            date.fromisoformat(pay_date) if pay_date else None,
            rate,
            last_value,
            fetched_at,
        )

    def last_day(self, ticker: str) -> date | None:
        row = self.conn.execute(
            "SELECT MAX(day) FROM prices WHERE ticker=?", (ticker,)
        ).fetchone()
        return date.fromisoformat(row[0]) if row and row[0] else None

    def row_before(self, ticker: str, day: date) -> tuple[date, float] | None:
        """Viimeisin talletettu rivi ennen päivää ``day``."""
        row = self.conn.execute(
            "SELECT day, close FROM prices WHERE ticker=? AND day<? ORDER BY day DESC LIMIT 1",
            (ticker, day.isoformat()),
        ).fetchone()
        return (date.fromisoformat(row[0]), row[1]) if row else None

    def first_day(self, ticker: str) -> date | None:
        row = self.conn.execute(
            "SELECT MIN(day) FROM prices WHERE ticker=?", (ticker,)
        ).fetchone()
        return date.fromisoformat(row[0]) if row and row[0] else None

    def series(self, ticker: str, start: date | None = None) -> list[tuple[date, float]]:
        if start:
            cur = self.conn.execute(
                "SELECT day, close FROM prices WHERE ticker=? AND day>=? ORDER BY day",
                (ticker, start.isoformat()),
            )
        else:
            cur = self.conn.execute(
                "SELECT day, close FROM prices WHERE ticker=? ORDER BY day", (ticker,)
            )
        return [(date.fromisoformat(d), c) for d, c in cur.fetchall()]

    # ------------------------------------------------------------ meta

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def delete_meta(self, key: str) -> None:
        self.conn.execute("DELETE FROM meta WHERE key=?", (key,))
        self.conn.commit()

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.conn.commit()
