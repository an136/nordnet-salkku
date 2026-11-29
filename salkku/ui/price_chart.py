"""Omistusnäkymän kurssikäyrä (:class:`PriceChart`): jaksovalitsin,
osto- ja myyntimerkit sekä päivänsisäinen "1 pv" -käyrä."""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta

from PySide6.QtCharts import QChart, QDateTimeAxis, QLineSeries, QScatterSeries, QValueAxis
from PySide6.QtCore import QMargins, QPointF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .. import background
from ..format import num, pct, price_decimals, qty
from ..holding import CHART_PERIODS, HoldingDetail, window
from ..models import Kind
from .charts import HoverChartView, _ms, axis_decimals
from .theme import PALETTE, color_for
from .widgets import Card

#: Osto- ja myyntimerkin koko pikseleinä.
_MARK = 12


def _triangle(color: str, down: bool) -> QImage:
    """Kolmio (▲ tai ▼) läpinäkyvälle taustalle kaavion merkiksi."""
    img = QImage(_MARK, _MARK, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(PALETTE["surface"]), 1))
    painter.setBrush(QColor(color))
    top, bottom = (1.0, _MARK - 1.0) if not down else (_MARK - 1.0, 1.0)
    painter.drawPolygon(QPolygonF([QPointF(_MARK / 2, top), QPointF(_MARK - 1.0, bottom),
                                   QPointF(1.0, bottom)]))
    painter.end()
    return img


class PriceChart(Card):
    """Arvopaperin kurssikäyrä euroina jaksovalitsimella; ostot ▲ ja
    myynnit ▼ merkkeinä, keskihankintahinta katkoviivana."""

    period_changed = Signal(str)
    #: Taustahaun tulos: (avain, palkit noteerausvaluutassa | None).
    _intraday_ready = Signal(str, object)
    #: Päivänsisäisen käyrän välimuistin ikä sekunteina.
    INTRADAY_TTL = 300

    def __init__(self, parent: QWidget | None = None, period: str = "1V"):
        super().__init__(parent, name="Panel")
        self._detail: HoldingDetail | None = None
        self._crypto = False
        self._period = period if period in dict(CHART_PERIODS) else "1V"
        self._shown: list[tuple[date, float]] = []
        self._default_readout = ""
        #: (avain, krypto) -> palkit noteerausvaluutassa | None; ks.
        #: :meth:`salkku.service.PortfolioService.intraday`.
        self.intraday_loader = None
        self._intraday: dict[str, tuple[float, list | None]] = {}
        self._intraday_pending: set[str] = set()
        self._intraday_shown: list[tuple[datetime, float]] = []
        self._intraday_ready.connect(self._on_intraday)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(8)

        top = QHBoxLayout()
        self.title = QLabel("Kurssi €")
        self.title.setObjectName("SectionTitle")
        top.addWidget(self.title)
        top.addStretch(1)
        self.readout = QLabel("")
        self.readout.setObjectName("Subtle")
        top.addWidget(self.readout)
        root.addLayout(top)

        self.chart = QChart()
        self.chart.legend().setVisible(False)
        self.chart.setBackgroundBrush(QColor(PALETTE["surface"]))
        self.chart.setBackgroundRoundness(0)
        self.chart.setPlotAreaBackgroundVisible(False)
        self.chart.setMargins(QMargins(0, 0, 0, 0))
        self.view = HoverChartView(self.chart)
        self.view.setMinimumHeight(240)
        self.view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.view.hovered.connect(self._on_hover)
        self.view.hovered_ms.connect(self._on_hover_ms)
        root.addWidget(self.view, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        self._group = QButtonGroup(self)
        self.buttons: dict[str, QPushButton] = {}
        for code, label in CHART_PERIODS:
            b = QPushButton(label)
            # Valittu painike piirretään lihavoituna: tilaa sille valmiiksi.
            b.setMinimumWidth(b.sizeHint().width() + 12)
            b.setCheckable(True)
            b.setChecked(code == self._period)
            b.clicked.connect(lambda _=False, c=code: self.set_period(c))
            self._group.addButton(b)
            bottom.addWidget(b)
            self.buttons[code] = b
        bottom.addStretch(1)
        self.note = QLabel("")
        self.note.setObjectName("Subtle")
        bottom.addWidget(self.note)
        root.addLayout(bottom)

    @property
    def period(self) -> str:
        return self._period

    def set_detail(self, detail: HoldingDetail, crypto: bool = False) -> None:
        self._detail = detail
        self._crypto = crypto
        self.rebuild()

    def set_period(self, code: str) -> None:
        self._period = code
        if code in self.buttons:
            self.buttons[code].setChecked(True)
        self.rebuild()
        self.period_changed.emit(code)

    def _fmt(self, value: float) -> str:
        return num(value, price_decimals(value, self._crypto)) + " €"

    def _clear(self) -> None:
        self.chart.removeAllSeries()
        for axis in self.chart.axes():
            self.chart.removeAxis(axis)
        self._shown = []
        self._intraday_shown = []

    def rebuild(self) -> None:
        self._clear()
        if self._period == "1PV":
            self._rebuild_intraday()
            return
        d = self._detail
        if d is None or not d.prices:
            self.readout.setText("Ei kurssihistoriaa")
            self.note.setText("")
            return
        start = d.chart_start(self._period)
        shown, change = window(d.prices, start)
        self._shown = shown
        last_day = d.prices[-1][0]
        self.note.setText(f"päätöskurssein {last_day:%d.%m.%Y}")
        if len(shown) < 1:
            self.readout.setText("Ei kursseja jaksolta")
            return

        line = QLineSeries()
        line.setPen(QPen(QColor(PALETTE["accent"]), 2))
        for day, px in shown:
            line.append(_ms(day), px)
        self.chart.addSeries(line)
        series = [line]

        lo = min(px for _, px in shown)
        hi = max(px for _, px in shown)
        first = shown[0][0]
        avg = d.position.avg_price if d.is_open else 0.0
        if avg > 0:
            avg_line = QLineSeries()
            pen = QPen(QColor(PALETTE["muted"]), 1, Qt.PenStyle.DashLine)
            avg_line.setPen(pen)
            avg_line.append(_ms(first), avg)
            avg_line.append(_ms(last_day), avg)
            self.chart.addSeries(avg_line)
            series.append(avg_line)
            lo, hi = min(lo, avg), max(hi, avg)

        for kind, color, down in ((Kind.BUY, PALETTE["up"], False),
                                  (Kind.SELL, PALETTE["down"], True)):
            marks = [t for t in d.trades if t.kind is kind and t.date >= first]
            if not marks:
                continue
            sc = QScatterSeries()
            # Qt:ssa ei ole alaspäin osoittavaa kolmiota: merkki piirretään
            # kuvana (sama tapa molemmille, jotta ▲ ja ▼ ovat samankokoiset).
            sc.setMarkerShape(QScatterSeries.MarkerShape.MarkerShapeRectangle)
            sc.setMarkerSize(_MARK)
            sc.setPen(QPen(Qt.PenStyle.NoPen))
            sc.setBrush(QBrush(_triangle(color, down)))
            for t in marks:
                sc.append(_ms(t.date), t.unit_eur)
                lo, hi = min(lo, t.unit_eur), max(hi, t.unit_eur)
            self.chart.addSeries(sc)
            series.append(sc)

        span = (last_day - first).days
        x = self._attach_axes(series, "dd.MM." if span <= 200 else "MM/yyyy", 6, lo, hi)
        # Reunoille vähän tilaa, ettei jakson ensimmäinen tai viimeinen
        # osto- tai myyntimerkki jää puoliksi piirtoalueen ulkopuolelle.
        margin = max(1, round(span * 0.015))
        x.setRange(x.min().addDays(-margin), x.max().addDays(margin))

        label = dict(CHART_PERIODS)[self._period]
        if change is None:
            self._default_readout = f"{label}: {self._fmt(shown[-1][1])}"
        else:
            self._default_readout = (
                f"{label}: {pct(change)}  ({self._fmt(shown[0][1])} → "
                f"{self._fmt(shown[-1][1])})")
        self.readout.setText(self._default_readout)
        self.readout.setStyleSheet(
            f"color: {color_for(change) if change is not None else PALETTE['muted']};")

    # ------------------------------------------------------ 1 pv -käyrä

    def _rebuild_intraday(self) -> None:
        d = self._detail
        self.readout.setStyleSheet(f"color: {PALETTE['muted']};")
        self.note.setText("")
        if d is None:
            self.readout.setText("")
            return
        key = d.key
        cached = self._intraday.get(key)
        fresh = cached is not None and time.monotonic() - cached[0] < self.INTRADAY_TTL
        if not fresh and self.intraday_loader is not None:
            self._start_intraday(key)
            if cached is None:
                self.readout.setText("Haetaan päivän kursseja…")
                return
        if cached is None:
            self.readout.setText("Päivän käyrää ei ole saatavilla")
            return
        bars = cached[1]
        if bars is None:
            self.readout.setText("Päivän käyrää ei haeta offline-tilassa eikä "
                                 "arvopaperille ilman Yahoo-tunnusta")
            return
        rate = d.eur_rate
        if not bars or not rate:
            self.readout.setText("Päivänsisäisiä kursseja ei saatu")
            return
        self._draw_intraday([(ts, px * rate) for ts, px in bars])

    def _start_intraday(self, key: str) -> None:
        if key in self._intraday_pending:
            return
        self._intraday_pending.add(key)
        loader, crypto, signal = self.intraday_loader, self._crypto, self._intraday_ready

        def work() -> None:
            try:
                bars = loader(key, crypto)
            except Exception:  # noqa: BLE001
                bars = []
            try:
                signal.emit(key, bars)
            except RuntimeError:            # ikkuna suljettu sillä välin
                pass

        background.Task(work, name="intraday")

    def _on_intraday(self, key: str, bars) -> None:
        self._intraday_pending.discard(key)
        self._intraday[key] = (time.monotonic(), bars)
        if self._period == "1PV" and self._detail is not None and self._detail.key == key:
            self.rebuild()

    def _draw_intraday(self, points: list[tuple[datetime, float]]) -> None:
        d = self._detail
        h = d.holding
        # Käyrä päättyy otsikon kurssiin, jos se on viimeistä palkkia uudempi.
        if h is not None and h.price and h.quote_time is not None \
                and h.quote_time > points[-1][0]:
            points = points + [(h.quote_time, h.price)]
        self._intraday_shown = points
        ms = [ts.timestamp() * 1000.0 for ts, _ in points]
        line = QLineSeries()
        line.setPen(QPen(QColor(PALETTE["accent"]), 2))
        for x, (_ts, px) in zip(ms, points, strict=True):
            line.append(x, px)
        self.chart.addSeries(line)
        series = [line]
        lo = min(px for _, px in points)
        hi = max(px for _, px in points)
        prev, what = self._intraday_ref(points)
        if prev:
            ref = QLineSeries()
            ref.setPen(QPen(QColor(PALETTE["muted"]), 1, Qt.PenStyle.DashLine))
            ref.append(ms[0], prev)
            ref.append(ms[-1], prev)
            self.chart.addSeries(ref)
            series.append(ref)
            lo, hi = min(lo, prev), max(hi, prev)

        self._attach_axes(series, "HH:mm", 7, lo, hi)

        first_local = points[0][0].astimezone()
        span = "24 h" if self._crypto else "1 pv"
        self.note.setText(
            f"päivänsisäinen, {first_local:%d.%m.%Y}" if not self._crypto
            else "päivänsisäinen, viimeiset 24 h")
        last = points[-1][1]
        if prev:
            change = last / prev - 1.0
            self._default_readout = (f"{span}: {pct(change)}  ({what} {self._fmt(prev)} → "
                                     f"{self._fmt(last)})")
            color = color_for(change)
        else:
            self._default_readout = f"{span}: {self._fmt(last)}"
            color = PALETTE["muted"]
        self.readout.setText(self._default_readout)
        self.readout.setStyleSheet(f"color: {color};")

    def _intraday_ref(self, points: list[tuple[datetime, float]]
                      ) -> tuple[float | None, str]:
        """Päivän käyrän vertailukurssi ja sen nimi. Krypto: käyrän oma
        kurssi 24 h ennen viimeistä pistettä. Muut: edellinen päätös
        (sama kuin omistusrivin päivän muutos), jos käyrä on samalta
        kaupankäyntipäivältä kuin omistuksen kurssi; muuten (esim.
        offline-tilan vanha kurssi) käyrän ensimmäinen kurssi."""
        d = self._detail
        h = d.holding
        prev = d.prev_close
        if self._crypto:
            # Otsikon 24 h muutos, jos sen kurssi on käyrän viimeinen piste.
            if (prev and h is not None and h.quote_time is not None
                    and abs(h.quote_time - points[-1][0]) <= timedelta(minutes=30)):
                return prev, "24 h sitten"
            return points[0][1], "24 h sitten"
        if prev and h is not None and h.price_date == points[-1][0].date():
            return prev, "edellinen päätös"
        return points[0][1], "päivän ensimmäinen"

    def _attach_axes(self, series: list, time_format: str, ticks: int,
                     lo: float, hi: float) -> QDateTimeAxis:
        """Aika-akseli alas ja arvoakseli (:meth:`_value_axis`) vasemmalle,
        molemmat kaikille sarjoille. Palauttaa aika-akselin."""
        x = QDateTimeAxis()
        x.setFormat(time_format)
        x.setTickCount(ticks)
        x.setLabelsColor(QColor(PALETTE["muted"]))
        x.setGridLineColor(QColor(PALETTE["border"]))
        x.setLabelsFont(QFont("Segoe UI", 8))
        y = self._value_axis(lo, hi)
        self.chart.addAxis(x, Qt.AlignmentFlag.AlignBottom)
        self.chart.addAxis(y, Qt.AlignmentFlag.AlignLeft)
        for s in series:
            s.attachAxis(x)
            s.attachAxis(y)
        return x

    def _value_axis(self, lo: float, hi: float) -> QValueAxis:
        y = QValueAxis()
        pad = (hi - lo) * 0.06 or max(abs(hi) * 0.02, 0.01)
        y.setRange(lo - pad, hi + pad)
        y.setTickCount(5)
        y.applyNiceNumbers()
        decimals = max(axis_decimals(lo - pad, hi + pad, 5),
                       price_decimals(hi, self._crypto) if self._crypto else 0)
        y.setLabelFormat(f"%.{min(decimals, 6)}f")
        y.setLabelsColor(QColor(PALETTE["muted"]))
        y.setGridLineColor(QColor(PALETTE["border"]))
        y.setLabelsFont(QFont("Segoe UI", 8))
        return y

    def _on_hover_ms(self, ms) -> None:
        if self._period != "1PV" or not self._intraday_shown:
            return
        if ms is None:
            self.readout.setText(self._default_readout)
            return
        point = None
        for p in self._intraday_shown:
            if p[0].timestamp() * 1000.0 <= ms:
                point = p
            else:
                break
        if point is None:
            self.readout.setText(self._default_readout)
            return
        self.readout.setText(f"klo {point[0].astimezone():%H.%M}  {self._fmt(point[1])}")

    def _on_hover(self, day: date | None) -> None:
        if self._period == "1PV":
            return
        if day is None or not self._shown:
            self.readout.setText(self._default_readout)
            return
        point = None
        for p in self._shown:
            if p[0] <= day:
                point = p
            else:
                break
        if point is None:
            self.readout.setText(self._default_readout)
            return
        text = f"{point[0]:%d.%m.%Y}  {self._fmt(point[1])}"
        trades = [t for t in (self._detail.trades if self._detail else [])
                  if t.date == point[0]]
        for t in trades:
            what = "Osto" if t.kind is Kind.BUY else "Myynti"
            text += f"  ·  {what} {qty(t.qty)} kpl à {self._fmt(t.unit_eur)} kuluineen"
        self.readout.setText(text)
