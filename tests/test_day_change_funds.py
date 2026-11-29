"""Päivän muutos viiveellä julkaistaville rahastoille."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from fakes import DAY0, tx

from salkku.engine import build_state
from salkku.instruments import Instrument, Registry, Source
from salkku.live import LiveQuote
from salkku.models import Kind


def _d(n: int) -> date:
    return DAY0 + timedelta(days=n)


def _buy(day, key, qty, price):
    return tx(day, Kind.BUY, -qty * price, qty=qty, price=price, isin=key,
              security=key, row_id=f"{day:03d}B{key}")


def _quote(ticker, price, day, currency="EUR", kind="EQUITY"):
    t = datetime(day.year, day.month, day.day, 14, 0, tzinfo=UTC)
    return LiveQuote(ticker, price, t, day, currency, "REGULAR", kind)


def _fund_registry():
    return Registry(items={
        "FI1": Instrument("FI1", "Hel Oyj", "HEL.HE", "EUR", Source.YAHOO),
        "FND": Instrument("FND", "Indeksirahasto", "0PFUND.F", "EUR", Source.YAHOO),
    })


def _fund_state(store, fund_navs, as_of, quotes=None):
    """DAY0 = ma: päivä 3 = to, 4 = pe, 7 = ma."""
    store.upsert("HEL.HE", [(_d(i), 10.0) for i in range(5)])
    store.upsert("0PFUND.F", fund_navs)
    txs = [tx(0, Kind.DEPOSIT, 3000.0), _buy(0, "FI1", 100, 10), _buy(0, "FND", 10, 100)]
    return build_state(txs, _fund_registry(), store, DAY0, as_of,
                       quotes=quotes, nav_lag={"FND"})


def test_rahaston_paivan_muutos_on_viimeisin_muutos(store):
    """Maanantaina perjantain arvo on uusin: rivi näyttää pe − to, vaikka
    perjantain päätöksessä (vertailupäivä) se on jo mukana."""
    from salkku.service import performance_for

    navs = [(_d(i), 100.0) for i in range(4)] + [(_d(4), 97.0)]
    st = _fund_state(store, navs, _d(7),
                     quotes={"HEL.HE": _quote("HEL.HE", 10.5, _d(7))})
    fund = next(h for h in st.holdings if h.position.key == "FND")
    stock = next(h for h in st.holdings if h.position.key == "FI1")
    assert fund.day_change == pytest.approx(-30.0)
    assert fund.change_from == _d(3)
    assert fund.day_change_pct == pytest.approx(-0.03)
    assert stock.day_change == pytest.approx(50.0) and stock.change_from is None

    d = st.day
    assert d.total == pytest.approx(20.0)
    assert d.nav_adjust == pytest.approx(30.0)
    assert d.ref_equity == pytest.approx(st.history_now[-2].equity + 30.0)
    p = performance_for(st).period("1PV", "1 pv")
    assert p.profit_eur == pytest.approx(d.total)
    assert p.start_equity == pytest.approx(d.ref_equity)
    assert p.holdings_twr == pytest.approx(d.holdings / d.ref_market_value)
    # Viikon jakso päivämäärien mukaan: rahaston muutos kerran, ei oikaisua.
    week = performance_for(st).period("1VK", "1 vk")
    assert week.profit_eur == pytest.approx(st.history_now[-1].equity - 3000.0)


def test_rahaston_uudet_osuudet_eivat_saa_edellista_muutosta(store):
    """Löydös 9.11.: perjantaina perjantain arvolla (97) ostetut osuudet
    saivat maanantaina rahaston pe − to -muutoksen, vaikka niitä ei ollut
    torstaina. Vain to-arvopäivänä omistetut 10 osuutta muuttuvat."""
    from salkku.service import performance_for

    navs = [(_d(i), 100.0) for i in range(4)] + [(_d(4), 97.0)]
    store.upsert("HEL.HE", [(_d(i), 10.0) for i in range(5)])
    store.upsert("0PFUND.F", navs)
    txs = [tx(0, Kind.DEPOSIT, 3000.0), _buy(0, "FI1", 100, 10), _buy(0, "FND", 10, 100),
           tx(4, Kind.DEPOSIT, 485.0, row_id="004D"), _buy(4, "FND", 5, 97)]
    st = build_state(txs, _fund_registry(), store, DAY0, _d(7),
                     quotes={"HEL.HE": _quote("HEL.HE", 10.5, _d(7))}, nav_lag={"FND"})
    fund = next(h for h in st.holdings if h.position.key == "FND")
    assert fund.day_change == pytest.approx(-30.0)
    assert st.day.nav_adjust == pytest.approx(30.0)
    assert st.day.total == pytest.approx(20.0)
    assert performance_for(st).period("1PV", "1 pv").profit_eur == pytest.approx(20.0)


def test_rahasto_ostettu_kokonaan_edellisen_arvon_jalkeen(store):
    """Kaikki osuudet ostettu perjantaina: ei oikaisua, muutos 0."""
    navs = [(_d(i), 100.0) for i in range(4)] + [(_d(4), 97.0)]
    store.upsert("HEL.HE", [(_d(i), 10.0) for i in range(5)])
    store.upsert("0PFUND.F", navs)
    txs = [tx(0, Kind.DEPOSIT, 3000.0), _buy(0, "FI1", 100, 10), _buy(4, "FND", 10, 97)]
    st = build_state(txs, _fund_registry(), store, DAY0, _d(7),
                     quotes={"HEL.HE": _quote("HEL.HE", 10.5, _d(7))}, nav_lag={"FND"})
    fund = next(h for h in st.holdings if h.position.key == "FND")
    assert fund.day_change == pytest.approx(0.0) and fund.change_from is None
    assert st.day.nav_adjust == 0.0


def test_vanha_rahastoarvo_nakyy_rivilla_mutta_ei_laskuissa(store):
    """Uusin arvo keskiviikolta, nyt maanantai (odotettu pe-arvo puuttuu):
    rivi näyttää viimeisimmän oman muutoksen (ti → ke), mutta kortissa ja
    "1 pv" -jaksossa rahaston muutos on nolla kuten Nordnetissa."""
    from salkku.service import performance_for

    navs = [(_d(i), 100.0) for i in range(2)] + [(_d(2), 95.0)]
    st = _fund_state(store, navs, _d(7),
                     quotes={"HEL.HE": _quote("HEL.HE", 10.5, _d(7))})
    fund = next(h for h in st.holdings if h.position.key == "FND")
    assert fund.day_change == pytest.approx(-50.0)
    assert fund.day_change_pct == pytest.approx(-0.05)
    assert fund.change_from == _d(1) and not fund.change_counted
    assert st.day.nav_adjust == 0.0
    assert st.day.total == pytest.approx(50.0)
    assert performance_for(st).period("1PV", "1 pv").profit_eur == pytest.approx(50.0)
    assert sum(h.day_change for h in st.holdings if h.change_counted) == pytest.approx(
        st.day.holdings - st.day.closed_today)


def test_odotettu_arvo_verrataan_vanhempaan_arvoon(store):
    """Tiistaina odotetaan maanantain arvoa; edellinen arvo on torstailta
    (pe-arvo puuttuu): muutos ma − to on mukana laskuissa."""
    navs = [(_d(i), 100.0) for i in range(4)] + [(_d(7), 98.0)]
    st = _fund_state(store, navs, _d(8),
                     quotes={"HEL.HE": _quote("HEL.HE", 10.5, _d(8))})
    fund = next(h for h in st.holdings if h.position.key == "FND")
    assert fund.change_counted and fund.change_from == _d(3)
    assert fund.day_change == pytest.approx(-20.0)
    assert st.day.nav_adjust == pytest.approx(20.0)


def test_ilman_rahastolistaa_ennallaan(store):
    navs = [(_d(i), 100.0) for i in range(4)] + [(_d(4), 97.0)]
    store.upsert("HEL.HE", [(_d(i), 10.0) for i in range(5)])
    store.upsert("0PFUND.F", navs)
    txs = [tx(0, Kind.DEPOSIT, 3000.0), _buy(0, "FI1", 100, 10), _buy(0, "FND", 10, 100)]
    st = build_state(txs, _fund_registry(), store, DAY0, _d(7),
                     quotes={"HEL.HE": _quote("HEL.HE", 10.5, _d(7))})
    assert st.day.total == pytest.approx(50.0) and st.day.nav_adjust == 0.0


def test_rahastot_tunnistetaan(tmp_path, monkeypatch):
    from salkku.service import PortfolioService

    svc = PortfolioService.__new__(PortfolioService)
    svc.registry = Registry(items={
        "A": Instrument("A", "Osake", "AAA.HE", "EUR", Source.YAHOO),
        "B": Instrument("B", "Rahasto", "0P0001.F", "EUR", Source.YAHOO),
        "C": Instrument("C", "Nordnet-rahasto", "NORDNET:C", "EUR", Source.NORDNET),
        "D": Instrument("D", "Yahoo-rahasto", "FUND.X", "EUR", Source.YAHOO),
        "E": Instrument("E", "Johdettu", None, "EUR", Source.TRANSACTIONS),
    })
    from salkku.market import QuoteInfo
    svc.market = type("M", (), {
        "quote_info": staticmethod(
            lambda t: QuoteInfo("EUR", "Europe/Berlin", "MUTUALFUND") if t == "FUND.X"
            else None)})()
    from salkku.config import Settings
    from salkku.targets import FetchTargets

    assert FetchTargets(svc.registry, svc.market, Settings()).fund_keys() == {"B", "C", "D"}


def test_ulkomaisen_rahaston_lahtoarvo_vertailupaivan_valuuttakurssilla(store):
    """Löydös 12.11.: SEK-rahasto nousi kruunuina, mutta lähtöarvo
    (edellinen NAV) euroistettiin oman arvopäivänsä kurssilla, jolloin päivän
    muutokseen tuli kahden päivän valuuttamuutos. Lähtöarvo euroistetaan
    vertailupäivän R kurssilla, kuten muillakin omistuksilla.

    DAY0 = ma; kaupankäyntipäivä to (3), R = ke (2). Rahaston uusin arvo ke
    102 SEK, edellinen ti 100 SEK. EUR/SEK ti 9,9, ke 10,0, to 10,1."""
    reg = Registry(items={
        "FI1": Instrument("FI1", "Hel Oyj", "HEL.HE", "EUR", Source.YAHOO),
        "FND": Instrument("FND", "Ruotsi-rahasto", "0PSEK.ST", "SEK", Source.YAHOO),
    })
    store.upsert("HEL.HE", [(_d(i), 10.0) for i in range(4)])
    store.upsert("0PSEK.ST", [(_d(0), 100.0), (_d(1), 100.0), (_d(2), 102.0)])
    store.upsert("EURSEK=X", [(_d(0), 9.9), (_d(1), 9.9), (_d(2), 10.0), (_d(3), 10.1)])
    txs = [tx(0, Kind.DEPOSIT, 3000.0), _buy(0, "FI1", 100, 10), _buy(0, "FND", 10, 100 / 9.9)]
    st = build_state(txs, reg, store, DAY0, _d(3), nav_lag={"FND"})
    fund = next(h for h in st.holdings if h.position.key == "FND")
    assert fund.change_from == _d(1)
    # 10 × (102 / 10,1 − 100 / 10,0); oman päivän kurssilla olisi
    # 10 × (102 / 10,1 − 100 / 9,9) ≈ −0,02 €.
    assert fund.day_change == pytest.approx(10 * (102 / 10.1 - 10.0))


def test_odottavan_rahaston_laskettu_osa_tasmaa_korttiin(store):
    """Odotettu pe-arvo puuttuu, ja rahastoa ostetaan tänään eri hinnalla
    kuin sen uusin arvo. Ostohinnan ero (−1 €) on laskuissa, mutta rivi
    näyttää vain rahaston oman viimeisimmän muutoksen (ti → ke, −50 €).
    Kortin erittely (omistukset = holdings − suljetut) täsmää summaan."""
    registry = Registry(items={
        "FI1": Instrument("FI1", "Hel Oyj", "HEL.HE", "EUR", Source.YAHOO),
        "FND": Instrument("FND", "Indeksirahasto", "0PFUND.F", "EUR", Source.YAHOO),
    })
    store.upsert("HEL.HE", [(_d(i), 10.0) for i in range(5)])
    store.upsert("0PFUND.F", [(_d(0), 100.0), (_d(1), 100.0), (_d(2), 95.0)])
    txs = [tx(0, Kind.DEPOSIT, 3000.0), _buy(0, "FI1", 100, 10),
           _buy(0, "FND", 10, 100), _buy(7, "FND", 1, 96)]
    st = build_state(txs, registry, store, DAY0, _d(7),
                     quotes={"HEL.HE": _quote("HEL.HE", 10.5, _d(7))}, nav_lag={"FND"})
    fund = next(h for h in st.holdings if h.position.key == "FND")
    assert not fund.change_counted
    assert fund.day_change == pytest.approx(-50.0)
    assert fund.day_change_pct == pytest.approx(-0.05)
    assert st.day.by_key["FND"] == pytest.approx(-1.0)
    assert st.day.total == pytest.approx(49.0)
    # Erittelyn "omistukset": 50 (osake) − 1 (rahaston osto), ei pelkät
    # laskuihin tulevat rivit (50).
    assert st.day.closed_today == 0.0
    assert st.day.holdings - st.day.closed_today == pytest.approx(49.0)
