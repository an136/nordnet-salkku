"""Kurssihaun suunnittelu ja haku: tyhjät vastaukset, suljetut
positiot, kryptorivit ja Nordnetin rahastoarvot."""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta

import pytest
from fakes import DAY0, FakeYahoo, fetch_nordnet, fetch_with

from salkku import forward_dividends, targets
from salkku.config import Settings
from salkku.forward_dividends import parse_yf_date
from salkku.instruments import Instrument, Registry, Source
from salkku.kinds import looks_like_crypto
from salkku.market import _EMPTY_STREAK_LIMIT, MarketData, _TickerFetch
from salkku.models import Kind, Transaction
from salkku.nordnet_funds import parse_fund_nav
from salkku.pricestore import PriceStore
from salkku.service import PortfolioService
from salkku.weekdays import weekdays_between


@pytest.fixture
def market(tmp_path):
    s = PriceStore(tmp_path / "market.db")
    yield MarketData(s, Settings())
    s.close()


def _d(offset: int) -> date:
    return DAY0 + timedelta(days=offset)


def _service(tmp_path, transactions) -> PortfolioService:
    """Palvelu ilman levyn asetuksia: vain kurssitarpeen päättelyyn."""
    svc = PortfolioService.__new__(PortfolioService)
    svc.settings = Settings()
    svc.settings.benchmarks = {}
    svc.registry = Registry(items={
        "FI0009000681": Instrument("FI0009000681", "Nokia", "NOKIA.HE", "EUR",
                                   Source.YAHOO),
    }, path=tmp_path / "instruments.json")
    svc.store = PriceStore(tmp_path / "p.db")
    svc.market = MarketData(svc.store, svc.settings)
    svc.transactions = transactions
    return svc


def _trade(i: int, day: date, kind: Kind, amount: float) -> Transaction:
    return Transaction(str(i), day, day, kind, kind.value, "Nokia", "FI0009000681",
                       100, 4.0, 0.0, amount, 0.0, 0.0, "")


def _nordnet(open_delay: float, calls: list):
    import types

    def open_session():
        time.sleep(open_delay)
        return None, ["Nordnetin rahastoarvojen haku epäonnistui (ConnectTimeout)."]

    def fetch(targets, session=None):
        calls.append(targets)
        return {}, []

    return types.SimpleNamespace(open_session=open_session, fetch_fund_navs=fetch)


def test_rikkinainen_meta_ei_kaada_suunnittelua(store):
    market = MarketData(store, Settings())
    store.upsert("HEL.HE", [(date(2026, 10, 1), 10.0)])
    store.set_meta("probed_from:HEL.HE", "rikki")
    plan = market.plan({"HEL.HE": date(2026, 1, 1)},
                       now=datetime(2026, 11, 9, 20, 0))
    assert plan.needed["HEL.HE"] == date(2026, 1, 1)    # ei tiedossa: haetaan

    store.upsert_forward_dividend("HEL.HE", None, None, None, None)
    store.conn.execute("UPDATE forward_dividends SET fetched_at='rikki'")
    assert forward_dividends.due(market.store, ["HEL.HE"], market.cutoff) == ["HEL.HE"]


@pytest.mark.parametrize("payload", [[], None, "virhe"])
def test_nordnet_outo_vastaus_on_epaonnistunut_haku(payload):
    with pytest.raises(ValueError):
        parse_fund_nav(payload, "IE00BMTD2M99", "EUR")


def test_nordnet_oudot_rivit_ohitetaan():
    payload = {"results": ["x", {"instrument_info": "x"},
                           {"instrument_info": {"isin": "I", "currency": None}},
                           {"instrument_info": {"isin": "I", "currency": "EUR"},
                            "price_info": {"last": 5}}]}
    assert parse_fund_nav(payload, "I", "EUR") is None


def test_nordnet_kayttaa_tunnuksen_omaa_odotettua_paivaa(market):
    """Tunnuskohtainen odotettu päivä (FetchPlan.expected_for): ajan tasalla
    oleva rahasto ei mene hakuun, vaikka yhteinen päivä olisi uudempi."""
    market.store.upsert("A.F", [(date(2026, 11, 6), 100.0)])
    market.store.upsert("B.F", [(date(2026, 11, 6), 100.0)])
    own = {"A.F": date(2026, 11, 6), "B.F": date(2026, 11, 9)}
    calls = []
    fetch_nordnet(
        market, {"A.F": ("ISIN1", "EUR"), "B.F": ("ISIN2", "EUR")}, own.__getitem__,
        fetcher=lambda t: (calls.append(sorted(t)) or ({}, [])),
        now=datetime(2026, 11, 10, 9, 0))
    assert calls == [["ISIN2"]]


def test_nordnet_tamanpaivan_arvoa_yritetaan_illalla_kerran(market):
    market.store.upsert("FUND.F", [(date(2026, 11, 9), 100.0)])
    targets = {"FUND.F": ("ISIN1", "EUR")}
    calls = []

    def fetcher(t):
        calls.append(t)
        return {"ISIN1": (date(2026, 11, 9), 100.0)}, []

    for hour in (18, 19, 21, 23):
        fetch_nordnet(market, targets, date(2026, 11, 10), fetcher=fetcher,
                      now=datetime(2026, 11, 10, hour, 0))
    assert len(calls) == 1
    # Seuraavana aamuna yritetään taas.
    fetch_nordnet(market, targets, date(2026, 11, 10), fetcher=fetcher,
                  now=datetime(2026, 11, 11, 8, 0))
    assert len(calls) == 2


def test_nordnet_iltapaivalla_yritetaan_harvemmin(market):
    market.store.upsert("FUND.F", [(date(2026, 11, 6), 100.0)])
    targets = {"FUND.F": ("ISIN1", "EUR")}
    expected = date(2026, 11, 9)
    calls = []

    def fetcher(t):
        calls.append(t)
        return {"ISIN1": (date(2026, 11, 6), 100.0)}, []

    for hh, mm in ((13, 0), (13, 45), (15, 30), (16, 1)):
        fetch_nordnet(market, targets, expected, fetcher=fetcher,
                      now=datetime(2026, 11, 10, hh, mm))
    assert len(calls) == 2                    # 13.00 ja 16.01 (3 h välein)


def test_poistunut_tunnus_merkitaan_yritetyksi_kolmannella_paivalla(tmp_path):
    """Ennen: tunnus, jolla on kursseja välimuistissa, tulkittiin tyhjällä
    vastauksella aina ohimeneväksi katkoksi ja haettiin joka latauksella."""
    store = PriceStore(tmp_path / "m.db")
    market = MarketData(store, Settings())
    old = date(2026, 7, 17)
    store.upsert("GONE.HE", [(old, 5.0)])
    store.upsert("NOKIA.HE", [(old, 6.0)])
    days = [date(2026, 7, 20), date(2026, 7, 21), date(2026, 7, 22)]
    yahoo = FakeYahoo({"NOKIA.HE": {d: 6.5 for d in days}})

    for i, day in enumerate(days, start=1):
        now = datetime(day.year, day.month, day.day, 20, 0)
        tickers = {"GONE.HE": old, "NOKIA.HE": old}
        plan = market.plan(tickers, now=now)
        assert "GONE.HE" in plan.needed
        _, warnings = fetch_with(market, yahoo, plan)
        again = market.plan(tickers, now=now)
        if i < _EMPTY_STREAK_LIMIT:
            assert "GONE.HE" in again.needed                 # vielä ohimenevä
            # Saman päivän uusi haku ei kasvata laskuria.
            fetch_with(market, yahoo, again)
            assert "GONE.HE" in market.plan(tickers, now=now).needed
        else:
            assert "GONE.HE" not in again.needed
            assert any("poistunut Yahoosta" in w for w in warnings)
    store.close()


def test_tyhja_vastaus_ilman_muiden_dataa_ei_kasvata_laskuria(tmp_path):
    """Verkkokatko (kukaan ei saa dataa) ei saa näyttää poistuneelta tunnukselta."""
    store = PriceStore(tmp_path / "m.db")
    market = MarketData(store, Settings())
    market._yahoo_reachable = lambda yf: False
    old = date(2026, 7, 17)
    store.upsert("GONE.HE", [(old, 5.0)])
    for day in (20, 21, 22, 23):
        plan = market.plan({"GONE.HE": old}, now=datetime(2026, 7, day, 20, 0))
        fetch_with(market, FakeYahoo({}), plan)
    assert store.get_meta("empty_streak:GONE.HE") is None
    assert "GONE.HE" in market.plan({"GONE.HE": old},
                                    now=datetime(2026, 7, 23, 20, 0)).needed
    store.close()


def test_pakotettu_haku_ei_koske_suljettuja_positioita(tmp_path):
    from salkku.service import PortfolioService

    svc = object.__new__(PortfolioService)
    svc.settings = Settings()
    svc.settings.benchmarks = {}
    svc.store = PriceStore(tmp_path / "p.db")
    svc.market = MarketData(svc.store, svc.settings)
    svc.registry = Registry(items={
        "OPEN": Instrument("OPEN", "Auki Oyj", "OPEN.HE", "EUR", Source.YAHOO),
        "SOLD": Instrument("SOLD", "Myyty Oyj", "SOLD.HE", "EUR", Source.YAHOO),
    })
    start, sold, today = _d(0), _d(30), _d(100)
    for ticker in ("OPEN.HE", "SOLD.HE"):
        svc.store.upsert(ticker, [(start - timedelta(days=20), 1.0), (today, 1.0)])
    held = {"OPEN": (start, None), "SOLD": (start, sold)}

    assert svc.fetch_targets.needing_data(start, today, False, held) == {}
    assert set(svc.fetch_targets.needing_data(start, today, True, held)) == {"OPEN.HE"}
    svc.store.close()


def test_irtoamispaiva_tulkitaan_utc_paivana():
    """Yahoon aikaleima on päivän keskiyö UTC:ssä; paikallinen tulkinta
    antaisi UTC:n länsipuolella edellisen päivän."""
    assert parse_yf_date(1767225600) == date(2026, 1, 1)          # 1.1.2026 00:00 UTC
    assert parse_yf_date(1767225600 + 23 * 3600) == date(2026, 1, 1)
    assert parse_yf_date(0) is None and parse_yf_date("x") is None


def test_suljettua_positiota_ei_haeta_kun_alku_osuu_viikonloppuun(tmp_path):
    """Ennen: ostopäivä − 10 pv oli sunnuntai, välimuisti alkoi maanantaista,
    ja "välimuisti alkaa liian myöhään" oli pysyvästi tosi — vuosia sitten
    myydylle osakkeelle suunniteltiin kurssihaku jokaisena uutena päivänä."""
    buy, sell = date(2024, 3, 20), date(2025, 2, 3)
    wanted = buy - timedelta(days=10)
    assert wanted.weekday() == 6
    svc = _service(tmp_path, [_trade(1, buy, Kind.BUY, -400.0),
                              _trade(2, sell, Kind.SELL, 400.0)])
    try:
        svc.store.upsert("NOKIA.HE", [(d, 4.0) for d in
                                      weekdays_between(wanted, date(2025, 2, 10))])
        svc.market._mark_probed("NOKIA.HE", wanted)      # kuten ensimmäinen haku

        need = svc.fetch_targets.needing_data(buy, date(2026, 11, 12), False,
                                              targets.held_span(svc.transactions))
        assert need == {}
        plan = svc.market.plan(need, now=datetime(2026, 11, 12, 20, 0))
        assert not plan.needs_network
    finally:
        svc.store.close()


def test_taaksepain_haetaan_yha_kun_alkua_ei_ole_koetettu(tmp_path):
    """Korjaus ei saa estää aitoa taannehakua: tunnus lisättiin myöhemmin,
    eikä vanhaa historiaa ole vielä yritetty hakea."""
    buy, sell = date(2024, 3, 20), date(2025, 2, 3)
    svc = _service(tmp_path, [_trade(1, buy, Kind.BUY, -400.0),
                              _trade(2, sell, Kind.SELL, 400.0)])
    try:
        svc.store.upsert("NOKIA.HE", [(d, 4.0) for d in
                                      weekdays_between(date(2024, 9, 2),
                                                           date(2025, 2, 10))])
        need = svc.fetch_targets.needing_data(buy, date(2026, 11, 12), False,
                                              targets.held_span(svc.transactions))
        assert need == {"NOKIA.HE": buy - timedelta(days=10)}
    finally:
        svc.store.close()


def test_tarkistamaton_kryptorivi_haetaan_kerran(tmp_path):
    store = PriceStore(tmp_path / "m.db")
    try:
        market = MarketData(store, Settings())
        sat = date(2026, 11, 14)
        now = datetime(2026, 11, 15, 12, 0)          # sunnuntai: lauantai valmis
        store.upsert("BTC-EUR", [(date(2026, 11, 13), 80000.0), (sat, 81000.0)])

        plan = market.plan({"BTC-EUR": date(2026, 11, 13)}, now=now,
                           round_the_clock={"BTC-EUR"})
        assert "BTC-EUR" in plan.needed
        assert plan.needed["BTC-EUR"] < sat           # päällekkäisyys kattaa rivin

        store.set_meta("utc_rows:BTC-EUR", "1")
        plan = market.plan({"BTC-EUR": date(2026, 11, 13)}, now=now,
                           round_the_clock={"BTC-EUR"})
        assert "BTC-EUR" in plan.skipped
    finally:
        store.close()


def test_kryptotunnus_nelikirjaimisella_valuutalla():
    assert looks_like_crypto("XRP-USDT")
    assert not looks_like_crypto("BRK-B")


def test_ilmoitus_naytetaan_kerran(tmp_path):
    svc = object.__new__(PortfolioService)
    svc.store = PriceStore(tmp_path / "p.db")
    try:
        assert svc._new_notices(["a", "b"]) == ["a", "b"]
        # Lataus kaatui ennen loppua: ei merkitty, näytetään uudelleen.
        assert svc._new_notices(["a", "b"]) == ["a", "b"]
        svc._mark_notices_shown()                   # onnistunut lataus
        assert svc._new_notices(["a", "b", "c"]) == ["c"]
    finally:
        svc.store.close()


def test_epaonnistunut_kryptorivin_uudelleenhaku_ei_toistu(tmp_path, monkeypatch):
    store = PriceStore(tmp_path / "m.db")
    try:
        market = MarketData(store, Settings())
        sat = date(2026, 11, 14)
        now = datetime(2026, 11, 15, 12, 0)          # su: lauantai valmis
        store.upsert("BTC-EUR", [(date(2026, 11, 13), 80000.0), (sat, 81000.0)])
        args = dict(now=now, round_the_clock={"BTC-EUR"})

        plan = market.plan({"BTC-EUR": date(2026, 11, 13)}, **args)
        assert "BTC-EUR" in plan.needed
        # Yahoo ei vastaa (429): utc_rows-merkintää ei synny.
        monkeypatch.setattr(market, "_fetch_one",
                            lambda yf, t, s, e, x: _TickerFetch(t, s, failed=True))
        market.fetch(plan, now=now)
        assert store.get_meta("utc_rows:BTC-EUR") is None

        # Samana päivänä ei haeta uudelleen joka latauksella ...
        plan = market.plan({"BTC-EUR": date(2026, 11, 13)}, **args)
        assert "BTC-EUR" in plan.skipped
        # ... mutta F5 yrittää aina.
        plan = market.plan({"BTC-EUR": date(2026, 11, 13)}, retry_stale=True, **args)
        assert "BTC-EUR" in plan.needed
    finally:
        store.close()


def test_lataus_palauttaa_kryptojoukon(portfolio):
    _svc, r = portfolio
    assert isinstance(r.crypto_tickers, frozenset)


def test_palvelu_antaa_kryptot_avaimina(tmp_path):
    svc = object.__new__(PortfolioService)
    svc.registry = Registry(items={
        "BTC": Instrument("BTC", "Bitcoin", "BTC-EUR", "EUR", Source.YAHOO),
        "FI1": Instrument("FI1", "Hel Oyj", "HEL.HE", "EUR", Source.YAHOO),
    })

    class _Market:
        @staticmethod
        def quote_info(t):
            return None

    svc.market = _Market()
    assert targets.FetchTargets(svc.registry, svc.market, Settings()).crypto_keys() == {"BTC"}


def test_nordnet_aikakatkaisun_jalkeen_ei_toista_odotusta(monkeypatch):
    from salkku import service

    monkeypatch.setattr(service, "_NORDNET_RETRY_MAX_WAIT", 0.05)
    calls = []
    job = service._NordnetJob(_nordnet(0.1, calls))
    job.send({"FI0001": "EUR"})
    navs, warnings = job.result()
    assert navs == {} and calls == []
    assert any("ConnectTimeout" in w for w in warnings)


def test_nordnet_nopea_virhe_yritetaan_yha_uudelleen(monkeypatch):
    from salkku import service

    monkeypatch.setattr(service, "_NORDNET_RETRY_MAX_WAIT", 5.0)
    calls = []
    job = service._NordnetJob(_nordnet(0.0, calls))
    job.send({"FI0001": "EUR"})
    job.result()
    assert calls == [{"FI0001": "EUR"}]
