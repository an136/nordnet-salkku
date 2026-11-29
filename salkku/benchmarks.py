"""Vertailuindeksit: euroistetut sarjat tilaan ja niistä luetut tuotot.

:func:`attach` liittää indeksit :class:`PortfolioState`en latauksen
yhteydessä. Muut funktiot lukevat vain tilaa, ja ne kaikki rajaavat
pisteet saman :func:`points`-funktion kautta salkun kaupankäyntipäivään,
jottei "sama aikaväli kuin salkulla" -rajaus voi eriytyä niiden välillä.
"""

from __future__ import annotations

from datetime import date

from . import series
from .models import PortfolioState
from .prices import LivePricer, PriceLookup


def comparison_day(state: PortfolioState) -> date | None:
    """Päivä, jonka muutosta salkun luvut kuvaavat: päivän muutoksen
    kaupankäyntipäivä (päivänsisäinen tai päätös), muuten viimeisin
    kurssipäivä. Vertailuindeksit rajataan tähän, ettei kortti vertaa salkun
    perjantaita indeksin maanantaihin."""
    return state.day.day if state.day is not None else state.price_asof


def attach(state: PortfolioState, codes, store, registry, live, start: date,
           fx: PriceLookup) -> None:
    """Liitä vertailuindeksit euroistettuina — ei suoraan raakana
    tietokannasta, koska osa indekseistä (S&P 500, Nasdaq, MSCI World,
    OMX Tukholma) noteerataan muussa valuutassa kuin eurossa. Sama
    :class:`PriceLookup` jota käytetään omistusten euroistukseen, jotta
    muunnos ei eriydy omaksi, mahdollisesti unohtuvaksi toteutuksekseen.

    ``live``: :class:`salkku.live.LiveQuotes` (päivänsisäiset kurssit)."""
    for code in codes:
        rows = store.series(code, start)
        if not rows:
            continue
        converted = [
            (d, v) for d, v in ((d, fx.price(code, d)) for d, _ in rows)
            if v is not None
        ]
        if converted:
            state.benchmarks[code] = converted

    # Päivänsisäinen arvo vain viimeiseksi pisteeksi KPI-korttien
    # vertailuriveille — ei sarjaan, josta Kehitys-kaavio piirretään.
    pricer = LivePricer(fx, registry, live.quotes, state.as_of)
    for code in state.benchmarks:
        q = live.get(code)
        if q is None or q.session_day > state.as_of:
            continue
        cur = fx.currency(code)
        if q.currency and q.currency != cur:
            continue
        last = fx.market_date(code, state.as_of)
        if last is not None and q.session_day <= last:
            continue                      # päätöskurssi jo talletettu
        rate = pricer.fx_now(cur)
        if rate is None:
            rate = fx.eur_per_unit(code, q.session_day)
        if rate:
            state.benchmark_now[code] = (q.session_day, q.price * rate)


def points(state: PortfolioState, code: str) -> list[tuple[date, float]] | None:
    """Vertailuindeksin pisteet: päätöskurssit rajattuna salkun
    kaupankäyntipäivään ja viimeisenä päivänsisäinen arvo, jos sellainen
    on — tai None jos ei dataa. Yhteinen suodatus :func:`period_return`/
    :func:`day_change`/:func:`last_day`ille ja KPI-korttien €-vertailulle,
    jottei "sama aikaväli kuin salkulla" -rajaus voi eriytyä niiden välillä."""
    rows = state.benchmarks.get(code)
    if not rows:
        return None
    end = comparison_day(state)
    if end is not None:
        rows = [r for r in rows if r[0] <= end]
    live = state.benchmark_now.get(code)
    if live is not None and (end is None or live[0] <= end):
        rows = [r for r in rows if r[0] < live[0]] + [live]
    return rows or None


def period_return(state: PortfolioState, code: str,
                  since: date | None = None) -> tuple[float, date] | None:
    """Vertailuindeksin kumulatiivinen tuotto ja sen tosiasiallinen alkupäivä.

    Lähtökohta haetaan :func:`salkku.series.benchmark_base_point`illa —
    sama funktio jota Kehitys-kaavion %-lukema (:func:`salkku.series.
    benchmark_base`) käyttää, joten ne eivät voi enää eriytyä hiljaa
    toisistaan (havaittu aiemmin käytännössä Tuotto kuukaudessa/vuodessa
    -korteilla, joiden jakso alkaa kesken indeksin datan: oma, käsin
    kirjoitettu toteutus käytti eri lähtöpistettä kuin kaavio).

    Yläpäästä rajataan ``state.price_asof``-päivään, ettei vertailu
    ulotu pidemmälle kuin salkun oma price_asof-ankkuroitu tuottoluku
    (indeksi voi olla haettu tuoreemmaksi kuin joku yksittäinen osake).

    Palautettu alkupäivä voi olla myöhempi kuin pyydetty ``since``, jos
    indeksillä (esim. myöhemmin listautuneella rahastolla) ei ole dataa
    niin pitkälle taaksepäin — kutsuja voi tällöin merkitä tuoton
    osittaiseksi vertailuksi.
    """
    rows = points(state, code)
    if rows is None or len(rows) < 2:
        return None
    base = rows[0] if since is None else series.benchmark_base_point(rows, since)
    if base is None or base[1] <= 0:
        return None
    return rows[-1][1] / base[1] - 1.0, base[0]


def day_change(state: PortfolioState, code: str) -> tuple[float, date] | None:
    """Vertailuindeksin muutos edellisestä päätöskurssista ja sen päivä.

    Yläpäästä rajataan ``state.price_asof``-päivään, jotta muutos mitataan
    samalta päivältä kuin salkun oma päivän muutos. Ilman rajausta indeksi
    voi olla haettu tuoreemmaksi kuin salkun osakkeet, jolloin kortti
    vertaisi salkun perjantaita indeksin torstaihin.

    Palautettu päivä voi silti olla ``price_asof``ia aiempi, jos indeksillä
    ei ole kurssia sille päivälle — kutsuja voi tällöin merkitä vertailun
    eriaikaiseksi.
    """
    rows = points(state, code)
    if rows is None or len(rows) < 2 or rows[-2][1] <= 0:
        return None
    return rows[-1][1] / rows[-2][1] - 1.0, rows[-1][0]


def last_day(state: PortfolioState, code: str) -> date | None:
    """Vertailuindeksin viimeisin tunnettu päivä (rajattuna ``price_asof``iin).

    Eri asia kuin :func:`period_return`in palauttama alkupäivä (jakson
    base) — tätä käytetään KPI-korttien vertailurivin LOPPUpisteen
    tuoreuden tarkistukseen (ks. ``kpi_bar.KpiBar._benchmark_rows``): jos
    indeksin data on jäänyt jälkeen (esim. Yahoon tilapäinen datakatko),
    %-luku laskettaisiin muuten hiljaa vanhentuneen pisteen perusteella.
    """
    rows = points(state, code)
    return rows[-1][0] if rows else None
