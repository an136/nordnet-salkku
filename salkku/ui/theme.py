"""Väripaletti, tyylitiedosto ja lukujen muotoilu.

Kaikki värit on määritelty yhdessä paikassa, jotta uuden teeman voi lisätä
vaihtamalla ``PALETTE``-sanakirjan.
"""

from __future__ import annotations

from datetime import date, datetime

# Muotoilufunktiot elävät omassa moduulissaan (ei Qt-riippuvuutta), mutta ne
# viedään täältä eteenpäin jotta UI-koodi saa kaiken yhdestä paikasta.

PALETTE = {
    "bg":        "#0d1117",
    "surface":   "#161b22",
    "surface2":  "#1b2230",
    "elevated":  "#212a38",
    "border":    "#293241",
    "text":      "#e6edf3",
    "muted":     "#8b949e",
    "faint":     "#5c6773",
    "accent":    "#4c8dff",
    "accent2":   "#a371f7",
    "up":        "#3fb950",
    "down":      "#f85149",
    "warn":      "#d29922",
    "cash":      "#58a6ff",
}

#: Kaavioiden sarjavärit (vertailuindeksit yms.)
SERIES_COLORS = [
    "#4c8dff", "#d29922", "#a371f7", "#3fb950",
    "#f778ba", "#56d4dd", "#f85149", "#8b949e",
]


def quote_stamp(t: datetime) -> str:
    """Päivänsisäisen kurssin aika paikallisena: "klo 15.42", tai
    päivämäärän kanssa, jos kurssi ei ole tältä päivältä."""
    local = t.astimezone()
    if local.date() == date.today():
        return f"klo {local:%H.%M}"
    return f"{local:%d.%m.} klo {local:%H.%M}"


def color_for(value: float) -> str:
    if value > 0.0000001:
        return PALETTE["up"]
    if value < -0.0000001:
        return PALETTE["down"]
    return PALETTE["muted"]


# ---------------------------------------------------------------- tyylit

#: Taulukoiden sarakeotsikoiden fontti ja reunus: (koko px, kirjainväli px,
#: sisennys px). Samat luvut tyylitiedostossa ja lajitteluväkäsen
#: sijoittelussa (:class:`salkku.ui.tables.SortHeader`), joka mittaa tekstin
#: leveyden itse — tyylitiedoston fontti ei näy otsikon ``font()``ista.
HEADER_FONT = (11, 0.6, 8)
#: Omistukset-taulukon (isompi) otsikko.
HOLDINGS_HEADER_FONT = (12, 0.2, 7)


def stylesheet() -> str:
    p = PALETTE
    return f"""
    QWidget {{
        background: {p['bg']};
        color: {p['text']};
        font-family: 'Segoe UI', 'Inter', sans-serif;
        font-size: 13px;
    }}
    QMainWindow, QDialog {{ background: {p['bg']}; }}

    QFrame#Card {{
        background: {p['surface']};
        border: 1px solid {p['border']};
        border-radius: 12px;
    }}
    QFrame#Panel {{
        background: {p['surface']};
        border: 1px solid {p['border']};
        border-radius: 12px;
    }}
    QLabel#KpiTitle {{
        color: {p['muted']};
        font-size: 11px;
        font-weight: 600;
        letter-spacing: 1.2px;
    }}
    QLabel#KpiValue  {{ font-size: 25px; font-weight: 700; }}
    QLabel#KpiSub    {{ color: {p['muted']}; font-size: 12px; }}
    QLabel#KpiCompareName  {{ color: {p['faint']}; font-size: 11px; }}
    QLabel#KpiCompareValue {{ font-size: 11px; font-weight: 600; }}
    QToolButton#KpiMenu {{
        color: {p['faint']};
        background: transparent;
        border: none;
        padding: 0 4px;
        font-size: 13px;
    }}
    QToolButton#KpiMenu:hover {{ color: {p['accent']}; }}
    QMenu {{
        background: {p['surface2']};
        border: 1px solid {p['border']};
        border-radius: 8px;
        padding: 5px;
    }}
    QMenu::item {{ padding: 6px 26px 6px 22px; border-radius: 5px; }}
    QMenu::item:selected {{ background: {p['elevated']}; }}
    QMenu::item:disabled {{ color: {p['faint']}; }}
    QMenu::separator {{ height: 1px; background: {p['border']}; margin: 4px 8px; }}
    QLabel#Title     {{ font-size: 20px; font-weight: 700; letter-spacing: 3px; }}
    QLabel#Subtle    {{ color: {p['muted']}; font-size: 12px; }}
    QLabel#SectionTitle {{
        color: {p['text']}; font-size: 14px; font-weight: 600; padding: 2px;
    }}

    QPushButton {{
        background: {p['surface2']};
        border: 1px solid {p['border']};
        border-radius: 7px;
        padding: 6px 14px;
        color: {p['text']};
    }}
    QPushButton:hover  {{ background: {p['elevated']}; border-color: {p['accent']}; }}
    QPushButton:pressed{{ background: {p['accent']}; color: #fff; }}
    QPushButton:checked{{
        background: {p['accent']}; border-color: {p['accent']}; color: #ffffff;
        font-weight: 600;
    }}
    QPushButton#Primary {{
        background: {p['accent']}; border: none; color: #fff; font-weight: 600;
    }}
    QPushButton#Primary:hover {{ background: #6ba1ff; }}
    QPushButton:disabled {{ color: {p['faint']}; border-color: {p['border']}; }}

    QTableView {{
        background: {p['surface']};
        alternate-background-color: {p['surface2']};
        gridline-color: transparent;
        border: none;
        selection-background-color: {p['elevated']};
        selection-color: {p['text']};
        outline: none;
    }}
    QTableView::item {{ padding: 5px 8px; border: none; }}

    /* Omistustaulukko on näkymän pääsisältö — isompi kuin muut taulukot. */
    QTableView#HoldingsTable {{ font-size: 15px; }}
    QTableView#HoldingsTable::item {{ padding: 7px 8px; }}
    QTableView#HoldingsTable QHeaderView::section {{
        font-size: {HOLDINGS_HEADER_FONT[0]}px;
        padding: 6px {HOLDINGS_HEADER_FONT[2]}px;
        letter-spacing: {HOLDINGS_HEADER_FONT[1]}px;
        color: {p['text']};
        border-bottom: 1px solid {p['border']};
    }}

    QHeaderView::section {{
        background: {p['bg']};
        color: {p['muted']};
        border: none;
        border-bottom: 1px solid {p['border']};
        padding: {HEADER_FONT[2]}px;
        font-size: {HEADER_FONT[0]}px;
        font-weight: 600;
        letter-spacing: {HEADER_FONT[1]}px;
    }}
    QHeaderView::section:hover {{ color: {p['text']}; }}
    /* Tyylin oma lajitteluväkänen piirtyy sarakkeen yläreunan keskelle,
       usein tekstin päälle; SortHeader piirtää sen tekstin viereen. */
    QHeaderView::up-arrow, QHeaderView::down-arrow {{
        image: none; width: 0px; height: 0px;
    }}
    QTableCornerButton::section {{ background: {p['bg']}; border: none; }}

    QTabWidget::pane {{
        border: 1px solid {p['border']};
        border-radius: 12px;
        background: {p['surface']};
        top: -1px;
    }}
    QTabBar::tab {{
        background: transparent;
        color: {p['muted']};
        padding: 8px 18px;
        margin-right: 4px;
        border: 1px solid transparent;
        border-top-left-radius: 9px;
        border-top-right-radius: 9px;
        font-weight: 600;
    }}
    QTabBar::tab:selected {{
        color: {p['text']};
        background: {p['surface']};
        border-color: {p['border']};
        border-bottom-color: {p['surface']};
    }}
    QTabBar::tab:hover:!selected {{ color: {p['text']}; }}

    QCheckBox {{ color: {p['muted']}; spacing: 6px; }}
    QCheckBox:hover {{ color: {p['text']}; }}
    QCheckBox::indicator {{
        width: 13px; height: 13px; border-radius: 4px;
        border: 1px solid {p['border']}; background: {p['surface2']};
    }}
    QCheckBox::indicator:checked {{ background: {p['accent']}; border-color: {p['accent']}; }}

    QScrollBar:vertical   {{ background: transparent; width: 10px; margin: 0; }}
    QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
    QScrollBar::handle {{ background: {p['border']}; border-radius: 5px; min-height: 30px; }}
    QScrollBar::handle:hover {{ background: {p['faint']}; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

    QStatusBar {{ background: {p['surface']}; color: {p['muted']}; }}
    QStatusBar::item {{ border: none; }}
    QToolTip {{
        background: {p['elevated']}; color: {p['text']};
        border: 1px solid {p['border']}; padding: 6px; border-radius: 6px;
    }}
    QSplitter::handle {{ background: transparent; }}
    QSplitter::handle:hover {{ background: {p['border']}; }}
    QProgressBar {{
        border: none; background: {p['surface2']}; border-radius: 3px;
        height: 6px; text-align: center; color: transparent;
    }}
    QProgressBar::chunk {{ background: {p['accent']}; border-radius: 3px; }}
    QComboBox {{
        background: {p['surface2']}; border: 1px solid {p['border']};
        border-radius: 7px; padding: 5px 10px;
    }}
    QComboBox QAbstractItemView {{
        background: {p['surface2']}; border: 1px solid {p['border']};
        selection-background-color: {p['accent']};
    }}
    QTextEdit {{
        background: {p['surface']}; border: 1px solid {p['border']};
        border-radius: 10px; padding: 8px;
    }}
    """
