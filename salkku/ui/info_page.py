"""Pääikkunan Tiedot-välilehti: tapahtumaviennit, tietolähteet,
huomautukset, hintalähde omistuksittain ja tunnistamattomat vientirivit."""

from __future__ import annotations

from html import escape as esc

from PySide6.QtCore import Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QStyle, QTabWidget, QTextBrowser

from ..format import eur
from ..service import LoadResult, PortfolioService
from .theme import PALETTE, quote_stamp


class InfoPage(QTextBrowser):
    """Tiedot-sivu. QTextBrowser: Tunnistamattomat vientirivit -kohdan
    kopiointilinkki. Lisätään välilehdeksi :meth:`add_to`:lla, jotta sivu voi
    merkitä oman välilehtensä varoituskuvakkeella."""

    #: Tilarivin viesti (kopiointilinkin kuittaus).
    message = Signal(str)

    def __init__(self, service: PortfolioService):
        super().__init__()
        self.service = service
        self.setReadOnly(True)
        self.setOpenLinks(False)
        self.anchorClicked.connect(self._on_info_link)
        self._info_tabs: QTabWidget | None = None
        self._info_tab = -1
        self._unrecognized_text = ""

    def add_to(self, tabs: QTabWidget, title: str) -> None:
        self._info_tabs = tabs
        self._info_tab = tabs.addTab(self, title)

    def render(self, r: LoadResult) -> None:
        st = r.state
        p = PALETTE
        warn = p["warn"]
        rows = []
        for h in st.holdings:
            src = h.ticker or "omat kaupat"
            flag = ""
            if h.estimated:
                flag = f" <span style='color:{warn}'>· arvio omista kaupoista</span>"
            elif h.approximate:
                flag = f" <span style='color:{warn}'>· korvaava noteeraus</span>"
            # Nimet, tunnukset ja huomautukset ovat dataa (vienti, käyttäjän
            # tiedostot, virheilmoitukset) — '<' muuttuisi muuten tagiksi ja
            # sen jälkeinen teksti katoaisi näkyvistä.
            if h.quote_time is not None:
                day = f"päivän kurssi {quote_stamp(h.quote_time)}"
            else:
                day = f"{h.price_date:%d.%m.%Y}" if h.price_date else "–"
                if h.live_fx:
                    day += " (valuutta nyt)"
            rows.append(
                f"<tr><td>{esc(h.position.name)}</td><td>{esc(h.position.isin or '–')}</td>"
                f"<td>{esc(src)}{flag}</td><td align='right'>{day}</td></tr>"
            )
        warn = "".join(f"<li>{esc(w)}</li>" for w in st.warnings) or "<li>Ei huomautuksia.</li>"
        unrec = self._unrecognized_html(r.unrecognized)
        imports = "".join(
            f"<tr><td>{esc(path.name)}</td><td align='right'>{total}</td>"
            f"<td align='right'>{new}</td></tr>"
            for path, total, new in self.service.import_detail
        )
        self.setHtml(
            f"""
            {unrec}
            <h3 style="color:{p['text']}">Tapahtumaviennit</h3>
            <p style="color:{p['muted']}">
            Kattavat {"–" if r.import_end is None else r.import_end.strftime("%d.%m.%Y")}
            asti. Uusi vienti tuodaan painikkeesta <b>Tuo vienti</b> (Ctrl+I);
            tiedostot yhdistetään ja päällekkäiset tapahtumat karsitaan
            Nordnetin tapahtumatunnuksen perusteella.
            </p>
            <table width="100%" cellpadding="4" style="color:{p['muted']}">
            <tr style="color:{p['text']}"><th align="left">Tiedosto</th>
            <th align="right">Rivejä</th><th align="right">Uusia</th></tr>
            {imports}
            </table>
            <h3 style="color:{p['text']}">Tietolähteet</h3>
            <p style="color:{p['muted']}">
            Omat kirjaukset: <code>data/journal.json</code> — {r.manual_count} kpl,
            hallinta painikkeesta <b>Omat tapahtumat</b> (Ctrl+N)<br>
            Kurssit: Yahoo Finance (yfinance) · välimuisti <code>data/salkku.db</code><br>
            Tunnuskartta: <code>data/instruments.json</code> — voit muokata tiedostoa
            ja painaa {"F5"}.<br>
            Verkkohaun raja-aika: {self.service.settings.close_cutoff_hour:02d}:
            {self.service.settings.close_cutoff_minute:02d} (ma–pe). Odotettu viimeisin
            päätöskurssipäivä: <b>{r.expected_close:%d.%m.%Y}</b>.
            </p>
            <h3 style="color:{p['text']}">Huomautukset</h3>
            <ul style="color:{p['muted']}">{warn}</ul>
            <h3 style="color:{p['text']}">Hintalähde omistuksittain</h3>
            <table width="100%" cellpadding="4" style="color:{p['muted']}">
            <tr style="color:{p['text']}"><th align="left">Arvopaperi</th>
            <th align="left">ISIN</th><th align="left">Lähde</th>
            <th align="right">Kurssin päivä</th></tr>
            {''.join(rows)}
            </table>
            """
        )

    #: Kopiointilinkin osoite Tiedot-välilehdellä.
    _COPY_UNRECOGNIZED = "salkku:copy-unrecognized"

    def _unrecognized_html(self, rows) -> str:
        """Tunnistamattomat vientirivit Tiedot-välilehden alkuun: taulukko,
        kehotus rakentaa tunnistus ja linkki rivien kopiointiin. Välilehteen
        tulee varoituskuvake, kun rivejä on. Otsikkoteksti ei muutu, koska
        viimeksi avoinna ollut välilehti muistetaan nimellä (ja tyylitiedosto
        ohittaisi tekstin värin)."""
        p = PALETTE
        tabs = self._info_tabs
        if not rows:
            self._unrecognized_text = ""
            tabs.setTabIcon(self._info_tab, QIcon())
            tabs.setTabToolTip(self._info_tab, "")
            return ""
        tabs.setTabIcon(self._info_tab, tabs.style().standardIcon(
            QStyle.StandardPixmap.SP_MessageBoxWarning))
        tabs.setTabToolTip(self._info_tab,
                           f"{len(rows)} vientiriviä, joita ohjelma ei tunnista")
        self._unrecognized_text = (
            "Salkku-ohjelma ei tunnista näitä Nordnetin tapahtumaviennin rivejä. "
            "Rakenna niille tunnistus.\n\n"
            + "\n\n".join(f"{u.reason}\n{u.details}" for u in rows))
        body = "".join(
            f"<tr><td>{'–' if u.day is None else f'{u.day:%d.%m.%Y}'}</td>"
            f"<td>{esc(u.raw_type or '(tyhjä)')}</td><td>{esc(u.security or '–')}</td>"
            f"<td align='right'>{'' if u.amount is None else eur(u.amount)}</td>"
            f"<td>{esc(u.reason)}</td></tr>"
            for u in rows)
        return f"""
            <h3 style="color:{p['warn']}">Tunnistamattomat vientirivit ({len(rows)})</h3>
            <p style="color:{p['muted']}">
            Ohjelma ei osaa käsitellä näitä tapahtumaviennin rivejä oikein, joten
            omistukset tai kassa voivat poiketa Nordnetista. Laskentaa ei ole
            muutettu niiden vuoksi. <b>Rakenna riveille tunnistus:</b> kopioi rivit
            ja liitä ne pyyntöön, jossa pyydät tunnistuksen tekemistä.
            <a href="{self._COPY_UNRECOGNIZED}" style="color:{p['accent']}">Kopioi
            rivit leikepöydälle</a>
            </p>
            <table width="100%" cellpadding="4" style="color:{p['muted']}">
            <tr style="color:{p['text']}"><th align="left">Päivä</th>
            <th align="left">Tyyppi</th><th align="left">Arvopaperi</th>
            <th align="right">Summa</th><th align="left">Syy</th></tr>
            {body}
            </table>
            """

    def _on_info_link(self, url) -> None:
        if url.toString() == self._COPY_UNRECOGNIZED and self._unrecognized_text:
            QApplication.clipboard().setText(self._unrecognized_text)
            self.message.emit("Tunnistamattomat vientirivit kopioitu leikepöydälle.")
