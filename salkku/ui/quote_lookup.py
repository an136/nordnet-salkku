"""Uuden Yahoo-tunnuksen noteerausvaluutta käyttöliittymässä.

Valuutta luetaan Yahoon vastauksesta heti kun käyttäjä syöttää tunnuksen —
sitä ei arvata tunnuksen päätteestä. Jos Yahoota ei tavoiteta, valuutta
kysytään ilman valmista valintaa, ja seuraava kurssihaku korjaa sen tarvittaessa
(:meth:`~salkku.service.PortfolioService._sync_currencies`).
"""

from __future__ import annotations

import re
import time

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QInputDialog, QMessageBox, QProgressDialog, QWidget

from .. import background
from ..instruments import QUOTE_CURRENCIES, Instrument, Registry
from ..market import is_minor_unit, lookup_quote, minor_unit_message

_PICK = "– valitse –"
_CODE = re.compile(r"[A-Z]{3}")

#: Haun enimmäiskesto sekunteina. yfinance ei noudata omaa aikarajaansa
#: evästeen haussa (30 s per yritys), joten ilman tätä katkos jäädyttäisi
#: lomakkeen jopa ~40 sekunniksi.
DEADLINE = 12.0


def _lookup(parent: QWidget | None, ticker: str):
    """Hae tunnuksen tiedot taustasäikeessä; käyttöliittymä pysyy elossa ja
    haun voi perua. Aikarajan ylitys tai peruutus = Yahoota ei tavoitettu."""
    try:
        import yfinance as yf
    except ImportError:
        return None, False
    # Aikarajan ylittänyt tai peruttu haku saa jatkua taustalla, mutta se ei
    # estä ohjelmaa sulkeutumasta (daemon-säie, ks. salkku.background).
    job = background.Task(lookup_quote, yf, ticker, name="quote-lookup")

    dlg = QProgressDialog(f"Haetaan tunnuksen {ticker} tietoja Yahoo Financesta…",
                          "Peruuta", 0, 0, parent)
    dlg.setWindowTitle("Yahoo-tunnus")
    dlg.setWindowModality(Qt.WindowModality.WindowModal)
    dlg.setMinimumDuration(400)
    loop = QEventLoop()
    deadline = time.monotonic() + DEADLINE

    def check() -> None:
        if job.wait(0) or dlg.wasCanceled() or time.monotonic() > deadline:
            loop.quit()

    timer = QTimer()
    timer.setInterval(50)
    timer.timeout.connect(check)
    timer.start()
    dlg.canceled.connect(loop.quit)
    check()
    if not job.wait(0):
        loop.exec()
    timer.stop()
    dlg.close()
    dlg.deleteLater()
    if not job.wait(0):
        return None, False
    try:
        return job.result()
    except Exception:  # noqa: BLE001
        return None, False


def resolve_quote_currency(parent: QWidget, ticker: str, offline: bool,
                           lookup=_lookup) -> str | None:
    """Tunnuksen noteerausvaluutta, tai None jos tunnusta ei hyväksytty
    (syy on jo näytetty käyttäjälle) tai käyttäjä perui."""
    info, answered = (None, False) if offline else lookup(parent, ticker)
    if info is not None and info.currency:
        if is_minor_unit(info.currency):
            QMessageBox.warning(parent, "Tunnusta ei tueta",
                                minor_unit_message(ticker, info.currency))
            return None
        return info.currency
    if answered:
        QMessageBox.warning(
            parent, "Tunnusta ei löydy",
            f"Yahoo Finance ei tunne tunnusta {ticker}. Tarkista kirjoitusasu "
            f"(esim. NOKIA.HE, AAPL, VOLV-B.ST).")
        return None
    why = ("Offline-tila on päällä" if offline
           else "Yahoo Finance ei vastannut tai ei ilmoittanut valuuttaa")
    text, ok = QInputDialog.getItem(
        parent, "Noteerausvaluutta",
        f"{why}, joten tunnuksen {ticker} valuuttaa ei voitu tarkistaa.\n\n"
        f"Missä valuutassa {ticker} noteerataan? Valuutta tarkistetaan\n"
        f"Yahoosta seuraavassa kurssihaussa.",
        [_PICK, *QUOTE_CURRENCIES], 0, True,
    )
    if not ok:
        return None
    code = text.strip().upper()
    if is_minor_unit(code):           # GBX, ZAX, ILA, KWF
        QMessageBox.warning(parent, "Valuuttaa ei tueta", minor_unit_message(ticker, code))
        return None
    if not _CODE.fullmatch(code):
        QMessageBox.warning(parent, "Valuutta puuttuu",
                            "Anna kolmikirjaiminen valuuttakoodi, esim. EUR tai USD.")
        return None
    return code


def store_instrument(parent: QWidget | None, registry: Registry, inst: Instrument,
                     after_entry: bool = False) -> None:
    """Vie käyttäjän muuttama instrumentti rekisteriin ja tallenna kartta.
    Jos tallennus ei onnistu, muutos on silti käytössä ja tallennusta
    yritetään uudelleen seuraavassa latauksessa
    (:meth:`~salkku.service.PortfolioService._save_registry`)."""
    try:
        registry.put(inst)
    except OSError as exc:
        lead = ("Kirjaus tallentui, mutta instrumenttikarttaa" if after_entry
                else "Instrumenttikarttaa")
        QMessageBox.warning(
            parent, "Instrumenttikarttaa ei tallennettu",
            f"{lead} ei voitu tallentaa:\n\n{exc}\n\nTunnus {inst.ticker or '–'} on "
            f"käytössä nyt, ja tallennusta yritetään uudelleen seuraavassa päivityksessä.")
