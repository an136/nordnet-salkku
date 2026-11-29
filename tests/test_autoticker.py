"""Uuden instrumentin hintalähteen automaattinen haku — ilman verkkoa."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

from fakes import DAY0, tx

from salkku.autoticker import is_candidate, resolve, trade_prices, verify
from salkku.instruments import AUTO_NOTE, Instrument, Source, nordnet_ticker
from salkku.models import Kind

ISIN = "IE00BMTD2M99"


def _auto(**kw):
    return Instrument(key=ISIN, name="Rahasto", ticker=None,
                      source=Source.TRANSACTIONS, note=AUTO_NOTE, **kw)


def test_vain_automaattisesti_lisatty_tai_nordnet_lahteinen_on_ehdokas():
    assert is_candidate(_auto())
    assert is_candidate(replace(_auto(), source=Source.NORDNET, ticker=nordnet_ticker(ISIN)))
    # Käsin päätetty kauppahintalähde (eri huomautus) jätetään rauhaan.
    assert not is_candidate(replace(_auto(), note="Käsin: ei markkinadataa"))
    assert not is_candidate(replace(_auto(), ticker="X.F", source=Source.YAHOO))
    assert not is_candidate(replace(_auto(), key="YHTIÖ MERKINTÄSITOUMUS"))


def test_rahaston_varmistus_vaatii_jokaisen_kauppapaivan_tasmaavan():
    d1, d2 = date(2026, 8, 14), date(2026, 9, 22)
    trades = [(d1, 186.658), (d2, 182.505)]
    assert verify({d1: (186.658, 186.658), d2: (182.505, 182.505)}, trades) == 2
    # Puuttuva kauppapäivä (listautumisen jälkeen) tai ~28 % ero hylätään.
    assert verify({date(2026, 8, 13): (1, 1e9), d1: (186.658, 186.658)}, trades) is None
    assert verify({d1: (186.658, 186.658), d2: (233.6, 233.6)}, trades) is None


def test_osakkeen_kauppahinta_osuu_paivan_vaihteluvaliin():
    d1, d2 = date(2026, 3, 13), date(2026, 3, 16)
    assert verify({d1: (6.145, 6.25)}, [(d1, 6.2)]) == 1
    assert verify({d1: (6.145, 6.25)}, [(d1, 6.4)]) is None
    # Yahoo oikaissut historian käänteisellä splitillä -> hylkäys.
    assert verify({d1: (9.74, 9.996), d2: (8.8, 9.2)}, [(d1, 0.496)]) is None


def test_listautumisannin_merkinta_ohitetaan_mutta_jokin_tarkistetaan():
    """Merkintä 28.11. hintaan 8,00, Yahoon ensimmäinen rivi 2.12."""
    ranges = {date(2025, 12, 2): (7.5, 8.2), date(2026, 3, 13): (6.145, 6.25)}
    trades = [(date(2025, 11, 28), 8.0), (date(2026, 3, 13), 6.2)]
    assert verify(ranges, trades) == 1
    # Pelkkä merkintä ilman yhtään tarkistettavaa kauppaa ei riitä.
    assert verify(ranges, trades[:1]) is None


def test_trade_prices_ottaa_vain_kaupat_ja_viimeisimmat():
    txs = [tx(i, Kind.BUY, -100.0, qty=1, price=100 + i, isin=ISIN) for i in range(8)]
    txs.append(tx(9, Kind.DIVIDEND, 5.0, isin=ISIN))
    rows = trade_prices(txs, ISIN)
    assert len(rows) == 5 and rows[-1][1] == 107


def test_yahoo_loytyy_ensin_eika_nordnetia_kysyta():
    inst = _auto()
    txs = [tx(0, Kind.BUY, -500.0, qty=2.68, price=186.658, isin=ISIN)]
    msgs = resolve([inst], txs, DAY0,
                   yahoo=lambda isin, cur, trades: ("0P0001K6NE.F", 1),
                   nordnet=lambda t: (_ for _ in ()).throw(AssertionError("ei kutsuta")))
    assert (inst.ticker, inst.source) == ("0P0001K6NE.F", Source.YAHOO)
    assert inst.resolved_source == Source.YAHOO and msgs


def test_ilman_yahoota_kaytetaan_nordnetia():
    inst = _auto()
    txs = [tx(0, Kind.BUY, -500.0, qty=2.68, price=186.658, isin=ISIN)]
    resolve([inst], txs, DAY0, yahoo=lambda *a: None,
            nordnet=lambda t: ({ISIN: (date(2026, 10, 19), 181.09)}, []))
    assert (inst.ticker, inst.source) == (nordnet_ticker(ISIN), Source.NORDNET)
    assert is_candidate(inst)        # Yahoo-hakua jatketaan myöhemmin


def test_osake_ilman_lahdetta_jaa_kauppahintoihin():
    inst = _auto()
    txs = [tx(0, Kind.BUY, -500.0, qty=10, price=50, isin=ISIN)]
    assert resolve([inst], txs, DAY0, yahoo=lambda *a: None,
                   nordnet=lambda t: ({}, [])) == []
    assert inst.resolved_source == Source.TRANSACTIONS and inst.note == AUTO_NOTE


def test_nordnet_lahteinen_muuttuu_yahooksi_kun_tunnus_loytyy():
    inst = replace(_auto(), source=Source.NORDNET, ticker=nordnet_ticker(ISIN))
    txs = [tx(0, Kind.BUY, -500.0, qty=2.68, price=186.658, isin=ISIN)]
    resolve([inst], txs, DAY0, yahoo=lambda *a: ("0P0001K6NE.F", 1))
    assert (inst.ticker, inst.source) == ("0P0001K6NE.F", Source.YAHOO)
    assert not is_candidate(inst)


def test_nordnet_lahde_kayttaa_kauppahintoja_ennen_ensimmaista_arvoa(tmp_path):
    from datetime import timedelta

    from salkku.instruments import Registry
    from salkku.prices import PriceLookup
    from salkku.pricestore import PriceStore

    store = PriceStore(tmp_path / "p.db")
    inst = replace(_auto(), source=Source.NORDNET, ticker=nordnet_ticker(ISIN))
    reg = Registry(items={ISIN: inst}, path=tmp_path / "i.json")
    store.upsert(inst.ticker, [(DAY0 + timedelta(days=10), 190.0)])
    txs = [tx(0, Kind.BUY, -500.0, qty=2.68, price=186.658, isin=ISIN)]
    pl = PriceLookup(reg, store, txs)
    assert pl.price(ISIN, DAY0 + timedelta(days=5)) == 186.658
    assert pl.is_estimated(ISIN, DAY0 + timedelta(days=5))
    assert pl.price(ISIN, DAY0 + timedelta(days=12)) == 190.0
    assert not pl.is_estimated(ISIN, DAY0 + timedelta(days=12))
    store.close()


def test_nordnet_ei_arvoa_jattaa_kauppahintoihin():
    inst = _auto()
    txs = [tx(0, Kind.BUY, -500.0, qty=10, price=50, isin=ISIN)]
    resolve([inst], txs, DAY0, yahoo=lambda *a: None,
            nordnet=lambda t: ({ISIN: None}, []))
    assert inst.resolved_source == Source.TRANSACTIONS


# ------------------------------------------------------------ verkkokatko


def _offline(*_a):
    from salkku.autoticker import YahooUnavailable
    raise YahooUnavailable(ISIN)


def test_verkkokatko_ei_ole_lopullinen_vastaus():
    """Yahoon tai Nordnetin haku kaatui: instrumenttia ei saa merkitä tälle
    päivälle yritetyksi, muuten ajastettu päivitys ei yrittäisi uudelleen."""
    txs = [tx(0, Kind.BUY, -500.0, qty=10, price=50, isin=ISIN)]

    answered: set[str] = set()
    resolve([_auto()], txs, DAY0, yahoo=_offline,
            nordnet=lambda t: ({ISIN: None}, []), answered=answered)
    assert answered == set()

    answered = set()
    resolve([_auto()], txs, DAY0, yahoo=lambda *a: None,
            nordnet=lambda t: ({}, ["katko"]), answered=answered)
    assert answered == set()


def test_lopullinen_vastaus_kirjataan():
    txs = [tx(0, Kind.BUY, -500.0, qty=10, price=50, isin=ISIN)]
    for yahoo, navs in [
        (lambda *a: ("X.F", 1), {}),                    # Yahoo löytyi
        (lambda *a: None, {ISIN: None}),                # kumpikin: ei ole
        (lambda *a: None, {ISIN: (DAY0, 50.0)}),        # Nordnet-arvo
    ]:
        answered: set[str] = set()
        resolve([_auto()], txs, DAY0, yahoo=yahoo,
                nordnet=lambda t, navs=navs: (navs, []), answered=answered)
        assert answered == {ISIN}


def test_nordnet_lahteinen_ilman_yahoo_vastausta_yritetaan_uudelleen():
    inst = replace(_auto(), source=Source.NORDNET, ticker=nordnet_ticker(ISIN))
    txs = [tx(0, Kind.BUY, -500.0, qty=10, price=50, isin=ISIN)]
    answered: set[str] = set()
    resolve([inst], txs, DAY0, yahoo=_offline, answered=answered)
    assert answered == set() and inst.source == Source.NORDNET


def test_yahoo_haun_kaatuminen_nostaa_poikkeuksen(monkeypatch):
    import sys
    import types

    import pytest

    from salkku.autoticker import YahooUnavailable, yahoo_lookup

    def down(*_a, **_k):
        raise ConnectionError("verkko poikki")

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Search=down))
    with pytest.raises(YahooUnavailable):
        yahoo_lookup(ISIN, "EUR", [(DAY0, 50.0)])

    # Haku vastasi, mutta ehdokkaan kurssihaku kaatui: ei "ei löytynyt".
    search = types.SimpleNamespace(quotes=[{"symbol": "X.F"}])
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(
        Search=lambda *a, **k: search, Ticker=down))
    with pytest.raises(YahooUnavailable):
        yahoo_lookup(ISIN, "EUR", [(DAY0, 50.0)])

    # Haku vastasi tyhjällä ja Yahoo on tavoitettavissa: lopullinen "ei löytynyt".
    empty = types.SimpleNamespace(quotes=[])
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(
        Search=lambda *a, **k: empty, Ticker=_tickers({"^GSPC": True})))
    assert yahoo_lookup(ISIN, "EUR", [(DAY0, 50.0)]) is None


def _tickers(has_data: dict[str, bool]):
    """yf.Ticker-korvike: tunnuksen kurssihaku palauttaa rivin tai — kuten
    yfinance verkkovirheessä — tyhjän taulukon."""
    import types

    import pandas as pd

    def ticker(symbol):
        def history(**_kw):
            if not has_data.get(symbol):
                return pd.DataFrame()
            return pd.DataFrame({"Low": [1.0], "High": [2.0], "Close": [1.5]},
                                index=pd.to_datetime([DAY0]))
        return types.SimpleNamespace(history=history)
    return ticker


def test_nielty_verkkovirhe_ei_ole_ei_loytynyt(monkeypatch):
    """yfinance palauttaa verkkovirheessä tyhjän taulukon eikä nosta
    poikkeusta. Ennen korjausta se luettiin "ei löytynyt" -vastaukseksi, ja
    koko päivän yritys kului; nyt koetus ratkaisee."""
    import sys
    import types

    import pytest

    from salkku.autoticker import YahooUnavailable, yahoo_lookup

    search = types.SimpleNamespace(quotes=[{"symbol": "X.F"}])
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(
        Search=lambda *a, **k: search, Ticker=_tickers({})))
    with pytest.raises(YahooUnavailable):
        yahoo_lookup(ISIN, "EUR", [(DAY0, 50.0)])

    # Haku katkesi jo ehdokaslistaan (virheellinen vastaus = tyhjä lista).
    empty = types.SimpleNamespace(quotes=[])
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(
        Search=lambda *a, **k: empty, Ticker=_tickers({})))
    with pytest.raises(YahooUnavailable):
        yahoo_lookup(ISIN, "EUR", [(DAY0, 50.0)])

    # Yahoo vastaa, ehdokkaalla ei vain ole kursseja: lopullinen vastaus.
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(
        Search=lambda *a, **k: search, Ticker=_tickers({"^GSPC": True})))
    assert yahoo_lookup(ISIN, "EUR", [(DAY0, 50.0)]) is None
