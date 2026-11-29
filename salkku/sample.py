"""Keksitty esimerkkisalkku: Nordnet-muotoinen tapahtumavienti ja synteettiset
kurssit.

Kaikki tässä on keksittyä — kaupat, summat ja kurssit. Kurssit ovat
deterministinen satunnaiskävely (sama siemen = sama data), ja kauppahinnat
otetaan samasta sarjasta, joten salkun arvostus on johdonmukainen.
Instrumentit ovat oikeita (ISIN ja Yahoo-tunnus), jotta tunnuskartta ja
valuuttamuunnos toimivat kuten oikealla salkulla; niiden tunnukset
kirjoitetaan esimerkin ``instruments.json``iin (:func:`write`).

Käyttö:

* testit: ``write(data_dir)`` luo tapahtumaviennin ja kurssivälimuistin
  (``tests/conftest.py``)
* kokeilu ilman omaa dataa::

      python -m salkku.sample esimerkki
      set SALKKU_DATA_DIR=esimerkki        (Windows; macOS/Linux: export ...)
      python main.py --offline

  ``--offline`` on tärkeä: muuten ohjelma hakee oikeat kurssit Yahoosta,
  eivätkä ne täsmää keksittyihin kauppahintoihin.
"""

from __future__ import annotations

import json
import math
import random
import sys
from datetime import date, timedelta
from pathlib import Path

from .kinds import fx_ticker, is_fx_ticker
from .weekdays import next_weekday, weekdays_between

START = date(2023, 12, 1)
END = date(2026, 10, 30)

#: Tunnus -> (alkuarvo, vuosivolatiliteetti, vuosittainen trendi).
_SERIES: dict[str, tuple[float, float, float]] = {
    "NOKIA.HE": (3.40, 0.30, 0.10),
    "KESKOB.HE": (18.50, 0.22, 0.04),
    "0P0001K6NI.F": (120.0, 0.14, 0.09),
    "INTC": (45.0, 0.40, -0.15),
    "^OMXHGI": (25000.0, 0.17, 0.06),
    "^GSPC": (4600.0, 0.16, 0.10),
    "EURUSD=X": (1.09, 0.07, 0.0),
}

#: (nimi, ISIN, tunnus, valuutta)
NOKIA = ("Nokia", "FI0009000681", "NOKIA.HE", "EUR")
KESKO = ("Kesko B", "FI0009000202", "KESKOB.HE", "EUR")
WORLD = ("Nordnet Maailma Indeksi", "IE00BMTD2H47", "0P0001K6NI.F", "EUR")
INTEL = ("Intel", "US4581401001", "INTC", "USD")
INSTRUMENTS = (NOKIA, KESKO, WORLD, INTEL)

#: Kotimaisen osingon ennakonpidätys: 25,5 % × 85 % veronalaisesta osasta.
_TAX_RATE = 0.255 * 0.85
#: Luoton vuosikorko, veloitetaan kuun viimeisenä arkipäivänä.
_CREDIT_RATE = 0.06

COLUMNS = [
    "Id", "Kirjauspäivä", "Kauppapäivä", "Maksupäivä", "Salkku",
    "Tapahtumatyyppi", "Arvopaperi", "ISIN", "Määrä", "Kurssi", "Korko",
    "Kokonaiskulut", "Valuutta", "Summa", "Valuutta", "Hankinta-arvo",
    "Valuutta", "Tulos", "Valuutta", "Kokonaismäärä", "Saldo", "Vaihtokurssi",
    "Tapahtumateksti", "Mitätöintipäivä", "Laskelma", "Vahvistusnumero",
    "Välityspalkkio", "Valuutta", "Viitevaluuttakurssi", "Alkuperäinen korko",
]


def synthetic_prices(seed: int = 2024) -> dict[str, list[tuple[date, float]]]:
    """Päätöskurssit arkipäiville ``START``–``END``."""
    rng = random.Random(seed)
    days = weekdays_between(START, END)
    out: dict[str, list[tuple[date, float]]] = {}
    for ticker in sorted(_SERIES):
        value, vol, drift = _SERIES[ticker]
        digits = 4 if is_fx_ticker(ticker) else 3
        rows = []
        for d in days:
            rows.append((d, round(value, digits)))
            shock = rng.gauss(0.0, 1.0)
            value *= math.exp((drift - vol * vol / 2) / 252 + vol / math.sqrt(252) * shock)
        out[ticker] = rows
    return out


def _fi(x: float, digits: int = 2) -> str:
    """Suomalainen lukumuoto kuten viennissä: '582,52', '-24,4', '800'."""
    s = f"{round(x, digits):.{digits}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s.replace(".", ",")


def _month_ends(a: date, b: date) -> list[date]:
    """Kuukausien viimeiset arkipäivät välillä [a, b]."""
    out = []
    for d in weekdays_between(a, b):
        nxt = next_weekday(d + timedelta(days=1))
        if nxt.month != d.month:
            out.append(d)
    return out


# (päivä, laji, parametrit) — päivä siirretään tarvittaessa seuraavaan arkipäivään.
_EVENTS: list[tuple[date, str, dict]] = [
    (date(2024, 1, 8), "deposit", {"amount": 5000.0}),
    (date(2024, 1, 9), "buy", {"inst": NOKIA, "qty": 600, "fee": 7.0}),
    (date(2024, 1, 10), "buy", {"inst": WORLD, "eur": 1500.0, "fee": 0.0}),
    (date(2024, 2, 15), "buy", {"inst": KESKO, "qty": 60, "fee": 7.0}),
    (date(2024, 3, 20), "buy", {"inst": INTEL, "qty": 15, "fee": 15.0}),
    (date(2024, 4, 10), "dividend", {"inst": KESKO, "per_share": 1.08}),
    (date(2024, 4, 25), "dividend", {"inst": NOKIA, "per_share": 0.10}),
    (date(2024, 6, 3), "deposit", {"amount": 2000.0, "realtime": True}),
    (date(2024, 6, 4), "buy", {"inst": NOKIA, "qty": 400, "fee": 7.0}),
    (date(2024, 8, 30), "fee", {"amount": 9.50, "text": "Palvelumaksu"}),
    (date(2024, 11, 12), "sell", {"inst": NOKIA, "qty": 700, "fee": 7.0}),
    (date(2025, 2, 3), "sell", {"inst": INTEL, "qty": 15, "fee": 15.0}),
    (date(2025, 3, 3), "buy", {"inst": KESKO, "qty": 80, "fee": 7.0}),
    (date(2025, 4, 9), "dividend", {"inst": KESKO, "per_share": 1.10}),
    (date(2025, 4, 24), "dividend", {"inst": NOKIA, "per_share": 0.12}),
    (date(2025, 6, 2), "withdrawal", {"amount": 1000.0}),
    (date(2025, 9, 15), "buy", {"inst": WORLD, "eur": 2000.0, "fee": 0.0}),
    (date(2026, 1, 20), "buy", {"inst": NOKIA, "qty": 500, "fee": 7.0}),
    (date(2026, 4, 8), "dividend", {"inst": KESKO, "per_share": 1.12}),
    (date(2026, 4, 23), "dividend", {"inst": NOKIA, "per_share": 0.14}),
    (date(2026, 5, 4), "deposit", {"amount": 1500.0}),
    (date(2026, 9, 10), "sell", {"inst": KESKO, "qty": 50, "fee": 7.0}),
    (date(2026, 10, 15), "buy", {"inst": WORLD, "eur": 500.0, "fee": 0.0}),
]


def build_rows(prices: dict[str, list[tuple[date, float]]]) -> list[list[str]]:
    """Viennin rivit vanhimmasta uusimpaan (vienti itse on uusin ensin)."""
    px = {t: dict(rows) for t, rows in prices.items()}

    def close(ticker: str, d: date) -> float:
        return px[ticker][d]

    def eur_per(cur: str, d: date) -> float:
        return 1.0 if cur == "EUR" else round(1.0 / close(fx_ticker("EUR", cur), d), 6)

    cash = 0.0
    qty: dict[str, float] = {}
    cost: dict[str, float] = {}          # keskihinta-kirjanpito Tulos-saraketta varten
    rows: list[list[str]] = []

    def row(d: date, kind: str, *, booked: date | None = None, inst=None,
            q: float = 0.0, price: float = 0.0, fee: float = 0.0,
            amount: float, cost_value: float | None = None,
            result: float | None = None, text: str = "", fx: float = 0.0) -> None:
        nonlocal cash
        cash = round(cash + amount, 2)
        r = [""] * len(COLUMNS)
        r[0] = str(1_000_000_001 + len(rows))
        r[1] = (booked or d).isoformat()
        r[2] = d.isoformat()
        r[3] = (booked or d).isoformat()
        r[5] = kind
        if inst:
            name, isin, _ticker, cur = inst
            r[6], r[7] = name, isin
            r[8] = _fi(q, 4)
            r[9] = _fi(price, 4)
            r[11], r[12] = _fi(fee), "EUR"
            r[16] = r[18] = cur
            r[19] = _fi(qty.get(isin, 0.0), 4)
            if fx:
                r[21] = _fi(fx, 6)
        r[13], r[14] = _fi(amount), "EUR"
        if cost_value is not None:
            r[15] = _fi(cost_value)
        if result is not None:
            r[17] = _fi(result)
        r[20] = _fi(cash)
        r[22] = text
        rows.append(r)

    events = sorted(((next_weekday(d), k, a) for d, k, a in _EVENTS),
                    key=lambda e: e[0])
    month_ends = _month_ends(START, END)
    mi = 0

    for d, kind, a in events:
        # Luoton korko kuukausittain ennen tämän päivän tapahtumia.
        while mi < len(month_ends) and month_ends[mi] < d:
            if cash < 0:
                row(month_ends[mi], "LAINAKORKO",
                    amount=round(cash * _CREDIT_RATE / 12, 2))
            mi += 1

        if kind in ("deposit", "withdrawal"):
            sign = 1 if kind == "deposit" else -1
            if kind == "deposit" and a.get("realtime"):
                row(d, "Reaaliaikainen talle", amount=a["amount"],
                    text="Talletus (pankin kautta)")
            else:
                row(d, "TALLETUS" if sign > 0 else "NOSTO",
                    amount=sign * a["amount"], text="Talletus" if sign > 0 else "Nosto")
        elif kind == "fee":
            row(d, "MAKSU", amount=-a["amount"], text=a["text"])
            row(d, "ALV", amount=-round(a["amount"] * 0.255, 2), text="Arvonlisävero")
        elif kind in ("buy", "sell"):
            inst = a["inst"]
            _name, isin, ticker, cur = inst
            price = close(ticker, d)
            fx = eur_per(cur, d)
            q = a.get("qty") or round(a["eur"] / (price * fx), 4)
            gross = q * price * fx
            if kind == "buy":
                amount = -round(gross + a["fee"], 2)
                qty[isin] = round(qty.get(isin, 0.0) + q, 4)
                cost[isin] = cost.get(isin, 0.0) - amount
                row(d, "OSTO", inst=inst, q=q, price=price, fee=a["fee"],
                    amount=amount, cost_value=-amount, result=0.0,
                    fx=fx if cur != "EUR" else 0.0)
            else:
                amount = round(gross - a["fee"], 2)
                avg = cost[isin] / qty[isin]
                result = amount - avg * q
                cost[isin] -= avg * q
                qty[isin] = round(qty[isin] - q, 4)
                row(d, "MYYNTI", inst=inst, q=q, price=price, fee=a["fee"],
                    amount=amount, result=result, fx=fx if cur != "EUR" else 0.0)
        elif kind == "dividend":
            inst = a["inst"]
            _name, isin, ticker, _cur = inst
            held = qty.get(isin, 0.0)
            gross = round(held * a["per_share"], 2)
            booked = next_weekday(d + timedelta(days=8))
            text = f"Osinko {ticker.split('.')[0]} {a['per_share']} EUR/osake"
            row(d, "OSINKO", booked=booked, inst=inst, q=held,
                price=a["per_share"], amount=gross, text=text)
            row(d, "ENNAKKOPIDÄTYS", booked=booked, inst=inst, q=held,
                amount=-round(gross * _TAX_RATE, 2), text=text)

    # Kokonaismäärä osinkoriveillä on Nordnetin viennissä 0.
    for r in rows:
        if r[5] in ("OSINKO", "ENNAKKOPIDÄTYS"):
            r[19] = "0"
    return rows


def write_export(path: Path, prices: dict[str, list[tuple[date, float]]] | None = None) -> Path:
    """Kirjoita tapahtumavienti Nordnetin muodossa (UTF-16, sarkain, uusin ensin)."""
    rows = build_rows(prices or synthetic_prices())
    lines = ["\t".join(COLUMNS)] + ["\t".join(r) for r in reversed(rows)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\r\n".join(lines) + "\r\n", encoding="utf-16")
    return path


def write(data_dir: Path) -> None:
    """Luo ``data_dir``iin esimerkkivienti (``import/``), kurssivälimuisti,
    tunnuskartta ja asetukset, joissa verkkohaku on pysyvästi pois päältä.

    Esimerkki käyttää oikeita tickereitä keksityillä kursseilla. Verkkohaku
    kirjoittaisi niiden päälle Yahoon oikeat kurssit (``refresh_overlap_days``
    taaksepäin), ja esimerkin luvut muuttuisivat mielivaltaisiksi — siksi
    offline ei jää ``--offline``-lipun muistamisen varaan.
    """
    from .pricestore import PriceStore

    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "settings.json").write_text(
        json.dumps({"offline": True}, indent=2), encoding="utf-8")
    (data_dir / "instruments.json").write_text(json.dumps(
        [{"key": isin, "name": name, "ticker": ticker, "currency": cur}
         for name, isin, ticker, cur in INSTRUMENTS],
        ensure_ascii=False, indent=2), encoding="utf-8")
    prices = synthetic_prices()
    write_export(data_dir / "import" / "esimerkki-vienti.csv", prices)
    store = PriceStore(data_dir / "salkku.db")
    try:
        for ticker, rows in prices.items():
            store.upsert(ticker, rows)
    finally:
        store.close()


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("Käyttö: python -m salkku.sample <kansio>")
        return 2
    target = Path(argv[0]).resolve()
    if (target / "salkku.db").exists() or (target / "import").exists():
        print(f"{target} sisältää jo dataa — valitse tyhjä kansio.")
        return 1
    write(target)
    print(f"Esimerkkisalkku luotu: {target}\n\n"
          f"Käynnistä se näin.\n\n"
          f"Windowsissa (PowerShell):\n"
          f'  $env:SALKKU_DATA_DIR = "{target}"; python main.py --offline\n\n'
          f"macOS/Linux:\n"
          f'  SALKKU_DATA_DIR="{target}" python main.py --offline\n')
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
