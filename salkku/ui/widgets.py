"""Pienet uudelleenkäytettävät käyttöliittymäkomponentit."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .theme import PALETTE, color_for


class Card(QFrame):
    """Pyöristetty paneeli."""

    def __init__(self, parent: QWidget | None = None, name: str = "Card"):
        super().__init__(parent)
        self.setObjectName(name)
        self.setFrameShape(QFrame.Shape.NoFrame)


class KpiCard(Card):
    """Otsikko + iso luku + alaotsikko, valinnaisilla vertailuriveillä.

    Jos ``selectable`` on tosi, otsikkorivin oikeaan reunaan ilmestyy pieni
    valikkopainike, jolla omistaja voi tarjota esimerkiksi vertailuindeksin
    valinnan (:attr:`menu_requested`).
    """

    menu_requested = Signal(object)   # painikkeen globaali sijainti

    def __init__(
        self,
        title: str,
        parent: QWidget | None = None,
        accent: str | None = None,
        tooltip: str = "",
        selectable: bool = False,
    ):
        super().__init__(parent)
        # Pystysuunnassa Minimum: korttia ei saa puristaa sisältöään
        # matalammaksi. Kiinteä setMinimumHeight ohittaisi sisällön oman
        # vähimmäiskoon, jolloin alla oleva näkymä puristi rivin ~86 px:iin
        # ja vertailurivit menivät päällekkäin (havaittu 1920×1040-ikkunassa).
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        if tooltip:
            self.setToolTip(tooltip)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(2)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(4)
        self.title = QLabel(title.upper())
        self.title.setObjectName("KpiTitle")
        if accent:
            self.title.setStyleSheet(f"color: {accent};")
        head.addWidget(self.title)
        head.addStretch(1)

        self.menu_button: QToolButton | None = None
        if selectable:
            self.menu_button = QToolButton()
            self.menu_button.setObjectName("KpiMenu")
            self.menu_button.setText("▾")
            self.menu_button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.menu_button.setToolTip("Valitse vertailuindeksit")
            self.menu_button.clicked.connect(
                lambda: self.menu_requested.emit(
                    self.menu_button.mapToGlobal(
                        self.menu_button.rect().bottomLeft()
                    )
                )
            )
            head.addWidget(self.menu_button)

        self.value = QLabel("–")
        self.value.setObjectName("KpiValue")

        self.sub = QLabel("")
        self.sub.setObjectName("KpiSub")

        lay.addLayout(head)
        lay.addWidget(self.value)
        lay.addWidget(self.sub)

        #: Vertailurivit erotinviivan alla.
        self._compare_box = QVBoxLayout()
        self._compare_box.setContentsMargins(0, 0, 0, 0)
        self._compare_box.setSpacing(1)
        self._compare_line = hline()
        self._compare_line.hide()
        lay.addSpacing(4)
        lay.addWidget(self._compare_line)
        lay.addLayout(self._compare_box)
        lay.addStretch(1)

    @staticmethod
    def _clear(layout) -> None:
        """Tyhjennä asettelu myös sisäkkäisistä riveistä.

        Rivit lisätään ``addLayout``-kutsulla, joten ylimmän tason alkiolla ei ole
        widgetiä lainkaan — pelkkä ``takeAt`` jättäisi labelit kortin lapsiksi ja
        ne jäisivät näkyviin vaikka vertailu on poistettu valikosta.
        """
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                KpiCard._clear(item.layout())
                item.layout().deleteLater()

    def set_comparisons(self, rows: list[tuple[str, str, str, str]]) -> None:
        """Näytä vertailurivit: (nimi, arvo, väri, tooltip). Tooltip tyhjä = ei tooltippiä."""
        self._clear(self._compare_box)
        self._compare_line.setVisible(bool(rows))
        for name, value, color, tooltip in rows:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)     # nimi ja arvo eivät saa koskettaa toisiaan
            left = QLabel(name)
            left.setObjectName("KpiCompareName")
            right = QLabel(value)
            right.setObjectName("KpiCompareValue")
            right.setStyleSheet(f"color: {color};")
            right.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            if tooltip:
                left.setToolTip(tooltip)
                right.setToolTip(tooltip)
            row.addWidget(left)
            row.addStretch(1)
            row.addWidget(right)
            self._compare_box.addLayout(row)

    def set_value(self, text: str, color: str | None = None) -> None:
        self.value.setText(text)
        self.value.setStyleSheet(f"color: {color};" if color else "")

    def set_sub(self, text: str, color: str | None = None) -> None:
        self.sub.setText(text)
        self.sub.setStyleSheet(f"color: {color};" if color else f"color: {PALETTE['muted']};")


class StatRow(QWidget):
    """Nimi–arvo -rivi tiivistelmäpaneeleihin."""

    def __init__(
        self,
        label: str,
        value: str = "",
        parent: QWidget | None = None,
        bold: bool = False,
        colorize: float | None = None,
    ):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 3, 0, 3)
        self.name = QLabel(label)
        self.name.setStyleSheet(f"color: {PALETTE['muted']};")
        self.val = QLabel(value)
        self.val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if bold:
            f = QFont()
            f.setBold(True)
            self.val.setFont(f)
            self.name.setStyleSheet(f"color: {PALETTE['text']};")
        if colorize is not None:
            self.val.setStyleSheet(f"color: {color_for(colorize)};")
        lay.addWidget(self.name)
        lay.addStretch(1)
        lay.addWidget(self.val)

    def set_value(self, text: str, colorize: float | None = None) -> None:
        self.val.setText(text)
        if colorize is not None:
            self.val.setStyleSheet(f"color: {color_for(colorize)};")


def hline() -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.Shape.HLine)
    f.setStyleSheet(f"color: {PALETTE['border']}; background: {PALETTE['border']};")
    f.setFixedHeight(1)
    return f
