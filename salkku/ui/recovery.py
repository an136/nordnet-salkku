"""Tallentamattomien muutosten käsittely käyttöliittymässä.

* :func:`offer_emergency_copies` — käynnistyksessä: edellisellä kerralla
  lukituksen takia tallentamatta jääneet muutokset (hätäkopiot) otetaan
  käyttöön, jätetään myöhemmäksi tai hylätään.
* :func:`confirm_close` — lopetettaessa: tallentamattomat muutokset
  yritetään tallentaa uudelleen niin monta kertaa kuin käyttäjä haluaa, ja
  ohjelmasta pääsee aina pois (muutokset jäävät hätäkopioiksi).
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QMessageBox, QWidget

from .. import storage


def _copies_per_original(copies: list[tuple[Path, Path]]) -> dict[Path, list[Path]]:
    """Kunkin alkuperäisen hätäkopiot uusin ensin. Hätäkopio on aina
    tiedoston koko sisältö, joten uusin ehjä riittää; vanhemmat ovat
    varalla, jos uusin on rikki. Ryhmittely tehdään
    :func:`salkku.storage.find_emergency_copies`in antaman alkuperäisen
    mukaan eikä nimen alun perusteella, ettei ``x.json``in palautus koske
    ``x.y.json``in kopioihin."""
    grouped: dict[Path, list[Path]] = {}
    for copy, original in copies:           # vanhin ensin (nimen aikaleima)
        grouped.setdefault(original, []).insert(0, copy)
    return grouped


def _split_superseded(grouped: dict[Path, list[Path]]):
    """Erota kopiot, joita ei voi enää ottaa käyttöön: alkuperäinen on
    tallennettu niiden jälkeen (:func:`salkku.storage.is_superseded`).
    Kopiot ovat uusin ensin, joten ensimmäisestä vanhentuneesta alkaen
    kaikki ovat vanhentuneita. Palauttaa (käyttökelpoiset, vanhentuneet)."""
    usable: dict[Path, list[Path]] = {}
    superseded: dict[Path, list[Path]] = {}
    for original, candidates in grouped.items():
        k = next((i for i, c in enumerate(candidates)
                  if storage.is_superseded(c, original)), len(candidates))
        if k:
            usable[original] = candidates[:k]
        if k < len(candidates):
            superseded[original] = candidates[k:]
    return usable, superseded


def _set_aside(copies: list[Path]) -> str:
    """Siirrä kopiot sivuun (:func:`salkku.storage.discard_emergency_copy`,
    ei poisteta) ja kerro, mihin ne menivät. Siirtovirhe ei kaada: kopio jää
    tarjolle, ja sekin kerrotaan eikä väitetä sitä siirretyksi."""
    moved, stuck = [], []
    for c in copies:
        try:
            moved.append(storage.discard_emergency_copy(c).name)
        except OSError:
            stuck.append(c.name)
    parts = []
    if moved:
        parts.append("Tallessa: " + ", ".join(moved) + ".")
    if stuck:
        parts.append("Sivuun ei saatu siirrettyä (tarjotaan uudelleen): "
                     + ", ".join(stuck) + ".")
    return " ".join(parts)


def _superseded_note(original: Path, copies: list[Path]) -> str:
    what = "hätäkopion" if len(copies) == 1 else "hätäkopioiden"
    return (f"{original.name} on tallennettu {what} {', '.join(c.name for c in copies)} "
            f"jälkeen, joten {'sitä' if len(copies) == 1 else 'niitä'} ei voi enää "
            f"ottaa käyttöön. {_set_aside(copies)}")


def _restore_newest_intact(original: Path, candidates: list[Path], done: list[str],
                           problems: list[str]) -> None:
    """Ota käyttöön uusin ehjä hätäkopio (``candidates`` uusin ensin).

    Rikkinäinen kopio ohitetaan ja kokeillaan seuraavaa vanhempaa. Kun yksi
    on otettu käyttöön, muut saman tiedoston kopiot (myös rikkinäiset)
    siirretään sivuun (``…hylatty-…``, ei poisteta), ettei niitä tarjota
    enää — muuten vanhempi kopio voitaisiin myöhemmin palauttaa uudemman
    päälle. Lukittu alkuperäinen tai lukuvirhe keskeyttää: kopiot säilyvät
    ja tarjotaan ensi kerralla uudelleen.

    Vanhentuneet kopiot on eroteltu jo ennen kysymystä
    (:func:`_split_superseded`); jos alkuperäinen tallentuu silti välissä,
    :func:`salkku.storage.restore_emergency_copy` kieltäytyy, ja kopio sekä
    sitä vanhemmat siirretään sivuun."""
    for i, copy in enumerate(candidates):
        try:
            ok, backup = storage.restore_emergency_copy(copy, original)
        except storage.SupersededCopyError:
            problems.append(_superseded_note(original, candidates[i:]))
            if i > 0:
                _set_aside(candidates[:i])          # rikkinäiset uudemmat
            return
        except ValueError:
            problems.append(f"{copy.name} on rikki (ei ehjää JSONia), eikä sitä "
                            "otettu käyttöön."
                            + (" Kokeillaan vanhempaa." if i + 1 < len(candidates) else ""))
            continue                        # rikki: kokeillaan vanhempaa
        except OSError as exc:
            problems.append(f"{copy.name}: {exc.strerror or exc}")
            return
        if not ok:
            problems.append(f"{original.name} on yhä lukittu — hätäkopio "
                            f"{copy.name} säilyy ja tarjotaan ensi kerralla uudelleen.")
            return
        done.append(f"{original.name} ({copy.name}"
                    + (f", edellinen versio: {backup.name})" if backup else ")"))
        _set_aside(candidates[:i] + candidates[i + 1:])
        return


def offer_emergency_copies(folder: Path, parent: QWidget | None = None) -> None:
    copies = storage.find_emergency_copies(folder)
    if not copies:
        return
    usable, superseded = _split_superseded(_copies_per_original(copies))
    # Vanhentuneista ei kysytä: niitä ei voi ottaa käyttöön, joten ne
    # siirretään sivuun (ei poisteta) ja asiasta vain kerrotaan.
    notes = [_superseded_note(o, c) for o, c in superseded.items()]
    if not usable:
        QMessageBox.information(parent, "Hätäkopiot", "\n\n".join(notes))
        return
    names = "\n".join(f"• {c[0].name}  →  {o.name}" for o, c in usable.items())
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("Tallentamattomia muutoksia")
    box.setText("Edellisellä kerralla osa muutoksista jäi tallentamatta, koska "
                "tiedosto oli toisen ohjelman (esim. OneDrive) lukitsema. Ne "
                "ovat tallessa hätäkopioina:\n\n" + names +
                "\n\nOtetaanko ne käyttöön? Nykyisistä tiedostoista otetaan ensin "
                "varmuuskopio (…ennen-palautusta-…).\n\n"
                "Ei nyt: jos tiedosto tallentuu tämän käynnistyksen aikana (esim. "
                "välilehden vaihto tallentaa asetukset, kirjaus päiväkirjan), sen "
                "hätäkopiota ei voi enää ottaa käyttöön; se jää talteen "
                "…hylatty-…-nimellä."
                + ("\n\n" + "\n".join(f"• {n}" for n in notes) if notes else ""))
    use = box.addButton("Ota käyttöön", QMessageBox.ButtonRole.AcceptRole)
    later = box.addButton("Ei nyt", QMessageBox.ButtonRole.RejectRole)
    discard = box.addButton("Hylkää", QMessageBox.ButtonRole.DestructiveRole)
    box.setDefaultButton(use)
    box.setEscapeButton(later)
    box.exec()
    clicked = box.clickedButton()
    if clicked is later or clicked is None:
        return
    if clicked is discard:
        sure = QMessageBox.question(
            parent, "Hylkää hätäkopiot",
            "Hylätyt hätäkopiot nimetään uudelleen (…hylatty-…), eikä niitä "
            "tarjota enää. Tiedostoja ei poisteta. Hylätäänkö?")
        if sure != QMessageBox.StandardButton.Yes:
            return
        problems = []
        for candidates in usable.values():
            for copy in candidates:
                try:
                    storage.discard_emergency_copy(copy)
                except OSError as exc:
                    problems.append(f"{copy.name}: {exc.strerror or exc}")
        if problems:
            QMessageBox.warning(parent, "Hylkääminen ei onnistunut kokonaan",
                                "\n".join(problems))
        return

    done, problems = [], []
    for original, candidates in usable.items():
        _restore_newest_intact(original, candidates, done, problems)
    text = ""
    if done:
        text += "Otettu käyttöön:\n" + "\n".join(f"• {d}" for d in done)
    if problems:
        text += ("\n\n" if text else "") + "Ei onnistunut:\n" + "\n".join(
            f"• {p}" for p in problems)
    (QMessageBox.warning if problems else QMessageBox.information)(
        parent, "Hätäkopiot", text)


def confirm_close(parent: QWidget) -> bool:
    """Saako ohjelman sulkea? Tallentamattomat muutokset yritetään ensin
    tallentaa. Käyttäjä voi yrittää uudelleen niin monta kertaa kuin haluaa,
    perua sulun tai lopettaa tallentamatta (muutokset hätäkopioiksi)."""
    if not storage.has_pending():
        return True
    while True:
        still = storage.retry_pending(block=True)
        if not still:
            return True
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Tallentamattomia muutoksia")
        box.setText("Seuraavia tiedostoja ei voitu tallentaa, koska toinen "
                    "ohjelma (esim. OneDrive tai virustorjunta) pitää niitä "
                    "lukittuna:\n\n" + "\n".join(f"• {n}" for n in still) +
                    "\n\nTiedosto on lukittu — yritä myöhemmin uudelleen. "
                    "Voit myös odottaa hetken (esim. OneDriven synkronointia) "
                    "ja yrittää sitten.")
        retry = box.addButton("Yritä uudelleen", QMessageBox.ButtonRole.AcceptRole)
        quit_ = box.addButton("Lopeta tallentamatta",
                              QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton("Peruuta", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(retry)
        box.setEscapeButton(cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is retry:
            continue
        if clicked is not quit_:
            return False
        sure = QMessageBox.question(
            parent, "Lopeta tallentamatta",
            "Muutokset kirjoitetaan hätäkopioiksi samaan kansioon "
            "(…tallentamaton-…), ja seuraava käynnistys tarjoaa niitä "
            "käyttöön. Lopetetaanko?")
        if sure != QMessageBox.StandardButton.Yes:
            continue
        written, failed = storage.write_emergency_copies()
        if failed:
            QMessageBox.critical(
                parent, "Hätäkopiota ei saatu tallennettua",
                "Näiden tiedostojen muutokset menetetään:\n\n"
                + "\n".join(f"• {n}: {why}" for n, why in failed)
                + ("\n\nHätäkopiot:\n" + "\n".join(f"• {p.name}" for p in written)
                   if written else ""))
        return True
