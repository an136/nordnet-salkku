"""Kaaviot: salkun kehitys aikajanalla ja omistusten jakauma."""

from __future__ import annotations

import math
from datetime import date
from html import escape as esc

from PySide6.QtCharts import (
    QAreaSeries,
    QChart,
    QChartView,
    QDateTimeAxis,
    QLineSeries,
    QPieSeries,
    QPieSlice,
    QValueAxis,
)
from PySide6.QtCore import QDate, QMargins, QPointF, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QFontMetrics,
    QGradient,
    QLinearGradient,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .. import series
from ..format import eur, pct
from ..models import DaySnapshot
from .theme import PALETTE, SERIES_COLORS, color_for
from .widgets import Card

#: (tunnus, otsikko, yksikkö)
METRICS = [
    ("EQUITY", "Oma pääoma", "€"),
    ("VALUE", "Salkun arvo", "€"),
    ("PROFIT", "Tuotto €", "€"),
    ("TWR", "Tuotto % (TWR)", "%"),
]

CHART_PERIODS = [
    ("1VK", "1 vk"), ("2VK", "2 vk"), ("1KK", "1 kk"), ("3KK", "3 kk"), ("6KK", "6 kk"),
    ("YTD", "YTD"), ("1V", "1 v"), ("2V", "2 v"), ("3V", "3 v"), ("4V", "4 v"), ("5V", "5 v"),
    ("ALKU", "Alusta"),
]


def _ms(d: date) -> float:
    return float(QDate(d.year, d.month, d.day).startOfDay().toMSecsSinceEpoch())


class HoverChartView(QChartView):
    """Kaavionäkymä pystysuoralla kohdistimella."""

    hovered = Signal(object)   # date | None
    #: Sama kohta millisekunteina (päivänsisäiset käyrät), None = poistui.
    hovered_ms = Signal(object)

    def __init__(self, chart: QChart):
        super().__init__(chart)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setMouseTracking(True)
        self.setFrameShape(QChartView.Shape.NoFrame)
        self._x: float | None = None

    def mouseMoveEvent(self, event):  # noqa: N802
        pos = event.position()
        area = self.chart().plotArea()
        if area.contains(pos):
            self._x = pos.x()
            val = self.chart().mapToValue(QPointF(pos.x(), pos.y()))
            self.hovered.emit(_from_ms(val.x()))
            self.hovered_ms.emit(val.x())
        else:
            self._x = None
            self.hovered.emit(None)
            self.hovered_ms.emit(None)
        self.viewport().update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._x = None
        self.hovered.emit(None)
        self.hovered_ms.emit(None)
        self.viewport().update()
        super().leaveEvent(event)

    def drawForeground(self, painter: QPainter, rect):  # noqa: N802
        if self._x is None:
            return
        area = self.chart().plotArea()
        pen = QPen(QColor(PALETTE["faint"]), 1, Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.drawLine(self._x, area.top(), self._x, area.bottom())


def axis_decimals(lo: float, hi: float, ticks: int) -> int:
    """Akselin nimiöiden desimaalit: niin monta, että vierekkäiset nimiöt
    eroavat. Kokonaisluvut kelpasivat euroille, mutta lyhyen jakson TWR
    (esim. −0,5…+1,4 %) näytti silloin "−0 %, −0 %, 0 %, 1 %, 1 %"."""
    step = (hi - lo) / max(1, ticks - 1)
    if step <= 0 or step >= 1:
        return 0
    return min(4, math.ceil(-math.log10(step) - 1e-9))


def _from_ms(ms: float) -> date | None:
    try:
        from datetime import datetime

        return datetime.fromtimestamp(ms / 1000.0).date()
    except (ValueError, OSError, OverflowError):
        return None


class PerformancePanel(Card):
    """Aikasarjakaavio mittari- ja jaksovalitsimineen."""

    #: Käyttäjä muutti vertailuindeksivalintaa (lista tunnuksia).
    benchmarks_changed = Signal(list)
    #: Käyttäjä vaihtoi mittaria (EQUITY/VALUE/PROFIT/TWR) tai jaksoa.
    metric_changed = Signal(str)
    period_changed = Signal(str)

    def __init__(
        self, parent: QWidget | None = None,
        default_period: str = "1V", default_metric: str = "TWR",
    ):
        super().__init__(parent, name="Panel")
        self._history: list[DaySnapshot] = []
        self._benchmarks: dict[str, list[tuple[date, float]]] = {}
        self._names: dict[str, str] = {}
        #: Viimeisin päivä jolta on aidosti kurssidataa (ei tämän päivän
        #: tyhjä/viimeisintä kurssia toisteleva rivi). Rajaa jaksot tähän,
        #: ei historian viimeiseen riviin asti.
        self._as_of: date | None = None
        valid_metrics = {code for code, _, _ in METRICS}
        self._metric = default_metric if default_metric in valid_metrics else "TWR"
        valid_periods = {code for code, _ in CHART_PERIODS}
        self._period = default_period if default_period in valid_periods else "1V"
        self._buttons_sized = False
        self._selected: list[str] = []
        #: (nimi, väri, [(päivä, arvo), ...], muutos jaksolla) jokaiselle
        #: piirretylle vertailuviivalle — pisteet hover-tilannenäyttöä varten,
        #: muutos oletuslukemaa varten (ks. series.benchmark_window_change:
        #: se ei ole sama kuin pisteiden ensimmäisen ja viimeisen erotus).
        self._bench_readout: list[
            tuple[str, QColor, list[tuple[date, float]], float | None]
        ] = []
        #: Piirretyn viivan rivit, arvot ja yksikkö hover-lukemaa varten
        #: (tyhjä = ei piirrettyä viivaa).
        self._rows_cache: list[DaySnapshot] = []
        self._values_cache: list[float] = []
        self._unit_cache = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        # --- yläpalkki: mittarit + jaksot ---------------------------
        top = QHBoxLayout()
        top.setSpacing(6)
        self._metric_group = QButtonGroup(self)
        self._metric_group.setExclusive(True)
        metric_buttons = []
        for code, label, _unit in METRICS:
            b = QPushButton(label)
            b.setCheckable(True)
            b.setChecked(code == self._metric)
            b.clicked.connect(lambda _=False, c=code: self._set_metric(c))
            self._metric_group.addButton(b)
            top.addWidget(b)
            metric_buttons.append(b)
        self._metric_buttons = metric_buttons
        top.addStretch(1)

        self._readout = QLabel("")
        self._readout.setObjectName("Subtle")
        top.addWidget(self._readout)
        root.addLayout(top)

        # --- kaavio -------------------------------------------------
        self.chart = QChart()
        self.chart.legend().setVisible(True)
        self.chart.legend().setAlignment(Qt.AlignmentFlag.AlignBottom)
        self.chart.legend().setLabelColor(QColor(PALETTE["muted"]))
        self.chart.legend().setFont(QFont("Segoe UI", 8))
        self.chart.setBackgroundBrush(QColor(PALETTE["surface"]))
        self.chart.setBackgroundRoundness(0)
        self.chart.setPlotAreaBackgroundVisible(False)
        self.chart.setMargins(QMargins(0, 0, 0, 0))
        self.chart.setAnimationOptions(QChart.AnimationOption.SeriesAnimations)
        self.chart.setAnimationDuration(350)

        self.view = HoverChartView(self.chart)
        self.view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.view.setMinimumHeight(240)
        self.view.hovered.connect(self._on_hover)
        root.addWidget(self.view, 1)

        # --- alapalkki: jaksot + vertailuindeksit -------------------
        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        self._period_group = QButtonGroup(self)
        period_buttons = []
        for code, label in CHART_PERIODS:
            b = QPushButton(label)
            b.setCheckable(True)
            b.setChecked(code == self._period)
            b.clicked.connect(lambda _=False, c=code: self._set_period(c))
            self._period_group.addButton(b)
            bottom.addWidget(b)
            period_buttons.append(b)
        self._period_buttons = period_buttons
        bottom.addStretch(1)
        self._bench_button = QPushButton("Vertailuindeksit ▾")
        self._bench_button.setToolTip(
            "Valitse vertailuindeksit.\n\n"
            "Tuotto % (TWR): indeksin oma tuotto samalta jaksolta.\n"
            "Tuotto €: mihin samat talletukset samoina päivinä olisivat "
            "indeksissä johtaneet — muutos juuri tällä jaksolla.\n"
            "Oma pääoma: sama simulaatio, mutta käyrä on siirretty alkamaan "
            "salkun omasta arvosta jakson alussa (paitsi Alusta-jaksolla, "
            "jossa siirtoa ei tarvita) — jakson sisäinen muoto on aito, "
            "mutta alkupiste ei tarkoita 'kaikki talletukset alusta "
            "indeksiin', vaan 'salkun silloinen arvo indeksiin jakson "
            "alusta'.\n"
            "Salkun arvo: ei vertailua — arvopapereiden markkina-arvolle ei "
            "ole vastinetta indeksissä."
        )
        self._bench_button.clicked.connect(self._show_benchmark_menu)
        bottom.addWidget(self._bench_button)
        root.addLayout(bottom)

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        if not self._buttons_sized:
            self._buttons_sized = True
            self._equalise_buttons(self._metric_buttons,
                                   [label for _, label, _ in METRICS])
            self._equalise_buttons(self._period_buttons,
                                   [label for _, label in CHART_PERIODS])

    def _equalise_buttons(self, buttons: list[QPushButton], labels: list[str]) -> None:
        """Anna painikeryhmälle sama leveys ilman että pisin teksti katkeaa.

        ``sizeHint`` ei kelpaa mitaksi: tyylitiedoston ``font-weight: 600``
        vaikuttaa vain piirtoon eikä näy widgetin fontissa (``font().weight()``
        on 400 valittunakin), joten Qt mitoittaa painikkeen ohuemmalle tekstille
        kuin se lopulta piirtää. Ero on vain muutama pikseli, mutta juuri sen
        verran että pisin nimi katkeaa valittuna. Sama koskee mittari- ja
        jaksopainikkeita, joten molemmat käyttävät tätä samaa apufunktiota.

        Siksi täyte ja reunus luetaan sizeHintistä ja tekstin leveys mitataan
        erikseen samalla paksuudella jota tyylitiedosto käyttää.
        """
        sample = buttons[0]
        base = sample.font()
        chrome = sample.sizeHint().width() - QFontMetrics(base).horizontalAdvance(
            sample.text()
        )
        checked = QFont(base)
        checked.setWeight(QFont.Weight.DemiBold)  # vastaa theme.py:n font-weight: 600
        metrics = QFontMetrics(checked)
        widest = max(metrics.horizontalAdvance(label) for label in labels)
        for b in buttons:
            b.setFixedWidth(widest + chrome + 2)

    # ------------------------------------------------------------ data

    def set_data(
        self,
        history: list[DaySnapshot],
        benchmarks: dict[str, list[tuple[date, float]]],
        names: dict[str, str],
        selected: list[str] | None = None,
        as_of: date | None = None,
    ) -> None:
        """``benchmarks`` sisältää kaikki saatavilla olevat indeksit,
        ``selected`` ne jotka piirretään. ``as_of`` on viimeisin päivä jolta on
        aidosti kurssidataa (``PortfolioState.price_asof``) — jaksot rajataan
        tähän, ei historian viimeiseen (mahdollisesti kurssitta olevaan)
        päivään."""
        self._history = history
        self._as_of = as_of or (history[-1].day if history else None)
        self._benchmarks = benchmarks
        self._names = names
        if selected is not None:
            # Myös tällä latauksella puuttuvat indeksit pysyvät valittuina
            # (piirretään vain saatavilla olevat, ks. _shown): muuten
            # seuraava valikkomuutos tallentaisi kavennetun listan, ja
            # hetkellisesti puuttuva indeksi katoaisi valinnasta pysyvästi.
            self._selected = list(selected)
        self._update_bench_button()
        self.rebuild()

    def _show_benchmark_menu(self, _=False) -> None:
        menu = QMenu(self)
        for code in self._names or self._benchmarks:
            if code not in self._benchmarks:
                continue
            act = QAction(self._names.get(code, code), menu)
            act.setCheckable(True)
            act.setChecked(code in self._selected)
            act.toggled.connect(lambda on, c=code: self._toggle_benchmark(c, on))
            menu.addAction(act)
        if not menu.actions():
            return
        menu.addSeparator()
        clear = QAction("Tyhjennä valinta", menu)
        clear.triggered.connect(lambda: self._set_selection([]))
        menu.addAction(clear)
        menu.exec(self._bench_button.mapToGlobal(
            self._bench_button.rect().bottomLeft()
        ))

    def _toggle_benchmark(self, code: str, on: bool) -> None:
        selected = [c for c in self._selected if c != code]
        if on:
            selected.append(code)
        self._set_selection(selected)

    def _shown(self) -> list[str]:
        """Valituista ne, joille tällä latauksella on dataa."""
        return [c for c in self._selected if c in self._benchmarks]

    def _set_selection(self, codes: list[str]) -> None:
        # Säilytä asetusten mukainen järjestys, ei klikkausjärjestys.
        # Puuttuvat (valikossa näkymättömät) valinnat säilyvät perässä.
        order = list(self._names) or list(self._benchmarks)
        self._selected = ([c for c in order if c in codes]
                          + [c for c in codes if c not in order])
        self._update_bench_button()
        self.rebuild()
        self.benchmarks_changed.emit(self._selected)

    def _update_bench_button(self) -> None:
        n = len(self._shown())
        self._bench_button.setText(
            f"Vertailuindeksit ({n}) ▾" if n else "Vertailuindeksit ▾"
        )

    def _set_metric(self, code: str) -> None:
        self._metric = code
        self.rebuild()
        self.metric_changed.emit(code)

    def _set_period(self, code: str) -> None:
        self._period = code
        self.rebuild()
        self.period_changed.emit(code)

    # ------------------------------------------------------------ piirto

    def _window(self) -> list[DaySnapshot]:
        return series.window(self._history, self._period, self._as_of)

    def _values(self, rows: list[DaySnapshot]) -> tuple[list[float], str]:
        return series.values(self._history, rows, self._metric)

    def rebuild(self) -> None:
        # removeSeries/removeAxis palauttavat omistajuuden kutsujalle;
        # removeAllSeries tuhoaisi oliot, joihin _keep yhä viittaa.
        for s in list(self.chart.series()):
            self.chart.removeSeries(s)
        for ax in list(self.chart.axes()):
            self.chart.removeAxis(ax)
        # QAreaSeries ei omista reunasarjojaan, joten kaikki luodut oliot on
        # pidettävä Pythonin puolella elossa piirron ajan.
        self._keep: list = []

        rows = self._window()
        if len(rows) < 2:
            # Käyrää ei voi piirtää yhdestä pisteestä. Sanotaan se, ettei
            # tyhjä kaavio jää näyttämään edellisen jakson lukemaa.
            self._readout.setText("Jaksolla ei ole tarpeeksi päiviä kuvaajaan.")
            self._bench_readout = []
            self._rows_cache = []
            return
        values, unit = self._values(rows)
        title = next(t for c, t, _ in METRICS if c == self._metric)

        line = QLineSeries()
        line.setName(title)
        for s, v in zip(rows, values, strict=True):
            line.append(_ms(s.day), v)
        pen = QPen(QColor(PALETTE["accent"]), 2.2)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        line.setPen(pen)

        # Täyttö vain kun sarja on yksinään (vertailu sotkisi kuvan).
        # Vertailu on mielekästä tuottonäkymissä. "Salkun arvo" jätetään pois:
        # se on pelkkä arvopapereiden markkina-arvo ilman kassaa, eikä sille
        # ole vastinetta indeksisimulaatiossa.
        shown = self._shown()
        show_bench = bool(shown) and self._metric in ("TWR", "PROFIT", "EQUITY")
        area = None
        if not show_bench:
            # QAreaSeries ottaa reunasarjat omistukseensa, joten sille annetaan
            # omat kopiot — sama olio ei saa olla myös suoraan kaaviossa.
            upper = QLineSeries()
            zero = QLineSeries()
            floor = min(0.0, min(values))
            for s, v in zip(rows, values, strict=True):
                upper.append(_ms(s.day), v)
                zero.append(_ms(s.day), floor)
            self._keep += [upper, zero]
            area = QAreaSeries(upper, zero)
            grad = QLinearGradient(0, 0, 0, 1)
            grad.setCoordinateMode(QGradient.CoordinateMode.ObjectBoundingMode)
            top = QColor(PALETTE["accent"])
            top.setAlpha(90)
            bot = QColor(PALETTE["accent"])
            bot.setAlpha(0)
            grad.setColorAt(0.0, top)
            grad.setColorAt(1.0, bot)
            area.setBrush(grad)
            area.setPen(QPen(Qt.PenStyle.NoPen))
            area.setName(title)
            self.chart.addSeries(area)

        self.chart.addSeries(line)

        bench_series = []
        self._bench_readout = []
        if show_bench:
            for i, code in enumerate(shown):
                s = QLineSeries()
                #: Rinnakkainen (päivä, arvo) -lista samoista pisteistä kuin
                #: sarjassa ``s`` — hover-tilannenäyttö lukee tästä, koska
                #: QLineSeries.points() on ms-aikaleimoissa eikä yhtä kätevä.
                readout_pts: list[tuple[date, float]] = []
                if unit == "%":
                    # Indeksin oma kumulatiivinen tuotto jakson alusta.
                    readout_pts = series.benchmark_pct_points(
                        self._benchmarks.get(code) or [], rows)
                    if not readout_pts:
                        continue
                    for d, val in readout_pts:
                        s.append(_ms(d), val)
                    s.setName(self._names.get(code, code))
                else:
                    # Eurot: simuloi samat talletukset indeksiin, kohdistettuna
                    # alkamaan samasta pisteestä kuin salkun oma viiva tällä
                    # jaksolla (ks. series.benchmark_window).
                    data = self._benchmarks.get(code)
                    if not data:
                        continue
                    # Koko historian simulaatio kerran: sekä viiva että
                    # muutoslukema (alla) luetaan siitä.
                    curve = series.benchmark_curve(self._history, data, self._metric)
                    window = series.benchmark_window(
                        self._history, data, rows, self._metric, curve
                    )
                    n = 0
                    for snap, val in zip(rows, window, strict=False):
                        if val is None:
                            continue
                        s.append(_ms(snap.day), val)
                        readout_pts.append((snap.day, val))
                        n += 1
                    if n < 2:
                        continue
                    s.setName(f"{self._names.get(code, code)} · samat talletukset")

                col = QColor(SERIES_COLORS[(i + 1) % len(SERIES_COLORS)])
                p = QPen(col, 1.5)
                p.setStyle(Qt.PenStyle.DashLine)
                s.setPen(p)
                self.chart.addSeries(s)
                bench_series.append(s)
                if unit == "%":
                    change = readout_pts[-1][1] if readout_pts else None
                else:
                    change = series.benchmark_window_change(
                        self._history, data, rows, self._metric, curve
                    )
                self._bench_readout.append(
                    (self._names.get(code, code), col, readout_pts, change)
                )

        # --- akselit ------------------------------------------------
        ax = QDateTimeAxis()
        span = (rows[-1].day - rows[0].day).days
        ax.setFormat("MMM yy" if span > 200 else ("d.M." if span < 70 else "MMM"))
        ax.setTickCount(min(8, max(3, span // 20 + 2)))
        ax.setLabelsColor(QColor(PALETTE["muted"]))
        ax.setLabelsFont(QFont("Segoe UI", 8))
        ax.setGridLineVisible(False)
        ax.setLineVisible(False)

        ay = QValueAxis()
        allv = list(values)
        for s in bench_series:
            allv += [p.y() for p in s.points()]
        lo, hi = min(allv), max(allv)
        pad = (hi - lo) * 0.12 or (abs(hi) * 0.1 or 1.0)
        ay.setRange(lo - pad, hi + pad)
        ay.setTickCount(6)
        # Tasaluvut (1, 2, 5 × 10ⁿ) välein: nolla osuu tarkasti viivalle
        # eikä näy "-0 %":na.
        ay.applyNiceNumbers()
        decimals = axis_decimals(ay.min(), ay.max(), ay.tickCount())
        # Qt tulkitsee muodon printf-tyylisenä: yksinäinen '%' kaataisi sen.
        ay.setLabelFormat(f"%.{decimals}f %%" if unit == "%" else f"%.{decimals}f")
        ay.setLabelsColor(QColor(PALETTE["muted"]))
        ay.setLabelsFont(QFont("Segoe UI", 8))
        ay.setGridLineColor(QColor(PALETTE["border"]))
        ay.setLineVisible(False)

        self._keep += [line, ax, ay, *bench_series]
        if area:
            self._keep.append(area)

        self.chart.addAxis(ax, Qt.AlignmentFlag.AlignBottom)
        self.chart.addAxis(ay, Qt.AlignmentFlag.AlignLeft)
        for s in [line, *bench_series] + ([area] if area else []):
            s.attachAxis(ax)
            s.attachAxis(ay)

        self.chart.legend().setVisible(bool(bench_series))
        if area:
            self.chart.legend().markers(area)[0].setVisible(False)

        self._readout.setTextFormat(Qt.TextFormat.RichText)
        self._rows_cache = rows
        self._values_cache = values
        self._unit_cache = unit
        # Sama lukema kuin hiiren poistuttua kaaviosta (ks. rebuild_readout_
        # default) — myös vertailuindeksien oma muutos jaksolla näkyy heti,
        # ei vasta hoverin jälkeen.
        self.rebuild_readout_default()

    # ------------------------------------------------------------ hover

    def _on_hover(self, day) -> None:
        rows = self._rows_cache
        if not rows:
            return
        if day is None:
            self.rebuild_readout_default()
            return
        i = min(range(len(rows)), key=lambda k: abs((rows[k].day - day).days))
        v = self._values_cache[i]
        s = rows[i]
        txt = f"{s.day:%d.%m.%Y} · "
        txt += f"<b>{v:+.2f} %</b>" if self._unit_cache == "%" else f"<b>{eur(v)}</b>"
        if self._metric in ("EQUITY", "VALUE"):
            txt += (f" <span style='color:{PALETTE['muted']}'>· luotto "
                    f"{eur(s.credit)}</span>")
        txt += self._bench_readout_text(s.day)
        self._readout.setText(txt)

    def _bench_readout_text(self, day: date) -> str:
        """Vertailuviivojen arvo annetulle päivälle, tilannenäytön jatkoksi."""
        bits = []
        for name, col, pts, _change in self._bench_readout:
            if not pts:
                continue
            j = min(range(len(pts)), key=lambda k: abs((pts[k][0] - day).days))
            bv = pts[j][1]
            val = f"{bv:+.2f} %" if self._unit_cache == "%" else eur(bv, sign=True)
            bits.append(f"<span style='color:{col.name()}'>· {esc(name)} {val}</span>")
        return (" " + " ".join(bits)) if bits else ""

    def rebuild_readout_default(self) -> None:
        rows = self._rows_cache
        if not rows:
            return
        values = self._values_cache
        change = series.window_change(self._history, rows, self._metric)
        if self._unit_cache == "%":
            txt = (
                f"{rows[0].day:%d.%m.%Y} – {rows[-1].day:%d.%m.%Y} · "
                f"<b style='color:{color_for(change)}'>{values[-1]:+.2f} %</b>"
            )
        else:
            txt = (
                f"{rows[0].day:%d.%m.%Y} – {rows[-1].day:%d.%m.%Y} · "
                f"<b style='color:{color_for(change)}'>{eur(change, sign=True)}</b>"
            )
        bits = []
        for name, col, pts, change in self._bench_readout:
            if len(pts) < 2 or change is None:
                continue
            val = (f"{change:+.2f} %" if self._unit_cache == "%"
                   else eur(change, sign=True))
            bits.append(f"<span style='color:{col.name()}'>· {esc(name)} {val}</span>")
        if bits:
            txt += " " + " ".join(bits)
        if self._as_of is not None:
            # Muut luvut (kortit, taulukot) ovat päivänsisäisin kurssein;
            # kaavio piirretään aina päätöskursseista.
            txt += (f" <span style='color:{PALETTE['muted']}'>· päätöskurssein "
                    f"{self._as_of:%d.%m.}</span>")
        self._readout.setText(txt)


class AllocationPanel(Card):
    """Donitsikaavio omistusten painoista."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, name="Panel")
        self._series: QPieSeries | None = None
        #: Kuvateksti ilman hoveria; palautetaan, kun hiiri poistuu siivusta.
        self._summary = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)

        header = QLabel("Jakauma")
        header.setObjectName("SectionTitle")
        lay.addWidget(header)

        self.chart = QChart()
        self.chart.setBackgroundBrush(QColor(PALETTE["surface"]))
        self.chart.setBackgroundRoundness(0)
        self.chart.legend().setVisible(False)
        self.chart.setMargins(QMargins(0, 0, 0, 0))
        # Ei animaatiota: donitsi piirretään usein uudelleen välilehteä
        # vaihdettaessa, ja animaatio näkyisi vilkkumisena.
        self.chart.setAnimationOptions(QChart.AnimationOption.NoAnimation)

        self.view = QChartView(self.chart)
        self.view.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.view.setFrameShape(QChartView.Shape.NoFrame)
        self.view.setMinimumHeight(220)
        lay.addWidget(self.view, 1)

        self.caption = QLabel("")
        self.caption.setObjectName("Subtle")
        self.caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.caption.setWordWrap(True)
        lay.addWidget(self.caption)

    def set_holdings(self, holdings) -> None:
        for s in list(self.chart.series()):
            self.chart.removeSeries(s)
        self._series = None
        rows = sorted(
            [h for h in holdings if h.market_value > 0],
            key=lambda h: h.market_value,
            reverse=True,
        )
        if not rows:
            # Kuvateksti on päivitettävä tässäkin: muuten edellisen latauksen
            # "N yhtiötä · suurin …" jäisi näkyviin tyhjän donitsin alle.
            self._summary = "Ei avoimia omistuksia"
            self.caption.setText(self._summary)
            return
        total = sum(h.market_value for h in rows)

        series = QPieSeries()
        series.setHoleSize(0.62)
        series.setPieSize(0.82)
        for i, h in enumerate(rows):
            sl = series.append(h.position.name, h.market_value)
            col = QColor(SERIES_COLORS[i % len(SERIES_COLORS)])
            col = col.lighter(100 + (i // len(SERIES_COLORS)) * 18)
            sl.setBrush(col)
            sl.setBorderColor(QColor(PALETTE["surface"]))
            sl.setBorderWidth(2)
            sl.setLabelVisible(False)
            share = h.market_value / total
            sl.setProperty("tip", f"{h.position.name}: {eur(h.market_value)} ({pct(share, 1, False)})")
        series.hovered.connect(self._on_slice_hover)
        self.chart.addSeries(series)
        self._series = series  # viite Pythonin puolella, ettei sarja katoa

        top = rows[0]
        self._summary = (
            f"{len(rows)} yhtiötä · suurin {top.position.name} "
            f"{pct(top.market_value / total, 1, False)}"
        )
        self.caption.setText(self._summary)

    def _on_slice_hover(self, sl, state: bool) -> None:
        sl.setExploded(state)
        sl.setLabelVisible(state)
        sl.setLabelColor(QColor(PALETTE["text"]))
        sl.setLabelPosition(QPieSlice.LabelPosition.LabelOutside)
        self.caption.setText((sl.property("tip") or sl.label()) if state
                             else self._summary)
