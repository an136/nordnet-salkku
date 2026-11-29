"""Päätöskurssin raja-aika ja haun raportointi.

* Yhdysvaltain tunnusten kesken päivän kurssia ei talleteta päätöskurssiksi
  klo 19 jälkeen (NYSE/Nasdaq sulkevat vasta klo 23 Suomen aikaa).
* Raja-ajan asetuksen kelvottomat arvot.
* Offline-tila tai epäonnistunut haku ei näy verkosta haettuna.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest
from fakes import FakeYahoo, fetch_with

from salkku.config import Settings
from salkku.instruments import Instrument, Registry, Source
from salkku.market import FetchPlan, MarketData
from salkku.pricestore import PriceStore

# 2026-07-28 on tiistai, 2026-07-27 maanantai, 2026-07-24 perjantai.
TUE, MON, FRI = date(2026, 7, 28), date(2026, 7, 27), date(2026, 7, 24)


@pytest.fixture
def market(tmp_path):
    store = PriceStore(tmp_path / "market.db")
    yield MarketData(store, Settings())
    store.close()


# ------------------------------------------------------------ suunnitelma


def test_us_tunnusta_ei_haeta_ennen_new_yorkin_sulkemista(market):
    """Oikea bugi: klo 20 odotettu päivä oli tiistai kaikille, joten S&P 500:n
    kesken päivän rivi haettiin ja jäi kantaan tiistain päätöskurssina."""
    market.store.upsert("^GSPC", [(MON, 6000.0)])
    market.store.upsert("NOKIA.HE", [(MON, 6.8)])
    now = datetime(2026, 7, 28, 20, 0)

    plan = market.plan({"^GSPC": MON, "NOKIA.HE": MON}, now=now,
                       late_close={"^GSPC"})

    assert "^GSPC" in plan.skipped                # maanantai on tuorein valmis
    assert plan.expected_for("^GSPC") == MON
    assert list(plan.needed) == ["NOKIA.HE"]      # Helsinki ennallaan
    assert plan.expected == TUE


def test_us_tunnus_haetaan_myohaisen_rajan_jalkeen(market):
    market.store.upsert("^GSPC", [(MON, 6000.0)])
    now = datetime(2026, 7, 28, 23, 45)

    plan = market.plan({"^GSPC": MON}, now=now, late_close={"^GSPC"})

    assert "^GSPC" in plan.needed
    assert plan.expected_for("^GSPC") == TUE


def test_us_tunnuksen_jo_yritetty_merkinta_kayttaa_omaa_paivaa(market):
    """'tried:'-esto vertaa tunnuksen omaan odotettuun päivään: klo 20
    maanantaille tehty yritys estää uuden haun, vaikka yleinen odotettu päivä
    on jo tiistai."""
    market.store.upsert("^GSPC", [(FRI, 6000.0)])
    market.store.set_meta("tried:^GSPC", MON.isoformat())
    now = datetime(2026, 7, 28, 20, 0)

    plan = market.plan({"^GSPC": FRI}, now=now, late_close={"^GSPC"})

    assert "^GSPC" in plan.skipped


def test_fetchplan_ilman_tunnuskohtaisia_paivia_toimii_kuten_ennen():
    plan = FetchPlan(expected=TUE, needed={"X": MON}, skipped=[])
    assert plan.expected_for("X") == TUE


# ------------------------------------------------------------ haku


def test_haku_ei_tallenna_us_tunnuksen_kesken_paivan_rivia(market):
    """Klo 20 Yahoolla on jo tiistain (kesken päivän) rivi S&P 500:lle;
    sitä ei saa pyytää eikä tallentaa, eikä tiistaita merkitä yritetyksi."""
    market.store.upsert("^GSPC", [(FRI, 5900.0)])
    market.store.upsert("NOKIA.HE", [(FRI, 6.7)])
    yahoo = FakeYahoo({
        "^GSPC": {MON: 6000.0, TUE: 6123.0},           # TUE = kesken päivän
        "NOKIA.HE": {MON: 6.8, TUE: 6.9},
    })
    now = datetime(2026, 7, 28, 20, 0)
    plan = market.plan({"^GSPC": FRI, "NOKIA.HE": FRI}, now=now,
                       late_close={"^GSPC"})

    _, warnings = fetch_with(market, yahoo, plan)

    assert warnings == []
    assert market.store.last_day("^GSPC") == MON
    assert market.store.last_day("NOKIA.HE") == TUE
    assert all(e <= TUE for t, _s, e in yahoo.calls if t == "^GSPC")
    assert market.store.get_meta("tried:^GSPC") == MON.isoformat()
    assert market.store.get_meta("tried:NOKIA.HE") == TUE.isoformat()


def test_suppea_karkihaku_kayttaa_tunnuksen_omaa_paivaa(market):
    """Kärjen täydennys (_fetch_narrow_rows) kohdistuu tunnuksen omaan
    odotettuun päivään, ei yleiseen — muuten se hakisi juuri sen kesken
    päivän rivin, jota myöhäinen raja välttelee."""
    market.store.upsert("^GSPC", [(FRI, 5900.0)])
    yahoo = FakeYahoo({"^GSPC": {FRI: 5900.0}})       # maanantai puuttuu vielä
    plan = FetchPlan(expected=TUE, needed={"^GSPC": FRI}, skipped=[],
                     expected_by_ticker={"^GSPC": MON})

    fetch_with(market, yahoo, plan)

    narrow = [(s, e) for t, s, e in yahoo.calls if t == "^GSPC"][1:]
    assert narrow and narrow[0] == (MON, TUE)


# ------------------------------------------------------------ palvelu


def test_us_tunnukset_paatellaan_valuutasta(tmp_path):
    from salkku.service import PortfolioService

    svc = object.__new__(PortfolioService)
    svc.settings = Settings()
    svc.market = MarketData(PriceStore(tmp_path / "p.db"), svc.settings)
    svc.registry = Registry(items={
        "US0378331005": Instrument("US0378331005", "Apple", "AAPL", "USD", Source.YAHOO),
        "FI0009000681": Instrument("FI0009000681", "Nokia", "NOKIA.HE", "EUR", Source.YAHOO),
    })
    tickers = ["AAPL", "NOKIA.HE", "^GSPC", "^IXIC", "URTH", "^OMXHGI",
               "^OMXSPI", "EURUSD=X"]

    assert svc.fetch_targets.late_close_tickers(tickers) == {"AAPL", "^GSPC", "^IXIC", "URTH"}


def test_offline_ei_vaita_hakeneensa_verkosta(portfolio, monkeypatch):
    """Oikea bugi: kun kursseja puuttui, offline-tilassakin used_network oli
    True ja tilarivi näytti "Haetaan kurssit (N kpl)…" — vaikka fetch()
    palasi heti hakematta mitään."""
    from salkku.service import PortfolioService

    settings = Settings.load()
    settings.offline = True
    svc = PortfolioService(settings)
    try:
        real_plan = svc.market.plan

        def plan_with_gap(tickers, **kw):
            p = real_plan(tickers, **kw)
            return FetchPlan(expected=p.expected,
                             needed={**p.needed, "PUUTTUU.HE": date(2026, 1, 1)},
                             skipped=p.skipped)

        monkeypatch.setattr(svc.market, "plan", plan_with_gap)
        said: list[str] = []
        result = svc.load(progress=said.append)
    finally:
        svc.close()

    assert result.used_network is False
    assert not any(s.startswith("Haetaan kurssit") for s in said)
    assert any("Offline" in m for m in result.state.warnings)


def test_oma_vertailuindeksi_ei_peita_omistuksen_usd_valuuttaa(tmp_path):
    """Oikea bugi: vertailuindeksien EUR-oletus kirjoitettiin instrumentti-
    kartan päälle, joten vertailuksi lisätty omistettu AAPL luokiteltiin
    euroiksi ja sen kesken päivän kurssi tallentui taas päätöskurssiksi."""
    from salkku.service import PortfolioService

    svc = object.__new__(PortfolioService)
    svc.settings = Settings()
    svc.market = MarketData(PriceStore(tmp_path / "p.db"), svc.settings)
    svc.settings.benchmarks = {**svc.settings.benchmarks,
                               "AAPL": "Apple", "OMA.HE": "Oma"}
    svc.registry = Registry(items={
        "US0378331005": Instrument("US0378331005", "Apple", "AAPL", "USD", Source.YAHOO),
    })

    late = svc.fetch_targets.late_close_tickers(["AAPL", "OMA.HE", "^GSPC"])

    assert late == {"AAPL", "^GSPC"}


# ------------------------------------------------------------ asetukset


@pytest.mark.parametrize("raw", [
    {"close_cutoff_hour": 24},
    {"close_cutoff_hour": -1},
    {"close_cutoff_minute": 99},
])
def test_raja_ajan_mahdoton_arvo_korvataan_oletuksella(tmp_path, monkeypatch, raw):
    """Oikea bugi: oikean tyyppinen mutta mahdoton raja-aika (esim. 24
    keskiyöksi tarkoitettuna) meni läpi Settings.loadista ja kaatoi jokaisen
    latauksen vasta MarketData.cutoffissa (time(24, 0) → ValueError)."""
    import json

    from salkku import config

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "settings.json")
    (tmp_path / "settings.json").write_text(json.dumps(raw), encoding="utf-8")

    s = Settings.load()

    assert (s.close_cutoff_hour, s.close_cutoff_minute) == (19, 0)
    store = PriceStore(tmp_path / "market.db")
    try:
        MarketData(store, s).plan({"NOKIA.HE": MON}, now=datetime(2026, 7, 28, 20, 0))
    finally:
        store.close()


def test_raja_ajan_reunat_kelpaavat(tmp_path, monkeypatch):
    import json

    from salkku import config

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "settings.json")
    (tmp_path / "settings.json").write_text(
        json.dumps({"close_cutoff_hour": 23, "close_cutoff_minute": 59}),
        encoding="utf-8")

    s = Settings.load()

    assert (s.close_cutoff_hour, s.close_cutoff_minute) == (23, 59)


@pytest.mark.parametrize("rows, expected", [(0, False), (3, True)])
def test_epaonnistunut_haku_ei_vaita_hakeneensa_verkosta(tmp_path, monkeypatch,
                                                         rows, expected):
    """Oikea bugi: kun Yahoo ei vastannut, used_network asetettiin todeksi jo
    ennen hakua, ja tilarivi näytti "Kurssidata verkosta haettu", vaikka
    yhtään kurssiriviä ei saatu."""
    from salkku.service import PortfolioService, _Fetched

    svc = object.__new__(PortfolioService)
    svc.settings = Settings()
    store = PriceStore(tmp_path / "p.db")
    svc.market = MarketData(store, svc.settings)
    svc.registry = Registry(items={})
    monkeypatch.setattr(svc.market, "fetch",
                        lambda plan, **k: (rows, ["Yahoo ei vastaa"] if not rows else []))
    plan = FetchPlan(expected=TUE, needed={"NOKIA.HE": MON}, skipped=[])
    out = _Fetched(start=MON, as_of=TUE, plan=plan, crypto_tickers=set(), messages=[])
    try:
        svc._fetch_closes(lambda msg: None, out)
    finally:
        store.close()

    assert out.used_network is expected
    assert out.fetched == rows
