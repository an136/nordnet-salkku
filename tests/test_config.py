"""Asetusten pysyvyys: ajonaikainen --offline ei saa jäädä levylle."""

from __future__ import annotations

import json

import pytest

from salkku import config
from salkku.config import RUNTIME_ONLY_FIELDS, Settings


@pytest.fixture
def eristetty(tmp_path, monkeypatch):
    """Ohjaa Settings.save()/load() väliaikaiseen tiedostoon."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "settings.json")
    return tmp_path / "settings.json"


def test_komentorivin_offline_ei_tallennu_levylle(eristetty):
    """Oikea bugi: --offline kirjoitettiin settings.offlineen, ja mikä tahansa
    käyttöliittymän tallennus (esim. välilehden vaihto) teki siitä pysyvän —
    ohjelma jäi hiljaa offline-tilaan ilman lippuakin."""
    s = Settings()
    s.offline_override = True             # kuten cli.main() tekee
    assert s.is_offline is True
    s.save()

    raw = json.loads(eristetty.read_text(encoding="utf-8"))
    assert "offline_override" not in raw
    assert raw["offline"] is False

    uudelleen = Settings.load()
    assert uudelleen.is_offline is False   # lippu ei jäänyt voimaan


def test_pysyva_offline_asetus_sailyy(eristetty):
    """Käyttäjän oma pysyvä valinta tallentuu edelleen normaalisti."""
    s = Settings()
    s.offline = True
    s.save()
    assert Settings.load().is_offline is True


def test_ajonaikaista_kenttaa_ei_lueta_levylta(eristetty):
    """Vaikka kenttä olisi jotenkin päätynyt tiedostoon, sitä ei oteta
    käyttöön — muuten vika palaisi vanhan settings.jsonin kautta."""
    eristetty.write_text(json.dumps({"offline_override": True}), encoding="utf-8")
    assert Settings.load().is_offline is False


def test_load_ei_kirjoita_tiedostoa_uudestaan_joka_kerta(eristetty):
    """RUNTIME_ONLY_FIELDS on rajattava pois myös load()in
    'puuttuuko kenttiä' -vertailusta, muuten save() laukeaisi joka
    käynnistyksellä ja settings.json kirjoitettaisiin turhaan uudelleen."""
    assert RUNTIME_ONLY_FIELDS                      # suoja tyhjältä joukolta
    Settings().save()
    ennen = eristetty.stat().st_mtime_ns
    Settings.load()
    assert eristetty.stat().st_mtime_ns == ennen


# ------------------------------------------------------------ vientien sijainti


def test_vanha_csv_path_pudotetaan_asetuksista(eristetty):
    """csv_path poistettiin (se osoitti ohjelmakansioon ja sekoitti
    SALKKU_DATA_DIR:llä valittuun esimerkkisalkkuun juureen jääneen oman
    viennin). Vanha settings.json latautuu silti, ja kenttä siivoutuu pois."""
    eristetty.write_text(json.dumps({
        "csv_path": "transactions-and-notes-export.csv",
        "offline": True,
    }), encoding="utf-8")
    s = Settings.load()
    assert s.offline is True
    assert not hasattr(s, "csv_path")
    assert "csv_path" not in json.loads(eristetty.read_text(encoding="utf-8"))


def test_tuontikansio_luetaan_luonnollisessa_jarjestyksessa(eristetty, monkeypatch):
    from salkku import importdir
    from salkku import service as service_mod

    tuonti = eristetty.parent / "import"
    tuonti.mkdir()
    for nimi in ("vienti10.csv", "vienti2.csv", "vienti1.csv"):
        (tuonti / nimi).write_text("", encoding="utf-8")
    monkeypatch.setattr(importdir, "IMPORT_DIR", tuonti)
    palvelu = service_mod.PortfolioService.__new__(service_mod.PortfolioService)
    palvelu.settings = Settings()
    assert [p.name for p in palvelu.import_sources()] == [
        "vienti1.csv", "vienti2.csv", "vienti10.csv"]


def test_salkku_lukee_vain_oman_datakansionsa(portfolio):
    """Jokainen luettu vienti on valitussa datakansiossa — esimerkkisalkkuun
    (tai SALKKU_DATA_DIR:n salkkuun) ei tule vientejä muualta."""
    service, _result = portfolio
    data = config.DATA_DIR.resolve()
    lahteet = service.import_sources()
    assert lahteet
    for p in lahteet:
        assert data in p.resolve().parents, p


def test_esimerkkisalkku_on_valmiiksi_offline(tmp_path):
    """Esimerkin oikeat tickerit keksityillä kursseilla: verkkohaku sotkisi
    luvut, joten offline ei saa jäädä --offline-lipun muistamisen varaan."""
    from salkku import sample

    sample.write(tmp_path)
    raw = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert raw["offline"] is True


def test_virheikkuna_nayttaa_koko_viestin_kun_vienti_puuttuu(eristetty, monkeypatch):
    """Oikea bugi: virheikkuna näytti vain jäljityksen viimeisen rivin, eli
    pelkän "Tuo vienti painikkeesta…" — ei sitä, mikä oli vialla eikä kansiota."""
    from salkku import importdir
    from salkku import service as service_mod
    from salkku.ui.mainwindow import error_text

    tuonti = eristetty.parent / "import"
    monkeypatch.setattr(importdir, "IMPORT_DIR", tuonti)
    palvelu = service_mod.PortfolioService.__new__(service_mod.PortfolioService)
    palvelu.settings = Settings()
    with pytest.raises(FileNotFoundError) as info:
        palvelu.load()
    teksti = error_text(info.value)
    assert "Tapahtumavientiä ei löydy" in teksti
    assert str(tuonti) in teksti
    assert "Tuo vienti" in teksti


def test_odottamattomaan_virheeseen_liitetaan_tyyppi():
    from salkku.ui.mainwindow import error_text

    assert error_text(KeyError("NOKIA.HE")) == "KeyError: 'NOKIA.HE'"
    assert error_text(RuntimeError()) == "RuntimeError"
