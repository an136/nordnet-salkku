"""Omien tiedostojen (instrumentit, asetukset, omat tapahtumat) luku:
kelvottomat rivit ja kentät merkitään, eivätkä ne kaada latausta."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, timedelta

import pytest

from salkku import config, storage
from salkku.config import Settings
from salkku.instruments import Registry
from salkku.journal import Entry, Journal, JournalUnavailable
from salkku.models import Kind


def _backups(path):
    return sorted(path.parent.glob(f"{path.stem}.rikki-*{path.suffix}"))


def test_instrumenttirivi_ilman_nimea_ei_kaada_latausta(tmp_path):
    path = tmp_path / "instruments.json"
    path.write_text(json.dumps([
        {"key": "XX0000000001", "ticker": "ABC"},                 # nimi puuttuu
        {"key": "XX0000000002", "name": "B", "ticker": 123},      # väärä tyyppi
        {"key": "XX0000000003", "name": "C", "currency": None},
        {"name": "ilman avainta"},
        "ei olio",
        {"key": "XX0000000004", "name": "D", "ticker": "DDD.HE", "source": "yahoo"},
    ]), encoding="utf-8")
    reg = Registry.load(path)
    assert reg.get("XX0000000001").name == "XX0000000001"
    assert reg.get("XX0000000001").ticker == "ABC"
    assert reg.get("XX0000000002").ticker is None
    assert reg.get("XX0000000003").currency == "EUR"
    assert reg.get("XX0000000004").ticker == "DDD.HE"
    # Alkuperäinen talteen ennen kuin korjattu versio tallennetaan päälle.
    assert len(_backups(path)) == 1
    assert not reg.save_blocked
    warnings = storage.drain_warnings()
    assert any("Instrumenttikartta" in w for w in warnings)


def test_ehja_instrumenttikartta_ei_tee_varmuuskopiota(tmp_path):
    path = tmp_path / "instruments.json"
    path.write_text(json.dumps([{"key": "XX0000000001", "name": "A", "ticker": "A.HE"}]),
                    encoding="utf-8")
    Registry.load(path)
    assert _backups(path) == []
    assert storage.drain_warnings() == []


@pytest.mark.parametrize("row", [
    {"date": "2026-13-01", "kind": "DEPOSIT", "amount": 100},
    {"date": "", "kind": "DEPOSIT", "amount": 100},
    {"date": "2026-01-02", "kind": "BUY", "qty": "5", "price": 10},
    {"date": "2026-01-02", "kind": "DEPOSIT", "amount": "100"},
    {"date": "2026-01-02", "kind": "BUY", "qty": True, "price": 10},
    {"date": "2026-01-02", "kind": "DEPOSIT", "amount": 1, "note": 5},
    # Toinen katselmointikierros:
    {"date": "2026-01-02", "kind": "BUY", "qty": float("inf"), "price": 0},
    {"date": "2026-01-02", "kind": "BUY", "qty": 10 ** 400, "price": 1},
    {"date": "20261002", "kind": "DEPOSIT", "amount": 100},
    {"date": "2026-W40-5", "kind": "DEPOSIT", "amount": 100},
    {"date": "2026-01-02", "kind": "BUY", "qty": 1e200, "price": 1e200},
    {"date": "2026-01-02", "kind": "BUY", "qty": 10 ** 300, "price": 1},
    {"date": "2026-01-02", "kind": "DEPOSIT", "Amount": 500},       # tuntematon kenttä
    {"date": "2026-01-02", "kind": "SEC_IN", "security": "X", "qty": 1},
    {"date": "2026-01-02", "kind": "buy", "security": "X", "qty": 1, "price": 1},
])
def test_kelvoton_kirjaus_merkitaan_eika_kaada(tmp_path, row):
    path = tmp_path / "journal.json"
    good = {"date": "2026-01-03", "kind": "DEPOSIT", "amount": 50.0, "id": "a1"}
    path.write_text(json.dumps([good, row]), encoding="utf-8")
    j = Journal.load(path)
    assert j.broken                                   # ei tallenneta päälle
    assert [e.id for e in j.entries] == ["a1"]
    # Lataus ja taulukko eivät kaadu: ehjät kirjaukset ovat käytettävissä.
    assert [t.amount for t in j.transactions()] == [50.0]
    with pytest.raises(JournalUnavailable):
        j.add(j.entries[0])


def test_kelvoton_lauseke_asetuksissa_hylataan(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(config, "SETTINGS_PATH", path)
    path.write_text(json.dumps({"internal_flow_pattern": "MERKINT[ÄA"}), encoding="utf-8")
    s = Settings.load()
    assert s.internal_flow_pattern == Settings().internal_flow_pattern
    warnings = storage.drain_warnings()
    assert any("internal_flow_pattern" in w and "lauseke" in w for w in warnings)
    assert len(_backups(path)) == 1


def test_lahde_ja_avain_korjataan_ja_kaksoisavain_huomataan(tmp_path):
    path = tmp_path / "instruments.json"
    path.write_text(json.dumps([
        {"key": "XX0000000001", "name": "A", "ticker": "A.HE", "source": "Transactions "},
        {"key": "XX0000000002", "name": "B", "ticker": "B.HE", "source": "jahoo"},
        {"key": " XX0000000003 ", "name": "C"},
        {"key": "XX0000000004", "name": "D1"},
        {"key": "XX0000000004", "name": "D2"},
    ]), encoding="utf-8")
    reg = Registry.load(path)
    assert reg.get("XX0000000001").source == "transactions"
    # Kirjoitusvirhe ei kytke verkkokurssia päälle.
    assert reg.get("XX0000000002").resolved_source == "transactions"
    assert reg.get("XX0000000003").name == "C"
    assert reg.get("XX0000000004").name == "D2"
    assert len(_backups(path)) == 1
    text = " ".join(storage.drain_warnings())
    assert "useammin" in text and "source" in text and "key" in text


def test_ehja_lahde_ei_tee_huomautusta(tmp_path):
    path = tmp_path / "instruments.json"
    path.write_text(json.dumps([
        {"key": "XX0000000001", "name": "A", "ticker": "A.HE", "source": "nordnet"}]),
        encoding="utf-8")
    Registry.load(path)
    assert _backups(path) == []


@pytest.mark.parametrize("pattern", ["MERK|a{4294967296}", "(" * 1500 + "a" + ")" * 1500],
                         ids=["toistoylivuoto", "syva-sisakkaisyys"])
def test_lauseke_joka_ylivuotaa_hylataan(tmp_path, monkeypatch, pattern):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(config, "SETTINGS_PATH", path)
    path.write_text(json.dumps({"internal_flow_pattern": pattern}), encoding="utf-8")
    s = Settings.load()
    assert s.internal_flow_pattern == Settings().internal_flow_pattern


@pytest.mark.parametrize("content", ["[" + "9" * 5000 + "]", "[" * 100000 + "]" * 100000],
                         ids=["valtava-kokonaisluku", "syva-sisakkaisyys"])
def test_jasentamaton_json_otetaan_talteen(tmp_path, content):
    path = tmp_path / "journal.json"
    path.write_text(content, encoding="utf-8")
    j = Journal.load(path)
    assert j.broken
    assert len(_backups(path)) == 1


def test_syottoikkunan_paivaraja_sama_kuin_luettaessa():
    from salkku.journal import Entry
    assert Entry(date="2062-10-02", kind="DEPOSIT", amount=5).validate()
    assert Entry(date="2026-10-02", kind="DEPOSIT", amount=5).validate() is None


@pytest.mark.parametrize("day", ["9999-12-31", "0001-01-01", "2062-10-02", "1969-05-02"])
def test_valin_ulkopuolinen_paiva_luetaan_mutta_ei_laskentaan(tmp_path, day):
    """Aiempi versio salli minkä tahansa päivän: sellainen kirjaus ei saa
    lukita päiväkirjaa, vaan sen pitää olla korjattavissa ikkunassa."""
    path = tmp_path / "journal.json"
    good = {"date": "2026-01-03", "kind": "DEPOSIT", "amount": 50.0, "id": "a1"}
    odd = {"date": day, "kind": "DEPOSIT", "amount": 70.0, "id": "b2"}
    path.write_text(json.dumps([good, odd]), encoding="utf-8")
    j = Journal.load(path)
    assert not j.broken
    assert sorted(e.id for e in j.entries) == ["a1", "b2"]
    assert [t.amount for t in j.transactions()] == [50.0]
    assert any("sallitun välin" in w for w in storage.drain_warnings())
    j.remove("b2")                                    # korjattavissa
    assert [e["id"] for e in json.loads(path.read_text(encoding="utf-8"))] == ["a1"]


def test_kaksoistunniste_saa_oman_eika_lukitse(tmp_path):
    path = tmp_path / "journal.json"
    row = {"date": "2026-01-03", "kind": "DEPOSIT", "amount": 50.0, "id": "a1"}
    path.write_text(json.dumps([row, dict(row, amount=60.0)]), encoding="utf-8")
    j = Journal.load(path)
    assert not j.broken
    assert len({e.id for e in j.entries}) == 2
    j.remove("a1")
    assert len(j.entries) == 1


def test_instrumentin_tuntematon_kentta_ja_pieni_valuutta(tmp_path):
    path = tmp_path / "instruments.json"
    path.write_text(json.dumps([
        {"key": "XX0000000001", "name": "A", "Ticker": "AAPL"},
        {"key": "XX0000000002", "name": "B", "ticker": "B.ST", "currency": "sek"},
        {"key": "XX0000000003", "name": "C", "ticker": "C.HE", "currency": "euro"},
    ]), encoding="utf-8")
    reg = Registry.load(path)
    assert reg.get("XX0000000002").currency == "SEK"
    assert reg.get("XX0000000003").currency == "EUR"          # oletus
    assert len(_backups(path)) == 1
    assert "Ticker" in " ".join(storage.drain_warnings())


def test_dividends_with_luetaan_ja_tyhja_jaa_pois_tallennuksesta(tmp_path):
    path = tmp_path / "instruments.json"
    rows = [
        {"key": "XX0000000001", "name": "A", "ticker": "A.HE", "currency": "EUR",
         "source": "yahoo", "approximate": False, "note": ""},
        {"key": "XX0000000002", "name": "A bonus", "ticker": None, "currency": "EUR",
         "source": "transactions", "approximate": False, "note": "",
         "dividends_with": "XX0000000001"},
    ]
    path.write_text(json.dumps(rows), encoding="utf-8")
    reg = Registry.load(path)
    assert reg.dividend_key("XX0000000002") == "XX0000000001"
    assert reg.dividend_key("XX0000000001") == "XX0000000001"
    assert reg.dividend_name("XX0000000001") == "A"
    assert reg.dividend_name("XX0000000002") is None
    assert _backups(path) == [] and storage.drain_warnings() == []
    before = path.stat().st_mtime_ns
    reg.save()                         # sama sisältö: ei kirjoitusta
    assert path.stat().st_mtime_ns == before
    reg.items["XX0000000003"] = replace(reg.get("XX0000000001"), key="XX0000000003")
    reg.save()
    saved = {r["key"]: r for r in json.loads(path.read_text(encoding="utf-8"))}
    assert "dividends_with" not in saved["XX0000000001"]
    assert saved["XX0000000002"]["dividends_with"] == "XX0000000001"


@pytest.mark.parametrize("value", [123, None, "XX0000000001"])
def test_kelvoton_dividends_with_ohitetaan(tmp_path, value):
    path = tmp_path / "instruments.json"
    path.write_text(json.dumps([{"key": "XX0000000001", "name": "A",
                                 "dividends_with": value}]), encoding="utf-8")
    reg = Registry.load(path)                # oma avain kelpaa yhtä huonosti
    assert reg.dividend_key("XX0000000001") == "XX0000000001"
    assert "dividends_with" in " ".join(storage.drain_warnings())


def test_asetusten_tuntematon_kentta_ja_valit(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(config, "SETTINGS_PATH", path)
    path.write_text(json.dumps({"Benchmarks": {"^N225": "Nikkei"},
                                "refresh_overlap_days": 1000000,
                                "base_currency": "eur"}), encoding="utf-8")
    s = Settings.load()
    assert s.refresh_overlap_days == Settings().refresh_overlap_days
    assert s.base_currency == "EUR"
    text = " ".join(storage.drain_warnings())
    assert "Benchmarks" in text and "refresh_overlap_days" in text and "base_currency" in text
    backups = _backups(path)
    assert len(backups) == 1 and "Benchmarks" in backups[0].read_text(encoding="utf-8")


def test_vanhat_asetuskentat_eivat_huomauta(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(config, "SETTINGS_PATH", path)
    path.write_text(json.dumps({"kpi_day_benchmark": "^OMXHGI", "csv_path": "x"}),
                    encoding="utf-8")
    Settings.load()
    assert _backups(path) == []


def test_tulevaisuuteen_paivatty_kirjaus_hylataan():
    """Ennen: vuoden eteenpäin päivätty kirjaus (vuosiluvun kirjoitusvirhe)
    kelpasi ja siirsi koko salkun päivän tulevaisuuteen."""
    huomenna = (date.today() + timedelta(days=1)).isoformat()
    e = Entry(date=huomenna, kind="BUY", security="Nokia", qty=10, price=5.0)
    assert e.validate() is not None
    assert replace(e, date=date.today().isoformat()).validate() is None


def test_aiemmin_tallennettu_tuleva_kirjaus_ei_ole_laskennassa(tmp_path):
    """Aiemman version tallentama tuleva kirjaus luetaan (jotta sen voi
    korjata), mutta sitä ei viedä laskentaan."""
    path = tmp_path / "journal.json"
    tuleva = (date.today() + timedelta(days=300)).isoformat()
    path.write_text(json.dumps([
        {"date": tuleva, "kind": "BUY", "security": "Nokia", "qty": 10, "price": 5.0},
        {"date": "2025-01-02", "kind": "DEPOSIT", "amount": 100.0},
    ]), encoding="utf-8")
    journal = Journal.load(path)
    assert len(journal.entries) == 2 and journal.broken is None
    assert [t.kind for t in journal.transactions()] == [Kind.DEPOSIT]


def test_puuttuva_paivakortin_vertailu_saa_oletuksen(tmp_path, monkeypatch):
    """Ennen: suppea settings.json (esimerkkisalkun {"offline": true})
    tyhjensi Päivän muutos -kortin vertailuindeksin."""
    path = tmp_path / "settings.json"
    monkeypatch.setattr(config, "SETTINGS_PATH", path)
    path.write_text(json.dumps({"offline": True}), encoding="utf-8")
    assert Settings.load().kpi_day_benchmarks == Settings().kpi_day_benchmarks

    path.write_text(json.dumps({"kpi_day_benchmark": ""}), encoding="utf-8")
    assert Settings.load().kpi_day_benchmarks == []      # vanha "ei valintaa" säilyy
    path.write_text(json.dumps({"kpi_day_benchmark": "^GSPC"}), encoding="utf-8")
    assert Settings.load().kpi_day_benchmarks == ["^GSPC"]


def test_paivakirja_ei_tunne_kaksoiskirjaustarkistusta():
    """Kaksoiskirjauksen automaattinen tunnistus ja massapoisto poistettiin
    14.11.: väärä osuma olisi poistanut aidon kirjauksen."""
    assert not hasattr(Journal, "covered")
    assert not hasattr(Journal, "remove_covered")
