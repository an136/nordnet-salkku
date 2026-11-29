"""Käyttäjän JSON-tiedostojen turvallinen luku ja kirjoitus.

Asetukset (``settings.json``), instrumenttikartta (``instruments.json``) ja
omat tapahtumat (``journal.json``) ovat käsin muokattavia tiedostoja, joista
omia tapahtumia ei ole tallessa missään muualla. Kolme periaatetta:

* **Kirjoitus on atominen**: ensin väliaikaistiedostoon, sitten
  :func:`os.replace`. Kesken jäänyt tallennus (ohjelma suljetaan, kone
  sammuu) jättää vanhan tiedoston ehjäksi eikä puolikasta JSONia.
  Kohdetta ei koskaan kirjoiteta suoraan.
* **Toisen ohjelman lukkoa kunnioitetaan**: jos OneDrive tai virustorjunta
  pitää tiedostoa lukittuna, muutos jää odottamaan ohjelman muistiin
  (:func:`retry_pending`). Lopetettaessa käyttäjä voi yrittää uudelleen tai
  lopettaa, jolloin muutokset kirjoitetaan hätäkopioiksi
  (:func:`write_emergency_copies`), jotka seuraava käynnistys tarjoaa
  käyttöön (:func:`find_emergency_copies`).
* **Lukukelvotonta tiedostoa ei koskaan ylikirjoiteta hiljaa**: ennen kuin
  ohjelma jatkaa oletusarvoilla (ja myöhemmin tallentaa niiden päälle),
  rikkinäisestä tiedostosta tehdään varmuuskopio ja käyttäjälle kerrotaan
  missä se on. Jos tiedostoa ei saa edes luettua varmuuskopiota varten,
  kutsujan on estettävä tallennus (:attr:`ReadResult.save_blocked`).

Huomautukset kerätään moduulin listaan, koska asetukset luetaan jo ennen kuin
palvelukerros on olemassa; :meth:`salkku.service.PortfolioService.load`
noutaa ne :func:`drain_warnings`illa ja käyttöliittymä näyttää ne.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

_lock = threading.Lock()
_warnings: list[str] = []


def warn(message: str) -> None:
    with _lock:
        if message not in _warnings:
            _warnings.append(message)


def drain_warnings() -> list[str]:
    """Palauta ja tyhjennä kertyneet tallennushuomautukset."""
    with _lock:
        out = list(_warnings)
        _warnings.clear()
    return out


#: Kuinka monta kertaa lukittua kohdetta yritetään korvata (väli
#: :data:`_RETRY_SLEEP`) ennen kuin tallennus jää odottamaan: noin 2 s.
#: OneDriven ja virustorjunnan lukot kestävät tyypillisesti millisekunteja.
_LOCK_ATTEMPTS = 40
_RETRY_SLEEP = 0.05

#: Lukituksen takia levylle kirjoittamatta jääneet tallennukset: polku ->
#: viimeisin sisältö. Tämä on tiedoston ajantasainen sisältö, joten
#: :func:`read_json` lukee sen levyn sijaan (lataus lukee omat tapahtumat
#: uudelleen joka kerta).
_pending: dict[Path, str] = {}
#: Kaikki kirjoitukset sarjassa: taustalataus ja käyttöliittymän
#: uusintayritys eivät saa korvata uudempaa sisältöä vanhemmalla.
_write_lock = threading.RLock()

#: Hätäkopion nimen osa: ``journal.tallentamaton-20261122-153000.json``.
EMERGENCY_LABEL = "tallentamaton"


def _key(path: Path) -> Path:
    return Path(os.path.abspath(path))


def _atomic_write(path: Path, text: str, attempts: int) -> bool:
    """Kirjoita väliaikaistiedostoon ja korvaa kohde sillä (``os.replace``).

    True = sisältö on levyllä. False = kohde pysyi lukittuna
    (PermissionError) kaikki ``attempts`` yritystä; kohde on ennallaan.
    Muut virheet (levy täynnä, kansio puuttuu) nostetaan.

    Väliaikaistiedoston nimi on joka kerta uusi: kaksi samaan aikaan
    tallentavaa prosessia eivät kirjoita samaan väliaikaistiedostoon eivätkä
    poista toistensa keskeneräistä tiedostoa. Kohdetta ei koskaan kirjoiteta
    suoraan: se on aina joko vanha ehjä tai uusi ehjä versio."""
    path.parent.mkdir(parents=True, exist_ok=True)
    _remove_stale_temps(path)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        for i in range(attempts):
            try:
                os.replace(tmp, path)
                return True
            except PermissionError:
                if i + 1 < attempts:
                    time.sleep(_RETRY_SLEEP)
    except BaseException:
        _unlink_quietly(tmp)
        raise
    _unlink_quietly(tmp)
    return False


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass       # jäänne siivotaan myöhemmin (:func:`_remove_stale_temps`)


#: Väliaikaistiedoston ikä (s), jonka jälkeen se on kaatuneen tallennuksen
#: jäänne. Keskeneräinen tallennus kestää sekunteja, joten toisen
#: prosessin käynnissä olevaa tallennusta ei poisteta.
STALE_TMP_AGE = 3600.0


def _remove_stale_temps(path: Path) -> None:
    """Poista kaatuneiden tallennusten väliaikaistiedostot (``<nimi>.*.tmp``
    ja vanha kiinteä ``<nimi>.tmp``), jotka ovat yli :data:`STALE_TMP_AGE`
    vanhoja. Virheet ohitetaan: siivous ei saa estää tallennusta."""
    cutoff = time.time() - STALE_TMP_AGE
    try:
        candidates = [*path.parent.glob(path.name + ".*.tmp"),
                      path.with_name(path.name + ".tmp")]
    except OSError:
        return
    for old in candidates:
        try:
            if old.is_file() and old.stat().st_mtime < cutoff:
                old.unlink()
        except OSError:
            pass


def write_text_atomic(path: Path, text: str) -> bool:
    """Kirjoita tiedosto kokonaan tai ei lainkaan.

    Jos toinen ohjelma (OneDrive, virustorjunta) pitää kohdetta lukittuna
    eikä lukko vapaudu noin kahdessa sekunnissa, lukitusta kunnioitetaan:
    tiedostoa ei kirjoiteta, vaan sisältö jää odottamaan muistiin
    (:func:`retry_pending`, :func:`write_emergency_copies`), ja paluuarvo on
    False. Jo odottavaa tiedostoa yritetään vain kerran, ettei jokainen
    valinnan vaihto jäädytä ikkunaa. Muut virheet nostetaan (OSError)."""
    key = _key(path)
    with _write_lock:
        already = key in _pending
        if _atomic_write(path, text, 1 if already else _LOCK_ATTEMPTS):
            _pending.pop(key, None)
            return True
        _pending[key] = text
    if not already:
        warn(f"{path.name} on toisen ohjelman lukitsema (esim. OneDrive tai "
             f"virustorjunta), eikä sitä voitu tallentaa. Muutokset ovat "
             f"tallessa ohjelman muistissa, ja tallennusta yritetään "
             f"automaattisesti uudelleen; lopetettaessa voit yrittää vielä itse.")
    return False


def write_json(path: Path, data: Any) -> bool:
    """:func:`write_text_atomic` JSONina. False = lukittu, odottaa."""
    return write_text_atomic(path, json.dumps(data, indent=2, ensure_ascii=False))


def has_pending() -> bool:
    """Onko lukituksen takia tallentamattomia muutoksia?"""
    with _write_lock:
        return bool(_pending)


def pending_names() -> list[str]:
    """Tallennusta odottavien tiedostojen nimet."""
    with _write_lock:
        return sorted(p.name for p in _pending)


def retry_pending(block: bool = True) -> list[str]:
    """Yritä kirjoittaa odottavat tallennukset. Palauttaa yhä odottavien
    nimet. ``block=False`` (ajastin): ohitetaan, jos toinen kirjoitus on
    käynnissä, ja kutakin tiedostoa yritetään vain kerran, ettei ikkuna
    jäädy."""
    if not _write_lock.acquire(blocking=block):
        return pending_names()
    try:
        for key, text in list(_pending.items()):
            try:
                if _atomic_write(key, text, _LOCK_ATTEMPTS if block else 1):
                    del _pending[key]
            except OSError:
                pass                    # odottaa yhä; syy ei muutu yrittämällä
        return sorted(p.name for p in _pending)
    finally:
        _write_lock.release()


def _free_name(path: Path, label: str) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = path.with_name(f"{path.stem}.{label}-{stamp}{path.suffix}")
    n = 2
    while target.exists():
        target = path.with_name(f"{path.stem}.{label}-{stamp}-{n}{path.suffix}")
        n += 1
    return target


def write_emergency_copies() -> tuple[list[Path], list[tuple[str, str]]]:
    """Kirjoita odottavat tallennukset hätäkopioiksi omille, uusille
    nimilleen (``<nimi>.tallentamaton-<aika>.json``) — lukko koskee vain
    alkuperäistä tiedostoa. Seuraava käynnistys tarjoaa niitä käyttöön
    (:func:`find_emergency_copies`). Palauttaa (kirjoitetut, [(tiedosto,
    syy)] epäonnistuneet)."""
    written: list[Path] = []
    failed: list[tuple[str, str]] = []
    with _write_lock:
        for key, text in list(_pending.items()):
            target = _free_name(key, EMERGENCY_LABEL)
            try:
                ok = _atomic_write(target, text, _LOCK_ATTEMPTS)
            except OSError as exc:
                failed.append((key.name, exc.strerror or str(exc)))
                continue
            if ok:
                written.append(target)
                del _pending[key]
            else:
                failed.append((key.name, "hätäkopiokin oli lukittu"))
    return written, failed


def find_emergency_copies(folder: Path) -> list[tuple[Path, Path]]:
    """Edellisen käynnistyksen hätäkopiot: [(hätäkopio, alkuperäinen)],
    vanhin ensin."""
    marker = f".{EMERGENCY_LABEL}-"
    try:
        files = sorted((f for f in folder.glob(f"*{marker}*")
                        if f.is_file() and f.suffix != ".tmp"),
                       key=lambda f: _stamp_order(f, marker))
    except OSError:
        return []
    out = []
    for f in files:
        stem, _, rest = f.name.partition(marker)
        out.append((f, f.with_name(stem + Path(rest).suffix)))
    return out


def _stamp_order(path: Path, marker: str) -> tuple[str, int, str]:
    """Järjestysavain :func:`_free_name`n nimille ``<nimi><marker><aika>[-n]``:
    aikaleima, sitten saman sekunnin järjestysnumero (ensimmäinen = 1).
    Pelkkä nimi lajittelisi ``…-120000-2.json``in ennen ``…-120000.json``ia
    (``-`` < ``.``), eli uudemman vanhemmaksi."""
    _, _, rest = path.name.partition(marker)
    date_part, _, tail = Path(rest).stem.partition("-")
    time_part, _, n = tail.partition("-")
    return f"{date_part}-{time_part}", int(n) if n.isdigit() else 1, path.name


class SupersededCopyError(Exception):
    """Hätäkopio on vanhempaa sisältöä kuin alkuperäinen (:func:`is_superseded`).
    Ei OSError eikä ValueError, ettei sitä käsitellä vahingossa lukuvirheenä
    tai rikkinäisenä kopiona."""


def is_superseded(copy: Path, original: Path) -> bool:
    """Onko alkuperäinen tallennettu hätäkopion kirjoittamisen jälkeen?
    Silloin kopio on vanhempaa sisältöä, eikä sitä saa palauttaa uudemman
    päälle (esim. käyttäjä valitsi "Ei nyt" ja jatkoi työtä, ja muutokset
    tallentuivat). Aika luetaan tiedostojärjestelmästä; sivuun siirto
    (:func:`discard_emergency_copy`) ei muuta sitä."""
    try:
        return original.exists() and original.stat().st_mtime > copy.stat().st_mtime
    except OSError:
        return False


def restore_emergency_copy(copy: Path, original: Path) -> tuple[bool, Path | None]:
    """Ota hätäkopio käyttöön alkuperäisen tilalle. Nykyinen alkuperäinen
    otetaan ensin talteen (``<nimi>.ennen-palautusta-<aika>.json``).

    Palauttaa (onnistui, varmuuskopio). Jos alkuperäinen on yhä lukittu,
    mitään ei muuteta (onnistui = False): hätäkopio säilyy ja tarjotaan
    seuraavalla käynnistyksellä uudelleen. Sitä ei jätetä odottamaan
    muistiin, koska silloin levyllä olisi sekä hätäkopio että myöhemmin
    tallentunut uudempi versio, ja vanha voitaisiin palauttaa uudemman
    päälle. Nostaa :class:`SupersededCopyError`in, jos alkuperäinen on
    tallennettu kopion jälkeen (:func:`is_superseded`; mitään ei muuteta),
    ValueErrorin, jos hätäkopio ei ole ehjää JSONia, ja OSErrorin, jos sitä
    ei voi lukea tai nykyisestä ei saada varmuuskopiota."""
    if is_superseded(copy, original):
        raise SupersededCopyError(
            f"{original.name} on tallennettu hätäkopion {copy.name} jälkeen.")
    text = copy.read_bytes().decode("utf-8-sig")
    json.loads(text)                       # rikkinäistä ei oteta käyttöön
    backup = None
    with _write_lock:
        if original.exists():
            backup = _backup(original, original.read_bytes(), label="ennen-palautusta")
            if backup is None:
                raise OSError(f"Tiedostosta {original.name} ei saatu varmuuskopiota.")
        if not _atomic_write(original, text, _LOCK_ATTEMPTS):
            return False, backup
        _pending.pop(_key(original), None)
    try:
        copy.unlink()
    except OSError:
        # Käytetty kopio ei saa jäädä tarjolle: myöhemmin se palauttaisi
        # vanhan sisällön uudemman päälle.
        discard_emergency_copy(copy)
    return True, backup


def discard_emergency_copy(copy: Path) -> Path:
    """Siirrä hätäkopio sivuun (``<nimi>.hylatty-<aika>.json``), ettei sitä
    tarjota uudelleen. Ei poisteta: käyttäjän tietoja ei hävitetä."""
    stem, _, rest = copy.name.partition(f".{EMERGENCY_LABEL}-")
    target = _free_name(copy.with_name(stem + Path(rest).suffix), "hylatty")
    copy.rename(target)
    return target


@dataclass
class ReadResult:
    #: Jäsennetty sisältö, tai None jos tiedostoa ei ole tai se ei kelpaa.
    data: Any = None
    #: True jos tiedosto on olemassa mutta sitä ei voitu käyttää.
    broken: bool = False
    #: Varmuuskopio rikkinäisestä tiedostosta (jos sellainen tehtiin).
    backup: Path | None = None

    @property
    def save_blocked(self) -> bool:
        """Tiedosto on olemassa, mutta siitä ei saatu varmuuskopiota —
        sen päälle ei saa kirjoittaa, ettei alkuperäinen sisältö katoa."""
        return self.broken and self.backup is None


def keep_copy(path: Path, what: str, problem: str) -> Path | None:
    """Ota tiedostosta varmuuskopio ennen kuin osa sen sisällöstä korvataan
    oletuksilla (tiedosto on jäsennettävä, mutta jokin sen kohta ei kelpaa).
    Palauttaa varmuuskopion polun tai None jos kopiota ei saatu."""
    try:
        backup = _backup(path, path.read_bytes())
    except OSError:
        backup = None
    if backup is not None:
        warn(f"{what} ({path.name}): {problem}. Alkuperäinen on tallessa "
             f"tiedostossa {backup.name}.")
    return backup


def _backup(path: Path, content: bytes, label: str = "rikki") -> Path | None:
    """Tallenna rikkinäisen tiedoston (tai ``label``-nimisen muun version)
    sisältö talteen. Sama sisältö tallennetaan vain kerran, vaikka tiedosto
    luettaisiin monta kertaa."""
    for old in sorted(path.parent.glob(f"{path.stem}.{label}-*{path.suffix}")):
        try:
            if old.read_bytes() == content:
                return old
        except OSError:
            continue
    target = _free_name(path, label)
    try:
        target.write_bytes(content)
    except OSError:
        return None
    return target


def _parse(content: bytes, expected: type) -> Any:
    """Jäsennetty sisältö, tai None jos se ei kelpaa."""
    try:
        data = json.loads(content.decode("utf-8-sig"))
    except (ValueError, RecursionError):        # myös UnicodeDecodeError, JSONDecodeError
        return None
    return data if isinstance(data, expected) else None


def read_json(path: Path, expected: type, what: str) -> ReadResult:
    """Lue JSON-tiedosto. ``expected`` on juuritason tyyppi (dict/list).

    UTF-8 BOM hyväksytään (Muistio tallentaa sellaisen). Jos tiedosto on
    olemassa mutta lukukelvoton, siitä tehdään varmuuskopio ja kirjataan
    huomautus; kutsuja jatkaa oletusarvoilla.
    """
    with _write_lock:
        pending = _pending.get(_key(path))
    if pending is not None:
        # Lukituksen takia levylle kirjoittamatta jäänyt sisältö on
        # tiedoston ajantasainen versio (ks. write_text_atomic).
        return ReadResult(data=_parse(pending.encode("utf-8"), expected))
    if not path.exists():
        return ReadResult()
    try:
        content = path.read_bytes()
    except OSError as exc:
        warn(
            f"{what} ({path.name}) ei voitu lukea: {exc.strerror or exc}. "
            f"Tiedostoon ei kirjoiteta ennen kuin se on luettavissa — "
            f"muutokset eivät tallennu tämän käynnistyksen aikana."
        )
        return ReadResult(broken=True)
    try:
        data = json.loads(content.decode("utf-8-sig"))
        problem = None if isinstance(data, expected) else (
            f"juuritason pitäisi olla {'olio {…}' if expected is dict else 'lista […]'}"
        )
    except UnicodeDecodeError:
        problem = "merkistö ei ole UTF-8"
    except json.JSONDecodeError as exc:
        problem = f"JSON-virhe rivillä {exc.lineno}, sarakkeessa {exc.colno}: {exc.msg}"
    except (ValueError, RecursionError) as exc:
        # ValueError: yli 4300-numeroinen kokonaisluku (Pythonin raja);
        # RecursionError: kymmeniätuhansia sisäkkäisiä listoja.
        problem = f"JSON-tiedostoa ei voitu jäsentää ({exc.__class__.__name__})"
    if problem is None:
        return ReadResult(data=data)

    backup = _backup(path, content)
    if backup is None:
        warn(
            f"{what} ({path.name}) on rikki ({problem}), eikä siitä saatu "
            f"varmuuskopiota. Tiedostoon ei kirjoiteta ennen kuin se on "
            f"korjattu — muutokset eivät tallennu tämän käynnistyksen aikana."
        )
    else:
        warn(
            f"{what} ({path.name}) on rikki ({problem}). Alkuperäinen on "
            f"tallessa tiedostossa {backup.name}; ohjelma jatkaa ilman sen "
            f"sisältöä. Korjaa virhe varmuuskopioon ja palauta se nimelle "
            f"{path.name}, kun ohjelma on suljettu."
        )
    return ReadResult(broken=True, backup=backup)
