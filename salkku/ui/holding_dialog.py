"""Omistusnäkymä: yhden arvopaperin tiedot, kurssikäyrä, erät ja tapahtumat.

Avautuu Omistukset- ja Suljetut positiot -taulukon kaksoisnapsautuksella sekä
Tapahtumat-välilehden valikosta. Ikkuna ei lukitse pääikkunaa, joten
useampaa arvopaperia voi katsoa rinnakkain. Luvut tulevat
:mod:`salkku.holding`ista (ei Qt:ta, testattavissa).
"""

from __future__ import annotations

import re
from datetime import date

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QScrollArea,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..format import eur, num, pct, price_decimals, qty
from ..holding import HoldingDetail
from ..models import tx_sort_key
from .company_panel import company_widget
from .price_chart import PriceChart
from .tables import TransactionsModel
from .theme import PALETTE, color_for
from .widgets import Card, StatRow

_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
#: Oikea ISIN; kryptoilla ja ISINittömillä avaimena on tunnus tai nimi.
_ISIN = re.compile(r"[A-Z]{2}[A-Z0-9]{9}[0-9]")


def _days_text(days: int | None) -> str:
    if days is None:
        return "–"
    years, rest = divmod(days, 365)
    if years:
        return f"{days} pv ({years} v {rest // 30} kk)"
    return f"{days} pv"


#: Tunnuslukupaneeli sarakkeittain: (avain, nimi).
_STATS = [
    [("qty", "Määrä"), ("value", "Markkina-arvo"), ("cost", "Hankinta-arvo (FIFO)"),
     ("avg", "Keskihankintahinta"), ("hi52", "52 vk ylin")],
    [("unrealized", "Avoin tuotto"), ("realized", "Toteutunut tuotto"),
     ("dividends", "Osingot (brutto)"), ("taxes", "Lähdeverot"),
     ("lo52", "52 vk alin")],
    [("total", "Kokonaistuotto"), ("xirr", "XIRR (vuosituotto)"),
     ("weight", "Osuus salkusta"), ("held", "Omistusaika"),
     ("from_hi", "Kurssi 52 vk ylimmästä")],
]
_STAT_TIPS = {
    "cost": "Jäljellä olevien erien hankintameno kuluineen; vanhin erä "
            "katsotaan aina myydyksi ensin.",
    "avg": "Keskihankintahinta kuluineen. Informatiivinen — tuotot lasketaan "
           "FIFO-hankintamenosta.",
    "unrealized": "Markkina-arvo − FIFO-hankinta-arvo",
    "realized": "Kaikkien myyntien tulos: luovutushinta myyntikulujen jälkeen "
                "− myytyjen erien hankintameno (erittely Myynnit-välilehdellä)",
    "dividends": "Kaikki tälle arvopaperille maksetut osingot ennen veroja, "
                 "myös jo myytyjen osakkeiden",
    "taxes": "Osingoista pidätetyt verot (ei vähennetty kokonaistuotosta, "
             "kuten ei muuallakaan ohjelmassa)",
    "total": "Avoin tuotto + toteutunut tuotto + osingot (brutto)",
    "xirr": "Nykyisen omistusjakson (viimeisimmästä kerrasta, kun omistus "
            "oli nolla) rahapainotettu vuosituotto: ostot, myynnit ja osingot "
            "kassavirtoina, nykyarvo loppuarvona. Lyhyellä jaksolla "
            "vuositettu luku voi olla suuri. Ei laskettavissa myydylle, "
            "jos arvopaperia on siirretty tilille tai pois (esim. "
            "lisäosakkeet), tai jos aikaa on alle 30 päivää.",
    "hi52": "Korkein päätöskurssi euroina viimeisen 52 viikon ajalta "
            "(nykyinen kurssi mukaan lukien)",
    "lo52": "Matalin päätöskurssi euroina viimeisen 52 viikon ajalta "
            "(nykyinen kurssi mukaan lukien)",
    "from_hi": "Nykyinen kurssi / 52 viikon ylin − 1",
    "held": "Avoimella omistuksella vanhimman jäljellä olevan erän "
            "ostopäivästä, myydyllä ensimmäisestä ostosta viimeiseen kauppaan",
}

#: Osingot-välilehden tunnusluvut sarakkeittain.
_DIV_STATS = [
    [("next_ex", "Irtoamispäivä"), ("next_pay", "Maksupäivä"),
     ("annual", "Vuosiosinko (Yahoo)")],
    [("expected", "Odotettu vuosiosinko omistukselle"),
     ("remaining", "Tänä vuonna vielä tulossa (arvio)"),
     ("fwd_yield", "Osinkotuotto (Yahoo, nykykurssi)")],
    [("yoc", "Osinkotuotto hankinta-arvolle (12 kk)"),
     ("ynow", "Osinkotuotto nykykurssilla (12 kk)"),
     ("per12", "Osingot viim. 12 kk €/osake")],
]
_DIV_TIPS = {
    "next_ex": "Yahoon ilmoittama seuraava tai viimeisin irtoamispäivä",
    "annual": "Yahoon vuosiosinko €/osake (viimeisin osinko suluissa), "
              "muunnettu euroiksi nykykurssilla",
    "expected": "Vuosiosinko €/osake × nykyinen määrä (brutto)",
    "remaining": "Kuluvan vuoden vielä saamatta oleva osinko — sama arvio "
                 "kuin Osingot-välilehden Tuleva-sarakkeessa (brutto)",
    "fwd_yield": "Yahoon vuosiosinko / nykyinen kurssi",
    "yoc": "Viimeisen 12 kk osingot €/osake × nykyinen määrä / "
           "FIFO-hankinta-arvo",
    "ynow": "Viimeisen 12 kk osingot €/osake / nykyinen kurssi",
    "per12": "Irtoamispäivän mukaan viimeisen 365 päivän osingot "
             "osaketta kohden",
}


def _stat_grid(grid: QGridLayout, columns: list[list[tuple[str, str]]],
               tips: dict[str, str]) -> dict[str, StatRow]:
    """Nimi–arvo-rivit ruudukkoon sarakkeittain; palauttaa rivit avaimittain."""
    rows: dict[str, StatRow] = {}
    for c, column in enumerate(columns):
        for r, (key, label) in enumerate(column):
            row = StatRow(label)
            if key in tips:
                row.setToolTip(tips[key])
            grid.addWidget(row, r, c)
            rows[key] = row
    return rows


def _table(headers: list[str], tooltips: list[str] | None = None) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    if tooltips:
        for i, tip in enumerate(tooltips):
            t.horizontalHeaderItem(i).setToolTip(tip)
    t.verticalHeader().setVisible(False)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    t.setAlternatingRowColors(True)
    t.setShowGrid(False)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    return t


def _fill(table: QTableWidget, rows: list[list[tuple[str, float | None]]]) -> None:
    """Rivit (teksti, väritysarvo) -pareina; ensimmäinen sarake vasemmalle."""
    table.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, (text, colorize) in enumerate(row):
            item = QTableWidgetItem(text)
            if c:
                item.setTextAlignment(_RIGHT)
            if colorize is not None:
                item.setForeground(QColor(color_for(colorize)))
            table.setItem(r, c, item)


class HoldingDialog(QDialog):
    """Yhden arvopaperin näkymä. ``edit_ticker``: pääikkunan hintalähteen
    vaihto (avain, nimi, ISIN). ``intraday_loader``: "1 pv" -käyrän haku
    (avain, krypto) -> palkit, ks. :meth:`PortfolioService.intraday`."""

    def __init__(self, detail: HoldingDetail, kind: str = "", crypto: bool = False,
                 edit_ticker=None, parent: QWidget | None = None,
                 period: str = "1V", intraday_loader=None):
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setModal(False)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.resize(1080, 940)
        self._edit_ticker = edit_ticker
        self.detail = detail

        # Sovelluksen tyylissä jokaisella widgetillä on taustaväri; paneelin
        # sisällä tekstit ja nimi–arvo-rivit ovat läpinäkyviä.
        self.setStyleSheet("QFrame#Panel QLabel, QFrame#Panel StatRow "
                           "{ background: transparent; }")
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        root.addLayout(self._build_header())
        stats = Card(name="Panel")
        grid = QGridLayout(stats)
        grid.setContentsMargins(16, 10, 16, 10)
        grid.setHorizontalSpacing(32)
        self.rows = _stat_grid(grid, _STATS, _STAT_TIPS)
        root.addWidget(stats)

        self.chart = PriceChart(self, period)
        self.chart.intraday_loader = intraday_loader
        root.addWidget(self.chart, 3)

        self.tabs = QTabWidget()
        self._build_tables()
        self.div_tab = self._build_dividends_tab()
        self.company_scroll = QScrollArea()
        self.company_scroll.setWidgetResizable(True)
        self.company_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.tabs.addTab(self.lots_table, "Hankintaerät")
        self.tabs.addTab(self.sales_table, "Myynnit")
        self.tabs.addTab(self.periods_table, "Tuotto jaksoittain")
        self.tabs.addTab(self.div_tab, "Osingot")
        self.tabs.addTab(self.company_scroll, "Yhtiö")
        self.tabs.addTab(self.tx_view, "Tapahtumat")
        root.addWidget(self.tabs, 3)

        self.set_detail(detail, kind, crypto)

    def _build_header(self) -> QHBoxLayout:
        """Otsikkorivi: nimi, tunnisteet, kurssi, muutos ja hintalähteen vaihto."""
        head = QHBoxLayout()
        names = QVBoxLayout()
        self.name_label = QLabel("")
        self.name_label.setStyleSheet("font-size: 22px; font-weight: 700;")
        self.sub_label = QLabel("")
        self.sub_label.setObjectName("Subtle")
        self.sub_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        names.addWidget(self.name_label)
        names.addWidget(self.sub_label)
        head.addLayout(names, 1)
        prices = QVBoxLayout()
        self.price_label = QLabel("")
        self.price_label.setStyleSheet("font-size: 22px; font-weight: 700;")
        self.price_label.setAlignment(_RIGHT)
        self.change_label = QLabel("")
        self.change_label.setAlignment(_RIGHT)
        prices.addWidget(self.price_label)
        prices.addWidget(self.change_label)
        head.addLayout(prices)
        self.ticker_button = QPushButton("Vaihda hintalähde…")
        self.ticker_button.setToolTip(
            "Aseta Yahoo Finance -tunnus. Tyhjä = arvo johdetaan omista kauppahinnoista.")
        self.ticker_button.clicked.connect(self._on_edit_ticker)
        head.addSpacing(12)
        head.addWidget(self.ticker_button, 0, Qt.AlignmentFlag.AlignTop)
        return head

    def _build_tables(self) -> None:
        """Hankintaerät, Myynnit, Tapahtumat ja Tuotto jaksoittain."""
        self.lots_table = _table(
            ["Ostopäivä", "Määrä kpl", "Hinta kuluineen €", "Hankintameno €",
             "Arvo nyt €", "Tuotto €", "Tuotto %", "Osingot €", "Omistettu",
             "Olettama €", "Verotettava €"],
            ["Erän ostopäivä (siirretyllä tai vaihdetulla erällä alkuperäinen)",
             "Erästä jäljellä oleva määrä", "Yhden kappaleen hankintahinta tämän oston "
             "kuluineen (vie hiiri solun päälle: kurssi ja kulut eriteltyinä)", "Määrä × hinta kuluineen",
             "Määrä × nykyinen kurssi",
             "Arvo nyt − hankintameno", "Tuotto € / hankintameno",
             "Erän nykyisille kappaleille maksetut osingot (brutto)",
             "Päiviä ostopäivästä",
             "Hankintameno-olettama, jos erä myytäisiin nykykurssilla: 20 % "
             "arvosta, 40 % kun erä on omistettu vähintään 10 vuotta. ✓ = "
             "olettama on todellista hankintamenoa edullisempi (vain voitollisella "
             "erällä; olettamalla ei voi syntyä tappiota). Olettamaa käytettäessä "
             "myyntikuluja ei voi vähentää erikseen.",
             "Arvio verotettavasta luovutusvoitosta (tai tappiosta), jos erä "
             "myytäisiin nykykurssilla: arvo − edullisempi hankintameno. "
             "Myyntikuluja ei ole huomioitu. Informatiivinen, ei veroneuvo."])
        # Paljon sarakkeita: leveys sisällön mukaan, vaakavieritys tarvittaessa.
        self.lots_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents)
        self.lots_table.horizontalHeader().setStretchLastSection(True)
        self.sales_table = _table(
            ["Myyntipäivä", "Määrä kpl", "Myyntihinta €", "Kulut €",
             "Luovutushinta €", "Hankintameno €", "Tulos €", "Tulos %"],
            ["Kauppapäivä", "Myyty määrä", "Määrä × kurssi euroina ennen kuluja",
             "Myynnin kulut (välityspalkkio ym.)",
             "Myyntihinta − kulut (viennin Summa)",
             "Myytyjen erien hankintameno kuluineen (FIFO)",
             "Luovutushinta − hankintameno", "Tulos € / hankintameno"])
        self.tx_model = TransactionsModel()
        self.tx_view = QTableView()
        self.tx_view.setModel(self.tx_model)
        self.tx_view.verticalHeader().setVisible(False)
        self.tx_view.setAlternatingRowColors(True)
        self.tx_view.setShowGrid(False)
        self.tx_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tx_view.horizontalHeader().setStretchLastSection(True)
        self.periods_table = _table(
            ["Jakso", "Kurssi %", "Alkuarvo €", "Ostot €", "Myynnit €", "Osingot €",
             "Loppuarvo €", "Tuotto €", "Tuotto %"],
            ["Sama jako kuin Tuottojaksot-välilehdellä",
             "Arvopaperin kurssimuutos euroina jaksolla (omistuksesta riippumatta)",
             "Omistuksen arvo jaksoa edeltävän päivän lopussa",
             "Jakson ostot kuluineen (ja rahattomat siirrot sisään hankinta-arvoon)",
             "Jakson myynnit kulujen jälkeen (ja siirrot pois)",
             "Jakson osingot (brutto, irtoamispäivän mukaan)",
             "Omistuksen arvo jakson lopussa",
             "Loppuarvo − alkuarvo − ostot + myynnit + osingot",
             "Tuotto € / (alkuarvo + ostot). Ei aikapainotettu: ostojen "
             "ajoitus vaikuttaa lukuun."])

    def _build_dividends_tab(self) -> QWidget:
        """Osingot-välilehti: tunnusluvut ja vuosittaiset osingot."""
        tab = QWidget()
        div_lay = QVBoxLayout(tab)
        div_lay.setContentsMargins(0, 8, 0, 0)
        div_card = Card(name="Panel")
        div_grid = QGridLayout(div_card)
        div_grid.setContentsMargins(16, 8, 16, 8)
        div_grid.setHorizontalSpacing(32)
        self.div_rows = _stat_grid(div_grid, _DIV_STATS, _DIV_TIPS)
        div_lay.addWidget(div_card)
        self.div_table = _table(
            ["Vuosi", "Osingot brutto €", "Verot €", "Netto €", "€ / osake"],
            ["Irtoamisvuosi", "Maksetut osingot ennen veroja",
             "Pidätetyt verot", "Brutto − verot",
             "Vuoden osakekohtaiset osingot yhteensä"])
        div_lay.addWidget(self.div_table, 1)
        return tab

    # ------------------------------------------------------------ data

    def set_detail(self, detail: HoldingDetail, kind: str = "", crypto: bool = False) -> None:
        self.detail = d = detail
        self._crypto = crypto
        self.setWindowTitle(f"{d.name} — Salkku")
        self.name_label.setText(d.name)
        isin = d.isin if _ISIN.fullmatch(d.isin or "") else ""
        parts = [d.ticker or "ei hintalähdettä", f"ISIN {isin}" if isin else "",
                 kind, d.currency, "" if d.is_open else "myyty"]
        self.sub_label.setText("  ·  ".join(p for p in parts if p))

        h = d.holding
        if h is not None and h.price:
            self.price_label.setText(self._price(h.price))
            when = self._quote_when(h)
            self.change_label.setText(
                f"{pct(h.day_change_pct)}  ({eur(h.day_change, sign=True)})  ·  {when}")
            self.change_label.setStyleSheet(f"color: {color_for(h.day_change)};")
        else:
            last = d.prices[-1] if d.prices else None
            self.price_label.setText(self._price(last[1]) if last else "–")
            self.change_label.setText(
                f"viimeisin päätöskurssi {last[0]:%d.%m.%Y}" if last else "")
            self.change_label.setStyleSheet(f"color: {PALETTE['muted']};")

        r = self.rows
        r["qty"].set_value(f"{qty(d.position.qty)} kpl" if d.is_open else "0 kpl")
        r["value"].set_value(eur(d.market_value))
        r["cost"].set_value(eur(d.fifo_cost) if d.is_open else "–")
        r["avg"].set_value(self._price(d.position.avg_price) if d.is_open else "–")
        upct = d.unrealized_pct
        r["unrealized"].set_value(
            eur(d.unrealized, sign=True) + (f"  ({pct(upct)})" if upct is not None else ""),
            d.unrealized)
        r["realized"].set_value(eur(d.realized, sign=True), d.realized)
        r["dividends"].set_value(eur(d.dividends), d.dividends)
        r["taxes"].set_value(eur(-d.taxes) if d.taxes else eur(0.0))
        r["total"].set_value(eur(d.total_return, sign=True), d.total_return)
        r["xirr"].set_value(pct(d.xirr) if d.xirr is not None else "–",
                            d.xirr if d.xirr is not None else 0.0)
        r["weight"].set_value(pct(d.weight, sign=False) if d.is_open else "–")
        since = f" (alkaen {d.held_since:%d.%m.%Y})" if d.held_since else ""
        r["held"].set_value(_days_text(d.held_days) + since)
        w52 = d.week52()
        if w52 is None:
            for k in ("hi52", "lo52", "from_hi"):
                r[k].set_value("–")
        else:
            hi, hi_day, lo, lo_day = w52
            r["hi52"].set_value(f"{self._price(hi)} ({hi_day:%d.%m.%y})")
            r["lo52"].set_value(f"{self._price(lo)} ({lo_day:%d.%m.%y})")
            now = d.holding.price if d.holding and d.holding.price else (
                d.prices[-1][1] if d.prices else None)
            gap = now / hi - 1.0 if now and hi else None
            r["from_hi"].set_value(pct(gap) if gap is not None else "–",
                                   gap if gap is not None else 0.0)

        self.chart.set_detail(d, crypto)

        _fill(self.lots_table, [
            [(f"{lot.date:%d.%m.%Y}", None), (qty(lot.qty), None),
             (num(lot.unit_cost, price_decimals(lot.unit_cost, crypto)
                  if crypto else 3), None),
             (num(lot.cost), None), (num(lot.value), None),
             (num(lot.gain, sign=True), lot.gain),
             (pct(lot.gain_pct) if lot.gain_pct is not None else "–", lot.gain),
             (num(lot.dividends) if lot.dividends else "", None),
             (_days_text(lot.days), None),
             (("✓ " if lot.uses_deemed else "") + num(lot.deemed_cost)
              + f" ({lot.deemed_rate * 100:.0f} %)", None),
             (num(lot.taxable_gain, sign=True), lot.taxable_gain)]
            for lot in d.lots
        ])
        for row, lot in enumerate(d.lots):
            self.lots_table.item(row, 2).setToolTip(self._lot_cost_tip(lot))
        _fill(self.sales_table, [
            [(f"{s.date:%d.%m.%Y}", None), (qty(s.qty), None), (num(s.gross), None),
             (num(-s.fees) if s.fees else "", None), (num(s.proceeds), None),
             (num(s.cost), None), (num(s.realized, sign=True), s.realized),
             (pct(s.realized / s.cost) if s.cost > 0 else "–", s.realized)]
            for s in d.sales
        ])
        _fill(self.periods_table, [
            [(p.label, None),
             (pct(p.price_change) if p.price_change is not None else "–", p.price_change),
             (num(p.start_value), None), (num(p.buys) if p.buys else "", None),
             (num(p.sells) if p.sells else "", None),
             (num(p.dividends) if p.dividends else "", None),
             (num(p.end_value), None), (num(p.profit, sign=True), p.profit),
             (pct(p.profit_pct) if p.profit_pct is not None else "–", p.profit)]
            for p in d.periods
        ])
        self._fill_dividends(d)
        self._fill_company(d)
        tab = self.tabs.indexOf
        self.tabs.setTabText(tab(self.lots_table), f"Hankintaerät ({len(d.lots)})")
        self.tabs.setTabText(tab(self.sales_table), f"Myynnit ({len(d.sales)})")
        self.tx_model.set_rows(sorted(d.transactions, key=tx_sort_key))
        self.tabs.setTabText(tab(self.tx_view), f"Tapahtumat ({len(d.transactions)})")
        self.tx_view.resizeColumnsToContents()
        if not d.is_open and self.tabs.currentIndex() == 0:
            self.tabs.setCurrentIndex(1)

    def _lot_cost_tip(self, lot) -> str:
        """Erän hinta kuluineen eriteltynä: kurssi euroina + oston kulut."""
        if not lot.unit_fee:
            return ("Ei ostokuluja" if lot.unit_cost else
                    "Siirretty erä ilman hankintamenoa")
        price = lot.unit_cost - lot.unit_fee
        decimals = (price_decimals(price, self._crypto) if self._crypto else 3)
        return (f"Kurssi {num(price, decimals)} € + kulut {num(lot.unit_fee, 4)} € / kpl\n"
                f"Erän kulut {num(lot.fees)} € (jäljellä olevien {qty(lot.qty)} kpl osuus)")

    def _fill_dividends(self, d: HoldingDetail) -> None:
        r = self.div_rows
        today = date.today()
        info = d.forward_info
        ex_date, pay_date, annual, last = info if info else (None, None, None, None)
        if ex_date is None:
            r["next_ex"].set_value("ei tiedossa")
        else:
            when = "tuleva" if ex_date >= today else "viimeisin"
            r["next_ex"].set_value(f"{ex_date:%d.%m.%Y} ({when})")
        r["next_pay"].set_value(f"{pay_date:%d.%m.%Y}" if pay_date else "–")
        if annual:
            extra = f"  (viim. {num(last, 3)} €)" if last else ""
            r["annual"].set_value(f"{num(annual, 3)} € / osake{extra}")
        else:
            r["annual"].set_value("–")
        r["expected"].set_value(eur(annual * d.position.qty)
                                if annual and d.is_open else "–")
        r["remaining"].set_value(eur(d.dividend_forward) if d.dividend_forward else "–")
        price = d.holding.price if d.holding else None
        r["fwd_yield"].set_value(pct(annual / price, sign=False)
                                 if annual and price else "–")
        r["yoc"].set_value(pct(d.yield_on_cost, sign=False)
                           if d.yield_on_cost is not None else "–")
        r["ynow"].set_value(pct(d.yield_now, sign=False)
                            if d.yield_now is not None else "–")
        per12 = d.dividends_12m_per_share()
        r["per12"].set_value(f"{num(per12, 3)} €" if per12 else "–")
        _fill(self.div_table, [
            [(str(y.year), None), (num(y.gross), None),
             (num(-y.tax) if y.tax else "", None), (num(y.net), None),
             (num(y.per_share, 3) if y.per_share else "", None)]
            for y in d.dividend_years
        ])
        self.tabs.setTabText(self.tabs.indexOf(self.div_tab),
                             f"Osingot ({len(d.dividend_years)} v)" if d.dividend_years
                             else "Osingot")

    def _fill_company(self, d: HoldingDetail) -> None:
        h = d.holding
        price = h.price / d.eur_rate if h is not None and h.price and d.eur_rate else None
        self.company_scroll.setWidget(company_widget(d.company, date.today(), price))

    def _price(self, value: float) -> str:
        decimals = price_decimals(value, self._crypto) if self._crypto else (
            3 if value < 100 else 2)
        return num(value, decimals) + " €"

    @staticmethod
    def _quote_when(h) -> str:
        if h.quote_time is not None:
            local = h.quote_time.astimezone()
            if local.date() == date.today():
                return f"klo {local:%H.%M}"
            return f"{local:%d.%m.} klo {local:%H.%M}"
        if h.price_date:
            return f"päätös {h.price_date:%d.%m.%Y}"
        return ""

    def _on_edit_ticker(self) -> None:
        if self._edit_ticker is not None:
            p = self.detail.position
            self._edit_ticker(p.key, p.name, p.isin)
