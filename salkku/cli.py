"""Käynnistyslogiikka: graafinen käyttöliittymä tai tekstiraportti."""

from __future__ import annotations

import sys


def _use_utf8() -> None:
    """Pakota tuloste UTF-8:ksi.

    Windowsin konsoli on oletuksena cp1252, joka ei osaa raportin
    erotinviivaa (U+2500) eikä edistymisviestien ``…``-merkkiä. Ilman tätä
    ``--report`` kaatuu ``UnicodeEncodeError``iin heti ensimmäiseen
    erotinriviin — eli komento ei ole koskaan toiminut tällä koneella.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass          # esim. putki jota ei voi konfiguroida uudelleen


def _tell(message: str) -> None:
    """Tulosta virheilmoitus — tai ikkunattomassa pythonw:ssä (Salkku.bat),
    jossa tulostetta ei näe kukaan, näytä se Windowsin ilmoitusikkunassa."""
    if sys.stderr is not None:
        print(message, file=sys.stderr)
        return
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, message, "Salkku", 0x10)
    except (AttributeError, OSError):
        pass          # ei Windows: ei muuta tapaa kertoa


def _import_yfinance() -> None:
    try:
        import yfinance  # noqa: F401
    except Exception:  # noqa: BLE001
        pass          # puuttuva kirjasto ilmoitetaan latauksessa


def _prewarm_yfinance() -> None:
    """Lataa yfinance (~0,8 s) taustasäikeessä sillä aikaa, kun
    käyttöliittymä avautuu. Ensimmäinen verkkohaku tarvitsee sen heti;
    Pythonin tuontilukko pitää samanaikaisen tuonnin turvallisena (haku
    odottaa tämän valmistumista eikä tuo kirjastoa toista kertaa)."""
    import threading
    threading.Thread(target=_import_yfinance, daemon=True,
                     name="prewarm-yfinance").start()


def _report(offline: bool) -> int:
    _use_utf8()
    from .config import Settings
    from .service import PortfolioService

    settings = Settings.load()
    settings.offline_override = offline
    svc = PortfolioService(settings)
    try:
        return _print_report(svc)
    except (FileNotFoundError, ValueError) as exc:
        # Käyttäjälle tarkoitetut latausvirheet (ei vientiä, tyhjä vienti):
        # sama viesti kuin käyttöliittymässä, ei Pythonin jäljitystä.
        print(f"\n  {exc}", file=sys.stderr)
        return 1
    finally:
        svc.close()
        _save_pending_report()


def _save_pending_report() -> None:
    """Raportilla ei ole lopetusikkunaa: lukituksen takia tallentamatta
    jääneet muutokset yritetään vielä kerran ja kirjoitetaan sitten
    hätäkopioiksi (seuraava graafinen käynnistys tarjoaa niitä)."""
    from . import storage
    if not storage.has_pending() or not storage.retry_pending(block=True):
        return
    written, failed = storage.write_emergency_copies()
    for path in written:
        print(f"  ! Tiedosto oli lukittu; muutokset hätäkopiossa {path.name}",
              file=sys.stderr)
    for name, why in failed:
        print(f"  ! {name}: muutoksia ei saatu tallennettua ({why})", file=sys.stderr)


def _print_report(svc) -> int:
    from .format import eur, num, pct, price_decimals, qty

    # Sama haku kuin käyttöliittymän käynnistyksessä ja F5:llä: uusimmat
    # päätös- ja päivänsisäiset kurssit sekä rahastojen arvot aina.
    r = svc.load(progress=lambda m: print(f"  … {m}", file=sys.stderr),
                 force_network=True, live=True)
    st = r.state

    print(f"\n  SALKKU {st.as_of:%d.%m.%Y}")
    print("  " + "─" * 100)
    # Sama suomalainen muotoilu kuin käyttöliittymässä; määrä näytetään
    # tarvittavin desimaalein, ettei murto-osainen krypto pyöristy nollaan.
    print(f"  {'Arvopaperi':30}{'kpl':>12}{'keskih.':>11}{'kurssi':>11}"
          f"{'arvo':>14}{'tuotto':>13}{'%':>9}")
    for h in st.holdings:
        # Kryptoille viisi merkitsevää numeroa kuten Omistukset-taulukossa
        # (XRP 0,90410), muille kolme desimaalia.
        crypto = (h.ticker or "") in r.crypto_tickers
        avg, price = h.position.avg_price, h.price or 0.0
        avg_d = price_decimals(avg, True) if crypto else 3
        price_d = price_decimals(price, True) if crypto else 3
        print(f"  {h.position.name[:29]:30}{qty(h.position.qty):>12}"
              f"{num(avg, avg_d):>11}{num(price, price_d):>11}"
              f"{num(h.market_value):>14}{num(h.gain, sign=True):>13}"
              f"{pct(h.gain_pct, 1):>9}")
    print("  " + "─" * 100)
    # Sama ero kuin graafisessa taulukossa (jossa se selviää tooltipistä):
    # keskihinta on informatiivinen näyttöluku, tuotto lasketaan FIFO:lla.
    print("  keskih. = keskihankintahinta (informatiivinen); "
          "tuotto lasketaan FIFO-hankintamenosta")
    for label, value in [
        ("Salkun arvo", eur(st.market_value)),
        ("Kassa / luotto", eur(st.cash)),
        ("Oma pääoma", eur(st.equity)),
        ("Nettotalletukset", eur(st.net_deposits)),
        ("Tuotto yhteensä", eur(st.profit, sign=True)),
    ]:
        print(f"  {label:24}{value:>20}")
    print()
    for p in r.performance.all_periods():
        print(f"  {p.label:16}{eur(p.profit_eur, sign=True):>16}"
              f"{pct(p.twr):>14} (TWR)")
    x = r.performance.xirr()
    print(f"  {'XIRR':16}{pct(x):>30}")
    for w in st.warnings:
        print(f"  ! {w}")
    return 0


def main() -> int:
    args = set(sys.argv[1:])
    offline = "--offline" in args
    if "--report" in args:
        return _report(offline)

    from . import instance
    from .config import APP_NAME, DATA_DIR, Settings

    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
    except ImportError:
        _tell("PySide6 puuttuu. Asenna:  pip install -r requirements.txt")
        return 1

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)

    # Toinen ikkuna kirjoittaisi omat muistissa olevat versionsa tämän
    # tallennusten päälle (ks. salkku.instance).
    if not instance.acquire(DATA_DIR):
        QMessageBox.information(None, APP_NAME,
                                "Salkku on jo auki. Käytä avoinna olevaa ikkunaa.")
        return 0

    # Edellisellä kerralla lukituksen takia tallentamatta jääneet muutokset
    # ennen kuin tiedostoja luetaan (myös settings.json).
    from .ui.recovery import offer_emergency_copies
    offer_emergency_copies(DATA_DIR)

    settings = Settings.load()
    if offline:
        settings.offline_override = True
    if not settings.is_offline:
        _prewarm_yfinance()

    from .service import PortfolioService
    from .ui.mainwindow import MainWindow

    window = MainWindow(PortfolioService(settings))
    # resize() määrittää palautuskoon, showMaximized() avaa koko ruudulle.
    if settings.start_maximized:
        window.showMaximized()
    else:
        window.show()
    # Sama haku kuin F5:llä (force=True), jotta uusimmat kurssit haetaan
    # aina käynnistyksessä eikä vain kerran odotettua päivää kohti.
    window.refresh(force=True)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
