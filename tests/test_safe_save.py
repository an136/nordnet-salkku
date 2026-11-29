"""Turvallinen tallennus: väliaikaistiedostot, lukittu kohde, hätäkopio
ja yksi ohjelma kerrallaan."""

from __future__ import annotations

import json
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from fakes import click_dialog_buttons

from salkku import config, instance, storage
from salkku import journal as journal_mod
from salkku.config import Settings
from salkku.journal import Entry, Journal


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def lukko(monkeypatch):
    """os.replace epäonnistuu lukittuun kohteeseen, kunnes lukko avataan."""
    locked: set = set()
    real = storage.os.replace

    def replace(src, dst):
        if storage._key(dst) in locked:
            raise PermissionError(13, "lukittu")
        return real(src, dst)

    monkeypatch.setattr(storage.os, "replace", replace)
    monkeypatch.setattr(storage.time, "sleep", lambda s: None)
    return locked


def test_lukittua_kohdetta_ei_kirjoiteta_suoraan(tmp_path, lukko):
    target = tmp_path / "journal.json"
    target.write_text("[1]", encoding="utf-8")
    lukko.add(storage._key(target))

    assert storage.write_json(target, [1, 2]) is False

    assert target.read_text(encoding="utf-8") == "[1]"      # lukkoa kunnioitettiin
    assert storage.pending_names() == ["journal.json"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["journal.json"]
    (msg,) = storage.drain_warnings()
    assert "lukitsema" in msg and "muistissa" in msg


def test_odottava_tallennus_luetaan_ja_kirjoitetaan_lukon_vapauduttua(tmp_path, lukko):
    """Lataus lukee omat tapahtumat joka kerta uudelleen: odottava sisältö
    on tiedoston ajantasainen versio, ei levyllä oleva vanha."""
    target = tmp_path / "journal.json"
    target.write_text("[]", encoding="utf-8")
    lukko.add(storage._key(target))
    storage.write_json(target, [1])
    storage.write_json(target, [1, 2])                    # viimeisin voittaa

    assert storage.read_json(target, list, "Omat tapahtumat").data == [1, 2]
    assert storage.retry_pending() == ["journal.json"]    # yhä lukittu

    lukko.clear()
    assert storage.retry_pending(block=False) == []
    assert json.loads(target.read_text(encoding="utf-8")) == [1, 2]
    assert not storage.has_pending()


def test_onnistunut_tallennus_poistaa_odotuksen(tmp_path, lukko):
    target = tmp_path / "x.json"
    lukko.add(storage._key(target))
    storage.write_json(target, [1])
    lukko.clear()
    assert storage.write_json(target, [2]) is True
    assert not storage.has_pending()
    assert json.loads(target.read_text(encoding="utf-8")) == [2]


def test_muu_virhe_nostetaan(tmp_path, monkeypatch):
    """Vain lukko (PermissionError) jää odottamaan; esim. täysi levy on
    virhe, josta kerrotaan heti."""
    def full(src, dst):
        raise OSError(28, "levy täynnä")

    monkeypatch.setattr(storage.os, "replace", full)
    with pytest.raises(OSError):
        storage.write_json(tmp_path / "x.json", [1])
    assert not storage.has_pending()
    assert list(tmp_path.glob("*.tmp")) == []


def test_omat_tapahtumat_sailyvat_lukitussa_tiedostossa(tmp_path, lukko):
    path = tmp_path / "journal.json"
    path.write_text("[]", encoding="utf-8")
    j = Journal.load(path)
    lukko.add(storage._key(path))
    j._write([])                     # ei poikkeusta
    assert storage.has_pending()
    assert Journal.load(path).entries == []


def test_hatakopio_ja_palautus(tmp_path, lukko):
    target = tmp_path / "journal.json"
    target.write_text("[1]", encoding="utf-8")
    lukko.add(storage._key(target))
    storage.write_json(target, [1, 2, 3])

    written, failed = storage.write_emergency_copies()
    assert failed == []
    (copy,) = written
    assert copy.name.startswith("journal.tallentamaton-") and copy.suffix == ".json"
    assert json.loads(copy.read_text(encoding="utf-8")) == [1, 2, 3]
    assert not storage.has_pending()
    assert storage.find_emergency_copies(tmp_path) == [(copy, target)]

    # Yhä lukittu: mitään ei muuteta, kopio säilyy eikä jää muistiin.
    ok, _ = storage.restore_emergency_copy(copy, target)
    assert not ok and copy.exists() and not storage.has_pending()
    assert target.read_text(encoding="utf-8") == "[1]"

    lukko.clear()
    ok, backup = storage.restore_emergency_copy(copy, target)
    assert ok and not copy.exists()
    assert json.loads(target.read_text(encoding="utf-8")) == [1, 2, 3]
    assert backup.name.startswith("journal.ennen-palautusta-")
    assert backup.read_text(encoding="utf-8") == "[1]"
    assert storage.find_emergency_copies(tmp_path) == []


def test_rikkinaista_hatakopiota_ei_oteta_kayttoon(tmp_path):
    target = tmp_path / "journal.json"
    target.write_text("[1]", encoding="utf-8")
    copy = tmp_path / "journal.tallentamaton-20261122-120000.json"
    copy.write_text("[1, 2", encoding="utf-8")
    with pytest.raises(ValueError):
        storage.restore_emergency_copy(copy, target)
    assert target.read_text(encoding="utf-8") == "[1]" and copy.exists()


def test_hylatty_hatakopio_ei_katoa(tmp_path):
    copy = tmp_path / "settings.tallentamaton-20261122-120000.json"
    copy.write_text("{}", encoding="utf-8")
    moved = storage.discard_emergency_copy(copy)
    assert moved.exists() and moved.name.startswith("settings.hylatty-")
    assert storage.find_emergency_copies(tmp_path) == []


def test_vain_yksi_salkku_kerrallaan(tmp_path):
    assert instance.acquire(tmp_path)
    try:
        import subprocess
        import sys
        code = ("import sys; from pathlib import Path; from salkku import instance; "
                f"sys.exit(0 if instance.acquire(Path({str(tmp_path)!r})) else 3)")
        other = subprocess.run([sys.executable, "-c", code], capture_output=True)
        assert other.returncode == 3, other.stderr
    finally:
        instance.release()
    other = subprocess.run([sys.executable, "-c", code], capture_output=True)
    assert other.returncode == 0, other.stderr


def test_sulku_kysyy_ja_kirjoittaa_hatakopion(tmp_path, lukko, monkeypatch, qapp):
    from PySide6.QtWidgets import QMessageBox

    from salkku.ui import recovery

    target = tmp_path / "journal.json"
    lukko.add(storage._key(target))
    storage.write_json(target, [7])
    storage.drain_warnings()

    click_dialog_buttons(monkeypatch, "Yritä uudelleen", "Peruuta")
    assert recovery.confirm_close(None) is False          # peruttiin
    assert storage.has_pending()

    click_dialog_buttons(monkeypatch, "Lopeta tallentamatta")
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    assert recovery.confirm_close(None) is True
    assert not storage.has_pending()
    (copy,) = tmp_path.glob("journal.tallentamaton-*.json")
    assert json.loads(copy.read_text(encoding="utf-8")) == [7]


def test_valiaikaistiedoston_nimi_on_joka_kerta_uusi(tmp_path, monkeypatch):
    """Kaksi samaan aikaan tallentavaa Salkkua eivät jaa väliaikaistiedostoa."""
    target = tmp_path / "instruments.json"
    sources = []
    real = storage.os.replace

    def spy(src, dst):
        sources.append(str(src))
        real(src, dst)

    monkeypatch.setattr(storage.os, "replace", spy)
    storage.write_json(target, [1])
    storage.write_json(target, [2])

    assert len(set(sources)) == 2
    assert all(s.endswith(".tmp") for s in sources)
    assert list(tmp_path.glob("*.tmp")) == []


def test_vanhat_valiaikaistiedostot_siivotaan(tmp_path):
    target = tmp_path / "journal.json"
    old = time.time() - storage.STALE_TMP_AGE - 60
    vanha = tmp_path / "journal.json.abc123.tmp"
    kiintea = tmp_path / "journal.json.tmp"
    tuore = tmp_path / "journal.json.def456.tmp"          # toisen ikkunan kesken
    muu = tmp_path / "instruments.json.ghi789.tmp"
    for p in (vanha, kiintea, tuore, muu):
        p.write_text("x", encoding="utf-8")
    for p in (vanha, kiintea, muu):
        os.utime(p, (old, old))

    storage.write_json(target, [1])

    assert not vanha.exists() and not kiintea.exists()
    assert tuore.exists() and muu.exists()


def test_epaonnistunut_tallennus_ei_jata_kirjausta_muistiin(tmp_path, monkeypatch):
    j = Journal(path=tmp_path / "journal.json")
    j.add(Entry(date="2026-10-01", kind="DEPOSIT", amount=500.0, id="a"))

    def locked(*a, **k):
        raise PermissionError("OneDrive lukitsee tiedoston")

    monkeypatch.setattr(journal_mod, "write_json", locked)
    with pytest.raises(OSError):
        j.add(Entry(date="2026-10-02", kind="DEPOSIT", amount=200.0, id="b"))
    assert [e.id for e in j.entries] == ["a"]
    with pytest.raises(OSError):
        j.remove("a")
    assert [e.id for e in j.entries] == ["a"]
    with pytest.raises(OSError):
        j.replace(Entry(date="2026-10-01", kind="DEPOSIT", amount=1.0, id="a"))
    assert j.entries[0].amount == 500.0
    monkeypatch.undo()
    assert [e.id for e in Journal.load(tmp_path / "journal.json").entries] == ["a"]


def test_asetusten_tallennusvirhe_ei_kaada_vaan_kerrotaan(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "settings.json")

    def lukittu(path, data):
        raise PermissionError(13, "Käyttö estetty")

    monkeypatch.setattr(config, "write_json", lukittu)
    Settings().save()                                   # ei poikkeusta
    Settings.load()                                     # eikä käynnistyksessä
    warnings = storage.drain_warnings()
    assert any("ei voitu tallentaa" in w for w in warnings)


# ------------------------------------------- hätäkopioiden tarjous käynnistyksessä

@pytest.fixture
def tarjous(tmp_path, monkeypatch, qapp):
    """Hätäkopiotarjouksen ikkunat ilman käyttäjää: ``valitse(nappi, varma)``
    asettaa vastaukset ja palauttaa listan näytetyistä ilmoituksista
    [(laji, teksti)]. Kysymysikkunoiden tekstit: ``valitse.dialogs``."""
    from PySide6.QtWidgets import QMessageBox

    from salkku.ui import recovery

    shown: list[tuple[str, str]] = []

    def valitse(nappi: str, varma: bool = True):
        valitse.dialogs = click_dialog_buttons(monkeypatch, nappi)
        answer = QMessageBox.StandardButton.Yes if varma else QMessageBox.StandardButton.No
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: answer)
        for kind in ("information", "warning"):
            monkeypatch.setattr(QMessageBox, kind,
                                lambda _p, _t, text, k=kind: shown.append((k, text)))
        recovery.offer_emergency_copies(tmp_path)
        return shown

    return valitse


def _kopiot(tmp_path):
    """journal.json ([1]) ja siitä kaksi hätäkopiota: vanhempi [1, 2] ja
    uudempi [1, 2, 3] (aikaleima nimessä)."""
    target = tmp_path / "journal.json"
    target.write_text("[1]", encoding="utf-8")
    old = tmp_path / "journal.tallentamaton-20261122-110000.json"
    new = tmp_path / "journal.tallentamaton-20261122-120000.json"
    old.write_text("[1, 2]", encoding="utf-8")
    new.write_text("[1, 2, 3]", encoding="utf-8")
    # Kopiot on kirjoitettu alkuperäisen viimeisen tallennuksen jälkeen.
    t0 = time.time() - 3600
    for i, f in enumerate((target, old, new)):
        os.utime(f, (t0 + 10 * i, t0 + 10 * i))
    return target, old, new


def test_kayttoonotto_palauttaa_uusimman_ja_siirtaa_vanhemman_sivuun(tmp_path, tarjous):
    target, old, new = _kopiot(tmp_path)
    shown = tarjous("Ota käyttöön")
    assert json.loads(target.read_text(encoding="utf-8")) == [1, 2, 3]
    assert not old.exists() and not new.exists()
    assert storage.find_emergency_copies(tmp_path) == []
    # Mitään ei poistettu: edellinen versio ja vanhempi kopio ovat tallessa.
    (backup,) = tmp_path.glob("journal.ennen-palautusta-*.json")
    assert backup.read_text(encoding="utf-8") == "[1]"
    (discarded,) = tmp_path.glob("journal.hylatty-*.json")
    assert discarded.read_text(encoding="utf-8") == "[1, 2]"
    ((kind, text),) = shown
    assert kind == "information"
    assert "journal.json" in text and new.name in text and backup.name in text


def test_ei_nyt_jattaa_kaiken_ennalleen(tmp_path, tarjous):
    target, old, new = _kopiot(tmp_path)
    assert tarjous("Ei nyt") == []
    # Kysymys kertoo, että tallentuva tiedosto vanhentaa kopion.
    (question,) = tarjous.dialogs
    assert "Ei nyt" in question and "hylatty" in question
    assert target.read_text(encoding="utf-8") == "[1]"
    assert storage.find_emergency_copies(tmp_path) == [(old, target), (new, target)]


def test_hylkays_siirtaa_kopiot_sivuun_poistamatta(tmp_path, tarjous):
    target, _old, _new = _kopiot(tmp_path)
    tarjous("Hylkää")
    assert target.read_text(encoding="utf-8") == "[1]"
    assert storage.find_emergency_copies(tmp_path) == []
    contents = sorted(p.read_text(encoding="utf-8")
                      for p in tmp_path.glob("journal.hylatty-*.json"))
    assert contents == ["[1, 2, 3]", "[1, 2]"]


def test_hylkayksen_peruminen_ei_muuta_mitaan(tmp_path, tarjous):
    target, old, new = _kopiot(tmp_path)
    tarjous("Hylkää", varma=False)
    assert storage.find_emergency_copies(tmp_path) == [(old, target), (new, target)]


def test_rikkinainen_kopio_kerrotaan_eika_oteta_kayttoon(tmp_path, tarjous):
    target = tmp_path / "journal.json"
    target.write_text("[1]", encoding="utf-8")
    copy = tmp_path / "journal.tallentamaton-20261122-120000.json"
    copy.write_text("[1, 2", encoding="utf-8")
    ((kind, text),) = tarjous("Ota käyttöön")
    assert kind == "warning" and copy.name in text
    assert target.read_text(encoding="utf-8") == "[1]" and copy.exists()


def test_rikkinaisen_uusimman_sijaan_otetaan_ehja_vanhempi(tmp_path, tarjous):
    """Uusin kopio katkesi kesken: vanhempi ehjä otetaan käyttöön, eikä
    rikkinäinen jää estämään palautusta joka käynnistyksellä."""
    target, old, new = _kopiot(tmp_path)
    new.write_text("[1, 2, 3", encoding="utf-8")
    ((kind, text),) = tarjous("Ota käyttöön")
    assert json.loads(target.read_text(encoding="utf-8")) == [1, 2]
    assert kind == "warning" and new.name in text and old.name in text
    assert storage.find_emergency_copies(tmp_path) == []
    (discarded,) = tmp_path.glob("journal.hylatty-*.json")
    assert discarded.read_text(encoding="utf-8") == "[1, 2, 3"     # ei poistettu


def test_palautus_ei_koske_pisteellisen_nimen_kopioihin(tmp_path, tarjous, lukko):
    """``x.json``in palautus ei siirrä sivuun ``x.y.json``in kopioita, vaikka
    niiden nimi alkaa samalla ``x.``-alulla. ``x.y.json`` on lukittu, joten
    sen kopiot jäävät odottamaan seuraavaa käynnistystä — molemmat."""
    target, _old, _new = _kopiot(tmp_path)
    other = tmp_path / "journal.vanha.json"
    other.write_text("[9]", encoding="utf-8")
    other_old = tmp_path / "journal.vanha.tallentamaton-20261122-100000.json"
    other_new = tmp_path / "journal.vanha.tallentamaton-20261122-130000.json"
    other_old.write_text("[9, 1]", encoding="utf-8")
    other_new.write_text("[9, 1, 2]", encoding="utf-8")
    lukko.add(storage._key(other))
    tarjous("Ota käyttöön")
    assert json.loads(target.read_text(encoding="utf-8")) == [1, 2, 3]
    assert other.read_text(encoding="utf-8") == "[9]"
    assert storage.find_emergency_copies(tmp_path) == [(other_old, other),
                                                       (other_new, other)]


def test_tallennusta_vanhempaa_kopiota_ei_palauteta(tmp_path, tarjous):
    """"Ei nyt" ja työ jatkui: alkuperäinen tallentui kopioiden jälkeen.
    Kopiot korvaisivat uudemmat muutokset, joten niitä ei palauteta; ne
    siirretään sivuun, ettei niitä tarjota enää."""
    target, old, new = _kopiot(tmp_path)
    target.write_text("[1, 2, 3, 4]", encoding="utf-8")       # uusin tallennus
    ((kind, text),) = tarjous("Ota käyttöön")
    assert tarjous.dialogs == []                 # ei kysytä: ei voi ottaa käyttöön
    assert target.read_text(encoding="utf-8") == "[1, 2, 3, 4]"
    assert kind == "information" and new.name in text and old.name in text
    assert storage.find_emergency_copies(tmp_path) == []
    assert sorted(p.read_text(encoding="utf-8")
                  for p in tmp_path.glob("journal.hylatty-*.json")) == ["[1, 2, 3]", "[1, 2]"]
    assert not list(tmp_path.glob("journal.ennen-palautusta-*.json"))


def test_rikkinaisen_jalkeen_ei_palauteta_tallennusta_vanhempaa(tmp_path, tarjous):
    """Uusin kopio on rikki ja vanhempi on alkuperäistä vanhempi: kumpaakaan
    ei oteta käyttöön, eikä alkuperäistä muuteta."""
    target, old, new = _kopiot(tmp_path)
    new.write_text("[1, 2, 3", encoding="utf-8")
    t_new = new.stat().st_mtime
    os.utime(target, (t_new - 1, t_new - 1))            # tallennettu ennen uusinta
    os.utime(old, (t_new - 2, t_new - 2))               # ...mutta vanhemman jälkeen
    ((kind, text),) = tarjous("Ota käyttöön")
    assert target.read_text(encoding="utf-8") == "[1]"
    assert kind == "warning" and "rikki" in text
    # Vanhentunut kopio kerrottiin jo kysymyksessä eikä sitä tarjottu.
    (question,) = tarjous.dialogs
    assert old.name in question.split("Ei nyt:")[1]
    assert storage.find_emergency_copies(tmp_path) == [(new, target)]


def test_saman_sekunnin_kopiot_jarjestyvat_numeron_mukaan(tmp_path):
    """``…-120000-2.json`` on kirjoitettu ``…-120000.json``in jälkeen, vaikka
    nimi lajittuu ennen sitä."""
    target = tmp_path / "journal.json"
    names = ["journal.tallentamaton-20261122-120000-2.json",
             "journal.tallentamaton-20261122-120000.json",
             "journal.tallentamaton-20261122-115959.json",
             "journal.tallentamaton-20261122-120000-10.json"]
    for n in names:
        (tmp_path / n).write_text("[]", encoding="utf-8")
    order = [c.name for c, o in storage.find_emergency_copies(tmp_path)]
    assert order == [names[2], names[1], names[0], names[3]]
    assert {o for _c, o in storage.find_emergency_copies(tmp_path)} == {target}


def test_vanhentunutta_kopiota_ei_palauteta_suoraankaan(tmp_path):
    """Suojaus on tallennuskerroksessa: myös suora kutsu kieltäytyy, eikä
    mitään muuteta (ei edes varmuuskopiota)."""
    target, _old, new = _kopiot(tmp_path)
    target.write_text("[1, 2, 3, 4]", encoding="utf-8")
    with pytest.raises(storage.SupersededCopyError):
        storage.restore_emergency_copy(new, target)
    assert target.read_text(encoding="utf-8") == "[1, 2, 3, 4]" and new.exists()
    assert not list(tmp_path.glob("journal.ennen-palautusta-*.json"))


def test_siirtovirhetta_ei_vaiteta_siirroksi(tmp_path, tarjous, monkeypatch):
    """Jos vanhentunutta kopiota ei saada sivuun, ilmoitus sanoo sen eikä
    väitä kopiota tallessa olevaksi; kopio jää tarjolle."""
    target, old, new = _kopiot(tmp_path)
    target.write_text("[1, 2, 3, 4]", encoding="utf-8")

    def lukittu(copy):
        raise PermissionError(13, "lukittu")

    monkeypatch.setattr(storage, "discard_emergency_copy", lukittu)
    ((kind, text),) = tarjous("Ota käyttöön")
    assert "ei saatu siirrettyä" in text and "Tallessa" not in text
    assert storage.find_emergency_copies(tmp_path) == [(old, target), (new, target)]


def test_lukittu_alkuperainen_sailyttaa_kopion(tmp_path, tarjous, lukko):
    target, _old, new = _kopiot(tmp_path)
    lukko.add(storage._key(target))
    ((kind, text),) = tarjous("Ota käyttöön")
    assert kind == "warning" and "lukittu" in text
    assert target.read_text(encoding="utf-8") == "[1]"
    assert new.exists()


def test_palautus_ei_ylikirjoita_ilman_varmuuskopiota(tmp_path, monkeypatch):
    """Jos nykyisestä tiedostosta ei saada varmuuskopiota, hätäkopiota ei
    kirjoiteta sen päälle: muuten nykyinen sisältö katoaisi."""
    target, _old, new = _kopiot(tmp_path)
    monkeypatch.setattr(storage, "_backup", lambda *a, **k: None)
    with pytest.raises(OSError):
        storage.restore_emergency_copy(new, target)
    assert target.read_text(encoding="utf-8") == "[1]" and new.exists()
