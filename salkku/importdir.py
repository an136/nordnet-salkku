"""Tuontikansio ``data/import/``: Nordnetin tapahtumaviennit, joista salkku luetaan.

Kansioon kopioidaan käyttäjän valitsemat viennit (:func:`import_files`), ja
lataus lukee ne kaikki luonnollisessa nimijärjestyksessä
(:func:`import_sources`). Vientiä ei koskaan korvata eikä muuteta.
"""

from __future__ import annotations

import filecmp
import os
import re
import shutil
from pathlib import Path

from .config import IMPORT_DIR
from .nordnet import ParseError, load_transactions


def natural_key(path: Path) -> list:
    """Lajitteluavain, jossa numerot verrataan lukuina: vienti2 < vienti10."""
    return [int(part) if part.isdigit() else part.lower()
            for part in re.split(r"(\d+)", path.name)]


def import_sources() -> list[Path]:
    """Kaikki luettavat vientitiedostot vanhimmasta uusimpaan.

    Jokainen ``data/import/``-kansion .csv luonnollisessa nimijärjestyksessä
    (``vienti2`` ennen ``vienti10``) — muualta vientejä ei lueta.
    Päällekkäiset tapahtumat karsitaan Nordnetin tapahtumatunnuksen
    perusteella, joten saman viennin voi tuoda vahingossa monta kertaa.
    """
    if not IMPORT_DIR.exists():
        return []
    return sorted(IMPORT_DIR.glob("*.csv"), key=natural_key)


def import_files(paths: list[Path]) -> tuple[list[Path], list[str]]:
    """Kopioi valitut viennit ``data/import/``-kansioon.

    Alkuperäisiä tiedostoja ei siirretä eikä muuteta. Kansiossa jo
    olevaa vientiä ei koskaan korvata: Nordnet nimeää jokaisen viennin
    samalla nimellä (``transactions-and-notes-export.csv``), joten
    lyhyemmän aikavälin uusi vienti hävittäisi vanhemman historian.
    Samansisältöistä tiedostoa ei kopioida toiseen kertaan; muuten uusi
    saa vapaan nimen :func:`free_import_name`.

    Tiedosto luetaan ennen kopiointia: muu kuin Nordnetin tapahtumavienti
    hylätään heti, eikä se jää kansioon varoittamaan jokaisella
    latauksella. Kopio saa aina päätteen ``.csv``, koska vain sellaiset
    luetaan (:func:`import_sources`) — esim. Excelistä "Unicode-tekstinä"
    tallennettu ``.txt`` jäisi muuten hiljaa lukematta.
    """
    IMPORT_DIR.mkdir(parents=True, exist_ok=True)
    copied: list[Path] = []
    errors: list[str] = []
    for src in paths:
        try:
            if (src.suffix.lower() == ".csv"
                    and src.resolve().parent == IMPORT_DIR.resolve()):
                copied.append(src)          # jo kansiossa
                continue
            load_transactions(src)          # ParseError: ei tapahtumavienti
            same = identical_import(src)
            if same is not None:
                copied.append(same)         # tuotu jo aiemmin
                continue
            copied.append(copy_new(src, src.stem + ".csv"))
        except ParseError as exc:
            errors.append(f"{src.name}: {exc}")
        except OSError as exc:
            errors.append(f"{src.name}: {exc.strerror or exc}")
    return copied, errors


def identical_import(src: Path) -> Path | None:
    """Kansiossa jo oleva vienti, jonka sisältö on tavu tavulta sama."""
    size = src.stat().st_size
    for existing in IMPORT_DIR.glob("*.csv"):
        try:
            if existing.stat().st_size == size and filecmp.cmp(src, existing, shallow=False):
                return existing
        except OSError:
            continue
    return None


def free_import_name(name: str) -> Path:
    """Vapaa nimi tuodulle viennille: ``nimi.csv``, ``nimi_2.csv``, ``nimi_3.csv``…

    Alaviiva (eikä esim. välilyönti tai väliviiva) siksi, että se lajittuu
    :func:`natural_key`ssä pisteen *jälkeen*: uudempi vienti luetaan näin
    vanhemman perässä ja tuontiraportin "uusia rivejä" -luku pysyy oikeana.
    """
    target = IMPORT_DIR / name
    if not target.exists():
        return target
    stem, suffix = target.stem, target.suffix
    n = 2
    while (IMPORT_DIR / f"{stem}_{n}{suffix}").exists():
        n += 1
    return IMPORT_DIR / f"{stem}_{n}{suffix}"


def copy_new(src: Path, name: str) -> Path:
    """Kopioi vienti kansioon uudelle nimelle — kokonaan tai ei ollenkaan.

    Ensin väliaikaistiedostoon (``.part``, jota :func:`import_sources` ei
    lue), vasta valmis kopio nimetään ``.csv``:ksi. Kesken katkennut kopio
    (levy täynnä, OneDrive-tiedoston lataus katkeaa) ei siis koskaan jää
    luettavaksi vientinä: vajaa tiedosto luettaisiin ennen myöhemmin tuotua
    ehjää, ja sen katkennut rivi voittaisi saman tunnuksen oikean rivin.
    ``os.rename`` ei korvaa olemassa olevaa tiedostoa Windowsissa, ja
    muualla nimi tarkistetaan juuri ennen siirtoa.
    """
    part = IMPORT_DIR / f".{name}.part"
    try:
        with open(src, "rb") as fin, open(part, "wb") as fout:
            shutil.copyfileobj(fin, fout)
        try:
            shutil.copystat(src, part)        # aikaleimat vain kosmeettisia
        except OSError:
            pass
        for _ in range(100):
            target = free_import_name(name)
            try:
                if os.name != "nt" and target.exists():
                    continue
                os.rename(part, target)
                return target
            except FileExistsError:
                continue                       # ehti syntyä välissä
        raise FileExistsError(f"vapaata nimeä ei löytynyt: {name}")
    finally:
        try:
            part.unlink()
        except OSError:
            pass
