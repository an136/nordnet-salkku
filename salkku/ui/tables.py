"""Taulukkomallit: omistukset, suljetut positiot, tapahtumat, tuottojaksot."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from html import escape as esc
from typing import NamedTuple

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPointF,
    QRectF,
    QSortFilterProxyModel,
    Qt,
    Signal,
)
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
)

from ..config import Settings
from ..dividends import Grid
from ..format import decimals_needed, eur, num, pct, price_decimals
from ..format import qty as fmt_qty
from ..models import Holding, Position, Transaction
from ..performance import PeriodResult
from .theme import PALETTE, color_for

SORT_ROLE = Qt.ItemDataRole.UserRole + 1
#: Omistukset-listan nimisarakkeen pieni alarivi (analyytikkokonsensus).
SUBTEXT_ROLE = Qt.ItemDataRole.UserRole + 2

_RIGHT = int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
_LEFT = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

#: Puuttuvan päivän lajitteluarvo: ennen jokaista oikeaa päivää
#: (``date.toordinal()`` on aina ≥ 1).
_NO_DATE = 0


def _date_sort_key(d: date | None) -> int:
    """Päiväsarakkeen arvo ``SORT_ROLE``lle. Qt ei osaa verrata Pythonin
    ``datetime.date``a (se kulkee PyObject-QVarianttina), joten
    QSortFilterProxyModel jättäisi päiväsarakkeen lajittelun tekemättä —
    kokonaisluku lajittuu oikein."""
    return d.toordinal() if d else _NO_DATE


def row_id(model, row: int):
    """Näkymän rivin pysyvä tunniste: lähdemallin ``row_key`` (omistuksen
    avain, tapahtumatunnus, …) lajittelevan välimallin läpi. Rivinumero ei
    kelpaa, koska päivitys voi muuttaa järjestystä (esim. markkina-arvon
    mukaan lajitellut omistukset päivän kursseilla). Mallille ilman
    ``row_key``tä tunniste on rivinumero."""
    src, src_row = model, row
    if isinstance(model, QSortFilterProxyModel):
        src = model.sourceModel()
        src_row = model.mapToSource(model.index(row, 0)).row()
    key = getattr(src, "row_key", None)
    return ("key", key(src_row)) if key is not None else ("row", row)


class BaseTableModel(QAbstractTableModel):
    """Taulukkomallien yhteiset otsikot: teksti, vihje ja tasaus."""

    headers: list[str] = []
    tooltips: list[str] = []
    #: Vasemmalle tasattavat sarakkeet (tekstit); muut (luvut) oikealle.
    left_columns: frozenset[int] = frozenset({0})

    def alignment(self, column: int) -> int:
        return _LEFT if column in self.left_columns else _RIGHT

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return len(self.headers)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if orientation is not Qt.Orientation.Horizontal:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return self.headers[section]
        if role == Qt.ItemDataRole.ToolTipRole and section < len(self.tooltips):
            return self.tooltips[section]
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return self.alignment(section)
        return None


class HoldingColumn(NamedTuple):
    """Omistukset-taulukon sarake: pysyvä tunniste (koodi viittaa
    sarakkeeseen tällä, ei numerolla), kaksirivinen otsikko (ylärivillä
    mitä, alarivillä yksikkö), työkaluvihje ja lajitteluarvo."""
    id: str
    header: str
    tooltip: str
    value: Callable[[HoldingsModel, Holding], object]


#: Omistukset-taulukon sarakkeet järjestyksessä. Uusi sarake lisätään vain
#: tähän; muu koodi löytää sarakkeet tunnisteella (:meth:`HoldingsModel.column`).
HOLDING_COLUMNS: tuple[HoldingColumn, ...] = (
    HoldingColumn("name", "Arvopaperi\n ",
        "Arvopaperin nimi. Merkki ≈ tarkoittaa, ettei arvo perustu "
        "pörssikurssiin — katso Tiedot-välilehti.",
        lambda m, h: h.position.name),
    HoldingColumn("qty", "Määrä\nkpl",
        "Omistettu kappalemäärä",
        lambda m, h: h.position.qty),
    HoldingColumn("avg_price", "Keski-\nhinta €",
        "Keskihankintahinta kuluineen: hankinta-arvo jaettuna kappalemäärällä. "
        "Informatiivinen — ei tuottolaskennan peruste, ks. Hankinta-arvo.",
        lambda m, h: h.position.avg_price),
    HoldingColumn("price", "Kurssi\n€",
        "Päivän kurssi (Yahoo Finance, voi olla viivästetty) tai viimeisin "
        "päätöskurssi — kellonaika ja päivä työkaluvihjeessä",
        lambda m, h: h.price or 0.0),
    HoldingColumn("day_pct", "Päivän\nmuutos %",
        "Omistuksen muutos viimeisenä kaupankäyntipäivänä (sama päivä kuin "
        "Päivän muutos -kortissa): osake edellisen päivän päätöksestä, rahasto "
        "edellisestä julkaistusta arvosta, krypto liukuvasti 24 h. Tänään ostettu "
        "mitataan ostohinnasta, osinko mukana. Euromäärä työkaluvihjeessä.",
        lambda m, h: h.day_change_pct),
    HoldingColumn("unit_change", "Instrum.\nmuutos €",
        "Instrumentin hinnanmuutos euroina yhtä kappaletta kohti, samalta jaksolta "
        "kuin Päivän muutos % (osake: edellisen päivän päätös, rahasto: edellinen "
        "julkaistu arvo, krypto: liukuva 24 h).",
        lambda m, h: h.unit_change),
    HoldingColumn("day_change", "Omistuksen\nmuutos €",
        "Omistuksen arvonmuutos euroina samalta jaksolta kuin Päivän muutos % — "
        "kappalemäärä huomioiden: tänään ostettu mitataan ostohinnasta, osinko mukana.",
        lambda m, h: h.day_change),
    HoldingColumn("cost", "Hankinta-\narvo €",
        "Jäljellä olevan omistuksen FIFO-hankinta-arvo kuluineen: vanhin "
        "hankintaerä katsotaan aina myydyksi ensin",
        lambda m, h: h.position.fifo_cost),
    HoldingColumn("value", "Markkina-\narvo €",
        "Nykyinen arvo: kappalemäärä × kurssi",
        lambda m, h: h.market_value),
    HoldingColumn("gain", "Tuotto\n€",
        "Arvonmuutos euroina: markkina-arvo − FIFO-hankinta-arvo",
        lambda m, h: h.gain),
    HoldingColumn("gain_pct", "Tuotto\n%",
        "Arvonmuutos suhteessa FIFO-hankinta-arvoon",
        lambda m, h: h.gain_pct),
    HoldingColumn("dividends", "Osingot\n€",
        "Nykyisille osakkeille saadut osingot (brutto, ennen veroa). Jo "
        "myytyjen osakkeiden osingot eivät ole mukana — ne näkyvät "
        "Osingot-välilehdellä ja salkun yhteenvedossa.",
        lambda m, h: h.position.lot_dividends),
    HoldingColumn("total", "Kokonais-\ntuotto €",
        "Arvonmuutos + nykyisille osakkeille saadut osingot",
        lambda m, h: h.total_return),
    HoldingColumn("weight", "Osuus\nsalkusta %",
        "Osuus salkun markkina-arvosta",
        lambda m, h: h.market_value / m._total),
)

#: Etumerkillä väritettävät ja näytettävät sarakkeet.
_COLORED = frozenset({"day_pct", "unit_change", "day_change", "gain", "gain_pct", "total"})
_SIGNED_EUR = frozenset({"day_change", "gain", "total"})


class HoldingsModel(BaseTableModel):
    columns = HOLDING_COLUMNS
    headers = [c.header for c in HOLDING_COLUMNS]
    tooltips = [c.tooltip for c in HOLDING_COLUMNS]
    _index = {c.id: i for i, c in enumerate(HOLDING_COLUMNS)}

    @classmethod
    def column(cls, cid: str) -> int:
        """Sarakkeen numero tunnisteen perusteella (KeyError, jos ei ole)."""
        return cls._index[cid]

    def __init__(self, holdings: list[Holding] | None = None):
        super().__init__()
        self._rows: list[Holding] = holdings or []
        self._total = sum(h.market_value for h in self._rows) or 1.0
        self._crypto: frozenset[str] = frozenset()
        self._company: dict = {}

    def set_holdings(self, holdings: list[Holding],
                     crypto: set[str] | frozenset[str] = frozenset(),
                     company: dict | None = None) -> None:
        """``crypto``: kryptotunnukset (:meth:`salkku.targets.FetchTargets.crypto_tickers`,
        Yahoon ilmoittama laji tai tunnuksen muoto) — niiden hinnat näytetään
        viidellä merkitsevällä numerolla. ``company``: Yahoo-tunnus ->
        :class:`salkku.fundamentals.Fundamentals` (analyytikkokonsensus
        nimen alle)."""
        self.beginResetModel()
        self._rows = holdings
        self._crypto = frozenset(crypto)
        self._company = dict(company or {})
        self._total = sum(h.market_value for h in holdings) or 1.0
        self.endResetModel()

    def holding(self, row: int) -> Holding:
        return self._rows[row]

    def _is_crypto(self, h: Holding) -> bool:
        return (h.ticker or "") in self._crypto

    def consensus(self, h: Holding) -> str:
        """Nimen alle: "osto/pito/myynti | tavoitehinta" (ks.
        :meth:`Fundamentals.consensus_text`), tyhjä jos tietoa ei ole."""
        f = self._company.get(h.ticker or "")
        return f.consensus_text(self._quote_price(h, f)) if f is not None else ""

    @staticmethod
    def _quote_price(h: Holding, f) -> float | None:
        """Kurssi tavoitehinnan valuutassa: euro-osakkeella rivin nykyinen
        kurssi, muuten Yahoon kurssi tunnuslukujen hakuhetkellä."""
        if (f.get("currency") or "EUR") == "EUR" and h.price:
            return h.price
        return None

    def row_key(self, row: int) -> str:
        """Rivin pysyvä tunniste (ks. :func:`row_id`)."""
        return self._rows[row].position.key

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return len(self._rows)

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        h = self._rows[index.row()]
        col = index.column()
        cid = self.columns[col].id
        p = h.position
        v = self.columns[col].value(self, h)

        if role == SORT_ROLE:
            return v
        if role == SUBTEXT_ROLE:
            return self.consensus(h) if cid == "name" else None
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return _LEFT if cid == "name" else _RIGHT
        if role == Qt.ItemDataRole.ToolTipRole:
            bits = [f"<b>{esc(p.name)}</b>", f"ISIN: {esc(p.isin or '–')}"]
            f = self._company.get(h.ticker or "")
            if cid == "name" and f is not None and self.consensus(h):
                c = f.consensus()
                n = f.num("numberOfAnalystOpinions")
                line = "Analyytikot (Yahoo"
                line += f", {n:.0f} tavoitehintaa)" if n else ")"
                if c:
                    line += f": osto {c[0]}, pito {c[1]}, myynti {c[2]}"
                target = f.target()
                if target:
                    line += f"; tavoitehintojen mediaani {num(target)}"
                    lo, hi = f.num("targetLowPrice"), f.num("targetHighPrice")
                    if lo and hi:
                        line += f" ({num(lo)}–{num(hi)})"
                    gap = f.target_gap(self._quote_price(h, f))
                    if gap is not None:
                        line += f", {pct(gap, 1)} nykykurssista"
                bits.append(esc(line))
            if h.ticker:
                bits.append(f"Tunnus: {esc(h.ticker)}")
            if h.quote_time is not None:
                bits.append(f"Päivän kurssi: klo {h.quote_time.astimezone():%H.%M %d.%m.%Y}")
            elif h.price_date:
                bits.append(f"Päätöskurssi: {h.price_date:%d.%m.%Y}"
                            + (" — euroiksi päivän valuuttakurssilla" if h.live_fx else ""))
            if h.change_from is not None and not h.change_counted:
                bits.append(f"Viimeisin muutos: {eur(h.day_change, sign=True)} "
                            f"({h.change_from:%d.%m.} arvosta) — ei mukana päivän "
                            f"muutoksessa, odotettu arvo puuttuu vielä")
            elif h.change_from is not None:
                bits.append(f"Päivän muutos: {eur(h.day_change, sign=True)} — rahaston "
                            f"viimeisin muutos {h.change_from:%d.%m.} arvosta")
            elif h.change_24h:
                bits.append(f"Muutos 24 h: {eur(h.day_change, sign=True)} — "
                            f"liukuva, 24 tuntia ennen kurssin aikaa")
            else:
                bits.append(f"Päivän muutos: {eur(h.day_change, sign=True)}")
            if h.estimated:
                bits.append("<i>Hinta johdettu omista kaupoista</i>")
            elif h.approximate:
                bits.append("<i>Korvaava noteeraus — arvo suuntaa-antava</i>")
            if p.realized:
                bits.append(f"Realisoitunut aiemmin: {eur(p.realized)}")
            return "<br>".join(bits)
        if role == Qt.ItemDataRole.ForegroundRole:
            if cid in _COLORED:
                return QBrush(QColor(color_for(v)))
            if cid == "name" and h.uncertain:
                return QBrush(QColor(PALETTE["warn"]))
            return None
        if role == Qt.ItemDataRole.FontRole and cid in ("value", "gain"):
            f = QFont()
            f.setBold(cid == "value")
            return f
        if role != Qt.ItemDataRole.DisplayRole:
            return None

        if cid == "name":
            return p.name + (" ≈" if h.uncertain else "")
        if cid == "qty":
            return fmt_qty(p.qty)
        if cid in ("avg_price", "price"):
            return num(v, price_decimals(v, self._is_crypto(h)))
        if cid in ("day_pct", "gain_pct"):
            return pct(v)
        if cid == "unit_change":            # €/kpl: pienen hinnan desimaalit
            d = price_decimals(h.price or 0.0, self._is_crypto(h))
            return eur(v, d, sign=True)
        if cid == "weight":                 # paino: osuus, ei euroja
            return pct(v, 1, sign=False)
        if cid == "dividends":
            return eur(v) if v else "–"
        return eur(v, sign=cid in _SIGNED_EUR)


class FlatItemDelegate(QStyledItemDelegate):
    """Solupiirto ilman käyttöjärjestelmän valinta- ja fokuskoristeita.

    Windows 11 -tyyli piirtää valitulle *kohteelle* korostusvärisen
    pystypalkin vasempaan reunaan. Taulukossa jokainen solu on kohde, joten
    valitulle riville tuli palkki jokaisen sarakkeen eteen — ne näyttivät
    irrallisilta sarakeviivoilta. Valinta piirretään siksi itse tasaisena
    rivin taustana, ja tyylille annetaan solu ilman valinta-, fokus- ja
    hover-tiloja. Kaikki taulukoiden delegaatit periytyvät tästä."""

    _STRIP = (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_HasFocus
              | QStyle.StateFlag.State_MouseOver)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index):
        opt = QStyleOptionViewItem(option)
        if opt.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(opt.rect, QColor(PALETTE["elevated"]))
        opt.state &= ~self._STRIP
        super().paint(painter, opt, index)


class NameDelegate(FlatItemDelegate):
    """Nimisarake, jonka alle piirretään pienellä harmaalla mallin
    :data:`SUBTEXT_ROLE`-teksti (Omistukset: analyytikkokonsensus)."""

    #: Vasen reuna samaan kohtaan kuin nimen teksti.
    _PAD = 11

    @staticmethod
    def _small(base: QFont) -> QFont:
        """Noin 85 % nimen koosta. Tyylitiedoston fontti voi olla annettu
        pikseleinä, jolloin pistekoko on -1."""
        f = QFont(base)
        if base.pixelSize() > 0:
            f.setPixelSize(max(10, round(base.pixelSize() * 0.85)))
        else:
            f.setPointSizeF(max(7.5, base.pointSizeF() * 0.85))
        return f

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index):
        sub = index.data(SUBTEXT_ROLE)
        if not sub:
            super().paint(painter, option, index)
            return
        small = self._small(option.font)
        sub_h = QFontMetrics(small).height()
        opt = QStyleOptionViewItem(option)
        if opt.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(opt.rect, QColor(PALETTE["elevated"]))
        opt.state &= ~self._STRIP
        # Nimi ylemmäs, pieni rivi sen alle.
        opt.rect = option.rect.adjusted(0, 0, 0, -sub_h + 2)
        QStyledItemDelegate.paint(self, painter, opt, index)
        painter.save()
        painter.setFont(small)
        painter.setPen(QColor(PALETTE["muted"]))
        r = option.rect
        text_rect = QRectF(r.left() + self._PAD, r.bottom() - sub_h - 3,
                           r.width() - self._PAD - 4, sub_h)
        painter.drawText(text_rect, int(Qt.AlignmentFlag.AlignLeft
                                        | Qt.AlignmentFlag.AlignVCenter), sub)
        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index):  # noqa: N802
        size = super().sizeHint(option, index)
        sub = index.data(SUBTEXT_ROLE)
        if sub:
            width = QFontMetrics(self._small(option.font)).horizontalAdvance(sub)
            size.setWidth(max(size.width(), width + self._PAD + 6))
        return size


class TableView(QTableView):
    """Taulukko, jonka valinnan saa myös pois: napsautus jo valittuun
    soluun, napsautus tyhjään kohtaan tai Esc poistaa valinnan. Muuten
    kerran napsautettu solu jäisi valituksi pysyvästi (SingleSelection).

    Valinnan poisto tehdään vasta painikkeen vapautuksessa, ja painallus
    menee aina Qt:n omalle käsittelylle — muuten kaksoisnapsautuksen
    tunnistus (``doubleClicked``, esim. tunnuksen muokkaus) voisi särkyä.

    Enter tai Return valitulla solulla lähettää :attr:`enter_pressed` —
    sama toiminto kuin kaksoisnapsautuksella, jos omistaja kytkee sen."""

    #: Enter/Return valitulla solulla (näkymän indeksi).
    enter_pressed = Signal(QModelIndex)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._toggle: tuple[int, int] | None = None
        self.setHorizontalHeader(SortHeader(Qt.Orientation.Horizontal, self))

    @staticmethod
    def _plain_left(event) -> bool:
        return (event.button() == Qt.MouseButton.LeftButton
                and event.modifiers() == Qt.KeyboardModifier.NoModifier)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        index = self.indexAt(event.position().toPoint())
        self._toggle = None
        if self._plain_left(event):
            if not index.isValid():
                self.clear_selection()
                return
            if self.selectionModel().isSelected(index):
                self._toggle = (index.row(), index.column())
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        super().mouseReleaseEvent(event)
        index = self.indexAt(event.position().toPoint())
        if (self._toggle is not None and self._plain_left(event)
                and index.isValid()
                and (index.row(), index.column()) == self._toggle):
            self.clear_selection()
        self._toggle = None

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        self._toggle = None
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape and self.selectionModel().hasSelection():
            self.clear_selection()
            return
        if (event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and event.modifiers() in (Qt.KeyboardModifier.NoModifier,
                                          Qt.KeyboardModifier.KeypadModifier)):
            selected = self.selectionModel().selectedIndexes()
            if selected:
                self.enter_pressed.emit(selected[0])
                return
        super().keyPressEvent(event)

    def clear_selection(self) -> None:
        self.clearSelection()
        self.setCurrentIndex(QModelIndex())


class WeightDelegate(FlatItemDelegate):
    """Piirtää painoprosentin palkkina."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index):
        super().paint(painter, option, index)
        w = index.data(SORT_ROLE)
        if not isinstance(w, (int, float)):
            return
        r = option.rect
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bar = QRectF(r.left() + 6, r.bottom() - 5, (r.width() - 12) * min(w, 1.0), 3)
        col = QColor(PALETTE["accent"])
        col.setAlpha(150)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(col)
        painter.drawRoundedRect(bar, 1.5, 1.5)
        painter.restore()


#: Sarakeryhmän erotus: joka toinen ryhmä (2., 4., …) hennosti sävytetyllä
#: taustalla, ja ryhmän alussa ohut korostusvärinen reunaviiva. Alfa-arvot:
#: otsikkorivi hieman vahvempi, jotta ryhmä erottuu jo sarakkeiden nimistä.
BAND_ALPHA_CELL = 16
BAND_ALPHA_HEADER = 26
EDGE_ALPHA = 110


def _paint_group_decoration(painter: QPainter, rect, model, column: int,
                            header: bool) -> None:
    starts = getattr(model, "separator_columns", lambda: frozenset())()
    if not starts:
        return
    group = sum(1 for s in starts if column >= s)    # 0 = ensimmäinen ryhmä
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    if group % 2 == 1:
        tint = QColor(PALETTE["accent"])
        tint.setAlpha(BAND_ALPHA_HEADER if header else BAND_ALPHA_CELL)
        painter.setBrush(tint)
        painter.drawRect(rect)
    if column in starts:
        edge = QColor(PALETTE["accent"])
        edge.setAlpha(EDGE_ALPHA)
        painter.setBrush(edge)
        painter.drawRect(rect.left(), rect.top(), 1, rect.height())
    painter.restore()


class GroupSeparatorDelegate(FlatItemDelegate):
    """Erottaa sarakeryhmät toisistaan sävytetyllä kaistalla ja reunaviivalla.
    Ryhmien alut kysytään mallilta (``separator_columns``) piirron aikana,
    joten ne seuraavat mallin vaihtuvaa sisältöä."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index):
        super().paint(painter, option, index)
        _paint_group_decoration(painter, option.rect, index.model(),
                                index.column(), header=False)


class SortHeader(QHeaderView):
    """Vaakaotsikko, jonka lajitteluväkänen on otsikkotekstin vieressä:
    oikealle tasatussa sarakkeessa tekstin vasemmalla puolella, vasemmalle
    tasatussa oikealla. Tyylin oma väkänen (sarakkeen yläreunan keskellä,
    usein tekstin päällä) on piilotettu tyylitiedostossa."""

    _GAP = 5
    _W, _H = 7.0, 4.0

    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)
        # QTableView asettaa nämä vain omalle oletusotsikolleen: ilman
        # napsautettavuutta lajittelu sarakeotsikosta ei toimisi.
        self.setSectionsClickable(True)
        self.setHighlightSections(True)

    def _font(self) -> tuple[QFont, int]:
        from .theme import HEADER_FONT, HOLDINGS_HEADER_FONT

        holdings = self.parent() is not None and self.parent().objectName() == "HoldingsTable"
        px, spacing, pad = HOLDINGS_HEADER_FONT if holdings else HEADER_FONT
        f = QFont(self.font())
        f.setPixelSize(px)
        f.setWeight(QFont.Weight.DemiBold)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
        return f, pad

    def indicator_rect(self, rect, logical_index: int) -> QRectF | None:
        """Väkäsen paikka sarakkeen ``logical_index`` alueella ``rect`` tai
        None, jos sarake ei ole lajittelusarake."""
        if (not self.isSortIndicatorShown() or self.model() is None
                or logical_index != self.sortIndicatorSection()):
            return None
        text = self.model().headerData(logical_index, self.orientation()) or ""
        align = self.model().headerData(logical_index, self.orientation(),
                                        Qt.ItemDataRole.TextAlignmentRole)
        right = bool(int(align or 0) & int(Qt.AlignmentFlag.AlignRight))
        font, pad = self._font()
        fm = QFontMetrics(font)
        width = max((fm.horizontalAdvance(line) for line in str(text).split("\n")),
                    default=0)
        y = rect.center().y() - self._H / 2
        if right:
            x = rect.right() - pad - width - self._GAP - self._W
            x = max(x, rect.left() + 2)
        else:
            x = rect.left() + pad + width + self._GAP
            x = min(x, rect.right() - self._W - 2)
        return QRectF(x, y, self._W, self._H)

    def paintSection(self, painter: QPainter, rect, logical_index: int) -> None:  # noqa: N802
        painter.save()
        super().paintSection(painter, rect, logical_index)
        painter.restore()
        box = self.indicator_rect(rect, logical_index)
        if box is None:
            return
        up = self.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
        top, bottom = box.top(), box.bottom()
        tip, base = (top, bottom) if up else (bottom, top)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(PALETTE["text"]))
        painter.drawPolygon(QPolygonF([QPointF(box.left(), base),
                                       QPointF(box.right(), base),
                                       QPointF(box.center().x(), tip)]))
        painter.restore()


class GroupSeparatorHeader(SortHeader):
    """Vaakaotsikko, joka jatkaa :class:`GroupSeparatorDelegate`n
    ryhmäjaon otsikkoriville. Käytössä vain lajittelemattomissa
    taulukoissa: otsikon napsautus ei tee mitään (kuten ennenkin)."""

    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)
        self.setSectionsClickable(False)
        self.setHighlightSections(False)

    def paintSection(self, painter: QPainter, rect, logical_index: int) -> None:  # noqa: N802
        super().paintSection(painter, rect, logical_index)
        _paint_group_decoration(painter, rect, self.model(), logical_index,
                                header=True)


class ClosedModel(BaseTableModel):
    headers = ["Arvopaperi", "Realisoitunut", "Osingot", "Verot", "Yhteensä", "Viim. kauppa"]
    tooltips = [
        "Suljettu positio",
        "Myyntitulo − FIFO-hankinta-arvo (vanhin hankintaerä myyty ensin)",
        "Saadut osingot (brutto)",
        "Ennakonpidätykset osingoista",
        "Realisoitunut + osingot − verot",
        "Position sulkupäivä",
    ]

    def __init__(self, rows: list[Position] | None = None):
        super().__init__()
        self._rows = rows or []

    def set_rows(self, rows: list[Position]) -> None:
        self.beginResetModel()
        self._rows = rows
        self.endResetModel()

    def row_key(self, row: int) -> str:
        return self._rows[row].key

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return len(self._rows)

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        p = self._rows[index.row()]
        col = index.column()
        total = p.realized + p.dividends - p.taxes
        raw = [p.name, p.realized, p.dividends, -p.taxes, total,
               p.last_trade][col]

        if role == SORT_ROLE:
            return _date_sort_key(raw) if col == 5 else raw
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return _LEFT if col == 0 else _RIGHT
        if role == Qt.ItemDataRole.ForegroundRole and col in (1, 4):
            return QBrush(QColor(color_for(raw)))
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if col == 0:
            return p.name
        if col == 5:
            return f"{p.last_trade:%d.%m.%Y}" if p.last_trade else "–"
        return eur(raw, sign=col in (1, 4))


class PeriodsModel(BaseTableModel):
    headers = ["Jakso", "Tuotto €", "Tuotto % (TWR)", "Yksinkert. %",
               "Pääoma alussa", "Nettotalletukset", "Pääoma lopussa"]
    tooltips = [
        "Tarkasteltava ajanjakso",
        "Oman pääoman muutos − jakson nettotalletukset",
        "Aikapainotettu tuotto: kassavirtojen vaikutus neutraloitu. "
        "Tämä on vertailukelpoinen indeksin kanssa.",
        "Tuotto € / oma pääoma jakson alussa",
        "Oma pääoma jakson alussa",
        "Talletukset − nostot jaksolla",
        "Oma pääoma jakson lopussa",
    ]

    def __init__(self, rows: list[PeriodResult] | None = None):
        super().__init__()
        self._rows = rows or []

    def set_rows(self, rows: list[PeriodResult]) -> None:
        self.beginResetModel()
        self._rows = rows
        self.endResetModel()

    def row_key(self, row: int) -> str:
        return self._rows[row].code

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return len(self._rows)

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        r = self._rows[index.row()]
        col = index.column()
        raw = [r.label, r.profit_eur, r.twr, r.simple,
               r.start_equity, r.net_flow, r.end_equity][col]

        if role == SORT_ROLE:
            return raw if raw is not None else -9e18
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return _LEFT if col == 0 else _RIGHT
        if role == Qt.ItemDataRole.ForegroundRole and col in (1, 2, 3) and raw is not None:
            return QBrush(QColor(color_for(raw)))
        if role == Qt.ItemDataRole.ToolTipRole:
            return (f"{r.start:%d.%m.%Y} – {r.end:%d.%m.%Y}"
                    + ("<br><i>Jakso alkaa ennen salkun aloitusta</i>" if r.partial else ""))
        if role == Qt.ItemDataRole.FontRole and r.code == "ALKU":
            f = QFont()
            f.setBold(True)
            return f
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if col == 0:
            return r.label
        if col in (2, 3):
            return pct(raw)
        return eur(raw, sign=col == 1)


class DividendGridModel(BaseTableModel):
    """Yleiskäyttöinen malli osinkotaulukoille (:class:`~salkku.dividends.Grid`).

    Ensimmäinen sarake on rivin nimi (yhtiö tai yhteenvetorivi), loput
    ``grid.col_labels``. Yhteenvetorivit lihavoidaan; yhteenvetosarakkeiden
    solut (paitsi yhteenvetoriveillä) väritetään himmeämmiksi, jotta ne
    erottuvat vuositason luvuista. ``None``-solu jätetään tyhjäksi.
    """

    def __init__(self, grid: Grid | None = None):
        super().__init__()
        self._grid = grid
        self.headers = ["Arvopaperi"] + (list(grid.col_labels) if grid else [])

    def set_grid(self, grid: Grid) -> None:
        self.beginResetModel()
        self._grid = grid
        self.headers = ["Arvopaperi"] + list(grid.col_labels)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return len(self._grid.row_labels) if self._grid else 0

    def row_key(self, row: int) -> str:
        return self._grid.row_labels[row]

    def separator_columns(self) -> frozenset[int]:
        """Näkymän sarakkeet, joiden vasempaan reunaan piirretään ryhmän
        erotinviiva (``Grid.group_starts`` + nimisarake)."""
        if not self._grid:
            return frozenset()
        return frozenset(c + 1 for c in self._grid.group_starts)

    def _is_meta_row(self, row: int) -> bool:
        g = self._grid
        return row >= len(g.row_labels) - g.n_meta_rows

    def _is_meta_col(self, col: int) -> bool:
        g = self._grid
        return col >= 1 + len(g.col_labels) - g.n_meta_cols

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not self._grid:
            return None
        g = self._grid
        row, col = index.row(), index.column()
        meta_row = self._is_meta_row(row)

        if role == Qt.ItemDataRole.TextAlignmentRole:
            return _LEFT if col == 0 else _RIGHT
        if role == Qt.ItemDataRole.FontRole and meta_row:
            f = QFont()
            f.setBold(True)
            return f
        if (
            role == Qt.ItemDataRole.ForegroundRole
            and col > 0
            and not meta_row
            and self._is_meta_col(col)
        ):
            return QBrush(QColor(PALETTE["muted"]))
        if role != Qt.ItemDataRole.DisplayRole:
            return None

        if col == 0:
            return g.row_labels[row]
        v = g.values[row][col - 1]
        if v is None:
            return ""
        text = eur(v) if v else "–"
        note = g.notes.get((row, col - 1))
        if note is not None:
            text += f"  ({pct(note, sign=False)})"
        return text


_KIND_LABEL = {
    "BUY": "Osto", "SELL": "Myynti", "DIVIDEND": "Osinko", "TAX": "Ennakonpidätys",
    "INTEREST": "Luoton korko", "FEE": "Palvelumaksu", "VAT": "ALV",
    "REBATE": "Hyvitys", "DEPOSIT": "Talletus", "WITHDRAWAL": "Nosto",
    "INTERNAL": "Sisäinen siirto", "SEC_IN": "AP sisään", "SEC_OUT": "AP ulos",
    "OTHER": "Muu",
}


class TransactionsModel(BaseTableModel):
    headers = ["Päivä", "Laji", "Arvopaperi", "kpl", "Kurssi", "Kulut", "Summa", "Selite"]
    tooltips = ["Kauppapäivä", "Normalisoitu laji", "", "", "", "Välityspalkkio",
                "Vaikutus kassaan", "Nordnetin tapahtumateksti"]

    def __init__(self, rows: list[Transaction] | None = None):
        super().__init__()
        self._rows = rows or []

    def set_rows(self, rows: list[Transaction]) -> None:
        self.beginResetModel()
        self._rows = list(reversed(rows))
        self.endResetModel()

    #: Lukusarakkeet oikealle, tekstisarakkeet vasemmalle — otsikko samoin.
    _NUMERIC = (3, 4, 5, 6)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if (role == Qt.ItemDataRole.TextAlignmentRole
                and orientation is Qt.Orientation.Horizontal):
            return _RIGHT if section in self._NUMERIC else _LEFT
        return super().headerData(section, orientation, role)

    def row_key(self, row: int) -> str:
        return self._rows[row].row_id

    def transaction(self, row: int) -> Transaction:
        return self._rows[row]

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return len(self._rows)

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        t = self._rows[index.row()]
        col = index.column()
        raw = [t.date, _KIND_LABEL.get(t.kind.value, t.kind.value), t.security,
               t.qty, t.price, t.fees, t.amount, t.text][col]

        if role == SORT_ROLE:
            return _date_sort_key(raw) if col == 0 else raw
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return _RIGHT if col in self._NUMERIC else _LEFT
        if role == Qt.ItemDataRole.ForegroundRole:
            if col == 6:
                return QBrush(QColor(color_for(t.amount)))
            if col == 1:
                if t.kind.value == "INTERNAL":
                    return QBrush(QColor(PALETTE["faint"]))
                if t.manual:
                    return QBrush(QColor(PALETTE["accent"]))
            return None
        if role == Qt.ItemDataRole.ToolTipRole:
            if t.manual:
                return ("Oma kirjaus — poisto hiiren oikealla painikkeella tai "
                        "Delete-näppäimellä.")
            return f"Nordnetin tyyppi: {esc(t.raw_type)}<br>Kirjauspäivä: {t.booked:%d.%m.%Y}"
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if col == 0:
            return f"{t.date:%d.%m.%Y}"
        if col == 1:
            return ("• " if t.manual else "") + str(raw)
        if col == 3:
            return fmt_qty(t.qty) if t.qty else ""
        if col == 4:
            # Niin monella desimaalilla kuin hinta on (krypto 8, osake 0–4).
            return num(t.price, decimals_needed(t.price, 0, 8)) if t.price else ""
        if col == 5:
            return eur(t.fees) if t.fees else ""
        if col == 6:
            return eur(t.amount, sign=True) if t.amount else ""
        return raw


def make_table(model, sortable: bool = True,
               group_separators: bool = False) -> QTableView:
    """``group_separators``: mallin ``separator_columns``-sarakkeista
    alkavat sarakeryhmät erotetaan sävytetyllä kaistalla ja reunaviivalla,
    myös otsikkorivillä.

    Valinta on solukohtainen, koska Ctrl+C kopioi valitun solun arvon.
    Se piirretään tasaisena (:class:`FlatItemDelegate`), ja sen saa pois
    napsauttamalla solua uudelleen, tyhjää kohtaa tai Esc
    (:class:`TableView`)."""
    v = TableView()
    if group_separators:
        v.setHorizontalHeader(GroupSeparatorHeader(Qt.Orientation.Horizontal, v))
        v.setItemDelegate(GroupSeparatorDelegate(v))
    else:
        v.setItemDelegate(FlatItemDelegate(v))
    v.setModel(model)
    v.setAlternatingRowColors(True)
    v.setShowGrid(False)
    v.setSortingEnabled(sortable)
    v.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
    v.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    v.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    v.verticalHeader().setVisible(False)
    v.verticalHeader().setDefaultSectionSize(30)
    v.horizontalHeader().setHighlightSections(False)
    v.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    v.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
    v.setWordWrap(False)
    return v


def restore_sort(view: QTableView, settings: Settings, name: str,
                 default_col: int | None,
                 default_order: Qt.SortOrder | None) -> None:
    """Palauta taulukon viimeksi valittu lajittelu (``Settings.table_sorts``)
    tai käytä oletusta, ja tallenna jokainen myöhempi muutos.

    Sarake tallennetaan otsikkonsa nimellä, ei numerolla: kun taulukkoon
    lisätään sarake, numero osoittaisi hiljaa väärään sarakkeeseen, mutta
    nimi löytää oikean (tai ei mitään, jolloin käytetään oletusta).
    Vanha numeromuoto ("6:desc") luetaan vielä sellaisenaan."""
    col, order = default_col, default_order
    saved = settings.table_sorts.get(name, "")
    head, _, direction = saved.rpartition(":")
    found = _sort_column(view, head)
    if found is not None and direction in ("asc", "desc"):
        col = found
        order = (Qt.SortOrder.AscendingOrder if direction == "asc"
                 else Qt.SortOrder.DescendingOrder)
    if col is not None and order is not None:
        view.sortByColumn(col, order)
    view.horizontalHeader().sortIndicatorChanged.connect(
        lambda c, o, v=view, n=name: _on_sort_changed(v, settings, n, c, o))


def _sort_column(view: QTableView, head: str) -> int | None:
    """Tallennetun lajittelusarakkeen numero nimen (tai vanhan numeron)
    perusteella, None = ei löydy."""
    model = view.model()
    count = model.columnCount()
    if head.isdigit():
        return int(head) if int(head) < count else None
    for c in range(count):
        if model.headerData(c, Qt.Orientation.Horizontal) == head:
            return c
    return None


def _on_sort_changed(view: QTableView, settings: Settings, name: str, col: int,
                     order: Qt.SortOrder) -> None:
    if col < 0:
        return
    head = view.model().headerData(col, Qt.Orientation.Horizontal)
    if not isinstance(head, str) or not head:
        return
    direction = "asc" if order == Qt.SortOrder.AscendingOrder else "desc"
    settings.table_sorts[name] = f"{head}:{direction}"
    settings.save()
