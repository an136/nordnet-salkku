"""Yhtiön tunnusluvut Yahoo Financesta omistusnäkymään.

Haetaan kerran päivässä avoimille osakeomistuksille (ei rahastoille eikä
kryptoille, joille tietoja ei ole) ja talletetaan kannan ``meta``-tauluun
JSONina, joten näkymä aukeaa heti ja toimii myös offline-tilassa.

Lähde on yfinancen ``Ticker.info`` (Yahoon epävirallinen rajapinta) sekä
``income_stmt`` (tilinpäätösten EBIT, liikevoitto, liikevaihto ja
nettotulos), ``calendar`` (raporttipäivä) ja ``recommendations``
(analyytikoiden suositukset kuluvalta kuukaudelta). Yksiköt tarkistettu
11/2026: ``dividendYield`` on prosentteina (0,72 = 0,72 %),
``payoutRatio``, ``profitMargins`` ja ``returnOnEquity`` osuuksina,
``debtToEquity`` prosentteina (49 = 49 %). Siksi osinkotuotto lasketaan
itse (osinko / kurssi) eikä Yahoon kentästä.

Yahoon raporttipäivä on havaittu viimeisimmän *julkaistun* raportin
päiväksi (lokakuun raportti vielä marraskuun puolivälissä): näkymä näyttää sen
seuraavana vain, jos se on tulevaisuudessa.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from . import background
from .marks import FUNDAMENTALS_FAILED, Marks
from .yahoo import limited, number

#: Ticker.info-kentät, jotka talletetaan (muut jätetään pois).
INFO_FIELDS = (
    "longName", "currency", "financialCurrency", "sector", "industry",
    "fullTimeEmployees", "country",
    "currentPrice", "marketCap", "sharesOutstanding",
    "trailingPE", "forwardPE", "priceToBook", "enterpriseValue",
    "enterpriseToEbitda", "ebitda", "totalRevenue", "profitMargins",
    "returnOnEquity", "debtToEquity", "trailingEps", "forwardEps", "bookValue",
    "dividendRate", "payoutRatio", "exDividendDate", "beta",
    "fiftyTwoWeekHigh", "fiftyTwoWeekLow",
    "numberOfAnalystOpinions", "recommendationMean", "recommendationKey",
    "targetMeanPrice", "targetMedianPrice", "targetLowPrice", "targetHighPrice",
)

#: Talletusmuodon versio: vanhempi haetaan uudelleen, vaikka se olisi
#: haettu tänään (2: analyytikoiden suositukset ja tavoitehinnat,
#: 3: tavoitehintojen mediaani).
FORMAT = 3

#: Yahoon suositusluokat (``Ticker.recommendations``, kuluva kuukausi).
RATING_KEYS = ("strongBuy", "buy", "hold", "sell", "strongSell")

#: Tilinpäätösrivit (income_stmt) talletettavassa järjestyksessä.
STATEMENT_ROWS = (
    ("Total Revenue", "Liikevaihto"),
    ("EBIT", "EBIT"),
    ("Operating Income", "Liikevoitto"),
    ("Net Income", "Nettotulos"),
)

_WORKERS = 6

#: Epäonnistunutta hakua ei yritetä uudelleen tätä aiemmin: muuten pysyvästi
#: epäonnistuva tunnus (esim. pörssistä poistunut) hidastaisi jokaista
#: latausta turhalla verkkohaulla.
RETRY_AFTER = timedelta(hours=1)


@dataclass
class Fundamentals:
    ticker: str
    fetched: date
    info: dict = field(default_factory=dict)
    #: [(vuosi, {rivin nimi: arvo})], uusin ensin, enintään kaksi vuotta.
    statements: list[tuple[int, dict[str, float]]] = field(default_factory=list)
    #: Yahoon raporttipäivät (yleensä yksi).
    earnings: list[date] = field(default_factory=list)
    #: Analyytikoiden suositukset kuluvalta kuukaudelta: {RATING_KEYS: lkm}.
    ratings: dict[str, int] = field(default_factory=dict)
    version: int = FORMAT

    def consensus(self) -> tuple[int, int, int] | None:
        """Suositukset (osto, pito, myynti): vahva osto lasketaan ostoksi
        ja vahva myynti myynniksi. None, jos suosituksia ei ole."""
        r = self.ratings
        buy = r.get("strongBuy", 0) + r.get("buy", 0)
        hold = r.get("hold", 0)
        sell = r.get("sell", 0) + r.get("strongSell", 0)
        return (buy, hold, sell) if buy + hold + sell else None

    def target(self) -> float | None:
        """Analyytikoiden tavoitehintojen mediaani (Yahoo). Mediaani eikä
        keskiarvo, jottei yksittäinen poikkeava tavoite vääristä lukua.
        Ei varalla keskiarvoa: luvun merkitys ei saa vaihtua huomaamatta."""
        return self.num("targetMedianPrice")

    def target_gap(self, price: float | None = None) -> float | None:
        """Tavoitehintojen mediaanin ero kurssiin osuutena (0,294 = +29,4 %).
        ``price`` noteerausvaluutassa; None = Yahoon kurssi hakuhetkellä."""
        target = self.target()
        price = price or self.num("currentPrice")
        if not target or not price:
            return None
        return target / price - 1.0

    def consensus_text(self, price: float | None = None) -> str:
        """Lyhyt merkintä Omistukset-listaan: "11/6/2 | 35,75 € (+29,4 %)"
        (osto/pito/myynti | tavoitehintojen mediaani ja ero kurssiin
        ``price``, ks. :meth:`target_gap`). Tyhjä, jos kumpaakaan ei ole."""
        from .format import num, pct

        parts = []
        c = self.consensus()
        if c:
            parts.append("/".join(str(x) for x in c))
        target = self.target()
        if target:
            cur = self.get("currency") or "EUR"
            text = f"{num(target)} {'€' if cur == 'EUR' else cur}"
            gap = self.target_gap(price)
            if gap is not None:
                text += f" ({pct(gap, 1)})"
            parts.append(text)
        return " | ".join(parts)

    def get(self, key: str):
        v = self.info.get(key)
        return v if isinstance(v, (int, float, str)) and not isinstance(v, bool) else None

    def num(self, key: str) -> float | None:
        return number(self.info.get(key))

    @property
    def dividend_yield(self) -> float | None:
        """Osinkotuotto osuutena: Yahoon vuosiosinko / kurssi (sama valuutta,
        sama haku). Ei Yahoon ``dividendYield``-kenttää, jonka yksikkö
        (prosentti) poikkeaa muista osuuksista."""
        rate, price = self.num("dividendRate"), self.num("currentPrice")
        if rate is None or not price:
            return None
        return rate / price

    def next_report(self, today: date) -> date | None:
        future = [d for d in self.earnings if d >= today]
        return min(future) if future else None

    def last_report(self, today: date) -> date | None:
        past = [d for d in self.earnings if d < today]
        return max(past) if past else None

    def to_json(self) -> str:
        return json.dumps({
            "fetched": self.fetched.isoformat(),
            "info": self.info,
            "statements": [[y, rows] for y, rows in self.statements],
            "earnings": [d.isoformat() for d in self.earnings],
            "ratings": self.ratings,
            "version": self.version,
        }, ensure_ascii=False)

    @classmethod
    def from_json(cls, ticker: str, raw: str | None) -> Fundamentals | None:
        if not raw:
            return None
        try:
            d = json.loads(raw)
            return cls(
                ticker=ticker,
                fetched=date.fromisoformat(d["fetched"]),
                info=dict(d.get("info") or {}),
                statements=[(int(y), dict(rows)) for y, rows in d.get("statements") or []],
                earnings=[date.fromisoformat(x) for x in d.get("earnings") or []],
                ratings={k: int(v) for k, v in (d.get("ratings") or {}).items()
                         if k in RATING_KEYS},
                version=int(d.get("version") or 1),
            )
        except (ValueError, KeyError, TypeError):
            return None


def _meta_key(ticker: str) -> str:
    return f"fundamentals:{ticker}"


def _failed_recently(store, ticker: str, now: datetime) -> bool:
    """Epäonnistuiko haku alle :data:`RETRY_AFTER` sitten? Tulevaisuuden
    aikaleima (kello oli edellä) ei estä hakua: muuten haku jäisi estetyksi,
    kunnes oikea aika ohittaa sen, eikä merkintä päivittyisi välillä."""
    raw = Marks(store).get(FUNDAMENTALS_FAILED, ticker)
    if raw is None:
        return False
    try:
        failed_at = datetime.fromisoformat(raw)
    except ValueError:
        return False
    return failed_at <= now < failed_at + RETRY_AFTER


def load(store, ticker: str) -> Fundamentals | None:
    return Fundamentals.from_json(ticker, store.get_meta(_meta_key(ticker)))


def due(store, tickers: list[str], today: date, now: datetime | None = None) -> list[str]:
    """Tunnukset, joiden tiedot on haettu ennen tätä päivää, vanhassa
    muodossa (:data:`FORMAT`) tai ei koskaan — paitsi jos haku epäonnistui
    viimeisen :data:`RETRY_AFTER`-ajan sisällä."""
    now = now or datetime.now()
    out = []
    for t in tickers:
        f = load(store, t)
        stale = f is None or f.fetched < today or f.version < FORMAT
        if stale and not _failed_recently(store, t, now):
            out.append(t)
    return out


@limited
def fetch_one(yf, ticker: str, today: date) -> Fundamentals | None:
    """Hae yhden tunnuksen tiedot. Verkko- ja jäsennysvirheissä None
    (vanhat talletetut tiedot jäävät voimaan)."""
    try:
        t = yf.Ticker(ticker)
        info = t.info or {}
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(info, dict) or not info.get("quoteType"):
        return None
    kept = {k: info[k] for k in INFO_FIELDS
            if k in info and isinstance(info[k], (int, float, str))
            and not isinstance(info[k], bool)}
    statements: list[tuple[int, dict[str, float]]] = []
    try:
        inc = t.income_stmt
        if inc is not None and not inc.empty:
            for col in list(inc.columns)[:2]:
                rows = {}
                for src, name in STATEMENT_ROWS:
                    if src in inc.index:
                        v = inc.loc[src, col]
                        if v == v:                      # NaN pois
                            rows[name] = float(v)
                if rows:
                    statements.append((col.year, rows))
    except Exception:  # noqa: BLE001
        pass
    earnings: list[date] = []
    try:
        cal = t.calendar or {}
        for d in cal.get("Earnings Date") or []:
            if isinstance(d, datetime):
                d = d.date()
            if isinstance(d, date):
                earnings.append(d)
    except Exception:  # noqa: BLE001
        pass
    ratings: dict[str, int] = {}
    try:
        rec = t.recommendations
        if rec is not None and not rec.empty:
            row = rec.iloc[0]
            if "period" not in rec.columns or row.get("period") == "0m":
                ratings = {k: int(row[k]) for k in RATING_KEYS
                           if k in rec.columns and row[k] == row[k]}
    except Exception:  # noqa: BLE001
        pass
    return Fundamentals(ticker, today, kept, statements, earnings, ratings)


def download(tickers: list[str], today: date | None = None
             ) -> list[tuple[str, Fundamentals | None]] | None:
    """Pelkkä verkkohaku: ``tickers`` rinnakkain, ei kantaa. Voidaan ajaa
    taustasäikeessä; tallennus :func:`save`lla kutsuvassa säikeessä.
    None, jos yfinance puuttuu (ei hakua, ei epäonnistumismerkintöjä)."""
    if not tickers:
        return []
    try:
        import yfinance as yf
    except ImportError:
        return None
    today = today or date.today()
    found = background.run_all(tickers, lambda t: fetch_one(yf, t, today),
                               _WORKERS, name="tunnusluvut")
    return list(zip(tickers, found, strict=True))


def save(store, results: list[tuple[str, Fundamentals | None]] | None,
         now: datetime | None = None) -> int:
    """Talleta :func:`download`in tulokset: onnistuneet tietoina,
    epäonnistuneille hakuaika (ks. :func:`due`). Palauttaa talletettujen
    määrän."""
    now = now or datetime.now()
    saved = 0
    for t, f in results or []:
        if f is not None:
            store.set_meta(_meta_key(f.ticker), f.to_json())
            saved += 1
        else:
            Marks(store).set(FUNDAMENTALS_FAILED, t, now.isoformat(timespec="seconds"))
    return saved

