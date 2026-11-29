"""Omistusnäkymän Yhtiö-välilehti: Yahoon tunnusluvut ryhmiteltyinä."""

from __future__ import annotations

from datetime import UTC, date, datetime

from PySide6.QtWidgets import (
    QGridLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from ..format import num, pct
from ..fundamentals import STATEMENT_ROWS as _STATEMENT_ROWS
from .widgets import Card, StatRow


def _money(value: float | None, currency: str) -> str:
    """Iso rahasumma luettavasti: 1,23 mrd € / 456,7 milj. €."""
    if value is None:
        return "–"
    unit = "€" if currency == "EUR" else currency
    a = abs(value)
    if a >= 1e9:
        return f"{num(value / 1e9, 2)} mrd {unit}"
    if a >= 1e6:
        return f"{num(value / 1e6, 1)} milj. {unit}"
    return f"{num(value, 0)} {unit}"


#: Yahoon ``recommendationKey`` suomeksi.
_RECOMMENDATION = {"strong_buy": "vahva osto", "buy": "osto", "hold": "pito",
                   "underperform": "alipaino", "sell": "myynti"}


def company_rows(f, today: date, price: float | None = None,
                 ) -> list[tuple[str, list[tuple[str, str, str]]]]:
    """Yhtiöpaneelin ryhmät: [(otsikko, [(nimi, arvo, vihje)])]. Puuttuvat
    arvot jätetään pois; tyhjä ryhmä jätetään pois. ``price``: nykyinen
    kurssi noteerausvaluutassa (tavoitehinnan eroon); None = Yahoon kurssi
    hakuhetkeltä."""
    cur = f.get("currency") or "EUR"
    fcur = f.get("financialCurrency") or cur
    unit = "€" if cur == "EUR" else cur
    funit = "€" if fcur == "EUR" else fcur

    def n(key, decimals=1):
        v = f.num(key)
        return None if v is None else num(v, decimals)

    def share(key):
        v = f.num(key)
        return None if v is None else pct(v, 1, sign=False)

    groups: list[tuple[str, list[tuple[str, str | None, str]]]] = []
    nxt, last = f.next_report(today), f.last_report(today)
    if nxt:
        report = f"{nxt:%d.%m.%Y}"
        report_name = "Seuraava raportti"
    elif last:
        report = f"{last:%d.%m.%Y} — seuraava ei vielä tiedossa"
        report_name = "Viimeisin raportti"
    else:
        report, report_name = "ei tiedossa", "Raporttipäivä"
    groups.append(("Arvostus", [
        (report_name, report, "Yahoo Financen raporttipäivä"),
        ("Markkina-arvo", _money(f.num("marketCap"), cur) if f.num("marketCap") else None,
         "Osakkeiden määrä × kurssi"),
        ("P/E", n("trailingPE"), "Kurssi / viimeisen 12 kk osakekohtainen tulos"),
        ("P/E ennuste", n("forwardPE"), "Kurssi / analyytikoiden ennustama tulos"),
        ("P/B", n("priceToBook", 2), "Kurssi / osakekohtainen oma pääoma"),
        ("EV/EBITDA", n("enterpriseToEbitda"),
         "Yritysarvo (markkina-arvo + nettovelka) / EBITDA"),
        ("Yritysarvo (EV)", _money(f.num("enterpriseValue"), cur)
         if f.num("enterpriseValue") else None, "Markkina-arvo + nettovelka"),
        ("Beta", n("beta", 2), "Kurssin herkkyys markkinan liikkeille (1 = markkina)"),
    ]))
    c = f.consensus()
    target = f.target()
    now = price or f.num("currentPrice")
    lo_t, hi_t = f.num("targetLowPrice"), f.num("targetHighPrice")
    mean = f.num("recommendationMean")
    key = _RECOMMENDATION.get(f.get("recommendationKey") or "")
    groups.append(("Analyytikot", [
        ("Suositukset", f"{c[0]} osto · {c[1]} pito · {c[2]} myynti" if c else None,
         "Yahoo Finance, kuluva kuukausi. Vahva osto on laskettu ostoksi ja "
         "vahva myynti myynniksi."),
        ("Yhteenveto", (f"{key} ({num(mean, 2)} / 5)" if mean is not None else key)
         if key else None,
         "Yahoon keskiarvo asteikolla 1 = vahva osto … 5 = vahva myynti. Voi "
         "perustua eri hetken tietoihin kuin suositusjakauma."),
        ("Tavoitehinta (mediaani)", f"{num(target, 2)} {unit}"
         + (f"  ({pct(f.target_gap(price), 1)})" if now else "") if target else None,
         "Analyytikoiden tavoitehintojen mediaani; suluissa ero nykykurssiin"),
        ("Tavoitehinnat", f"{num(lo_t, 2)} – {num(hi_t, 2)} {unit}"
         if lo_t and hi_t else None, "Matalin ja korkein tavoitehinta"),
        ("Analyytikoita", num(f.num("numberOfAnalystOpinions"), 0)
         if f.num("numberOfAnalystOpinions") else None,
         "Tavoitehinnan antaneiden analyytikoiden määrä"),
    ]))
    groups.append(("Tulos 12 kk", [
        ("Liikevaihto", _money(f.num("totalRevenue"), fcur)
         if f.num("totalRevenue") else None, "Viimeiset 12 kuukautta"),
        ("EBITDA", _money(f.num("ebitda"), fcur) if f.num("ebitda") else None,
         "Käyttökate, viimeiset 12 kuukautta"),
        ("Nettotulosprosentti", share("profitMargins"), "Nettotulos / liikevaihto"),
        ("EPS", f"{n('trailingEps', 2)} {funit}" if f.num("trailingEps") is not None
         else None, "Osakekohtainen tulos, viimeiset 12 kk"),
        ("EPS ennuste", f"{n('forwardEps', 2)} {funit}" if f.num("forwardEps") is not None
         else None, "Analyytikoiden ennuste"),
        ("ROE", share("returnOnEquity"), "Oman pääoman tuotto"),
    ]))
    for year, rows in f.statements:
        items = [(name, _money(rows.get(name), fcur) if name in rows else None,
                  f"Tilinpäätös {year}") for _src, name in _STATEMENT_ROWS]
        rev, op = rows.get("Liikevaihto"), rows.get("Liikevoitto")
        if rev and op is not None:
            items.append(("Liikevoitto-%", pct(op / rev, 1, sign=False),
                          "Liikevoitto / liikevaihto"))
        groups.append((f"Tilinpäätös {year}", items))
    debt = f.num("debtToEquity")
    groups.append(("Tase", [
        ("Oma pääoma / osake", f"{n('bookValue', 2)} {funit}"
         if f.num("bookValue") is not None else None, "Kirjanpitoarvo osaketta kohden"),
        ("Velka / oma pääoma", pct(debt / 100, 0, sign=False) if debt is not None else None,
         "Velat / oma pääoma (Yahoo, totalDebt). Pankeille ei vertailukelpoinen."),
    ]))
    ex = f.num("exDividendDate")
    ex_text = None
    if ex:
        try:
            ex_text = f"{datetime.fromtimestamp(ex, UTC):%d.%m.%Y}"
        except (OverflowError, OSError, ValueError):
            ex_text = None
    dy = f.dividend_yield
    groups.append(("Osinko", [
        ("Vuosiosinko", f"{n('dividendRate', 2)} {unit}"
         if f.num("dividendRate") is not None else None, "Yahoon vuosiosinko osaketta kohden"),
        ("Osinkotuotto", pct(dy, 2, sign=False) if dy is not None else None,
         "Vuosiosinko / kurssi"),
        ("Osinkosuhde", share("payoutRatio"), "Osingot / nettotulos"),
        ("Irtoamispäivä", ex_text, "Yahoon viimeisin tai tuleva irtoamispäivä"),
    ]))
    hi, lo = f.num("fiftyTwoWeekHigh"), f.num("fiftyTwoWeekLow")
    emp = f.num("fullTimeEmployees")
    groups.append(("Muut", [
        ("52 vk ylin", f"{num(hi, 2)} {unit}" if hi is not None else None, ""),
        ("52 vk alin", f"{num(lo, 2)} {unit}" if lo is not None else None, ""),
        ("Toimiala", f.get("sector"), f.get("industry") or ""),
        ("Henkilöstö", num(emp, 0) if emp else None, ""),
        ("Maa", f.get("country"), ""),
    ]))
    out = []
    for title, items in groups:
        kept = [(a, b, c) for a, b, c in items if b]
        if kept:
            out.append((title, kept))
    return out


def company_widget(f, today: date, price: float | None = None) -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 8, 0, 0)
    if f is None:
        msg = QLabel("Yhtiön tunnuslukuja ei ole. Ne haetaan Yahoo Financesta kerran "
                     "päivässä omistuksessa oleville osakkeille, joilla on Yahoo-tunnus "
                     "(ei rahastoille eikä kryptoille), kun ohjelma on online-tilassa.")
        msg.setWordWrap(True)
        msg.setObjectName("Subtle")
        lay.addWidget(msg)
        lay.addStretch(1)
        return w
    grid = QGridLayout()
    grid.setHorizontalSpacing(12)
    grid.setVerticalSpacing(12)
    groups = company_rows(f, today, price)
    columns = 3
    for i, (title, items) in enumerate(groups):
        card = Card(name="Panel")
        box = QVBoxLayout(card)
        box.setContentsMargins(14, 8, 14, 8)
        box.setSpacing(0)
        head = QLabel(title)
        head.setStyleSheet("font-weight: 700;")
        box.addWidget(head)
        for name, value, tip in items:
            row = StatRow(name, value)
            if tip:
                row.setToolTip(tip)
            box.addWidget(row)
        box.addStretch(1)
        grid.addWidget(card, i // columns, i % columns)
    lay.addLayout(grid)
    src = QLabel(f"Lähde: Yahoo Finance, haettu {f.fetched:%d.%m.%Y}. Tiedot ovat "
                 "Yahoon epävirallisesta rajapinnasta eikä niitä ole tarkistettu.")
    src.setObjectName("Subtle")
    src.setWordWrap(True)
    lay.addWidget(src)
    lay.addStretch(1)
    return w
