"""Verkkohaun tarpeellisuuden päättely: ei mene verkkoon jos ei tarvitse.

Nämä testit eivät koske yfinancea eivätkä verkkoa — ``plan()`` on puhdasta
päivämääräpäättelyä ``PriceStore``in yli.
"""

from __future__ import annotations

import sys
import types
from datetime import date, datetime, time, timedelta

import pytest
from fakes import fetch_nordnet

from salkku.config import Settings
from salkku.market import (
    FetchPlan,
    MarketData,
    latest_expected_close,
    previous_business_day,
)
from salkku.pricestore import PriceStore


@pytest.fixture
def market(tmp_path):
    store = PriceStore(tmp_path / "market.db")
    yield MarketData(store, Settings())
    store.close()


def test_odotettu_paatoskurssi_viikonloppuna_on_perjantai():
    # 2026-07-25 on lauantai.
    now = datetime(2026, 7, 25, 12, 0)
    assert latest_expected_close(now, time(19, 0)) == date(2026, 7, 24)


def test_odotettu_paatoskurssi_arkena_ennen_rajaa_on_edellinen_paiva():
    # 2026-07-28 on tiistai.
    now = datetime(2026, 7, 28, 8, 0)
    assert latest_expected_close(now, time(19, 0)) == date(2026, 7, 27)


def test_odotettu_paatoskurssi_arkena_rajan_jalkeen_on_sama_paiva():
    now = datetime(2026, 7, 28, 20, 0)
    assert latest_expected_close(now, time(19, 0)) == date(2026, 7, 28)


def test_previous_business_day_hyppaa_viikonlopun_yli():
    assert previous_business_day(date(2026, 7, 27)) == date(2026, 7, 24)  # ma -> pe


def test_ajan_tasalla_oleva_tunnus_ei_mene_verkkoon(market):
    first = date(2026, 7, 27)
    market.store.upsert("TEST.HE", [(first, 10.0)])
    now = datetime(2026, 7, 28, 8, 0)
    # history_start == ensimmäinen tunnettu päivä, jottei plan() tulkitse
    # tätä taaksepäin-täydennystarpeeksi (eri logiikka kuin tämä testi koskee).
    plan = market.plan({"TEST.HE": first}, now=now)
    assert not plan.needs_network
    assert "TEST.HE" in plan.skipped


def test_jo_koetettu_odotettu_paiva_ohitetaan_ilman_retry_stalea(market):
    """Sama tilanne kuin oikea bugi: tunnus on jäljessä, mutta samalle
    odotetulle päivälle on jo yritetty (esim. Yahoo ei vielä julkaissut
    kurssia) — ilman ``retry_stale``ia sitä ei yritetä uudestaan."""
    first = date(2026, 7, 24)
    market.store.upsert("TEST.HE", [(first, 10.0)])
    market.store.set_meta("tried:TEST.HE", "2026-07-27")
    now = datetime(2026, 7, 28, 8, 0)
    plan = market.plan({"TEST.HE": first}, now=now)
    assert "TEST.HE" not in plan.needed
    assert "TEST.HE" in plan.skipped


def test_retry_stale_ohittaa_jo_koetettu_paiva_eston(market):
    """F5 / 'Päivitä kurssit' -painikkeen pitää voida yrittää uudestaan
    silloinkin kun sama päivä on jo kerran koetettu ja epäonnistunut —
    README lupaa napin 'pakottavan kurssien haun'."""
    first = date(2026, 7, 24)
    market.store.upsert("TEST.HE", [(first, 10.0)])
    market.store.set_meta("tried:TEST.HE", "2026-07-27")
    now = datetime(2026, 7, 28, 8, 0)
    plan = market.plan({"TEST.HE": first}, now=now, retry_stale=True)
    assert "TEST.HE" in plan.needed
    assert "TEST.HE" not in plan.skipped


def test_retry_stale_ei_hae_jo_ajantasaista_tunnusta_uudestaan(market):
    """retry_stale ohittaa vain 'jo yritetty' -eston, ei 'jo ajan tasalla'
    -tarkistusta — muuten se hakisi kaiken uudestaan joka F5-painalluksella."""
    first = date(2026, 7, 27)
    market.store.upsert("TEST.HE", [(first, 10.0)])
    now = datetime(2026, 7, 28, 8, 0)
    plan = market.plan({"TEST.HE": first}, now=now, retry_stale=True)
    assert "TEST.HE" not in plan.needed
    assert "TEST.HE" in plan.skipped


def test_probed_from_estaa_taaksepain_haun_toistumisen(market):
    """Kun tunnuksen data ei ulotu niin kauas taakse kuin haluttaisiin
    (esim. myöhemmin listautunut rahasto), sitä ei yritetä joka
    käynnistyksellä — ``probed_from`` säilyttää aikaisimman koetetun alun."""
    market.store.upsert("TEST.HE", [(date(2022, 3, 7), 10.0), (date(2026, 7, 27), 12.0)])
    market.store.set_meta("probed_from:TEST.HE", "2021-01-01")
    now = datetime(2026, 7, 28, 8, 0)
    plan = market.plan({"TEST.HE": date(2021, 1, 1)}, now=now)
    assert "TEST.HE" not in plan.needed


# --------------------------------------------------- tulevat osingot

from salkku import forward_dividends


def _haettu(market, ticker: str, when: str) -> None:
    """Aseta tunnuksen tulevan osingon hakuhetki (fetched_at) käsin."""
    market.store.upsert_forward_dividend(
        ticker, date(2026, 9, 1), None, 1.5, 1.5,
    )
    market.store.conn.execute(
        "UPDATE forward_dividends SET fetched_at=? WHERE ticker=?", (when, ticker),
    )
    market.store.conn.commit()


def test_puuttuva_tuleva_osinkotieto_on_vanhentunut(market):
    """Tunnus jolle ei ole koskaan haettu Ticker.info-ennustetta tarvitsee haun."""
    assert forward_dividends.due(market.store, ["TEST.HE"], market.cutoff) == ["TEST.HE"]


def test_saman_paivan_tuleva_osinkotieto_ei_ole_vanhentunut(market):
    # 2026-07-28 on tiistai; klo 20 on rajan (19:00) jälkeen, joten odotettu
    # päätöskurssi on saman päivän.
    _haettu(market, "TEST.HE", "2026-07-28T20:05:00")
    now = datetime(2026, 7, 28, 20, 30)
    assert forward_dividends.due(market.store, ["TEST.HE"], market.cutoff, now=now) == []


def test_edellisen_paatoskurssin_jalkeen_haetaan_uudestaan(market):
    """Uusi odotettu päätöskurssipäivä (ti klo 20) tekee maanantaisesta
    hausta vanhentuneen — enintään yksi haku per pörssipäivä."""
    _haettu(market, "TEST.HE", "2026-07-27T20:00:00")
    now = datetime(2026, 7, 28, 20, 0)
    assert forward_dividends.due(market.store, ["TEST.HE"], market.cutoff, now=now) == ["TEST.HE"]


def test_viikonloppuna_ei_haeta_uudestaan(market):
    """Osinkoennuste muuttuu vain kun yhtiö tiedottaa, eli pörssipäivinä.
    Perjantai-illan haun jälkeen la/su ei saa laukaista uutta verkkohakua —
    aiempi raaka 24 h -ajastin teki turhan haun joka viikonloppu."""
    _haettu(market, "TEST.HE", "2026-07-24T20:00:00")          # pe klo 20
    for now in (
        datetime(2026, 7, 25, 21, 0),                          # lauantai
        datetime(2026, 7, 26, 12, 0),                          # sunnuntai
        datetime(2026, 7, 27, 8, 0),                           # ma ennen rajaa
    ):
        assert forward_dividends.due(market.store, ["TEST.HE"], market.cutoff, now=now) == [], now


def _forward(market, tickers):
    """Tulevien osinkojen haku kuten latauksessa: verkko, sitten kirjaus."""
    return forward_dividends.save(market.store, forward_dividends.download(tickers))


def _fake_yfinance(monkeypatch, info_or_exc) -> None:
    """Korvaa ``import yfinance`` forward_dividends.downloadin sisällä."""
    class _Ticker:
        def __init__(self, ticker: str) -> None:
            pass

        @property
        def info(self):
            if isinstance(info_or_exc, Exception):
                raise info_or_exc
            return info_or_exc

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=_Ticker))


def test_verkkovirhe_ei_pyyhi_aiempaa_tulevaa_osinkotietoa(market, monkeypatch):
    """Ohimenevä .info-virhe ei saa ylikirjoittaa edellistä onnistunutta
    hakua tyhjillä kentillä — muuten yksi timeout nollaisi Osingot-näytön
    "Tuleva"-sarakkeen seuraavaan onnistuneeseen hakuun asti. Sama erottelu
    kuin kurssihaussa: _TickerFetch.failed (älä kirjoita) vs. .no_data."""
    market.store.upsert_forward_dividend("TEST.HE", date(2026, 10, 14), None, 0.90, 0.22)
    _fake_yfinance(monkeypatch, ConnectionError("timeout"))

    warnings = _forward(market, ["TEST.HE"])

    assert warnings and "epäonnistui" in warnings[0]
    ex_date, _pay, rate, last_value, _fetched = market.store.forward_dividend("TEST.HE")
    assert (ex_date, rate, last_value) == (date(2026, 10, 14), 0.90, 0.22)


def test_vastaus_ilman_osinkokenttia_kirjataan_silti(market, monkeypatch):
    """Toinen puoli erottelusta: Yahoo vastasi normaalisti mutta ilman
    osinkotietoja (esim. osinkoa maksamaton yhtiö) — rivi kirjoitetaan, jotta
    samaa tunnusta ei yritetä uudestaan joka käynnistyksellä."""
    _fake_yfinance(monkeypatch, {"longName": "Ei osinkoa Oyj"})

    assert _forward(market, ["TEST.HE"]) == []

    row = market.store.forward_dividend("TEST.HE")
    assert row is not None                       # eri asia kuin "ei koskaan haettu"
    assert row[:4] == (None, None, None, None)


# ------------------------------------------------------------ Nordnet-rahastoarvot

from salkku.nordnet_funds import parse_fund_nav

# 19.10.2026 00:00 UTC millisekunteina, kuten Nordnetin tick_timestamp.
_TS_1910 = 1792368000000


def _fundlist(isin="IE00BMTD2M99", currency="EUR", price=181.09, ts=_TS_1910):
    return {"results": [{
        "instrument_info": {"isin": isin, "currency": currency},
        "price_info": {"last": {"price": price, "decimals": 2}, "tick_timestamp": ts},
    }]}


def test_nordnet_rahastoarvo_jasennetaan_paivineen():
    assert parse_fund_nav(_fundlist(), "IE00BMTD2M99", "EUR") == (date(2026, 10, 19), 181.09)


@pytest.mark.parametrize("isin, currency", [("IE000ZGCANK0", "EUR"), ("IE00BMTD2M99", "SEK")])
def test_nordnet_rahastoarvo_hylataan_jos_isin_tai_valuutta_ei_tasmaa(isin, currency):
    """Vapaa tekstihaku voi palauttaa väärän rahaston tai osuussarjan —
    sen hinta ei saa päätyä toisen instrumentin kurssisarjaan."""
    assert parse_fund_nav(_fundlist(), isin, currency) is None


def test_nordnet_arvo_taydentaa_vain_sarjan_karjen(market):
    """Nordnetin arvo kirjoitetaan vain uudemmalle päivälle kuin Yahoon
    viimeisin — Yahoon tarkempaa arvoa ei korvata."""
    market.store.upsert("FUND.F", [(date(2026, 10, 16), 182.606)])
    market.store.upsert("OLD.F", [(date(2026, 10, 19), 181.088)])
    navs = {"ISIN1": (date(2026, 10, 19), 181.09), "ISIN2": (date(2026, 10, 19), 181.09)}
    calls = []

    def fetcher(targets):
        calls.append(targets)
        return navs, []

    targets = {"FUND.F": ("ISIN1", "EUR"), "OLD.F": ("ISIN2", "EUR")}
    n, _ = fetch_nordnet(market, targets, date(2026, 10, 20), fetcher=fetcher)
    assert n == 1
    assert market.store.series("FUND.F")[-1] == (date(2026, 10, 19), 181.09)
    assert market.store.series("OLD.F")[-1] == (date(2026, 10, 19), 181.088)

    # Toinen käynnistys samana päivänä ei mene verkkoon, F5 menee.
    fetch_nordnet(market, targets, date(2026, 10, 20), fetcher=fetcher)
    assert len(calls) == 1
    fetch_nordnet(market, targets, date(2026, 10, 20), retry_stale=True, fetcher=fetcher)
    assert len(calls) == 2


def test_nordnet_arvoa_ei_haeta_jos_yahoo_on_ajan_tasalla(market):
    market.store.upsert("FUND.F", [(date(2026, 10, 20), 180.0)])
    n, _ = fetch_nordnet(
        market, {"FUND.F": ("ISIN1", "EUR")}, date(2026, 10, 20),
        fetcher=lambda t: pytest.fail("ei pitänyt hakea"),
    )
    assert n == 0


# ------------------------------------------------------------ Nasdaq-indeksit

from salkku import nasdaq


def test_nasdaq_vastaus_jasennetaan_vanhimmasta_uusimpaan():
    payload = {"data": {"charts": {"rows": [
        {"dateTime": "2026-10-20", "close": "10,505.31"},
        {"dateTime": "2026-10-19", "close": "10,637.39"},
        {"dateTime": "2026-10-18", "close": ""},           # tyhjä: ohitetaan
    ]}}}
    assert nasdaq.parse_rows(payload) == [
        (date(2026, 10, 19), 10637.39), (date(2026, 10, 20), 10505.31)
    ]
    assert nasdaq.parse_rows({}) == []


def test_omxh25gi_haetaan_nasdaqista_eika_yahoosta(market, monkeypatch):
    calls = []

    def fake(orderbook_id, start, end, timeout=30.0):
        calls.append((orderbook_id, start, end))
        return [(date(2026, 10, 19), 10637.39), (date(2026, 10, 20), 10505.31)]

    monkeypatch.setattr(nasdaq, "fetch_index_history", fake)

    class NoYahoo:
        def Ticker(self, *_):
            raise AssertionError("Yahoota ei pidä kutsua")

    r = market._fetch_one(NoYahoo(), "^OMXH25GI", date(2026, 10, 1),
                          date(2026, 10, 21), date(2026, 10, 20))
    assert calls == [("IX14238", date(2026, 10, 1), date(2026, 10, 20))]
    assert r.prices[-1] == (date(2026, 10, 20), 10505.31)
    assert not r.failed and not r.no_data


def test_nordnet_verkkovirhe_ei_esta_uutta_yritysta(market):
    """Epäonnistunut haku (ISIN puuttuu vastauksesta) ei merkitse päivää
    yritetyksi; lopullinen 'ei arvoa' (None) merkitsee."""
    targets = {"FUND.F": ("ISIN1", "EUR"), "NOFUND.F": ("ISIN2", "EUR")}
    expected = date(2026, 10, 20)
    calls = []

    def failing(t):
        calls.append(sorted(t))
        return {"ISIN2": None}, ["ISIN1: verkkovirhe"]

    fetch_nordnet(market, targets, expected, fetcher=failing)
    fetch_nordnet(market, targets, expected, fetcher=failing)
    assert calls == [["ISIN1", "ISIN2"], ["ISIN1"]]


def test_nordnet_puuttuva_arvo_haetaan_aamulla_uudelleen(market):
    """Löydös 10.11.: illan haku merkitsi odotetun päivän yritetyksi, eikä
    aamun käynnistys hakenut yön aikana julkaistua arvoa ennen F5:tä.
    Puuttuvaa arvoa yritetään uudelleen 30 minuutin kuluttua."""
    from datetime import datetime, timedelta

    market.store.upsert("FUND.F", [(date(2026, 11, 6), 100.0)])
    targets = {"FUND.F": ("ISIN1", "EUR")}
    expected = date(2026, 11, 9)
    evening = datetime(2026, 11, 9, 22, 34)
    calls = []

    def fetcher(t):
        calls.append(sorted(t))
        if len(calls) == 1:                   # illalla arvo ei vielä julkaistu
            return {"ISIN1": (date(2026, 11, 6), 100.0)}, []
        return {"ISIN1": (date(2026, 11, 9), 101.0)}, []

    fetch_nordnet(market, targets, expected, fetcher=fetcher, now=evening)
    fetch_nordnet(market, targets, expected, fetcher=fetcher,
                  now=evening + timedelta(minutes=15))
    assert len(calls) == 1                    # ei alle 30 min välein
    n, _ = fetch_nordnet(market, targets, expected, fetcher=fetcher,
                         now=datetime(2026, 11, 10, 9, 0))
    assert n == 1 and len(calls) == 2
    assert market.store.last_day("FUND.F") == expected
    # Arvo saatu: ei enää hakua.
    fetch_nordnet(market, targets, expected, fetcher=fetcher,
                  now=datetime(2026, 11, 10, 12, 0))
    assert len(calls) == 2


def test_nordnet_ei_arvoa_haetaan_kerran_per_odotettu_paiva(market):
    """Rahasto, jota Nordnetissa ei ole: ei toistuvia hakuja eikä varoituksia."""
    from datetime import datetime

    market.store.upsert("NOFUND.F", [(date(2026, 11, 6), 100.0)])
    targets = {"NOFUND.F": ("ISIN2", "EUR")}
    calls = []

    def fetcher(t):
        calls.append(sorted(t))
        return {"ISIN2": None}, ["ISIN2: ei arvoa"]

    fetch_nordnet(market, targets, date(2026, 11, 9), fetcher=fetcher,
                  now=datetime(2026, 11, 9, 20, 0))
    _, warnings = fetch_nordnet(market, targets, date(2026, 11, 9), fetcher=fetcher,
                                now=datetime(2026, 11, 10, 9, 0))
    assert len(calls) == 1 and warnings == []
    fetch_nordnet(market, targets, date(2026, 11, 10), fetcher=fetcher,
                  now=datetime(2026, 11, 10, 20, 0))
    assert len(calls) == 2                    # uusi odotettu päivä: yritetään


def test_nordnet_vanha_yritettymerkinta_haetaan(market):
    """Vanhan muotoinen merkintä (pelkkä päivä, ei hakuhetkeä) ei estä hakua."""
    market.store.upsert("FUND.F", [(date(2026, 11, 6), 100.0)])
    market.store.set_meta("nordnet_tried:FUND.F", "2026-11-09")
    calls = []
    fetch_nordnet(market, {"FUND.F": ("ISIN1", "EUR")}, date(2026, 11, 9),
                  fetcher=lambda t: (calls.append(t) or ({}, [])))
    assert len(calls) == 1


# ------------------------------------------------- Yahoon NaN-kärki (ks. market._fetch_narrow_rows)

import math

import pandas as pd


class _NanTipYahoo:
    """Jäljittelee mitattua Yahoo-käytöstä: ``expected``-päivän rivi on
    mukana, mutta ``Close`` on ``NaN`` aina kun kysely kattaa yli yhden
    päivän. Vain tasan yhden päivän kysely antaa oikean päätöskurssin.
    """

    #: Oikeat päätöskurssit, myös se jonka laaja kysely antaa NaN:ina.
    closes = {
        date(2026, 11, 2): 7.682,
        date(2026, 11, 3): 7.648,
        date(2026, 11, 4): 7.402,
        date(2026, 11, 5): 6.846,
    }
    nan_day = date(2026, 11, 5)

    def __init__(self) -> None:
        self.calls: list[tuple[date, date]] = []

    def Ticker(self, ticker: str):
        return self

    def history(self, *, start, end, interval, auto_adjust, raise_errors,
                actions=False):
        start, end = date.fromisoformat(start), date.fromisoformat(end)
        self.calls.append((start, end))
        days = [d for d in sorted(self.closes) if start <= d < end]
        if not days:
            return pd.DataFrame()
        one_day = (end - start).days <= 1
        rows = {
            "Close": [
                self.closes[d] if one_day or d != self.nan_day else math.nan
                for d in days
            ],
            "Stock Splits": [0.0] * len(days),
            "Dividends": [0.0] * len(days),
        }
        return pd.DataFrame(rows, index=pd.DatetimeIndex(days))


def test_puuttuva_karki_haetaan_tasan_odotetulta_paivalta(market):
    """Mitattu 6.11.2026: Yahoo antaa Helsingin osakkeille ``NaN``:in
    edellisen päivän päätöskurssiksi kahden ja kolmen päivän kyselyssä,
    mutta oikean arvon tasan yhden päivän kyselyssä. Kierron täytyy siis
    osua yhteen päivään, ei kolmeen."""
    yf = _NanTipYahoo()
    expected = date(2026, 11, 5)

    r = market._fetch_one(yf, "NOKIA.HE", date(2026, 11, 2),
                          expected + timedelta(days=1), expected)

    assert dict(r.narrow_prices)[expected] == pytest.approx(6.846)
    # Laaja haku ensin, sitten tasan odotettu päivä — kolmen päivän
    # vararatkaisua ei tarvita, kun yhden päivän kysely tuotti kärjen.
    assert yf.calls == [
        (date(2026, 11, 2), date(2026, 11, 6)),
        (date(2026, 11, 5), date(2026, 11, 6)),
    ]


def test_karjen_taydennys_ei_korvaa_kehityshistoriaa(market):
    """Suppea haku kirjoitetaan laajan haun *lisäksi*: koko pyydetty väli
    päätyy kurssisarjaan, jotta kehityskäyrään ei jää aukkoja."""
    yf = _NanTipYahoo()
    expected = date(2026, 11, 5)
    plan = FetchPlan(expected=expected,
                     needed={"NOKIA.HE": date(2026, 11, 2)}, skipped=[])

    monkey = types.SimpleNamespace(Ticker=yf.Ticker)
    sys.modules["yfinance"] = monkey
    try:
        written, warnings = market.fetch(plan)
    finally:
        del sys.modules["yfinance"]

    assert warnings == []
    series = dict(market.store.series("NOKIA.HE"))
    assert series == {
        date(2026, 11, 2): pytest.approx(7.682),
        date(2026, 11, 3): pytest.approx(7.648),
        date(2026, 11, 4): pytest.approx(7.402),
        date(2026, 11, 5): pytest.approx(6.846),
    }
    assert written == len(series)
    # Kärki saatiin, joten päivää ei leimata "yritetyksi" tyhjänä.
    assert market.store.last_day("NOKIA.HE") == expected


def test_jos_yhden_paivan_kysely_ei_tuota_mitaan_kokeillaan_viela_laajemmin(market):
    """Vararatkaisu säilyy: jos tasan odotetulta päivältä ei tule riviä
    (pörssi kiinni, tai Yahoo vaikenee), kolmen päivän ikkuna kokeillaan
    vielä — se voi täyttää aukon edellisiltä päiviltä."""
    yf = _NanTipYahoo()
    expected = date(2026, 11, 6)                 # ei lainkaan dataa

    r = market._fetch_one(yf, "NOKIA.HE", date(2026, 11, 2),
                          expected + timedelta(days=1), expected)

    assert yf.calls[-2:] == [
        (date(2026, 11, 6), date(2026, 11, 7)),  # tasan odotettu päivä: tyhjä
        (date(2026, 11, 4), date(2026, 11, 7)),  # vararatkaisu
    ]
    assert expected not in dict(r.narrow_prices)


def test_rahastolle_ei_tehda_suppeaa_karkihakua(market):
    """Rahasto julkaisee päivän arvonsa vasta seuraavana aamuna: suppea
    haku odotetulle päivälle palaisi illalla tyhjänä ja yfinance tulostaisi
    konsoliin "possibly delisted". Kärjen täydentää Nordnet-haku."""
    yf = _NanTipYahoo()
    expected = date(2026, 11, 6)                 # arvo ei vielä julkaistu

    r = market._fetch_one(yf, "0P0001K6NE.F", date(2026, 11, 2),
                          expected + timedelta(days=1), expected)

    assert yf.calls == [(date(2026, 11, 2), date(2026, 11, 7))]
    assert r.narrow_prices == []
    assert dict(r.prices)[date(2026, 11, 4)] == pytest.approx(7.402)


# ------------------------------------------------- valuuttarivi kesken päivän

def test_kesken_paivan_talletettu_valuuttarivi_haetaan_uudelleen(market):
    """Oikea bugi (mitattu 13.11.2026): klo 19 jälkeen talletettu valuuttarivi
    jäi illan tilannekuvaksi seuraavan arkipäivän iltaan asti, koska
    ``last >= expected`` ohitti tunnuksen."""
    tue, start = date(2026, 7, 28), date(2026, 7, 1)        # tiistai
    for t in ("EURSEK=X", "TEST.HE"):
        market.store.upsert(t, [(start, 10.0), (tue, 11.0)])
    tickers = {"EURSEK=X": start, "TEST.HE": start}

    # Sama ilta: valuuttapäivä on kesken, osakkeen päätöskurssi lopullinen.
    evening = datetime(2026, 7, 28, 22, 0)
    plan = market.plan(tickers, now=evening)
    assert set(plan.needed) == {"EURSEK=X"}
    assert plan.needed["EURSEK=X"] == tue - timedelta(days=5)
    market._mark_open_row("EURSEK=X", evening)
    market._mark_open_row("TEST.HE", evening)
    assert market.store.get_meta("open_row:EURSEK=X") == tue.isoformat()
    assert market.store.get_meta("open_row:TEST.HE") is None

    # Seuraava aamu: päivä on päättynyt, mutta talletettu rivi on yhä illan
    # arvo — haetaan kerran, ja lopullinen rivi poistaa merkinnän.
    morning = datetime(2026, 7, 29, 8, 0)
    assert set(market.plan(tickers, now=morning).needed) == {"EURSEK=X"}
    market._mark_open_row("EURSEK=X", morning)
    assert market.store.get_meta("open_row:EURSEK=X") is None
    assert not market.plan(tickers, now=morning).needs_network
