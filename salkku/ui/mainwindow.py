"""Pääikkuna: otsikkorivi, omistustaulukko, kaaviot ja välilehdet sekä
lataus ja sulku.

Omat moduulinsa: KPI-rivi (:mod:`.kpi_bar`), Yhteenveto-kortti
(:mod:`.summary_panel`), Tiedot-välilehti (:mod:`.info_page`) ja
Osingot-sivu (:mod:`.dividends_page`)."""

from __future__ import annotations

import traceback
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import (
    QObject,
    QSortFilterProxyModel,
    Qt,
    QThread,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .. import storage
from ..config import APP_NAME, APP_VERSION
from ..service import LoadResult, PortfolioService
from ..weekdays import is_weekend
from .charts import AllocationPanel, PerformancePanel
from .dividends_page import DividendsPage
from .holding_dialog import HoldingDialog
from .info_page import InfoPage
from .journal_dialog import JournalDialog, confirm_remove
from .kpi_bar import KpiBar
from .quote_lookup import resolve_quote_currency, store_instrument
from .recovery import confirm_close
from .summary_panel import SummaryPanel
from .tables import (
    SORT_ROLE,
    ClosedModel,
    HoldingsModel,
    NameDelegate,
    PeriodsModel,
    TransactionsModel,
    WeightDelegate,
    make_table,
    restore_sort,
    row_id,
)
from .theme import PALETTE, quote_stamp, stylesheet
from .widgets import Card

METHOD_NOTE = """
<b>Miten oman pääoman tuotto lasketaan?</b><br><br>
Oma pääoma = arvopapereiden markkina-arvo + kassa. Kassa on negatiivinen kun
luottoa on käytössä, joten <i>oma pääoma = markkina-arvo − luotto</i>.<br><br>
Pääoman muutosta ei voi sellaisenaan kutsua tuotoksi: talletus kasvattaa
pääomaa tuottamatta senttiäkään. Siksi jokainen jakso lasketaan kolmella
tavalla:<br><br>
<b>Tuotto €</b> = oman pääoman muutos jaksolla − jakson nettotalletukset.
Tämä on aito euromääräinen tulos: arvonmuutos + osingot − kaupankäyntikulut −
luoton korot − verot.<br><br>
<b>Tuotto % (TWR)</b> = aikapainotettu tuotto. Jokaiselle päivälle lasketaan
r = (oma pääoma<sub>loppu</sub> − päivän nettotalletus) / oma pääoma<sub>alku</sub> − 1
ja päivätuotot ketjutetaan yhteen. Pohjana on oma pääoma, ei salkun
markkina-arvo, joten luottovipu vahvistaa lukua molempiin suuntiin ja luoton
korot vähentävät sitä. Talletusten ajoitus ei vaikuta tulokseen, joten tämä on
tuottoluvuista se, jonka voi rinnastaa indeksiin — vertailu ei silti ole täysin
riskineutraali, koska indeksissä ei ole vipua.<br><br>
<b>Yksinkertainen %</b> = tuotto € / oma pääoma jakson alussa. Havainnollinen,
mutta vääristyy jos jaksolla on tehty isoja talletuksia.<br><br>
<b>XIRR</b> (alla) on rahapainotettu vuosituotto: se ottaa huomioon myös sen,
osuivatko talletukset hyvään vai huonoon hetkeen.<br><br>
<span style="color:#8b949e">Huom. listautumisantien merkintämaksujen varaukset
ja palautukset näkyvät Nordnetin viennissä nostoina ja talletuksina, mutta ne
eivät ole oikeaa rahaliikennettä. Ne on suodatettu pois kassavirroista —
muuten tuottoluvut heittäisivät tuhansia euroja.</span>
"""


def error_text(exc: BaseException) -> str:
    """Virheikkunan teksti: koko viesti, ei vain jäljityksen viimeistä riviä.

    Palvelun omat virheet (puuttuva vienti, tyhjä vienti) ovat monirivisiä
    suomenkielisiä ohjeita, joista viimeinen rivi yksin ei kerro, mikä oli
    vialla. Muihin, odottamattomiin virheisiin liitetään tyyppi, koska esim.
    KeyErrorin viesti on pelkkä avain. Täysi jäljitys menee Tiedot-välilehdelle.
    """
    msg = str(exc).strip()
    if isinstance(exc, (FileNotFoundError, ValueError)) and msg:
        return msg
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


class LoadWorker(QObject):
    progress = Signal(str)
    done = Signal(object)
    #: (näytettävä virheteksti, täysi jäljitys)
    failed = Signal(str, str)

    def __init__(self, service: PortfolioService, force: bool, live: bool = True):
        super().__init__()
        self.service = service
        self.force = force
        self.live = live

    @Slot()
    def run(self) -> None:
        try:
            result = self.service.load(
                progress=self.progress.emit, force_network=self.force, live=self.live
            )
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(error_text(exc), traceback.format_exc())
            return
        self.done.emit(result)


#: Automaattisen päivityksen väli (päivänsisäiset kurssit ikkunan ollessa auki).
AUTO_REFRESH_MS = 15 * 60 * 1000
#: Kuinka usein (ms) tilarivin tallentamattomien muutosten merkki
#: tarkistetaan, ja monennellako kerralla tallennusta yritetään uudelleen
#: (5 s × 6 = 30 s).
PENDING_CHECK_MS = 5000
PENDING_RETRY_TICKS = 6
#: Automaattinen päivitys vain arkipäivinä tänä aikana (paikallista aikaa):
#: Euroopan rahastot ja pörssit avautuvat 9–10, USA sulkeutuu 23.
AUTO_REFRESH_HOURS = ((9, 0), (23, 45))


def auto_refresh_due(now: datetime) -> bool:
    """Onko ``now`` automaattisen päivityksen aikaikkunassa?"""
    if is_weekend(now):
        return False
    (h0, m0), (h1, m1) = AUTO_REFRESH_HOURS
    return (h0, m0) <= (now.hour, now.minute) <= (h1, m1)


class MainWindow(QMainWindow):
    def __init__(self, service: PortfolioService):
        super().__init__()
        self.service = service
        self.result: LoadResult | None = None
        #: Auki olevat omistusnäkymät avaimittain (ks. open_holding).
        self._holding_dialogs: dict[str, HoldingDialog] = {}
        self._holding_period = "1V"
        self._thread: QThread | None = None
        #: Sulkua pyydettiin latauksen aikana (ks. closeEvent).
        self._close_pending = False
        #: Käynnissä oleva lataus on ajastettu: ei ikkunoita, valinnat säilyvät.
        self._quiet = False
        #: Juuri tuotujen vientitiedostojen nimet, kunnes lataus raportoi ne
        #: (ks. _report_import); None = ei tuontia kesken.
        self._pending_import: list[str] | None = None
        #: Tässä istunnossa jo näytetyt datatiedostovaroitukset.
        self._storage_shown: set[str] = set()
        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(AUTO_REFRESH_MS)
        self._auto_timer.timeout.connect(self._auto_refresh)
        self._auto_timer.start()

        self.setWindowTitle(f"{APP_NAME} {APP_VERSION}")
        self.resize(1560, 960)
        self.setMinimumSize(1120, 700)
        self.setStyleSheet(stylesheet())

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 12, 16, 8)
        root.setSpacing(12)
        root.addLayout(self._build_header())
        self.kpis = KpiBar(service)
        root.addWidget(self.kpis)
        root.addWidget(self._build_body(), 1)

        self.dividends_page = DividendsPage()
        self.dividends_page.back_requested.connect(self._hide_dividends)

        # Osingot avautuu koko ikkunan täyttävänä omana sivunaan (paljon
        # tilaa vaativat taulukot), ei välilehtenä muiden joukossa.
        self.stack = QStackedWidget()
        self.stack.addWidget(central)
        self.stack.addWidget(self.dividends_page)
        self.setCentralWidget(self.stack)

        self.status = self.statusBar()
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedWidth(140)
        self.progress.hide()
        self.status.addPermanentWidget(self.progress)

        # Lukituksen takia tallentamatta jääneet muutokset (storage):
        # pysyvä merkki tilarivillä, ja tallennusta yritetään taustalla.
        self.unsaved_label = QLabel("")
        self.unsaved_label.setStyleSheet(f"color: {PALETTE['warn']}; font-weight: 600;")
        self.unsaved_label.hide()
        self.status.addPermanentWidget(self.unsaved_label)
        self._pending_ticks = 0
        self._pending_timer = QTimer(self)
        self._pending_timer.setInterval(PENDING_CHECK_MS)
        self._pending_timer.timeout.connect(self._check_pending)
        self._pending_timer.start()

        act = QAction("Päivitä", self)
        act.setShortcut(QKeySequence("F5"))
        act.triggered.connect(lambda: self.refresh(force=True))
        self.addAction(act)

        new_entry = QAction("Omat tapahtumat", self)
        new_entry.setShortcut(QKeySequence("Ctrl+N"))
        new_entry.triggered.connect(self.open_journal)
        self.addAction(new_entry)

        do_import = QAction("Tuo vienti", self)
        do_import.setShortcut(QKeySequence("Ctrl+I"))
        do_import.triggered.connect(self.import_export)
        self.addAction(do_import)

    # ------------------------------------------------------------ rakenne

    def _build_header(self) -> QHBoxLayout:
        bar = QHBoxLayout()
        bar.setSpacing(12)

        title = QLabel("SALKKU")
        title.setObjectName("Title")
        bar.addWidget(title)

        self.header_sub = QLabel("")
        self.header_sub.setObjectName("Subtle")
        bar.addWidget(self.header_sub)
        bar.addStretch(1)

        self.data_note = QLabel("")
        self.data_note.setObjectName("Subtle")
        self.data_note.setAlignment(Qt.AlignmentFlag.AlignRight)
        bar.addWidget(self.data_note)

        self.import_btn = QPushButton("Tuo vienti")
        self.import_btn.setToolTip(
            "Tuo uusi Nordnetin tapahtumavienti (.csv). Aiemmat viennit "
            "säilyvät — tiedostot yhdistetään ja päällekkäisyydet karsitaan "
            "automaattisesti. (Ctrl+I)"
        )
        self.import_btn.clicked.connect(self.import_export)
        bar.addWidget(self.import_btn)

        self.journal_btn = QPushButton("Omat tapahtumat")
        self.journal_btn.setToolTip(
            "Lisää ostoja, myyntejä, osinkoja, talletuksia, nostoja ja korkoja "
            "käsin (Ctrl+N)"
        )
        self.journal_btn.clicked.connect(self.open_journal)
        bar.addWidget(self.journal_btn)

        self.dividends_btn = QPushButton("Osingot")
        self.dividends_btn.setToolTip("Osinkoanalyysi koko näytöllä")
        self.dividends_btn.clicked.connect(self._show_dividends)
        bar.addWidget(self.dividends_btn)

        self.refresh_btn = QPushButton("Päivitä kurssit")
        self.refresh_btn.setObjectName("Primary")
        self.refresh_btn.clicked.connect(lambda: self.refresh(force=True))
        bar.addWidget(self.refresh_btn)
        return bar

    def _build_body(self) -> QWidget:
        outer = QSplitter(Qt.Orientation.Vertical)
        outer.setChildrenCollapsible(False)
        outer.setHandleWidth(10)

        top = QSplitter(Qt.Orientation.Horizontal)
        top.setChildrenCollapsible(False)
        top.setHandleWidth(10)

        # --- omistukset --------------------------------------------
        holdings_card = Card(name="Panel")
        hl = QVBoxLayout(holdings_card)
        hl.setContentsMargins(0, 8, 0, 0)
        hl.setSpacing(0)
        hdr = QLabel("  Omistukset")
        hdr.setObjectName("SectionTitle")
        hl.addWidget(hdr)

        self.holdings_model = HoldingsModel()
        self.holdings_proxy = QSortFilterProxyModel()
        self.holdings_proxy.setSourceModel(self.holdings_model)
        self.holdings_proxy.setSortRole(SORT_ROLE)
        self.holdings_view = make_table(self.holdings_proxy)
        self.holdings_view.setObjectName("HoldingsTable")
        self.holdings_view.verticalHeader().setDefaultSectionSize(38)
        # Kaksirivinen otsikko tarvitsee oman korkeutensa.
        self.holdings_view.horizontalHeader().setFixedHeight(48)
        self.holdings_view.setItemDelegateForColumn(
            HoldingsModel.column("weight"), WeightDelegate(self.holdings_view))
        # Nimen alle pienellä analyytikkokonsensus (osto/pito/myynti | tavoite).
        self.holdings_view.setItemDelegateForColumn(0, NameDelegate(self.holdings_view))
        # Avain "holdings2": sarakkeita lisättiin 13.11., ja "holdings"-avaimen
        # vanha sarakenumero osoittaisi väärään sarakkeeseen. Nyt sarake
        # tallennetaan nimellä (ks. tables.restore_sort).
        restore_sort(self.holdings_view, self.service.settings, "holdings2",
                     HoldingsModel.column("value"),
                     Qt.SortOrder.DescendingOrder)
        self.holdings_view.doubleClicked.connect(self._open_holding_row)
        self.holdings_view.enter_pressed.connect(self._open_holding_row)
        self.holdings_view.setToolTip(
            "Kaksoisnapsauta riviä (tai valitse se ja paina Enter) avataksesi "
            "arvopaperin tiedot ja kurssikäyrän. "
            "Hintalähteen (Yahoo-tunnus) vaihto: oikea napsautus."
        )
        self.holdings_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.holdings_view.customContextMenuRequested.connect(self._holdings_menu)
        hl.addWidget(self.holdings_view)
        top.addWidget(holdings_card)

        # --- oikea sarake: jakauma + yhteenveto --------------------
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(12)
        self.allocation = AllocationPanel()
        self.allocation.view.setMinimumHeight(110)
        # Yhteenveto saa luontaisen korkeutensa, jakauma joustaa — näin
        # tunnusluvut eivät koskaan leikkaudu ikkunaa pienennettäessä.
        rl.addWidget(self.allocation, 1)
        self.summary = SummaryPanel(self.service.settings)
        rl.addWidget(self.summary, 0)
        top.addWidget(right)
        top.setSizes([1400, 520])

        outer.addWidget(top)
        outer.addWidget(self._build_tabs())
        outer.setSizes([540, 400])
        return outer

    def _build_tabs(self) -> QWidget:
        tabs = QTabWidget()

        self.performance = PerformancePanel(
            default_period=self.service.settings.default_period,
            default_metric=self.service.settings.default_metric,
        )
        self.performance.benchmarks_changed.connect(self._on_chart_benchmarks)
        self.performance.metric_changed.connect(self._on_chart_metric)
        self.performance.period_changed.connect(self._on_chart_period)
        tabs.addTab(self.performance, "Kehitys")

        # --- tuottojaksot ------------------------------------------
        periods = QWidget()
        pl = QHBoxLayout(periods)
        pl.setContentsMargins(12, 12, 12, 12)
        pl.setSpacing(12)
        self.periods_model = PeriodsModel()
        self.periods_view = make_table(self.periods_model, sortable=False)
        pl.addWidget(self.periods_view, 3)
        note = QTextEdit()
        note.setReadOnly(True)
        note.setHtml(METHOD_NOTE)
        note.setMinimumWidth(360)
        pl.addWidget(note, 2)
        tabs.addTab(periods, "Tuottojaksot")

        # --- suljetut positiot -------------------------------------
        self.closed_model = ClosedModel()
        self.closed_proxy = QSortFilterProxyModel()
        self.closed_proxy.setSourceModel(self.closed_model)
        self.closed_proxy.setSortRole(SORT_ROLE)
        self.closed_view = make_table(self.closed_proxy)
        restore_sort(self.closed_view, self.service.settings, "closed", 4,
                     Qt.SortOrder.DescendingOrder)
        self.closed_view.doubleClicked.connect(self._open_closed_row)
        self.closed_view.enter_pressed.connect(self._open_closed_row)
        self.closed_view.setToolTip("Kaksoisnapsauta riviä avataksesi arvopaperin tiedot")
        tabs.addTab(self.closed_view, "Suljetut positiot")

        # --- tapahtumat --------------------------------------------
        self.tx_model = TransactionsModel()
        self.tx_proxy = QSortFilterProxyModel()
        self.tx_proxy.setSourceModel(self.tx_model)
        self.tx_proxy.setSortRole(SORT_ROLE)
        self.tx_view = make_table(self.tx_proxy)
        restore_sort(self.tx_view, self.service.settings, "transactions", None, None)
        # Oman kirjauksen poisto: kahteen kertaan kirjattu tapahtuma (oma
        # kirjaus + sama rivi uudessa viennissä) näkyy täällä rinnakkain.
        self.tx_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tx_view.customContextMenuRequested.connect(self._tx_menu)
        delete = QShortcut(QKeySequence(QKeySequence.StandardKey.Delete), self.tx_view)
        delete.setContext(Qt.ShortcutContext.WidgetShortcut)
        delete.activated.connect(
            lambda: self._delete_tx(self.tx_view.currentIndex()))
        tabs.addTab(self.tx_view, "Tapahtumat")

        # --- tiedot -------------------------------------------------
        self.info = InfoPage(self.service)
        self.info.message.connect(lambda m: self.status.showMessage(m))
        self.info.add_to(tabs, "Tiedot")

        # Palauta viimeksi avoinna ollut välilehti ja muista jatkossa vaihdot.
        names = [tabs.tabText(i) for i in range(tabs.count())]
        saved = self.service.settings.default_tab
        if saved in names:
            tabs.setCurrentIndex(names.index(saved))
        tabs.currentChanged.connect(lambda i: self._on_tab_changed(tabs.tabText(i)))
        return tabs

    def _show_dividends(self) -> None:
        self.stack.setCurrentWidget(self.dividends_page)
        self.dividends_page.fit_history()

    def _hide_dividends(self) -> None:
        self.stack.setCurrentIndex(0)

    # ------------------------------------------------------------ asetukset

    def _on_chart_benchmarks(self, codes: list[str]) -> None:
        self.service.settings.active_benchmarks = list(codes)
        self.service.settings.save()

    def _on_chart_metric(self, code: str) -> None:
        self.service.settings.default_metric = code
        self.service.settings.save()

    def _on_chart_period(self, code: str) -> None:
        self.service.settings.default_period = code
        self.service.settings.save()

    def _on_tab_changed(self, name: str) -> None:
        self.service.settings.default_tab = name
        self.service.settings.save()

    # ------------------------------------------------------------ tunnukset

    def _edit_ticker(self, index) -> None:
        """Omistukset-rivin hintalähteen vaihto (rivin valikosta)."""
        if not index.isValid():
            return
        row = self.holdings_proxy.mapToSource(index).row()
        p = self.holdings_model.holding(row).position
        self._edit_ticker_for(p.key, p.name, p.isin)

    def _edit_ticker_for(self, key: str, name: str, isin: str) -> None:
        """Aseta arvopaperin Yahoo-tunnus (Omistukset-rivin valikko tai
        omistusnäkymän painike).

        Uusi yhtiö voi tulla salkkuun tapahtumaviennin mukana, jolloin sillä
        ei ole vielä kurssilähdettä. Tästä sen saa kytkettyä ilman että
        instruments.json pitää avata käsin.
        """
        if self._loading("vaihda hintalähde"):
            return
        self.service.reload_registry_if_changed()
        inst = self.service.registry.ensure(key, name)
        text, ok = QInputDialog.getText(
            self,
            "Yahoo-tunnus",
            f"{name}\nISIN {isin or '–'}\n\n"
            "Yahoo Finance -tunnus (esim. NOKIA.HE). Tyhjä = arvo johdetaan\n"
            "omista kauppahinnoista.",
            text=inst.ticker or "",
        )
        if not ok:
            return
        # Yahoo-tunnukset ovat isoin kirjaimin; "aapl" toimisi haussa, mutta
        # kurssit ja tiedot tallentuisivat eri avaimelle kuin "AAPL".
        ticker = text.strip().upper()
        if ticker == (inst.ticker or "").upper():
            return
        currency = inst.currency
        if ticker:
            # Instrumentin valuutta on sen noteerauksen valuutta (ks.
            # prices.PriceLookup): jos tunnus vaihtuu toisen pörssin
            # noteeraukseen, esim. SSAB:n Helsingin EUR-listauksesta
            # Tukholman SEK-listaukseen, kruunukurssi luettaisiin muuten
            # euroina. Valuutta luetaan Yahoolta, ei arvata päätteestä.
            currency = resolve_quote_currency(
                self, ticker, self.service.settings.is_offline)
            if currency is None:
                return
        store_instrument(self, self.service.registry, inst.with_quote(ticker, currency))
        self.refresh()

    # ------------------------------------------------------------ tuonti

    def import_export(self) -> None:
        """Valitse ja tuo uusi Nordnetin tapahtumavienti."""
        if self._loading("tuo vienti"):
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Valitse Nordnetin tapahtumavienti",
            str(Path.home() / "Downloads"),
            "Tapahtumaviennit (*.csv);;Kaikki tiedostot (*.*)",
        )
        if not paths:
            return

        copied, errors = self.service.import_files([Path(p) for p in paths])
        if errors:
            QMessageBox.warning(
                self, "Osa tiedostoista jäi tuomatta", "\n".join(errors)
            )
        if not copied:
            return
        self._pending_import = [p.name for p in copied]
        self.status.showMessage("Tuodaan vientiä…")
        self.refresh()

    def _report_import(self, r: LoadResult) -> None:
        """Kerro mitä juuri tuotu vienti toi mukanaan."""
        names = self._pending_import
        if not names:
            return
        self._pending_import = None
        rows = [
            f"{p.name}: {total} riviä, joista {new} uutta"
            for p, total, new in self.service.import_detail
            if p.name in names
        ]
        QMessageBox.information(
            self,
            "Vienti tuotu",
            "Tuotu kansioon data/import/.\n\n"
            + ("\n".join(rows) if rows else "\n".join(names))
            + f"\n\nSalkussa nyt {len(r.state.transactions)} tapahtumaa, "
            f"vienti kattaa "
            f"{'–' if r.import_end is None else r.import_end.strftime('%d.%m.%Y')} asti.",
        )

    # ------------------------------------------------------------ omat kirjaukset

    def _tx_at(self, index):
        """Tapahtumat-taulukon rivin tapahtuma (proxy-indeksistä) tai None."""
        if not index.isValid():
            return None
        return self.tx_model.transaction(self.tx_proxy.mapToSource(index).row())

    def _tx_menu(self, pos) -> None:
        index = self.tx_view.indexAt(pos)
        t = self._tx_at(index)
        if t is None:
            return
        menu = QMenu(self)
        if t.key and self._has_position(t.key):
            show = menu.addAction(f"Näytä arvopaperi: {t.security}")
            show.triggered.connect(lambda: self.open_holding(t.key))
            menu.addSeparator()
        if t.manual:
            act = menu.addAction("Poista oma kirjaus…")
            act.triggered.connect(lambda: self._delete_tx(index))
            if self._thread is not None:
                act.setEnabled(False)
                act.setText("Poista oma kirjaus… (päivitys kesken)")
        else:
            act = menu.addAction("Vientirivi — poistettavissa vain omat kirjaukset (•)")
            act.setEnabled(False)
        menu.exec(self.tx_view.viewport().mapToGlobal(pos))

    # ------------------------------------------------------------ omistusnäkymä

    def _has_position(self, key: str) -> bool:
        st = self.result.state if self.result else None
        return st is not None and (
            any(h.position.key == key for h in st.holdings)
            or any(p.key == key for p in st.closed))

    def _holdings_menu(self, pos) -> None:
        index = self.holdings_view.indexAt(pos)
        if not index.isValid():
            return
        menu = QMenu(self)
        menu.addAction("Avaa tiedot…").triggered.connect(
            lambda: self._open_holding_row(index))
        edit = menu.addAction("Vaihda hintalähde (Yahoo-tunnus)…")
        edit.triggered.connect(lambda: self._edit_ticker(index))
        if self._thread is not None:
            edit.setEnabled(False)
            edit.setText("Vaihda hintalähde… (päivitys kesken)")
        menu.exec(self.holdings_view.viewport().mapToGlobal(pos))

    def _open_holding_row(self, index) -> None:
        if index.isValid():
            row = self.holdings_proxy.mapToSource(index).row()
            self.open_holding(self.holdings_model.row_key(row))

    def _open_closed_row(self, index) -> None:
        if index.isValid():
            row = self.closed_proxy.mapToSource(index).row()
            self.open_holding(self.closed_model.row_key(row))

    def _holding_detail(self, key: str):
        """Omistusnäkymän tiedot viimeisimmästä latauksesta, tai None."""
        if self.result is None:
            return None
        inst = self.service.registry.items.get(key)
        return self.result.holding_detail(
            key, inst.ticker if inst else None,
            (inst.currency if inst and inst.currency else
             self.service.settings.base_currency))

    def _holding_extras(self, detail) -> tuple[str, bool]:
        """(laji, onko krypto) näkymän otsikkoon ja hintojen tarkkuuteen."""
        kinds = self.result.kinds if self.result else {}
        crypto = bool(self.result and detail.ticker
                      and detail.ticker in self.result.crypto_tickers)
        return kinds.get(detail.key, ""), crypto

    def open_holding(self, key: str) -> None:
        """Avaa (tai tuo eteen) arvopaperin omistusnäkymä."""
        dlg = self._holding_dialogs.get(key)
        if dlg is not None:
            dlg.raise_()
            dlg.activateWindow()
            return
        detail = self._holding_detail(key)
        if detail is None:
            return
        kind, crypto = self._holding_extras(detail)
        dlg = HoldingDialog(detail, kind, crypto, edit_ticker=self._edit_ticker_for,
                            parent=self, period=self._holding_period,
                            intraday_loader=self.service.intraday)
        dlg.chart.period_changed.connect(self._remember_holding_period)
        dlg.destroyed.connect(lambda _=None, k=key: self._holding_dialogs.pop(k, None))
        self._holding_dialogs[key] = dlg
        dlg.show()

    def _remember_holding_period(self, code: str) -> None:
        self._holding_period = code

    def _refresh_holding_dialogs(self) -> None:
        """Päivitä auki olevat omistusnäkymät uuden latauksen luvuilla;
        sulje ne, joiden arvopaperia ei enää ole."""
        for key, dlg in list(self._holding_dialogs.items()):
            detail = self._holding_detail(key)
            if detail is None:
                dlg.close()
                continue
            kind, crypto = self._holding_extras(detail)
            dlg.set_detail(detail, kind, crypto)

    def _delete_tx(self, index) -> None:
        """Poista Tapahtumat-välilehdellä valittu oma kirjaus vahvistuksen
        jälkeen. Vientirivejä ei poisteta: ne tulevat Nordnetin tiedostosta,
        jota ohjelma ei muuta."""
        t = self._tx_at(index)
        if t is None:
            return
        # Lataus lukee omat kirjaukset juuri nyt; poisto sen aikana jäisi
        # näkymättä laskentaan.
        if self._loading("poista kirjaus"):
            return
        if not t.manual:
            QMessageBox.information(
                self, "Vientirivi",
                "Tämä rivi tulee Nordnetin tapahtumaviennistä, eikä ohjelma muuta "
                "vientitiedostoja. Poistettavissa ovat vain omat kirjaukset (•).")
            return
        journal = self.service.journal
        entry = journal.entry_for(t.row_id)
        if entry is None or not confirm_remove(self, journal, entry):
            return
        self.status.showMessage("Oma kirjaus poistettu — lasketaan uudelleen…")
        self.refresh(live=False)

    def open_journal(self) -> None:
        """Avaa omien tapahtumien hallinnan ja lataa salkku uudelleen."""
        if self._loading("avaa omat tapahtumat"):
            return
        self.service.reload_registry_if_changed()
        names = sorted({i.name for i in self.service.registry.items.values() if i.name})
        dlg = JournalDialog(
            self,
            self.service.journal,
            self.service.registry,
            self.service.import_end,
            names,
            offline=self.service.settings.is_offline,
        )
        dlg.exec()
        if dlg.changed:
            self.status.showMessage("Omat tapahtumat päivitetty — lasketaan uudelleen…")
            self.refresh(live=False)

    # ------------------------------------------------------------ lataus

    def _auto_refresh(self) -> None:
        """Ajastettu päivitys: päivänsisäiset kurssit ja tarvittaessa uudet
        päätöskurssit, hiljaa. Ohitetaan, jos käyttäjä on kesken jonkin
        (avoin ikkuna tai valikko), ikkuna on pienennetty, ohjelma on
        offline-tilassa tai pörssit ovat kiinni."""
        if (self._thread is not None or self._close_pending
                or self.service.settings.is_offline
                or self.isMinimized() or not self.isVisible()
                or QApplication.activeModalWidget() is not None
                or QApplication.activePopupWidget() is not None
                or not auto_refresh_due(datetime.now())):
            return
        self.refresh(quiet=True)

    def refresh(self, force: bool = False, quiet: bool = False,
                live: bool = True) -> None:
        """Lataa salkku taustasäikeessä.

        ``live``: hae myös päivänsisäiset kurssit. Pois vain, kun lataus
        laskee uudelleen pelkkiä omia kirjauksia — silloin muistissa olevat
        kurssit kelpaavat, eikä tallennus saa jäädä odottamaan Yahoota.
        Tunnuksen vaihto ja tuonti hakevat, koska niissä voi tulla uusi
        omistus tai tunnus, jolle kurssia ei vielä ole."""
        if self._thread is not None:
            return
        self._quiet = quiet
        if not quiet:
            # Käsin päivitetty: seuraava ajastettu vasta täyden välin päästä.
            self._auto_timer.start()
        self.refresh_btn.setEnabled(False)
        self.journal_btn.setEnabled(False)
        self.import_btn.setEnabled(False)
        self.progress.show()

        self._thread = QThread(self)
        self._worker = LoadWorker(self.service, force, live)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.progress.connect(self._on_progress)
        self._worker.done.connect(self._on_done)
        self._worker.failed.connect(self._on_failed)
        self._thread.start()

    @Slot(str)
    def _on_progress(self, message: str) -> None:
        # Kun sulkua odotetaan, sen ilmoitus pysyy tilarivillä — latauksen
        # edistymisviestit eivät saa peittää sitä.
        if not self._close_pending:
            self.status.showMessage(message)

    def _finish_thread(self) -> None:
        if self._thread:
            self._thread.quit()
            self._thread.wait()
            # QThread(self) on ikkunan lapsi, joten pelkkä viitteen nollaus ei
            # vapauta sitä — muuten jokainen F5, tuonti ja oma kirjaus jättäisi
            # valmistuneen säieolion elämään ohjelman loppuun asti.
            self._thread.deleteLater()
            self._thread = None
        self.refresh_btn.setEnabled(True)
        self.journal_btn.setEnabled(True)
        self.import_btn.setEnabled(True)
        self.progress.hide()

    @Slot(object)
    def _on_done(self, result: LoadResult) -> None:
        self.result = result
        quiet, self._quiet = self._quiet, False
        self._finish_thread()
        if self._close_pending:
            # Sulkeutuvalle ikkunalle ei enää piirretä eikä näytetä tuonti-
            # raporttia, mutta rikkinäisen datatiedoston varmuuskopion sijainti
            # kerrotaan silti: lataus on jo voinut tallentaa tiedoston uudelleen
            # ehjänä, jolloin seuraava käynnistys ei enää huomaisi mitään.
            self._report_storage(result.storage_warnings)
            self._close_if_pending()
            return
        if quiet:
            views = self._capture_views()
            self._render(result)
            self._restore_views(views)
            self.status.showMessage(
                f"Päivitetty automaattisesti klo {datetime.now():%H.%M}", 10_000)
        else:
            self._render(result)
            self._report_import(result)
        self._report_storage(result.storage_warnings)

    def _all_views(self):
        return (self.holdings_view, self.closed_view, self.tx_view, self.periods_view,
                self.dividends_page.history_view, self.dividends_page.estimate_view)

    def _capture_views(self) -> list:
        """Taulukoiden valinnat ja vierityskohdat ennen ajastettua päivitystä —
        muuten luku- tai vertailukohta katoaisi kesken käytön. Valinta
        muistetaan rivin tunnisteella (:func:`row_id`), ei rivinumerolla:
        päivän kurssit voivat vaihtaa lajitellun taulukon järjestystä."""
        out = []
        for v in self._all_views():
            model, sel = v.model(), v.selectionModel()
            cells = ([(row_id(model, i.row()), i.column()) for i in sel.selectedIndexes()]
                     if sel else [])
            cur = v.currentIndex()
            out.append((v, v.verticalScrollBar().value(),
                        v.horizontalScrollBar().value(), cells,
                        (row_id(model, cur.row()), cur.column()) if cur.isValid() else None))
        return out

    @staticmethod
    def _restore_views(captured: list) -> None:
        from PySide6.QtCore import QItemSelectionModel

        for v, vs, hs, cells, cur in captured:
            model, sel = v.model(), v.selectionModel()
            if sel is not None:
                rows = {row_id(model, r): r for r in range(model.rowCount())}
                for rid, c in cells:
                    if rid in rows and c < model.columnCount():
                        sel.select(model.index(rows[rid], c),
                                   QItemSelectionModel.SelectionFlag.Select)
                if cur is not None and cur[0] in rows and cur[1] < model.columnCount():
                    sel.setCurrentIndex(model.index(rows[cur[0]], cur[1]),
                                        QItemSelectionModel.SelectionFlag.NoUpdate)
            v.verticalScrollBar().setValue(vs)
            v.horizontalScrollBar().setValue(hs)

    def _new_storage_warnings(self, warnings: list[str]) -> list[str]:
        """Palauta varoituksista ne, joita ei vielä ole näytetty, ja merkitse
        ne näytetyiksi — sama ilmoitus vain kerran istunnossa, vaikka tiedosto
        luettaisiin joka päivityksellä."""
        new = [w for w in warnings if w not in self._storage_shown]
        self._storage_shown.update(new)
        return new

    def _report_storage(self, warnings: list[str]) -> None:
        """Rikkinäisistä datatiedostoista kerrotaan ikkunalla — huomautuslista
        Tiedot-välilehdellä jäisi helposti huomaamatta. Sama varoitus vain
        kerran istunnossa (:meth:`_new_storage_warnings`)."""
        new = self._new_storage_warnings(warnings)
        if new:
            QMessageBox.warning(self, "Datatiedostossa ongelma", "\n\n".join(new))

    @Slot(str, str)
    def _on_failed(self, message: str, tb: str) -> None:
        quiet, self._quiet = self._quiet, False
        self._finish_thread()
        # Rikkinäisistä datatiedostoista kerrotaan myös silloin, kun lataus
        # kaatuu — muuten varmuuskopion sijainti jäisi kertomatta.
        warnings = storage.drain_warnings()
        if self._close_pending:
            # Sulkeutuvalle ikkunalle ei näytetä latausvirhettä, mutta
            # varmuuskopion sijainti kerrotaan ennen sulkua (ks. _on_done).
            self._report_storage(warnings)
            self._close_if_pending()
            return
        if quiet:
            # Ajastettu päivitys ei avaa virheikkunaa: edelliset luvut jäävät
            # näkyviin, ja syy on tilarivillä (F5 näyttää koko virheen).
            self.status.showMessage(
                f"Automaattinen päivitys epäonnistui klo {datetime.now():%H.%M} — "
                f"näytetään edelliset luvut ({message.splitlines()[0] if message else ''})")
            self._report_storage(warnings)
            return
        # Käsin käynnistetty: varoitukset samaan virheikkunaan.
        extra = self._new_storage_warnings(warnings)
        self.status.showMessage("Lataus epäonnistui")
        QMessageBox.critical(
            self, "Virhe", f"Salkun lataus epäonnistui.\n\n{message}"
            + "".join(f"\n\n{w}" for w in extra)
        )
        self.info.setPlainText(tb)

    # ------------------------------------------------------------ piirto

    def _render(self, r: LoadResult) -> None:
        st = r.state
        self._refresh_holding_dialogs()

        header = f"tilanne {st.as_of:%d.%m.%Y}"
        if st.price_asof:
            header += f"  ·  päätöskurssit {st.price_asof:%d.%m.%Y}"
        if st.day is not None and st.day.live_count and st.day.quote_time:
            header += f"  ·  päivän kurssit {quote_stamp(st.day.quote_time)}"
        self.header_sub.setText(header)
        src = "verkosta haettu" if r.used_network else "välimuistista"
        if r.live_fetched:
            src += ", päivän kurssit haettu"
        last = f"{r.last_fetch:%d.%m.%Y %H:%M}" if r.last_fetch else "–"
        self.data_note.setText(
            f"Kurssidata {src} · odotettu päätöskurssi {r.expected_close:%d.%m.%Y} · "
            f"viimeksi haettu {last}"
        )

        self.kpis.render(r)

        # --- taulukot ja kaaviot ------------------------------------
        self.holdings_model.set_holdings(st.holdings, r.crypto_tickers, r.fundamentals)
        # Nimisarake sovitetaan sisältöön, mutta rajataan — pitkä nimi ei saa
        # syödä tilaa lukusarakkeilta.
        self.holdings_view.resizeColumnToContents(0)
        self.holdings_view.setColumnWidth(
            0, min(max(self.holdings_view.columnWidth(0) + 12, 170), 230)
        )
        self.allocation.set_holdings(st.holdings)
        self.closed_model.set_rows(st.closed)
        self.closed_view.resizeColumnToContents(0)
        self.closed_view.setColumnWidth(
            0, min(max(self.closed_view.columnWidth(0) + 12, 170), 320)
        )
        self.tx_model.set_rows(st.transactions)
        self.periods_model.set_rows(r.performance.all_periods())
        # Lasketaan taustasäikeessä (LoadResult.dividends, aina latauksessa);
        # käyttöliittymä vain piirtää.
        if r.dividends is not None:
            self.dividends_page.set_tables(*r.dividends)
        self.performance.set_data(
            st.history,
            st.benchmarks,
            {c: n for c, n in self.service.settings.benchmarks.items()
             if c in st.benchmarks},
            self.service.settings.active_benchmarks,
            as_of=st.price_asof,
        )

        self.summary.render(r)
        self.info.render(r)

        self.journal_btn.setText(
            f"Omat tapahtumat ({r.manual_count})" if r.manual_count
            else "Omat tapahtumat"
        )

        msg = f"Valmis · {len(st.holdings)} omistusta · {len(st.transactions)} tapahtumaa"
        if r.manual_count:
            msg += f" (joista {r.manual_count} omaa kirjausta)"
        if r.fetched_rows:
            msg += f" · {r.fetched_rows} uutta kurssiriviä"
        self.status.showMessage(msg, 8000)

    # ------------------------------------------------------------ sulku

    def _check_pending(self) -> None:
        """Päivitä tallentamattomien muutosten merkki ja yritä tallentaa
        ne uudelleen joka :data:`PENDING_RETRY_TICKS`. kerta. Yritys ei jää
        odottamaan (block=False), ettei ikkuna jäädy."""
        names = storage.pending_names()
        if names:
            self._pending_ticks += 1
            if self._pending_ticks >= PENDING_RETRY_TICKS:
                self._pending_ticks = 0
                names = storage.retry_pending(block=False)
                if not names:
                    self.status.showMessage("Tallentamattomat muutokset tallennettu.", 10000)
        else:
            self._pending_ticks = 0
        self._show_pending(names)

    def _show_pending(self, names: list[str]) -> None:
        if not names:
            self.unsaved_label.hide()
            return
        self.unsaved_label.setText("⚠ Tallentamattomia muutoksia (tiedosto lukittu)")
        self.unsaved_label.setToolTip(
            "Toinen ohjelma (esim. OneDrive) pitää näitä tiedostoja lukittuna:\n"
            + "\n".join(names) + "\n\nMuutokset ovat tallessa ohjelman muistissa, "
            "ja tallennusta yritetään automaattisesti uudelleen.")
        self.unsaved_label.show()

    def closeEvent(self, event):  # noqa: N802
        # Kesken olevaa latausta ei voi keskeyttää: quit() lopettaa vain
        # säikeen tapahtumasilmukan, ja verkkohaku ja kirjoitukset jatkuvat
        # loppuun. Ikkunan sulkeminen tuhoaisi silti sen lapsen, käynnissä
        # olevan QThreadin, mikä kaataa koko prosessin ("QThread: Destroyed
        # while thread is still running") kesken kurssien tai tiedostojen
        # tallennuksen. Siksi sulku siirretään latauksen valmistumiseen
        # (_on_done/_on_failed kutsuvat close():a uudelleen), ja käyttäjä
        # näkee tilarivillä, miksi ikkuna ei vielä sulkeudu.
        if self._thread is not None:
            self._close_pending = True
            self.status.showMessage(
                "Odotetaan päivityksen valmistumista — ikkuna sulkeutuu itsestään…"
            )
            event.ignore()
            return
        # Lukituksen takia tallentamatta jääneet muutokset: uudelleenyritys
        # niin monta kertaa kuin käyttäjä haluaa, tai hätäkopiot.
        if not confirm_close(self):
            self._show_pending(storage.pending_names())
            event.ignore()
            return
        self._pending_timer.stop()
        self.service.close()
        super().closeEvent(event)

    def _loading(self, action: str) -> bool:
        """Onko lataus kesken? Jos on, kerrotaan tilarivillä, ettei
        toimintoa ``action`` tehty — sama käytös painikkeelle,
        pikanäppäimelle ja valikolle, vaikka painike olisi harmaana."""
        if self._thread is None:
            return False
        self.status.showMessage(
            f"Päivitys on kesken — {action}, kun lataus on valmis.", 8000)
        return True

    def _close_if_pending(self) -> None:
        """Sulje ikkuna, jos sulkua pyydettiin latauksen aikana. Kutsuja
        näyttää rikkinäisten datatiedostojen varoitukset ennen tätä."""
        if not self._close_pending:
            return
        self._close_pending = False
        self.close()
