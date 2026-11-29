"""Latauksen rinnakkaiset verkkohaut: taustasäie välittää tuloksen ja
poikkeuksen, Nordnetin rahastohaku toimii valmiiksi avatulla istunnolla, ja
tunnusluvut haetaan jo päätöskurssien aikana."""

from __future__ import annotations

import sys
import threading
import time
import types
from datetime import date

import pytest

from salkku import forward_dividends, fund_navs, nordnet_funds, targets
from salkku.background import Task as _Background
from salkku.config import Settings


def test_tausta_palauttaa_tuloksen_ja_poikkeuksen():
    assert _Background(lambda a, b: a + b, 2, 3).result() == 5

    def rikki():
        raise ValueError("verkko")

    job = _Background(rikki)
    with pytest.raises(ValueError, match="verkko"):
        job.result()


def test_tausta_ajaa_toisessa_saikeessa():
    main = threading.get_ident()
    assert _Background(threading.get_ident).result() != main


class _Resp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise _FakeRequests.RequestException(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def _row(isin, currency, price, ms):
    return {"instrument_info": {"isin": isin, "currency": currency},
            "price_info": {"last": {"price": price}, "tick_timestamp": ms}}


class _FakeRequests(types.ModuleType):
    class RequestException(Exception):
        pass

    def __init__(self, answers):
        super().__init__("requests")
        self.answers = answers
        self.seen_cookies: list[dict] = []
        outer = self

        class Session:
            def __init__(self):
                self.headers = {}
                self.cookies = _Cookies()

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def close(self):
                pass

            def get(self, url, params=None, timeout=None):
                if params is None:                    # etusivu: evästeet
                    self.cookies.update({"NEXT": "abc"})
                    return _Resp({})
                outer.seen_cookies.append(dict(self.cookies))
                answer = outer.answers[params["free_text_search"]]
                if isinstance(answer, Exception):
                    raise answer
                return answer

        self.Session = Session


class _Cookies(dict):
    def get_dict(self):
        return dict(self)


def test_rahastohaku_jarjestys_virheet_evasteet(monkeypatch):
    """Kolme rahastoa: yksi arvolla, yksi ilman (lopullinen None), yksi
    verkkovirheellä (puuttuu tuloksesta). Varoitukset ISIN-järjestyksessä,
    ja jokainen pyyntö saa etusivun evästeen."""
    ms = 1_763_164_800_000                         # 15.11.2025 00:00 UTC
    fake = _FakeRequests({
        "FI0001": _Resp({"results": [_row("FI0001", "EUR", 12.5, ms)]}),
        "FI0002": _Resp({"results": []}),
        "FI0003": _FakeRequests.RequestException("katko"),
    })
    monkeypatch.setitem(sys.modules, "requests", fake)
    navs, warnings = nordnet_funds.fetch_fund_navs(
        {"FI0003": "EUR", "FI0001": "EUR", "FI0002": "EUR"})

    assert navs == {"FI0001": (date(2025, 11, 15), 12.5), "FI0002": None}
    assert warnings == [
        "FI0002: Nordnetista ei löytynyt rahastoarvoa.",
        "FI0003: Nordnetin rahastoarvon haku epäonnistui (RequestException).",
    ]
    assert fake.seen_cookies == [{"NEXT": "abc"}] * 3


def test_rahastohaku_valmiilla_istunnolla(monkeypatch):
    """Valmiiksi avattu istunto (open_session taustalla) kelpaa sellaisenaan:
    etusivua ei haeta uudelleen, ja tyhjä haku vain sulkee istunnon."""
    ms = 1_763_164_800_000
    fake = _FakeRequests({"FI0001": _Resp({"results": [_row("FI0001", "EUR", 3.0, ms)]})})
    monkeypatch.setitem(sys.modules, "requests", fake)
    session, warnings = nordnet_funds.open_session()
    assert warnings == [] and dict(session.cookies) == {"NEXT": "abc"}
    calls = []
    real_get = session.get
    session.get = lambda url, params=None, timeout=None: (
        calls.append(params), real_get(url, params, timeout))[1]
    closed = []
    session.close = lambda: closed.append(True)

    navs, warnings = nordnet_funds.fetch_fund_navs({"FI0001": "EUR"}, session=session)

    assert navs == {"FI0001": (date(2025, 11, 15), 3.0)} and warnings == []
    assert calls == [{"free_text_search": "FI0001", "limit": 5}]   # ei etusivua
    assert nordnet_funds.fetch_fund_navs({}, session=session) == ({}, [])
    assert closed == [True]


def test_tunnusluvut_haetaan_jo_paatoskurssien_aikana(portfolio, monkeypatch):
    """Tunnuslukujen verkkohaku alkaa ennen päätöskurssien jälkeisiä vaiheita
    (tässä valuuttakurssit), ja osakelista tarkistetaan päätöskurssien
    jälkeen: rahastoksi osoittautunutta ei talleteta, uusi osake haetaan
    perään. Kirjoitukset tehdään latauksen omassa säikeessä."""
    import conftest

    from salkku import fundamentals, service

    if conftest._SAMPLE_DIR is None:
        pytest.skip("kirjoittaa kantaan: vain esimerkkisalkulla")
    settings = Settings.load()
    settings.offline = False
    svc = service.PortfolioService(settings)
    started = threading.Event()
    seen: dict[str, object] = {}
    downloads: list[list[str]] = []
    saved: list[tuple[list[str], int]] = []
    lists = iter([["A.HE", "RAHASTO"], ["A.HE", "UUSI.HE"]])

    def download(tickers, today=None):
        downloads.append(list(tickers))
        started.set()
        return [(t, None) for t in tickers]

    def fx(*a, **k):
        seen["started_before_fx"] = started.wait(2)
        return 0, []

    def save(store, results, now=None):
        saved.append(([t for t, _ in results], threading.get_ident()))
        return 0

    try:
        monkeypatch.setattr(targets, "equity_tickers", lambda *a: next(lists))
        monkeypatch.setattr(svc, "_fetch_new_fx", fx)
        monkeypatch.setattr(svc.market, "fetch", lambda plan, **k: (0, []))
        monkeypatch.setattr(forward_dividends, "due", lambda *a, **k: [])
        monkeypatch.setattr(fund_navs, "todo", lambda *a, **k: {})
        monkeypatch.setattr(service, "fetch_live", lambda t: ({}, []))
        monkeypatch.setattr(service.autoticker, "resolve", lambda *a, **k: [])
        monkeypatch.setattr(fundamentals, "due", lambda store, t, today, now=None: list(t))
        monkeypatch.setattr(fundamentals, "download", download)
        monkeypatch.setattr(fundamentals, "save", save)
        svc.load(live=True)
    finally:
        svc.close()

    assert seen["started_before_fx"] is True
    assert downloads == [["A.HE", "RAHASTO"], ["UUSI.HE"]]
    me = threading.get_ident()
    assert saved == [(["A.HE"], me), (["UUSI.HE"], me)]


def _load_with_nordnet(monkeypatch, todos, opened_session):
    """Lataa esimerkkisalkku verkkotilassa niin, että verkkohaut on korvattu.
    ``todos``: fund_navs.todo-kutsujen vastaukset järjestyksessä (ennen ja
    jälkeen päätöskurssien). Palauttaa (havainnot, latauksen tulos)."""
    import conftest

    from salkku import nordnet_funds, service

    if conftest._SAMPLE_DIR is None:
        pytest.skip("kirjoittaa kantaan: vain esimerkkisalkulla")
    settings = Settings.load()
    settings.offline = False
    svc = service.PortfolioService(settings)
    opened = threading.Event()
    seen: dict[str, object] = {"fetched": []}
    answers = iter(todos)

    def open_session(timeout=20.0):
        opened.set()
        return opened_session

    def fetch(targets, timeout=20.0, session=None):
        seen["fetched"].append((targets, session))
        return {"FI0001": None}, ["varoitus"]

    def fx(*a, **k):
        seen["opened_before_fx"] = opened.wait(2)
        return 0, []

    def store(_store, t, navs, expected, now=None):
        seen["stored"] = (t, navs, threading.get_ident())
        return 0

    try:
        monkeypatch.setattr(svc, "_fetch_new_fx", fx)
        monkeypatch.setattr(targets, "fund_targets", lambda *a: {"0PRAHASTO.F": ("FI0001", "EUR")})
        monkeypatch.setattr(svc.market, "fetch", lambda plan, **k: (0, []))
        monkeypatch.setattr(forward_dividends, "due", lambda *a, **k: [])
        monkeypatch.setattr(fund_navs, "todo", lambda *a, **k: dict(next(answers)))
        monkeypatch.setattr(fund_navs, "save", store)
        monkeypatch.setattr(service, "fetch_live", lambda t: ({}, []))
        monkeypatch.setattr(service.autoticker, "resolve", lambda *a, **k: [])
        monkeypatch.setattr(service.fundamentals, "due", lambda *a, **k: [])
        monkeypatch.setattr(nordnet_funds, "open_session", open_session)
        monkeypatch.setattr(nordnet_funds, "fetch_fund_navs", fetch)
        said: list[str] = []
        result = svc.load(progress=said.append, live=True)
    finally:
        svc.close()
    seen["said"] = said
    return seen, result


_TODO = {"0PRAHASTO.F": ("FI0001", "EUR")}


def test_nordnet_istunto_avataan_ennen_paatoskursseja(portfolio, monkeypatch):
    """Nordnet-istunto avataan taustalla jo ennen päätöskurssien jälkeisiä
    vaiheita, ja sama istunto annetaan rahastohaulle; tulokset kirjataan
    latauksen omassa säikeessä."""
    marker = object()
    seen, result = _load_with_nordnet(monkeypatch, [_TODO, _TODO], (marker, []))

    assert seen["opened_before_fx"] is True
    assert seen["fetched"] == [({"FI0001": "EUR"}, marker)]
    assert seen["stored"] == (_TODO, {"FI0001": None}, threading.get_ident())
    assert "varoitus" in result.state.warnings
    assert any(m.startswith("Haetaan rahastojen arvot") for m in seen["said"])


def test_nordnet_esiavauksen_virhe_yritetaan_uudelleen(portfolio, monkeypatch):
    """Esiavaus epäonnistui (hetkellinen katko latauksen alussa): rahastot
    haetaan silti uudella istunnolla, kun ne tiedetään."""
    seen, result = _load_with_nordnet(monkeypatch, [_TODO, _TODO], (None, ["ei yhteyttä"]))

    assert seen["fetched"] == [({"FI0001": "EUR"}, None)]       # oma istunto
    assert seen["stored"] == (_TODO, {"FI0001": None}, threading.get_ident())
    assert "varoitus" in result.state.warnings


def test_nordnet_turha_esiavaus_vain_suljetaan(portfolio, monkeypatch):
    """Päätöskurssit poistivat tarpeen: esiavattu istunto annetaan tyhjälle
    haulle (joka sulkee sen), eikä tuloksia kirjata."""
    marker = object()
    seen, result = _load_with_nordnet(monkeypatch, [_TODO, {}], (marker, []))

    assert "stored" not in seen
    assert "varoitus" not in result.state.warnings
    # Tilarivi ei väitä hakevansa rahastoja, kun Nordnetiin ei mennä.
    assert not any("rahastojen arvot" in m for m in seen["said"])
    deadline = time.monotonic() + 2
    while not seen["fetched"] and time.monotonic() < deadline:
        time.sleep(0.01)
    assert seen["fetched"] == [({}, marker)]


def _fake_nordnet(marker, calls):
    def fetch(targets, session=None):
        calls.append((targets, session))
        return ({"FI0001": None} if targets else {}), []
    return types.SimpleNamespace(open_session=lambda: (marker, []), fetch_fund_navs=fetch)


def test_nordnet_hidas_lataus_kayttaa_esiavattua_istuntoa():
    """Rahastot voi antaa milloin tahansa: aikarajaa ei ole, ja esiavattu
    istunto kelpaa myös hitaan latauksen jälkeen."""
    from salkku import service

    marker = object()
    calls = []
    opened = threading.Event()
    fake = _fake_nordnet(marker, calls)
    real_open = fake.open_session
    fake.open_session = lambda: (opened.set(), real_open())[1]
    job = service._NordnetJob(fake)
    assert opened.wait(2)
    job.send({"FI0001": "EUR"})
    assert job.result() == ({"FI0001": None}, [])
    assert calls == [({"FI0001": "EUR"}, marker)]


def test_nordnet_kaatunut_lataus_sulkee_istunnon_heti(monkeypatch):
    """Verkkohakuvaihe kaatuu ennen kuin rahastot annetaan: työ perutaan
    heti (background.Jobs), istunto suljetaan eikä säie jää odottamaan;
    poikkeus välittyy."""
    from salkku import service

    marker = object()
    calls = []
    svc = object.__new__(service.PortfolioService)

    def crashing_fetch(jobs, *_args):
        jobs.adopt(service._NordnetJob(_fake_nordnet(marker, calls)))
        raise RuntimeError("kaatui")

    monkeypatch.setattr(svc, "_fetch_all", crashing_fetch, raising=False)
    with pytest.raises(RuntimeError, match="kaatui"):
        svc._fetch(None, False, False, {}, [], [])
    deadline = time.monotonic() + 2
    while not calls and time.monotonic() < deadline:
        time.sleep(0.01)
    assert calls == [({}, marker)]


def test_nordnet_peruutus_ja_toinen_peruutus():
    from salkku import service

    marker = object()
    calls = []
    job = service._NordnetJob(_fake_nordnet(marker, calls))
    job.cancel()
    assert job.result() == ({}, [])
    assert calls == [({}, marker)]
    job.cancel()                                  # toinen peruutus ei kaadu


def test_yahoo_katto_rajaa_samanaikaiset_haut(monkeypatch):
    """Kaikki Yahoo-haut jakavat saman katon, vaikka ne tulisivat eri
    säievarannoista yhtä aikaa."""
    from concurrent.futures import ThreadPoolExecutor

    from salkku import yahoo

    monkeypatch.setattr(yahoo, "_slots", threading.BoundedSemaphore(3))
    lock = threading.Lock()
    running = [0, 0]                              # nyt, enimmillään

    @yahoo.limited
    def one(_):
        with lock:
            running[0] += 1
            running[1] = max(running[1], running[0])
        time.sleep(0.02)
        with lock:
            running[0] -= 1

    with ThreadPoolExecutor(10) as pool:
        list(pool.map(one, range(20)))
    assert running[1] == 3


def test_muut_kuin_yahoo_haut_eivat_varaa_paikkaa(monkeypatch, tmp_path):
    """Nasdaq-indeksi (ei Yahoo) ja muistista löytyvä kryptojen 24 h
    -lähtöarvo eivät jonota Yahoo-paikkaa: täysi katto ei pysäytä niitä."""
    from datetime import UTC, datetime

    from salkku import live, yahoo
    from salkku.market import NASDAQ_INDEXES, MarketData
    from salkku.pricestore import PriceStore

    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(yahoo, "_slots", slots)
    assert slots.acquire(blocking=False)          # katto täynnä
    try:
        market = MarketData(PriceStore(tmp_path / "p.db"), Settings())
        monkeypatch.setattr(MarketData, "_fetch_nasdaq",
                            staticmethod(lambda result, end: result))
        index = sorted(NASDAQ_INDEXES)[0]
        got = _Background(market._fetch_one, None, index, date(2026, 11, 1),
                          date(2026, 11, 2), date(2026, 11, 1))
        assert got._thread.join(1) is None and not got._thread.is_alive()
        assert got.result().ticker == index

        at = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
        monkeypatch.setattr(live, "cached_ref", lambda ticker, when: 7.0)
        ref = _Background(live._fetch_ref_one, None,
                          types.SimpleNamespace(ticker="BTC-EUR", time=at))
        ref._thread.join(1)
        assert not ref._thread.is_alive() and ref.result() == 7.0
    finally:
        slots.release()


# ------------------------------------------------- Yahoo-katon vartija

_YAHOO_CALLS = {"Ticker", "Tickers", "Search", "download"}


def _yahoo_call(node) -> bool:
    import ast

    if not isinstance(node, ast.Call):
        return False
    f = node.func
    if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
        return f.value.id == "yf" and f.attr in _YAHOO_CALLS
    return isinstance(f, ast.Name) and f.id == "YfData"


def _uncovered_yahoo_calls(trees: dict[str, object]) -> list[tuple[str, int, str]]:
    """Yahoo-kutsut, jotka eivät ole katon alla: (tiedosto, rivi, funktio).

    Funktio on katon alla, jos se on @limited, tai jos *jokainen* viittaus
    siihen — kutsu tai pelkkä nimi (``pool.map(apuri)``), missä tahansa
    tiedostossa — on katon alla olevan funktion sisällä. Moduulitason
    viittaus ei ole koskaan katon alla. Nimet ovat koko pakkauksen
    yhteisiä: saman niminen funktio toisessa tiedostossa tekee arviosta
    varovaisemman, ei löysempää."""
    import ast

    defs: list[tuple[str, ast.AST]] = []           # (tiedosto, funktio)
    users: dict[str, set[str]] = {}                # nimi -> viittaajat
    module_level = "<moduuli>"

    def is_limited(fn) -> bool:
        return any(isinstance(d, ast.Name) and d.id == "limited"
                   or isinstance(d, ast.Attribute) and d.attr == "limited"
                   for d in fn.decorator_list)

    def visit(node, owner: str, file: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                defs.append((file, child))
                visit(child, child.name, file)
                continue
            ref = (child.id if isinstance(child, ast.Name)
                   else child.attr if isinstance(child, ast.Attribute) else None)
            if ref is not None:
                users.setdefault(ref, set()).add(owner)
            visit(child, owner, file)

    for file, tree in trees.items():
        visit(tree, module_level, file)
    names = {fn.name for _f, fn in defs}
    limited_names = {fn.name for _f, fn in defs if is_limited(fn)}
    # Saman nimen kaikki määrittelyt koristeltuja -> nimi katon alla.
    covered = {n for n in limited_names
               if all(is_limited(fn) for _f, fn in defs if fn.name == n)}
    changed = True
    while changed:
        changed = False
        for n in names - covered:
            who = users.get(n, set()) - {n}
            if who and who <= covered:
                covered.add(n)
                changed = True
    return [(f, node.lineno, fn.name) for f, fn in defs if fn.name not in covered
            for node in ast.walk(fn) if _yahoo_call(node)]


def test_jokainen_yahoo_kutsu_on_katon_alla():
    """Jokainen ``yf.Ticker``-, ``yf.Search``- tai ``YfData``-kutsu on
    @limited-funktiossa tai apurissa, johon viitataan vain sellaisista.
    Uusi Yahoo-haku ei siis voi ohittaa yhteistä kattoa huomaamatta."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "salkku"
    trees = {str(path.relative_to(root.parent)): ast.parse(path.read_text(encoding="utf-8"))
             for path in sorted(root.rglob("*.py"))}
    bad = [f"{f}:{line} {name}" for f, line, name in _uncovered_yahoo_calls(trees)]
    assert bad == [], "Yahoo-kutsu ilman @limited-kattoa:\n" + "\n".join(bad)


def test_vartija_huomaa_koristamattoman_kutsun():
    """Vartijan oma testi: koristelematon kutsu löytyy; koristeltu ja apuri,
    johon viitataan vain siitä, eivät. Apuri löytyy, jos siihen viitataan
    katon ulkopuolelta: toisesta tiedostosta, funktioviitteenä
    (``pool.map``) tai moduulitasolla."""
    import ast

    a = """
@limited
def ok(yf):
    return apuri(yf)

def apuri(yf):
    return yf.Ticker("A")

def huono(yf):
    return yf.Search("B")

def jaettu(yf):
    return YfData()

@limited
def ok2(yf):
    return jaettu(yf)

def viite(yf):
    return yf.Ticker("C")

@limited
def ok3(yf):
    return viite(yf)

def ajo(pool, yf):
    return pool.map(viite, [yf])

def moduulista(yf):
    return yf.Ticker("D")

@limited
def ok4(yf):
    return moduulista(yf)

X = moduulista
"""
    b = """
def muualta(yf):
    return jaettu(yf)
"""
    got = _uncovered_yahoo_calls({"a.py": ast.parse(a), "b.py": ast.parse(b)})
    assert got == [("a.py", 10, "huono"), ("a.py", 13, "jaettu"),
                   ("a.py", 20, "viite"), ("a.py", 30, "moduulista")]


def _blocked_until_release(fn, *args):
    """Aja ``fn`` täyden katon aikana: palauttaa (odottiko, tulos)."""
    from salkku import yahoo

    slots = threading.BoundedSemaphore(1)
    yahoo._slots, old = slots, yahoo._slots
    try:
        assert slots.acquire(blocking=False)
        job = _Background(fn, *args)
        job._thread.join(0.2)
        waited = job._thread.is_alive()
        slots.release()
        return waited, job.result()
    finally:
        yahoo._slots = old


class _QuoteYf:
    """yfinance-korvike: tunnuksella on viiden päivän kurssit ja metat."""

    class Ticker:
        def __init__(self, symbol):
            import pandas as pd

            self.symbol = symbol
            self._df = pd.DataFrame(
                {"Close": [10.0], "Low": [9.0], "High": [11.0]},
                index=pd.to_datetime(["2026-11-02"]))
            self.history_metadata = {"currency": "EUR", "instrumentType": "EQUITY"}

        def history(self, *a, **k):
            return self._df

        def get_history_metadata(self):
            return self.history_metadata

    class Search:
        def __init__(self, isin, max_results=10):
            self.quotes = [{"symbol": "TEST.HE"}]


def test_tunnushaku_odottaa_yahoo_paikkaa():
    from salkku.market import lookup_quote

    waited, (info, answered) = _blocked_until_release(lookup_quote, _QuoteYf, "TEST.HE")
    assert waited and answered and info.currency == "EUR"


def test_isin_haku_odottaa_yahoo_paikkaa(monkeypatch):
    from salkku import autoticker

    monkeypatch.setitem(sys.modules, "yfinance", _QuoteYf)
    waited, found = _blocked_until_release(
        autoticker.yahoo_lookup, "FI0000000001", "EUR", [(date(2026, 11, 2), 10.0)])
    assert waited and found == ("TEST.HE", 1)
