"""Osingot-sivu: toteutunut osinkohistoria ja kuluvan vuoden taulukko
(toteutunut ja loppuvuoden arvio) koko ikkunan kokoisena sivuna."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QStyle, QVBoxLayout, QWidget

from ..dividends import Grid
from .tables import DividendGridModel, make_table
from .widgets import Card

_HISTORY_TITLE = "  Toteutunut osinkohistoria (aiemmat vuodet)"


def _no_dividend_years(years) -> str:
    """Otsikon lisäys vuosista, joilta ei tullut osinkoja (niillä ei ole omaa
    saraketta): " · ei osinkoja vuosina 2021 ja 2025"."""
    years = [str(y) for y in years]
    if not years:
        return ""
    if len(years) == 1:
        return f" · ei osinkoja vuonna {years[0]}"
    return f" · ei osinkoja vuosina {', '.join(years[:-1])} ja {years[-1]}"


class _ResizeAwarePage(QWidget):
    """Sivu, joka ilmoittaa koon muutoksesta (Osingot-sivun taulukkojen
    korkeuksien sovitus)."""

    resized = Signal()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.resized.emit()


class DividendsPage(_ResizeAwarePage):
    """Osingot omana koko ikkunan sivunaan — taulukot tarvitsevat enemmän
    tilaa kuin muiden välilehtien joukossa olisi tarjolla.

    ``back_requested``: Takaisin-painike tai Esc."""

    back_requested = Signal()

    def __init__(self):
        super().__init__()
        self.resized.connect(self.fit_history)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 12, 16, 8)
        outer.setSpacing(12)

        top = QHBoxLayout()
        top.setSpacing(12)
        back = QPushButton("← Takaisin")
        back.setObjectName("Primary")
        back.setToolTip("Takaisin päänäkymään (Esc)")
        back.clicked.connect(lambda: self.back_requested.emit())
        top.addWidget(back)
        title = QLabel("OSINGOT")
        title.setObjectName("Title")
        top.addWidget(title)
        top.addStretch(1)
        outer.addLayout(top)

        hist_card = Card(name="Panel")
        hcl = QVBoxLayout(hist_card)
        hcl.setContentsMargins(0, 8, 0, 8)
        hcl.setSpacing(0)
        ht = QLabel(_HISTORY_TITLE)
        ht.setObjectName("SectionTitle")
        self.history_title = ht
        ht.setToolTip(
            "Tapahtumaviennistä: solu = bruttosinko. Ennakonpidätys- ja "
            "nettorivi/-sarake yhteenvetojen jälkeen. Kuluva vuosi näkyy "
            "alla omana taulunaan."
        )
        hcl.addWidget(ht)
        self.history_model = DividendGridModel()
        self.history_view = make_table(self.history_model, sortable=False)
        hcl.addWidget(self.history_view)
        # Historia vie vain rivimääränsä verran tilaa (ks. fit_history);
        # kaikki loppu tila menee kuluvan vuoden taulukolle, jossa on enemmän rivejä.
        outer.addWidget(hist_card, 0)

        est_card = Card(name="Panel")
        ecl = QVBoxLayout(est_card)
        ecl.setContentsMargins(0, 8, 0, 8)
        ecl.setSpacing(0)
        et = QLabel(
            "  Kuluva vuosi: toteutunut ja loppuvuoden arvio"
            "   ·   sävytetyt sarakkeet: kaikki vuodet"
        )
        et.setObjectName("SectionTitle")
        et.setToolTip(
            "Mennyt: kuluvana vuonna jo saadut osingot tapahtumaviennistä — "
            "brutto, ennakonpidätys ja netto. Tuleva (loppuvuosi): arvio "
            "jäljellä olevalle vuodelle, vain brutto (pidätystä ei vielä "
            "tiedetä), "
            "vain nykyisille avoimille positioille joilla on Yahoo-tunnus. "
            "Lasketaan Yahoon vuosiosingosta vähentämällä tänä vuonna jo "
            "irronneet osingot, joten myös useasti vuodessa maksavan yhtiön "
            "kaikki jäljellä olevat maksut ovat mukana — ei siis vain "
            "seuraavaa. Yahoon ilmoittama seuraava irtoamispäivä ratkaisee "
            "vain sen, onko loppuvuonna enää maksuja tulossa. Kesken vuotta "
            "ostetulla osakkeella alkuvuoden maksuja ei tiedetä, jolloin "
            "arvio putoaa yhteen maksuun. Vuosi yhteensä = Mennyt brutto + "
            "Tuleva. Kaikki vuodet brutto = koko historian maksetut + Tuleva "
            "(tiedossa olevat); Kaikki vuodet netto = koko historian maksetut "
            "pidätysten jälkeen (ei Tulevaa). Yhtiöt, joilta ei tänä vuonna "
            "tule osinkoa, ovat rivillä 'Muut yhtiöt (aiemmat vuodet)'."
        )
        ecl.addWidget(et)
        self.estimate_model = DividendGridModel()
        self.estimate_view = make_table(
            self.estimate_model, sortable=False, group_separators=True
        )
        ecl.addWidget(self.estimate_view)
        outer.addWidget(est_card, 1)

        QShortcut(QKeySequence("Escape"), self).activated.connect(
            lambda: self.back_requested.emit())

    def set_tables(self, history: Grid, estimate: Grid) -> None:
        """Täytä taulukot (:meth:`salkku.service.PortfolioService._dividend_tables`)."""
        self.history_model.set_grid(history)
        self.history_title.setText(_HISTORY_TITLE + _no_dividend_years(history.empty_years))
        self.estimate_model.set_grid(estimate)
        for v in (self.history_view, self.estimate_view):
            v.resizeColumnToContents(0)
            v.setColumnWidth(0, min(max(v.columnWidth(0) + 12, 170), 230))
        self.fit_history()

    def fit_history(self) -> None:
        """Osinkohistorian taulukon korkeus rivien mukaan, jotta kuluvan vuoden
        taulukko saa kaiken muun tilan eikä sitä tarvitse vierittää. Historia
        saa enintään puolet sivusta; pidempi historia vierii omassa ruudussaan.

        Vierityspalkkien tarve lasketaan sarakkeiden leveydestä eikä
        vierityspalkin tilasta: Qt päivittää palkit viiveellä (esim. heti
        sarakkeiden levityksen jälkeen palkki puuttuu vielä), ja korkeusrajan
        ylittyessä ilmestyvä pystypalkki kaventaa näkymää ja voi tuoda
        vaakapalkin vasta jälkikäteen — se peittäisi viimeisen rivin."""
        v = self.history_view
        header = v.horizontalHeader()
        frame = 2 * v.frameWidth()
        chrome = max(header.height(), header.sizeHint().height()) + frame
        rows = sum(v.rowHeight(r) for r in range(v.model().rowCount()))
        bar = v.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, None, v)
        content_w = header.length()
        avail_w = v.width() - frame

        def total(narrowed: bool) -> int:
            wide = content_w > avail_w - (bar if narrowed else 0)
            return chrome + rows + (bar if wide else 0)

        page_h = self.height()
        full = total(narrowed=False)
        cap = page_h // 2 if page_h > 0 else full
        if full > cap:                       # pystypalkki ilmestyy ja kaventaa
            full = total(narrowed=True)
        v.setFixedHeight(max(chrome + v.verticalHeader().defaultSectionSize(),
                             min(full, cap)))
