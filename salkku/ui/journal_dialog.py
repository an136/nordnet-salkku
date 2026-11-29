"""Omien tapahtumien hallinta: lisää, muokkaa ja poista kirjauksia.

Tästä ikkunasta salkku pysyy ajan tasalla myös Nordnet-vientien välillä:
ostot ja myynnit (yhtiö, kpl, hinta/kpl, kulut), osingot, talletukset,
nostot ja luoton korot.
"""

from __future__ import annotations

from datetime import date

from PySide6.QtCore import QDate, QModelIndex, Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ..format import decimals_needed, eur
from ..format import qty as fmt_qty
from ..instruments import Instrument, Registry
from ..journal import (
    ENTRY_KINDS,
    FIRST_DAY,
    KIND_LABEL,
    MAX_ABS,
    NEEDS_SECURITY,
    Entry,
    Journal,
    JournalUnavailable,
    last_day,
)
from ..models import Kind
from .quote_lookup import resolve_quote_currency, store_instrument
from .tables import SORT_ROLE, BaseTableModel, FlatItemDelegate
from .theme import PALETTE, color_for

#: Määrä- ja hintakentän desimaalit (ks. EntryDialog).
QTY_DECIMALS = 8
PRICE_DECIMALS = 8


class _TrimmedSpinBox(QDoubleSpinBox):
    """Lukukenttä, joka näyttää vain tarvittavat desimaalit: "100" eikä
    "100,00000000", mutta "0,02617731" kokonaan."""

    def textFromValue(self, value: float) -> str:  # noqa: N802
        text = super().textFromValue(value)
        point = self.locale().decimalPoint()
        if point in text:
            text = text.rstrip("0")
            if text.endswith(point):
                text = text[:-len(point)]
        return text


def write_journal(parent: QWidget | None, action) -> bool:
    """Suorita päiväkirjan muutos; kerro, jos tallennus ei onnistunut.

    Journal muuttaa muistissa olevaa listaa vasta onnistuneen tallennuksen
    jälkeen (:meth:`Journal._write`), joten epäonnistunut muutos ei näy."""
    try:
        action()
    except OSError as exc:
        QMessageBox.critical(
            parent, "Tallennus ei onnistunut",
            str(exc) if isinstance(exc, JournalUnavailable)
            else f"Omia tapahtumia ei voitu tallentaa:\n\n{exc}",
        )
        return False
    return True


def confirm_remove(parent: QWidget | None, journal: Journal, entry: Entry) -> bool:
    """Kysy vahvistus ja poista oma kirjaus (Omat tapahtumat -ikkuna ja
    Tapahtumat-välilehden rivivalikko). True = poistettu ja tallennettu."""
    ok = QMessageBox.question(
        parent, "Poista oma kirjaus",
        f"Poistetaanko oma kirjaus {entry.day:%d.%m.%Y} — {entry.describe()}?")
    return (ok == QMessageBox.StandardButton.Yes
            and write_journal(parent, lambda: journal.remove(entry.id)))


class JournalModel(BaseTableModel):
    headers = ["Päivä", "Laji", "Arvopaperi", "kpl", "Hinta", "Kulut", "Summa", "Selite"]
    left_columns = frozenset({0, 1, 2, 7})

    def __init__(self, journal: Journal):
        super().__init__()
        self.journal = journal

    def refresh(self) -> None:
        self.beginResetModel()
        self.endResetModel()

    def entry(self, row: int) -> Entry | None:
        rows = self.journal.entries
        return rows[row] if 0 <= row < len(rows) else None

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return len(self.journal.entries)

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        e = self.entry(index.row())
        if e is None:
            return None
        col = index.column()
        cash = e.cash_effect()
        raw = [e.day, KIND_LABEL.get(e.kind, e.kind), e.security,
               e.qty, e.price, e.fees, cash, e.note][col]

        if role == SORT_ROLE:
            return raw
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return self.alignment(col)
        if role == Qt.ItemDataRole.ForegroundRole:
            if col == 6:
                return QBrush(QColor(color_for(cash)))
            return None
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if col == 0:
            return f"{e.day:%d.%m.%Y}"
        if col == 3:
            return fmt_qty(e.qty) if e.qty else ""
        if col == 4:
            # Hinta niin monella desimaalilla kuin se on kirjattu (väh. 2).
            return eur(raw, decimals_needed(raw, 2, PRICE_DECIMALS)) if raw else ""
        if col == 5:
            return eur(raw) if raw else ""
        if col == 6:
            return eur(cash, sign=True)
        return str(raw)


class EntryDialog(QDialog):
    """Yhden kirjauksen syöttölomake."""

    def __init__(
        self,
        parent: QWidget | None,
        registry: Registry,
        entry: Entry | None = None,
        known_names: list[str] | None = None,
        offline: bool = False,
    ):
        super().__init__(parent)
        self.registry = registry
        self.entry = entry
        self.offline = offline
        #: Hyväksytyn kirjauksen vaatima uusi tai muutettu instrumentti.
        #: Kutsuja vie sen rekisteriin vasta kun kirjaus on tallennettu
        #: (:meth:`JournalDialog._apply_instrument`) — peruttu tai epäonnistunut
        #: tallennus ei saa muuttaa instrumenttikarttaa.
        self.pending_instrument: Instrument | None = None
        self.setWindowTitle("Muokkaa kirjausta" if entry else "Uusi kirjaus")
        self.setMinimumWidth(430)

        form = QFormLayout()
        form.setSpacing(8)

        self.kind = QComboBox()
        for k, label, _ in ENTRY_KINDS:
            self.kind.addItem(label, k.value)
        self.kind.currentIndexChanged.connect(self._update_fields)
        form.addRow("Laji", self.kind)

        self.date = QDateEdit()
        self.date.setCalendarPopup(True)
        self.date.setDisplayFormat("d.M.yyyy")
        # Sama väli kuin Entry.validate: Qt:n oletusväli 1752–9999 päästi
        # läpi kirjoitusvirheitä (2062), jotka kaatoivat laskennan.
        last = last_day()
        self.date.setDateRange(QDate(FIRST_DAY.year, FIRST_DAY.month, FIRST_DAY.day),
                               QDate(last.year, last.month, last.day))
        self.date.setDate(QDate.currentDate())
        form.addRow("Päivä", self.date)

        self.security = QComboBox()
        self.security.setEditable(True)
        self.security.addItem("")
        for name in sorted(known_names or []):
            self.security.addItem(name)
        #: Tunnus, jonka lomake itse täytti (nimen perusteella tai muokattavasta
        #: kirjauksesta). Kun nimi vaihtuu, se vaihtuu mukana; käyttäjän itse
        #: kirjoittamaan tunnukseen ei kosketa.
        self._auto_ticker = ""
        self.security.currentTextChanged.connect(self._autofill_instrument)
        self.security_row = self._row(form, "Yhtiö / arvopaperi", self.security)

        self.ticker = QLineEdit()
        self.ticker.setPlaceholderText("esim. NOKIA.HE — tyhjä = ei kurssihakua")
        self.ticker_row = self._row(form, "Yahoo-tunnus", self.ticker)

        # Sama yläraja kuin Entry.validate ja journal.json-tiedoston luku
        # (MAX_ABS): tiukempi raja leikkaisi tiedostosta luetun kirjauksen
        # arvon hiljaa, kun kirjaus avataan muokattavaksi.
        # Kahdeksan desimaalia: kryptovaluutan määrä ilmoitetaan sillä
        # tarkkuudella (0,02617731 BTC). Neljällä desimaalilla se pyöristyi
        # 0,0262:ksi eli 0,09 % pieleen; turhat nollat jätetään näyttämättä.
        self.qty = self._spin(0, MAX_ABS, QTY_DECIMALS, trim=True)
        self.qty_row = self._row(form, "Määrä (kpl)", self.qty)

        # Samoin hinta: pienen kolikon hinta (0,00001234 €) ei erotu neljällä
        # desimaalilla, ja tarkka hinta tarvitaan, jotta kpl × hinta + kulut
        # antaa maksetun summan sentilleen.
        self.price = self._spin(0, MAX_ABS, PRICE_DECIMALS, trim=True)
        self.price_row = self._row(form, "Hinta / kpl (€)", self.price)

        self.fees = self._spin(0, MAX_ABS, 2)
        self.fees_row = self._row(form, "Kulut yhteensä (€)", self.fees)

        self.amount = self._spin(0, MAX_ABS, 2)
        self.amount_row = self._row(form, "Summa (€)", self.amount)
        #: Muokattavan kirjauksen alkuperäiset arvot: kenttä -> (kentän
        #: näyttämä pyöristetty arvo, alkuperäinen). Ks. :meth:`_value`.
        self._original: dict[QDoubleSpinBox, tuple[float, float]] = {}

        self.note = QLineEdit()
        self._row(form, "Selite", self.note)

        self.hint = QLabel("")
        self.hint.setObjectName("Subtle")
        self.hint.setWordWrap(True)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Tallenna")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Peruuta")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)

        root = QVBoxLayout(self)
        root.addLayout(form)
        root.addWidget(self.hint)
        root.addStretch(1)
        root.addWidget(buttons)

        if entry:
            self._fill_from(entry)
        self._update_fields()

    # ------------------------------------------------------------ apurit

    @staticmethod
    def _spin(lo: float, hi: float, decimals: int, trim: bool = False) -> QDoubleSpinBox:
        s = _TrimmedSpinBox() if trim else QDoubleSpinBox()
        s.setDecimals(decimals)
        s.setRange(lo, hi)
        s.setGroupSeparatorShown(True)
        s.setAlignment(Qt.AlignmentFlag.AlignRight)
        return s

    @staticmethod
    def _row(form: QFormLayout, label: str, widget: QWidget) -> tuple[QLabel, QWidget]:
        lab = QLabel(label)
        form.addRow(lab, widget)
        return lab, widget

    def _set_visible(self, row: tuple[QLabel, QWidget], visible: bool) -> None:
        row[0].setVisible(visible)
        row[1].setVisible(visible)

    def _update_fields(self) -> None:
        kind = self.kind.currentData()
        is_trade = kind in (Kind.BUY.value, Kind.SELL.value)
        needs_security = kind in NEEDS_SECURITY

        self._set_visible(self.security_row, needs_security)
        self._set_visible(self.ticker_row, needs_security)
        self._set_visible(self.qty_row, is_trade or kind == Kind.DIVIDEND.value)
        self._set_visible(self.price_row, is_trade)
        self._set_visible(self.fees_row, is_trade)
        self._set_visible(self.amount_row, not is_trade)

        hints = {
            Kind.BUY.value: "Hankinta-arvoksi kirjataan kpl × hinta + kulut.",
            Kind.SELL.value: "Myyntitulo on kpl × hinta − kulut; realisoitunut "
                             "tulos lasketaan FIFO:lla — vanhinta jäljellä "
                             "olevaa hankintaerää vastaan.",
            Kind.DIVIDEND.value: "Anna osingon kokonaissumma bruttona. "
                                 "Ennakonpidätys kirjataan omana rivinään.",
            Kind.DEPOSIT.value: "Kasvattaa omaa pääomaa mutta ei ole tuottoa — "
                                "tuottolaskenta neutraloi talletukset.",
            Kind.WITHDRAWAL.value: "Pienentää omaa pääomaa mutta ei ole tappiota.",
            Kind.INTEREST.value: "Luoton korko on kulu ja pienentää tuottoa.",
        }
        self.hint.setText(hints.get(kind, ""))

    def _autofill_instrument(self, name: str) -> None:
        """Täytä Yahoo-tunnus automaattisesti tunnetulle arvopaperille.

        Aiemmin täytetty tunnus vaihtuu nimen mukana: muuten Nokia-kirjauksen
        nimen vaihtaminen Nordeaksi olisi vienyt NOKIA.HE-tunnuksen Nordealle."""
        current = self.ticker.text().strip()
        if current and current != self._auto_ticker:
            return                        # käyttäjän kirjoittama
        match = self._find_by_name(name.strip()) if name.strip() else None
        new = (match.ticker or "") if match else ""
        self.ticker.setText(new)
        self._auto_ticker = new

    def _find_by_name(self, name: str) -> Instrument | None:
        return next((i for i in self.registry.items.values()
                     if i.name.casefold() == name.casefold()), None)

    def _fill_from(self, e: Entry) -> None:
        i = self.kind.findData(e.kind)
        if i >= 0:
            self.kind.setCurrentIndex(i)
        self.date.setDate(QDate(e.day.year, e.day.month, e.day.day))
        self.security.setCurrentText(e.security)
        inst = self.registry.get(e.isin) if e.isin else None
        self.ticker.setText(inst.ticker if inst and inst.ticker else "")
        self._auto_ticker = self.ticker.text()
        for spin, value in ((self.qty, e.qty), (self.price, e.price),
                            (self.fees, e.fees),
                            (self.amount, abs(e.amount) if e.amount is not None else 0.0)):
            spin.setValue(value)
            self._original[spin] = (spin.value(), value)
        self.note.setText(e.note)

    def _value(self, spin: QDoubleSpinBox) -> float:
        """Kentän arvo tallennettavaksi. Jos käyttäjä ei koskenut kenttään,
        palautetaan muokattavan kirjauksen alkuperäinen arvo: kenttä näyttää
        sen pyöristettynä (esim. hinta 0,00005 € neljällä desimaalilla on
        0,0000), eikä pelkän selitteen korjaus saa muuttaa lukua."""
        shown, original = self._original.get(spin, (None, 0.0))
        return original if shown is not None and spin.value() == shown else spin.value()

    # ------------------------------------------------------------ tallennus

    def _accept(self) -> None:
        kind = self.kind.currentData()
        d = self.date.date()
        # Piilotettu kenttä (esim. ostolomake vaihdettu talletukseksi) ei kuulu
        # kirjaukseen eikä saa luoda instrumenttia.
        name = self.security.currentText().strip() if kind in NEEDS_SECURITY else ""
        # Sama koskee lukukenttiä (näkyvyys kuten _update_fields): muuten
        # ostolle syötetty hinta ja kulut jäisivät osingon tai talletuksen
        # kirjaukseen ja näkyisivät taulukoissa.
        is_trade = kind in (Kind.BUY.value, Kind.SELL.value)
        has_qty = is_trade or kind == Kind.DIVIDEND.value

        fields = dict(
            date=date(d.year(), d.month(), d.day()).isoformat(),
            kind=kind,
            security=name,
            isin="",
            qty=self._value(self.qty) if has_qty else 0.0,
            price=self._value(self.price) if is_trade else 0.0,
            fees=self._value(self.fees) if is_trade else 0.0,
            amount=None if is_trade else self._value(self.amount),
            note=self.note.text().strip(),
        )
        # Muokattaessa säilytetään sama tunniste, uudelle se arvotaan.
        if self.entry:
            fields["id"] = self.entry.id
        entry = Entry(**fields)
        error = entry.validate()
        if error:
            QMessageBox.warning(self, "Puuttuvia tietoja", error)
            return
        planned = self._plan_instrument(name)
        if planned is None:
            return                    # tunnus hylätty tai valuutan kysely peruttu
        entry.isin, self.pending_instrument = planned
        self.result_entry = entry
        self.accept()

    def _plan_instrument(self, name: str) -> tuple[str, Instrument | None] | None:
        """(instrumentin avain, rekisteriin vietävä instrumentti tai None).

        Ei muuta rekisteriä. None = tunnusta ei hyväksytty (syy näytetty)."""
        if not name:
            return "", None
        # Yahoo-tunnukset ovat isoin kirjaimin (ks. MainWindow._edit_ticker).
        ticker = self.ticker.text().strip().upper()
        existing = self._find_by_name(name)
        if existing is None and ticker:
            # Sama arvopaperi eri nimellä ("Nokia Oyj" vs. "Nokia"): muuten
            # syntyisi toinen instrumentti ja erillinen positio.
            existing = self.registry.get(ticker) or next(
                (i for i in self.registry.items.values()
                 if i.ticker and i.ticker.upper() == ticker), None)
        if existing is None:
            # Nimi on olemassa olevan instrumentin avain (esim. ISIN): uusi
            # instrumentti samalla avaimella korvaisi sen.
            existing = self.registry.get(name)
        if existing is not None:
            if not ticker or ticker == (existing.ticker or "").upper():
                return existing.key, None
            if existing.ticker and QMessageBox.question(
                self, "Vaihdetaanko tunnus?",
                f"{existing.name}: vaihdetaanko Yahoo-tunnus {existing.ticker} → "
                f"{ticker}?\n\nMuutos koskee kaikkia {existing.name} -kirjauksia ja "
                f"omistusta.",
            ) != QMessageBox.StandardButton.Yes:
                return None
            currency = resolve_quote_currency(self, ticker, self.offline)
            if currency is None:
                return None
            return existing.key, existing.with_quote(ticker, currency)
        currency = "EUR"              # hinta omista kaupoista, jotka syötetään euroina
        if ticker:
            currency = resolve_quote_currency(self, ticker, self.offline)
            if currency is None:
                return None
        key = ticker or name
        return key, Instrument(
            key=key, name=name, note="Lisätty käsin syötetystä kirjauksesta.",
        ).with_quote(ticker, currency)


class JournalDialog(QDialog):
    """Omien tapahtumien lista ja hallinta."""

    def __init__(
        self,
        parent: QWidget | None,
        journal: Journal,
        registry: Registry,
        import_end: date | None,
        known_names: list[str],
        offline: bool = False,
    ):
        super().__init__(parent)
        self.journal = journal
        self.registry = registry
        self.offline = offline
        self.import_end = import_end
        self.known_names = known_names
        self.changed = False

        self.setWindowTitle("Omat tapahtumat")
        self.resize(920, 520)
        if parent:
            self.setStyleSheet(parent.styleSheet())

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        info = QLabel(
            "Näillä kirjauksilla salkku pysyy ajan tasalla Nordnet-vientien "
            "välissä. Vientitiedostoa ei muuteta.<br>"
            f"Nykyinen vienti kattaa päivät "
            f"{'–' if import_end is None else import_end.strftime('%d.%m.%Y')} asti. "
            "Kun uusi vienti sisältää jo käsin kirjatun tapahtuman, poista oma "
            "kirjaus täältä tai Tapahtumat-välilehdeltä (oma kirjaus on siellä "
            "merkitty pisteellä •, poisto hiiren oikealla painikkeella)."
        )
        info.setObjectName("Subtle")
        info.setWordWrap(True)
        info.setTextFormat(Qt.TextFormat.RichText)
        root.addWidget(info)
        if journal.broken:
            broken = QLabel(journal.broken)
            broken.setWordWrap(True)
            broken.setStyleSheet(f"color: {PALETTE['down']}; font-weight: 600;")
            root.addWidget(broken)

        self.model = JournalModel(journal)
        self.view = QTableView()
        # Sama tasainen valintapiirto kuin pääikkunassa (ks. FlatItemDelegate).
        # Valinta jää tässä tarkoituksella pysyväksi: Muokkaa/Poista käyttää sitä.
        self.view.setItemDelegate(FlatItemDelegate(self.view))
        self.view.setModel(self.model)
        self.view.setAlternatingRowColors(True)
        self.view.setShowGrid(False)
        self.view.verticalHeader().setVisible(False)
        self.view.verticalHeader().setDefaultSectionSize(28)
        self.view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.view.doubleClicked.connect(lambda _: self._edit())
        root.addWidget(self.view, 1)

        bar = QHBoxLayout()
        for text, slot, primary in [
            ("Lisää…", self._add, True),
            ("Muokkaa…", self._edit, False),
            ("Poista", self._delete, False),
        ]:
            b = QPushButton(text)
            if primary:
                b.setObjectName("Primary")
            b.clicked.connect(slot)
            bar.addWidget(b)

        bar.addStretch(1)
        close = QPushButton("Sulje")
        close.clicked.connect(self.accept)
        bar.addWidget(close)
        root.addLayout(bar)

    # ------------------------------------------------------------ toiminnot

    def _selected(self) -> Entry | None:
        rows = self.view.selectionModel().selectedRows()
        return self.model.entry(rows[0].row()) if rows else None

    def _names(self) -> list[str]:
        return sorted(set(self.known_names) | self.journal.securities())

    def _write(self, action) -> bool:
        if not write_journal(self, action):
            return False
        self._after_change()
        return True

    def _apply_instrument(self, inst: Instrument | None) -> None:
        """Vie tallennetun kirjauksen instrumentti rekisteriin."""
        if inst is None:
            return
        store_instrument(self, self.registry, inst, after_entry=True)
        self.changed = True

    def _writable(self) -> bool:
        if self.journal.broken:
            QMessageBox.critical(self, "Omat tapahtumat ei käytettävissä",
                                 self.journal.broken)
            return False
        return True

    def _add(self) -> None:
        if not self._writable():
            return
        dlg = EntryDialog(self, self.registry, None, self._names(), self.offline)
        if (dlg.exec() == QDialog.DialogCode.Accepted
                and self._write(lambda: self.journal.add(dlg.result_entry))):
            self._apply_instrument(dlg.pending_instrument)

    def _edit(self) -> None:
        entry = self._selected()
        if entry is None:
            QMessageBox.information(self, "Valitse rivi", "Valitse muokattava kirjaus.")
            return
        if not self._writable():
            return
        dlg = EntryDialog(self, self.registry, entry, self._names(), self.offline)
        if (dlg.exec() == QDialog.DialogCode.Accepted
                and self._write(lambda: self.journal.replace(dlg.result_entry))):
            self._apply_instrument(dlg.pending_instrument)

    def _delete(self) -> None:
        entry = self._selected()
        if entry is None:
            QMessageBox.information(self, "Valitse rivi", "Valitse poistettava kirjaus.")
            return
        if confirm_remove(self, self.journal, entry):
            self._after_change()

    def _after_change(self) -> None:
        self.changed = True
        self.model.refresh()
