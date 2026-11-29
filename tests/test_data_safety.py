"""Käyttäjän data ei saa kadota: tuonti, rikkinäiset JSON-tiedostot, verkkokatko.

Jokainen testi vastaa katselmoinnissa löytynyttä oikeaa tapaa menettää
tietoja ilman varoitusta.
"""

from __future__ import annotations

import sys
import types
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from fakes import FullHistoryYahoo

from salkku import config, importdir, service, storage
from salkku.config import Settings
from salkku.instruments import Registry
from salkku.journal import Entry, Journal, JournalUnavailable
from salkku.market import PROBE_TICKER, FetchPlan, MarketData
from salkku.pricestore import PriceStore


@pytest.fixture(autouse=True)
def _tyhjat_huomautukset():
    storage.drain_warnings()
    yield
    storage.drain_warnings()


def _backups(path: Path) -> list[Path]:
    return sorted(path.parent.glob(f"{path.stem}.rikki-*{path.suffix}"))


# ------------------------------------------------------------------ tuonti


@pytest.fixture
def import_dir(tmp_path, monkeypatch):
    d = tmp_path / "import"
    monkeypatch.setattr(importdir, "IMPORT_DIR", d)
    return d


def _import(paths):
    # import_files ei käytä palvelun tilaa; ohitetaan raskas __init__.
    svc = object.__new__(service.PortfolioService)
    return svc.import_files(paths)


def _vienti(tag: str) -> str:
    """Pienin tapahtumavienti, jonka tuonti hyväksyy; ``tag`` erottaa sisällön."""
    return f"Id\tKauppapäivä\tTapahtumatyyppi\tSumma\n{tag}\t2026-01-02\tTALLETUS\t100,00\n"


def test_samanniminen_uusi_vienti_ei_korvaa_vanhaa(tmp_path, import_dir):
    """Oikea bugi: Nordnet nimeää jokaisen viennin samoin, ja lyhyemmän
    aikavälin uusi vienti korvasi koko historian sisältäneen vanhan."""
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    src = downloads / "transactions-and-notes-export.csv"

    src.write_text(_vienti("koko historia"), encoding="utf-8")
    first, errors = _import([src])
    assert errors == []

    src.write_text(_vienti("vain kolme kuukautta"), encoding="utf-8")
    second, errors = _import([src])
    assert errors == []

    assert first[0].read_text(encoding="utf-8") == _vienti("koko historia")
    assert second[0] != first[0]
    assert second[0].read_text(encoding="utf-8") == _vienti("vain kolme kuukautta")
    # Uudempi lajittuu vanhemman perään (luetaan viimeisenä).
    ordered = sorted(import_dir.glob("*.csv"), key=importdir.natural_key)
    assert ordered == [first[0], second[0]]


def test_sama_vienti_kahdesti_ei_tee_kopiota(tmp_path, import_dir):
    src = tmp_path / "vienti.csv"
    src.write_text(_vienti("sama sisältö"), encoding="utf-8")
    first, _ = _import([src])
    again, _ = _import([src])
    assert again == first
    assert len(list(import_dir.glob("*.csv"))) == 1


def test_katkennut_kopio_ei_jaa_luettavaksi(tmp_path, import_dir, monkeypatch):
    """Katselmoinnin löydös: kesken katkennut kopio jäi .csv:ksi, luettiin
    ennen myöhemmin tuotua ehjää ja sen katkennut rivi voitti oikean."""
    src = tmp_path / "vienti.csv"
    src.write_text(_vienti("1"), encoding="utf-8")
    real = importdir.shutil.copyfileobj

    def full_disk(fin, fout, *a, **kw):
        fout.write(fin.read()[:-5])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(importdir.shutil, "copyfileobj", full_disk)
    copied, errors = _import([src])
    assert copied == [] and errors
    assert list(import_dir.iterdir()) == []          # ei vajaata eikä .part-tiedostoa

    monkeypatch.setattr(importdir.shutil, "copyfileobj", real)
    copied, errors = _import([src])
    assert [p.name for p in copied] == ["vienti.csv"]
    assert copied[0].read_bytes() == src.read_bytes()


def test_numerointi_jatkuu_vapaaseen_nimeen(tmp_path, import_dir):
    src = tmp_path / "vienti.csv"
    names = []
    for i in range(3):
        src.write_text(_vienti(f"versio {i}"), encoding="utf-8")
        names.append(_import([src])[0][0].name)
    assert names == ["vienti.csv", "vienti_2.csv", "vienti_3.csv"]


def test_muu_kuin_csv_tuodaan_luettavaksi(tmp_path, import_dir):
    """Excelin "Unicode-teksti" (.txt) on sama sarkaineroteltu vienti, mutta
    kansiosta luetaan vain .csv:t — kopio jäi aiemmin hiljaa lukematta."""
    src = tmp_path / "vienti.txt"
    src.write_text(_vienti("1"), encoding="utf-16")
    copied, errors = _import([src])
    assert errors == []
    assert [p.name for p in copied] == ["vienti.csv"]
    svc = object.__new__(service.PortfolioService)
    assert svc.import_sources() == copied
    assert [t.row_id for t in service.load_many(copied, "x")[0]] == ["1"]


def test_muu_kuin_tapahtumavienti_hylataan(tmp_path, import_dir):
    """Väärä tiedosto ei jää kansioon varoittamaan jokaisella latauksella."""
    src = tmp_path / "ostoslista.csv"
    src.write_text("maito;leipä\n", encoding="utf-8")
    copied, errors = _import([src])
    assert copied == []
    assert len(errors) == 1 and errors[0].startswith("ostoslista.csv: ")
    assert list(import_dir.iterdir()) == []


# ------------------------------------------------------------------ asetukset


@pytest.fixture
def settings_path(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    p = tmp_path / "settings.json"
    monkeypatch.setattr(config, "SETTINGS_PATH", p)
    return p


def test_rikkinainen_asetustiedosto_otetaan_talteen(settings_path):
    """Oikea bugi: ylimääräinen pilkku käsin muokatessa nollasi kaikki
    asetukset pysyvästi, koska oletukset tallennettiin tiedoston päälle."""
    broken = '{"refresh_overlap_days": 10, "benchmarks": {"^FCHI": "CAC 40"},}'
    settings_path.write_text(broken, encoding="utf-8")

    s = Settings.load()

    assert s.refresh_overlap_days == 5                  # oletus
    backups = _backups(settings_path)
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == broken
    warnings = storage.drain_warnings()
    assert any(backups[0].name in w for w in warnings)


def test_bom_asetustiedosto_luetaan(settings_path):
    """Muistio tallentaa UTF-8:n BOM:in kanssa — tiedosto on silti ehjä."""
    settings_path.write_text('{"refresh_overlap_days": 9}', encoding="utf-8-sig")
    assert Settings.load().refresh_overlap_days == 9
    assert _backups(settings_path) == []


@pytest.mark.parametrize("content", [
    b"[]",
    '{"benchmarks": {"^X": "Ä"}}'.encode("cp1252"),       # ANSI-tallennus
])
def test_vaaranmuotoinen_asetustiedosto_ei_kaada(settings_path, content):
    settings_path.write_bytes(content)
    s = Settings.load()                                   # ei poikkeusta
    assert s.benchmarks == dict(config.DEFAULT_BENCHMARKS)
    assert _backups(settings_path)[0].read_bytes() == content


def test_vaaran_tyyppinen_kentta_korvataan_oletuksella(settings_path):
    settings_path.write_text(
        '{"benchmarks": null, "refresh_overlap_days": 7, "offline": "kyllä"}',
        encoding="utf-8")
    s = Settings.load()
    assert s.benchmarks == dict(config.DEFAULT_BENCHMARKS)
    assert s.offline is False
    assert s.refresh_overlap_days == 7                    # ehjä kenttä säilyy
    warnings = storage.drain_warnings()
    assert any("benchmarks" in w for w in warnings)
    assert any("offline" in w for w in warnings)


def test_hylatty_kentta_otetaan_talteen_ennen_ylikirjoitusta(settings_path):
    """Katselmoinnin löydös: yksi väärä arvo omien vertailuindeksien
    joukossa hylkäsi koko kentän, ja oletus tallennettiin päälle ilman
    varmuuskopiota — kaikki omat indeksit katosivat."""
    original = '{"benchmarks": {"^FCHI": "CAC 40", "^X": null}, "refresh_overlap_days": 7}'
    settings_path.write_text(original, encoding="utf-8")

    Settings.load()                                  # tallentaa oletukset päälle

    assert "^FCHI" not in settings_path.read_text(encoding="utf-8")
    backups = _backups(settings_path)
    assert [b.read_text(encoding="utf-8") for b in backups] == [original]


def test_lukittu_kohde_ei_katoa(tmp_path, monkeypatch):
    """os.replace epäonnistuu Windowsissa, jos joku pitää kohdetta auki.
    Lukkoa kunnioitetaan (kohde ennallaan), mutta tallennus ei katoa: se
    odottaa muistissa, ja luku palauttaa sen."""
    target = tmp_path / "x.json"
    target.write_text("[]", encoding="utf-8")

    def locked(src, dst):
        raise PermissionError(13, "lukittu")

    monkeypatch.setattr(storage.os, "replace", locked)
    monkeypatch.setattr(storage.time, "sleep", lambda s: None)
    assert storage.write_json(target, [1, 2]) is False

    assert target.read_text(encoding="utf-8") == "[]"
    assert list(tmp_path.glob("*.tmp")) == []
    assert storage.read_json(target, list, "x").data == [1, 2]
    monkeypatch.undo()
    assert storage.retry_pending() == []
    assert storage.read_json(target, list, "x").data == [1, 2]
    assert not storage.has_pending()


def test_lukukelvotonta_asetustiedostoa_ei_ylikirjoiteta(settings_path, monkeypatch):
    """Jos tiedostoa ei saa luettua edes varmuuskopiota varten (esim.
    OneDrive lukitsee sen), sen päälle ei saa tallentaa oletuksia."""
    settings_path.write_text('{"refresh_overlap_days": 8}', encoding="utf-8")
    real = Path.read_bytes

    def locked(self):
        if self == settings_path:
            raise PermissionError(13, "lukittu")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", locked)
    s = Settings.load()
    s.default_tab = "Osingot"
    s.save()
    monkeypatch.setattr(Path, "read_bytes", real)
    assert settings_path.read_text(encoding="utf-8") == '{"refresh_overlap_days": 8}'


def test_tallennus_on_atominen(settings_path):
    Settings().save()
    assert settings_path.exists()
    assert list(settings_path.parent.glob("*.tmp")) == []


# ------------------------------------------------------------------ omat tapahtumat


def _entry() -> Entry:
    return Entry(date="2026-11-02", kind="DEPOSIT", amount=100.0)


def test_rikkinainen_paivakirja_ei_ylikirjoitu(tmp_path):
    """Oikea bugi: katkennut journal.json luettiin tyhjänä, ja seuraava
    kirjaus kirjoitti sen päälle — kaikki aiemmat omat tapahtumat katosivat."""
    path = tmp_path / "journal.json"
    truncated = '[{"date": "2026-01-02", "kind": "BUY", "secur'
    path.write_text(truncated, encoding="utf-8")

    j = Journal.load(path)
    assert j.broken
    with pytest.raises(JournalUnavailable):
        j.add(_entry())
    assert j.entries == []                         # ei näennäistä lisäystä
    with pytest.raises(JournalUnavailable):
        j.remove("x")

    assert path.read_text(encoding="utf-8") == truncated
    assert _backups(path)[0].read_text(encoding="utf-8") == truncated


def test_kelvoton_rivi_ehjassa_tiedostossa_ei_katoa(tmp_path):
    """Katselmoinnin löydös: jäsennettävän tiedoston kelvoton rivi (esim.
    "pvm" kentän "date" tilalla) ohitettiin hiljaa ja poistui seuraavassa
    tallennuksessa."""
    path = tmp_path / "journal.json"
    content = ('[{"date": "2026-01-02", "kind": "DEPOSIT", "amount": 100, "id": "a"},'
               ' {"pvm": "2026-01-03", "kind": "DEPOSIT", "amount": 500}]')
    path.write_text(content, encoding="utf-8")

    j = Journal.load(path)

    assert [e.id for e in j.entries] == ["a"]        # ehjät luetaan
    assert j.broken and "2" in j.broken
    with pytest.raises(JournalUnavailable):
        j.add(_entry())
    assert path.read_text(encoding="utf-8") == content
    assert _backups(path)[0].read_text(encoding="utf-8") == content


def test_varmuuskopio_tehdaan_vain_kerran(tmp_path):
    """Päiväkirja luetaan joka päivityksellä — kopioita ei saa kertyä."""
    path = tmp_path / "journal.json"
    path.write_text("{rikki", encoding="utf-8")
    for _ in range(3):
        Journal.load(path)
    assert len(_backups(path)) == 1


def test_ehja_paivakirja_toimii_kuten_ennen(tmp_path):
    path = tmp_path / "journal.json"
    j = Journal.load(path)
    j.add(_entry())
    again = Journal.load(path)
    assert not again.broken
    assert [e.id for e in again.entries] == [j.entries[0].id]
    assert list(tmp_path.glob("*.tmp")) == []


# ------------------------------------------------------------------ instrumenttikartta


def test_rikkinainen_instrumenttikartta_otetaan_talteen(tmp_path):
    """Oikea bugi: rikkinäinen instruments.json luettiin pelkkänä pohjana ja
    seuraava tallennus pyyhki käsin lisätyt ticker-kytkennät."""
    path = tmp_path / "instruments.json"
    broken = '[{"key": "XX0000000001", "name": "Oma", "ticker": "OMA.HE"},]'
    path.write_text(broken, encoding="utf-8")

    reg = Registry.load(path)
    reg.save()

    assert "XX0000000001" not in reg.items
    assert _backups(path)[0].read_text(encoding="utf-8") == broken
    assert any("Instrumenttikartta" in w for w in storage.drain_warnings())


# ------------------------------------------------------------------ verkkokatko


@pytest.fixture
def market(tmp_path):
    store = PriceStore(tmp_path / "market.db")
    yield MarketData(store, Settings())
    store.close()


def _fetch(market, yahoo, needed):
    plan = FetchPlan(expected=date(2026, 11, 5), needed=needed, skipped=[])
    sys.modules["yfinance"] = types.SimpleNamespace(Ticker=yahoo.Ticker)
    try:
        return market.fetch(plan)
    finally:
        del sys.modules["yfinance"]


def test_verkkokatko_ei_esta_taannehakua(market):
    """Oikea bugi: yfinance palauttaa verkkovirheessä tyhjän taulukon, joka
    tulkittiin "Yahoossa ei ole dataa" — vanhaa historiaa ei haettu enää
    koskaan (probed_from), ei edes F5:llä."""
    market.store.upsert("NOKIA.HE", [(date(2025, 1, 2), 5.0), (date(2026, 11, 2), 6.8)])
    needed = {"NOKIA.HE": date(2024, 1, 1)}

    _, warnings = _fetch(market, FullHistoryYahoo({}, down=True), needed)

    assert market.store.get_meta("probed_from:NOKIA.HE") is None
    assert market.store.get_meta("tried:NOKIA.HE") is None
    assert market.store.get_meta("last_fetch") is None
    assert any("ei vastannut" in w for w in warnings)
    # Seuraava suunnitelma yrittää yhä koko väliä.
    assert market.plan(needed, now=pd.Timestamp("2026-11-06 10:00").to_pydatetime()
                       ).needed == needed


def test_osittainen_katko_ei_esta_taannehakua(market):
    """Katselmoinnin löydös: yksi pyyntö katkeaa, muut onnistuvat. Tunnuksella
    on jo kursseja pyydetyltä väliltä, joten tyhjä vastaus ei ole aito —
    taannehakua ei saa merkitä koetuksi."""
    market.store.upsert("NOKIA.HE", [(date(2025, 1, 2), 5.0), (date(2026, 11, 2), 6.8)])
    yahoo = FullHistoryYahoo({"UPM.HE": {date(2026, 11, 5): 30.0}})
    needed = {"NOKIA.HE": date(2024, 1, 1), "UPM.HE": date(2026, 11, 1)}

    _, warnings = _fetch(market, yahoo, needed)

    assert market.store.get_meta("probed_from:NOKIA.HE") is None
    assert market.store.get_meta("tried:NOKIA.HE") is None
    assert market.store.get_meta("tried:UPM.HE") == "2026-11-05"
    assert any("NOKIA.HE" in w and "ei vastannut" in w for w in warnings)


def test_aidosti_tyhja_tunnus_merkitaan_kun_muut_vastaavat(market):
    yahoo = FullHistoryYahoo({"UPM.HE": {date(2026, 11, 5): 30.0}})
    needed = {"UPM.HE": date(2026, 11, 1), "POISTUNUT.HE": date(2026, 11, 1)}

    _, warnings = _fetch(market, yahoo, needed)

    assert market.store.get_meta("tried:POISTUNUT.HE") == "2026-11-05"
    assert market.store.get_meta("probed_from:POISTUNUT.HE") == "2026-11-01"
    assert "POISTUNUT.HE: ei dataa Yahoo Financesta" in warnings
    assert PROBE_TICKER not in yahoo.asked   # koetusta ei tarvittu


def test_kaikki_tyhjia_mutta_yahoo_vastaa_koetukseen(market):
    """Ainoa haettava tunnus on aidosti tyhjä: erillinen koetus erottaa
    tämän verkkokatkosta, ettei tunnusta haeta turhaan joka käynnistyksellä."""
    yahoo = FullHistoryYahoo({PROBE_TICKER: {date(2026, 11, 5): 6000.0}})

    _fetch(market, yahoo, {"POISTUNUT.HE": date(2026, 11, 1)})

    assert market.store.get_meta("tried:POISTUNUT.HE") == "2026-11-05"
    assert PROBE_TICKER in yahoo.asked


# ------------------------------------------------------- Yahoon kurssit sellaisinaan


def test_limittainen_haku_korvaa_talletetut_kurssit_yahoon_arvoilla(market):
    """Yahoon jälkikäteen muuttamia päätöskursseja (11/2026: Kesko ×0,9731)
    ei tunnisteta eikä korjata: limittäinen haku tallettaa Yahoon arvot
    sellaisinaan, eikä siitä varoiteta."""
    real = {date(2026, 11, 2): 26.06, date(2026, 11, 3): 25.94}
    market.store.upsert("KESKOB.HE", list(real.items()))
    scaled = {d: round(v * 0.973098, 4) for d, v in real.items()}
    yahoo = FullHistoryYahoo({"KESKOB.HE": {**scaled, date(2026, 11, 5): 25.88}})

    _, warnings = _fetch(market, yahoo, {"KESKOB.HE": date(2026, 11, 2)})

    assert dict(market.store.series("KESKOB.HE")) == {**scaled, date(2026, 11, 5): 25.88}
    assert not any("kertoimella" in w for w in warnings)
    assert market.store.get_meta("rescaled:KESKOB.HE") is None


# ------------------------------------------------------------------ uusi splitti


def test_uusi_splitti_talletetaan_toteutuneina_ilman_uudelleenhakua(market):
    """Splitti 3:1 talletetun historian aikana: Yahoo jakaa sitä edeltävät
    kurssit. Kanta sisältää toteutuneet kurssit, joten haun splittiä
    edeltävät rivit kerrotaan suhteella, eikä vanhoihin riveihin kosketa
    (aiemmin koko historia haettiin uudelleen)."""
    raw = {date(2026, 10, 1): 90.0, date(2026, 10, 30): 93.0, date(2026, 11, 2): 96.0}
    market.store.upsert("S.HE", list(raw.items()))
    adjusted = {d: v / 3 for d, v in raw.items() if d >= date(2026, 10, 30)}
    yahoo = FullHistoryYahoo({"S.HE": {**adjusted, date(2026, 11, 3): 32.5}},
                             splits={"S.HE": {date(2026, 11, 3): 3.0}})

    _, warnings = _fetch(market, yahoo, {"S.HE": date(2026, 10, 28)})

    got = dict(market.store.series("S.HE"))
    assert got[date(2026, 10, 1)] == 90.0
    assert got[date(2026, 10, 30)] == pytest.approx(93.0)
    assert got[date(2026, 11, 2)] == pytest.approx(96.0)
    assert got[date(2026, 11, 3)] == pytest.approx(32.5)
    assert market.store.splits("S.HE") == [(date(2026, 11, 3), 3.0)]
    assert sum("talletettu toteutuneina" in w for w in warnings) == 1
    assert not any("haettu uudelleen" in w for w in warnings)

    # Seuraava limittäinen haku: splitti on jo tiedossa, ei uutta varoitusta.
    _, warnings = _fetch(market, yahoo, {"S.HE": date(2026, 10, 28)})
    assert not any("talletettu toteutuneina" in w for w in warnings)
    assert dict(market.store.series("S.HE"))[date(2026, 10, 30)] == pytest.approx(93.0)


def test_vaarin_merkitty_splitti_ei_muuta_kursseja(market):
    """Metadatan "splitti", jota Yahoo ei ole soveltanut kursseihin (esim.
    splitiksi merkitty lunastusjako): kurssi hyppää splittipäivänä, joten
    rivit talletetaan sellaisinaan eikä splittiä kirjata."""
    yahoo = FullHistoryYahoo({"S.HE": {date(2026, 10, 30): 93.0, date(2026, 11, 2): 96.0,
                                       date(2026, 11, 3): 80.0}},
                             splits={"S.HE": {date(2026, 11, 3): 1.2}})

    _fetch(market, yahoo, {"S.HE": date(2026, 10, 28)})

    assert dict(market.store.series("S.HE")) == {date(2026, 10, 30): 93.0,
                                                 date(2026, 11, 2): 96.0,
                                                 date(2026, 11, 3): 80.0}
    assert market.store.splits("S.HE") == []


def test_yksittaisen_paivan_korjaus_ja_eri_kertoimet_menevat_lapi(market):
    """Yahoo korjaa joskus aidosti yksittäisen päätöskurssin, ja eri suuntiin
    muuttuneet päivät eivät ole yksi skaalaus — ne talletetaan."""
    market.store.upsert("A.HE", [(date(2026, 11, 2), 10.0), (date(2026, 11, 3), 10.0)])
    market.store.upsert("B.HE", [(date(2026, 11, 2), 10.0), (date(2026, 11, 3), 10.0)])
    yahoo = FullHistoryYahoo({"A.HE": {date(2026, 11, 2): 10.0, date(2026, 11, 3): 10.5},
                              "B.HE": {date(2026, 11, 2): 9.7, date(2026, 11, 3): 10.4}})

    _, warnings = _fetch(market, yahoo, {"A.HE": date(2026, 11, 2), "B.HE": date(2026, 11, 2)})

    assert dict(market.store.series("A.HE"))[date(2026, 11, 3)] == 10.5
    assert dict(market.store.series("B.HE")) == {date(2026, 11, 2): 9.7, date(2026, 11, 3): 10.4}
    assert not any("kertoimella" in w for w in warnings)
