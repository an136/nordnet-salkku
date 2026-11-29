"""Vain yksi Salkku kerrallaan samalla datakansiolla.

Kaksi samaan aikaan auki olevaa ikkunaa tallentaisivat samoja tiedostoja
vuorotellen, ja kumpikin kirjoittaisi oman muistissa olevan versionsa toisen
muutosten päälle. Lukko on käyttöjärjestelmän tiedostolukko
väliaikaiskansiossa (ei OneDrive-kansiossa, jota OneDrive synkronoisi ja
voisi itse lukita): se vapautuu automaattisesti, kun prosessi päättyy — myös
kaatuessa, joten "jäänyttä" lukkoa ei tarvitse siivota.
"""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
from pathlib import Path

_handle = None        # pidetään auki koko prosessin ajan


def _lock_path(data_dir: Path) -> Path:
    key = hashlib.sha1(os.path.normcase(os.path.abspath(data_dir)).encode()).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / f"salkku-{key}.lock"


def acquire(data_dir: Path) -> bool:
    """Ota lukko. False = toinen Salkku on jo auki samalla datakansiolla.
    Jos lukkotiedostoa ei voi edes avata, jatketaan ilman lukkoa (True):
    lukon puute ei saa estää ohjelman käyttöä."""
    global _handle
    try:
        f = open(_lock_path(data_dir), "a+b")       # noqa: SIM115 — auki tarkoituksella
    except OSError:
        return True
    try:
        if sys.platform == "win32":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return False
    _handle = f
    return True


def release() -> None:
    """Vapauta lukko (testit; prosessin päättyminen vapauttaa sen muutenkin)."""
    global _handle
    if _handle is not None:
        try:
            _handle.close()
        finally:
            _handle = None
