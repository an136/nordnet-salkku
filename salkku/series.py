"""Kehityskaavion sarjalaskenta ilman Qt-riippuvuutta.

Nämä funktiot ratkaisevat *mitä* kaaviossa lukee; :mod:`salkku.ui.charts`
vastaa vain siitä miltä se näyttää. Erottelu on tässä siksi, että kaavion
luvut on voitava testata samaa dataa vasten kuin Tuottojaksot-taulukon luvut —
ne kaksi ovat eri koodipolkuja samaan kysymykseen, ja juuri niiden hiljainen
eriytyminen on ollut tämän ohjelman toistuvin virhelähde.

Keskeinen sääntö: **jakso mitataan aina ikkunaa edeltävästä päivästä**, samoin
kuin :meth:`salkku.performance.Performance.period`. Ikkunan ensimmäisen päivän
oma muutos kuuluu jaksoon.
"""

from __future__ import annotations

import bisect
from datetime import date, timedelta

from .models import DaySnapshot
from .performance import MIN_INDEX, period_start, prior_index


def window(
    history: list[DaySnapshot], period: str, as_of: date | None = None
) -> list[DaySnapshot]:
    """Jakson päivät. ``as_of`` = viimeisin päivä jolta on aidosti kurssidataa."""
    if not history:
        return []
    end = as_of or history[-1].day
    start = period_start(period, end, history[0].day)
    rows = [s for s in history if start <= s.day <= end]
    # Yhden päivän ikkuna on täysin kelvollinen (jakso "1 pv"): tuotto
    # mitataan silloinkin edeltävästä päivästä, joten luku on oikein vaikka
    # käyrää ei voi piirtää. Tyhjä ikkuna sen sijaan tarkoittaa, ettei jakso
    # osu historiaan lainkaan — silloin näytetään koko historia.
    return rows or history


def values(
    history: list[DaySnapshot], rows: list[DaySnapshot], metric: str
) -> tuple[list[float], str]:
    """Mittarin arvot ikkunan päiville ja yksikkö (``€`` tai ``%``)."""
    if metric == "EQUITY":
        return [s.equity for s in rows], "€"
    if metric == "VALUE":
        return [s.market_value for s in rows], "€"

    prev = prior_index(history, rows[0].day)
    if metric == "PROFIT":
        # Tyhjän tilin lähtökohta on 0 € (sama kuin PortfolioState.profit).
        base = history[prev].profit if prev >= 0 else 0.0
        return [s.profit - base for s in rows], "€"
    # TWR-indeksi on kertova, joten tyhjän tilin lähtökohta on 1.0.
    twr_base = history[prev].twr_index if prev >= 0 else 1.0
    if twr_base <= MIN_INDEX:
        twr_base = rows[0].twr_index or 1.0
    return [(s.twr_index / twr_base - 1.0) * 100.0 for s in rows], "%"


def change_base(
    history: list[DaySnapshot], rows: list[DaySnapshot], metric: str
) -> float:
    """Vertailukohta 'muutos jaksolla' -lukemalle Oma pääoma/Salkun arvo.

    Sama periaate kuin muualla tässä moduulissa ja
    :meth:`salkku.performance.Performance.period`in ``base_equity``illa:
    jakso mitataan aina ikkunaa edeltävästä päivästä, ja jos ikkuna ulottuu
    salkun alkuun, tiliä ei sitä ennen ollut — lähtökohta on 0 €, ei
    ensimmäisen päivän jo kertynyttä (esim. talletuksen jälkeistä) arvoa.
    """
    prev = prior_index(history, rows[0].day)
    if prev < 0:
        return 0.0
    return history[prev].equity if metric == "EQUITY" else history[prev].market_value


def window_change(
    history: list[DaySnapshot], rows: list[DaySnapshot], metric: str
) -> float:
    """Jakson 'muutos'-lukema :func:`values`in sarjalle — sama luku kuin
    Tuottojaksot-taulukon ``profit_eur``/``twr`` millä tahansa mittarilla.

    ``PROFIT`` ja ``TWR``: :func:`values` on jo suhteuttanut jokaisen
    pisteen ikkunaa edeltävään päivään, joten muutos on suoraan viimeinen
    piste — lähtökohta ei ole ikkunan oma ensimmäinen piste (se sisältää jo
    ensimmäisen päivän oman tuoton, jota ei siis pidä vähentää toiseen
    kertaan).

    ``EQUITY``/``VALUE``: sarja on raaka, joten lähtökohta haetaan
    :func:`change_base`ista.

    Tämä on ainoa paikka joka laskee tämän — Kehitys-kaavion oma (ei-hover)
    lukema kutsuu tätä sen sijaan että laskisi saman uudestaan itse. Väärä
    lähtökohta TWR-tilassa (aiemmin ikkunan oma ensimmäinen piste) ei
    näkynyt %-lukemassa itsessään (se on aina viimeinen piste suoraan) vaan
    vain sen väripäätöksessä — havaittu käytännössä: '1 pv' näytti oikean
    −1,01 %:n harmaana/neutraalina punaisen sijaan, koska laskettu 'muutos'
    osui vahingossa nollaan.
    """
    vals, _ = values(history, rows, metric)
    if metric in ("EQUITY", "VALUE"):
        return vals[-1] - change_base(history, rows, metric)
    return vals[-1]


def benchmark_curve(
    history: list[DaySnapshot],
    data: list[tuple[date, float]],
    metric: str,
) -> list[float | None]:
    """Simuloi salkun omat kassavirrat vertailuindeksiin.

    Indeksipisteitä ei voi verrata euroihin sellaisenaan. Sen sijaan lasketaan,
    mihin *samat talletukset samoina päivinä* olisivat indeksissä johtaneet:
    jokainen talletus ostaa indeksiosuuksia sen päivän kurssiin ja nosto myy
    niitä. Näin syntyvä eurokäyrä on suoraan rinnastettavissa salkun omaan.

    Palauttaa arvon jokaiselle koko historian päivälle (``None`` jos indeksillä
    ei vielä ole kurssia).
    """
    days = [d for d, _ in data]
    prices = [v for _, v in data]

    units = 0.0
    pending = 0.0            # talletukset joita ei vielä voitu sijoittaa
    out: list[float | None] = []
    for s in history:
        i = bisect.bisect_right(days, s.day)
        price = prices[i - 1] if i else None
        if not price or price <= 0:
            # Indeksillä ei vielä kurssia: pidetään raha odottamassa, ettei se
            # katoa simulaatiosta.
            pending += s.external_flow
            out.append(None)
            continue
        units += (s.external_flow + pending) / price
        pending = 0.0
        value = units * price
        out.append(value - s.cum_external if metric == "PROFIT" else value)
    return out


def benchmark_window(
    history: list[DaySnapshot],
    data: list[tuple[date, float]],
    rows: list[DaySnapshot],
    metric: str,
    curve: list[float | None] | None = None,
) -> list[float | None]:
    """Vertailuindeksin ('samat talletukset' -simulaatio) arvot ikkunan
    päiville, kohdistettuna alkamaan samasta pisteestä kuin salkun oma viiva
    tällä jaksolla — muuten pidemmältä ajalta kertynyt ero (joko suuntaan)
    vääristäisi käyrien muodon vertailua silmämääräisesti, koska
    :func:`benchmark_curve` on aina laskettu koko historian ajalta.

    ``PROFIT``: nollakohta on ikkunaa edeltävä päivä (tai 0 €, jos ikkuna
    ulottuu salkun alkuun) — sama periaate kuin oman Tuotto €-viivan
    (:func:`values`) kanssa.

    ``EQUITY``: vertailuviiva siirretään pystysuunnassa niin että sen arvo
    ikkunan ensimmäisenä (tunnettuna) päivänä täsmää salkun omaan Oma
    pääomaan sinä päivänä. Siirto on vakio koko ikkunan ajan, joten jakson
    *muutos* (viimeinen miinus ensimmäinen) ei muutu — vain käyrän
    pystysijainti kaaviossa.

    Palauttaa ``None``-arvoja koko ikkunalle, jos indeksillä ei ole
    lainkaan dataa ikkunan sisällä.

    ``curve``: valmiiksi laskettu :func:`benchmark_curve` samoille
    argumenteille — kaavio laskee sen kerran ja käyttää sekä tähän että
    :func:`benchmark_window_change`en.
    """
    if curve is None:
        curve = benchmark_curve(history, data, metric)
    offset = prior_index(history, rows[0].day) + 1
    window = curve[offset:offset + len(rows)]
    # Kohdistuspäivä on se, jolta indeksillä on ensimmäinen tunnettu arvo
    # ikkunan *sisällä* — ei aina ikkunan ensimmäinen päivä, jos indeksin
    # oma data alkaa vasta kesken ikkunan (esim. myöhemmin listautunut
    # rahasto-osake). Muuten kohdistus osuisi väärälle salkun päivälle.
    start_idx = next((i for i, v in enumerate(window) if v is not None), None)
    if start_idx is None:
        return [None] * len(rows)
    window_start = window[start_idx]
    if metric == "PROFIT":
        prior = curve[offset - 1] if offset > 0 else 0.0
        base = prior if prior is not None else window_start
        shift = -base
    else:
        shift = rows[start_idx].equity - window_start
    return [None if v is None else v + shift for v in window]


def benchmark_window_change(
    history: list[DaySnapshot],
    data: list[tuple[date, float]],
    rows: list[DaySnapshot],
    metric: str,
    curve: list[float | None] | None = None,
) -> float | None:
    """Vertailuviivan aito 'muutos jaksolla' samalla lähtöpisteen periaatteella
    kuin salkun omalla vastaavalla lukemalla (:func:`change_base`, ja PROFIT-
    metriikan nollakohta :func:`values`issa): ikkunaa edeltävä päivä, tai 0 €
    jos ikkuna ulottuu salkun alkuun.

    Tämä EI ole sama kuin :func:`benchmark_window`in ensimmäisen ja viimeisen
    pisteen erotus — se käyrä on kohdistettu *visuaalisesti* alkamaan ikkunan
    ensimmäisestä tunnetusta päivästä, jotta se piirtyy vierekkäin salkun oman
    käyrän kanssa samalla asteikolla. "Muutos" laskettuna siitä olisi
    järjestelmällisesti liian pieni aina kun ikkunan alkupäivänä on
    kassavirtaa: havaittu käytännössä ("Alusta"-jakso) —
    näytetty vertailuindeksin muutos oli n. puolet oikeasta, koska salkun oma
    lukema laskee mukaan koko ensimmäisen talletuksen mutta ikkunan alkuun
    kohdistettu indeksiluku ei.
    """
    if curve is None:
        curve = benchmark_curve(history, data, metric)
    offset = prior_index(history, rows[0].day) + 1
    end_idx = offset + len(rows) - 1
    if end_idx >= len(curve):
        return None
    end = curve[end_idx]
    if end is None:
        return None
    window = curve[offset:offset + len(rows)]
    start_idx = next((i for i, v in enumerate(window) if v is not None), None)
    if start_idx is None:
        return None
    prior = curve[offset - 1] if offset > 0 else 0.0
    base = prior if prior is not None else window[start_idx]
    return end - base


def benchmark_period_profit(
    data: list[tuple[date, float]],
    rows: list[DaySnapshot],
    base_equity: float,
) -> float | None:
    """Jakson tuotto euroina, jos sama raha olisi ollut indeksissä *tällä
    jaksolla*: jakson alun oma pääoma ``base_equity`` (0 € salkun alusta
    alkavalla jaksolla) sijoitetaan indeksiin ikkunaa edeltävän päivän
    kurssiin, ja jakson talletukset ja nostot ostavat ja myyvät sitä
    päivänsä kurssiin. Tulos = loppuarvo − alun pääoma − nettotalletukset,
    eli täsmälleen sama kaava kuin kortin omalla luvulla
    (:meth:`salkku.performance.Performance.period`), joten ne ovat
    rinnastettavissa.

    Ero :func:`benchmark_window_change`iin: se mittaa salkun alusta asti
    simuloidun indeksisalkun muutosta jaksolla, jolloin luvun mittakaava on
    indeksisalkun koko — indeksin aiemman menestyksen paisuttama tai
    kutistama — eikä oma pääoma. Lyhyellä jaksolla (päivä, kuukausi) ero on
    suuri: 2,5 %:n päivä näkyi 17 500 €:n indeksisalkun muutoksena, vaikka
    omaa pääomaa oli 12 200 €.

    None, jos indeksillä ei ole kurssia jakson lopussa, tai alussa vaikka
    pääomaa on — tai alun pääoma on negatiivinen (luottoa enemmän kuin
    varallisuutta), jolloin "sama raha indeksiin" ei ole mielekäs."""
    if not rows or base_equity < 0:
        return None
    days = [d for d, _ in data]
    prices = [v for _, v in data]

    def price_on(day: date) -> float | None:
        i = bisect.bisect_right(days, day)
        p = prices[i - 1] if i else None
        return p if p and p > 0 else None

    units = 0.0
    if base_equity > 0:
        p0 = price_on(rows[0].day - timedelta(days=1))
        if p0 is None:
            return None
        units = base_equity / p0
    pending = 0.0                # talletukset ennen indeksin ensimmäistä kurssia
    for s in rows:
        price = price_on(s.day)
        if price is None:
            pending += s.external_flow
            continue
        units += (s.external_flow + pending) / price
        pending = 0.0
    end = price_on(rows[-1].day)
    if end is None:
        return None
    net_flow = sum(s.external_flow for s in rows)
    return units * end + pending - base_equity - net_flow


def benchmark_base_point(
    data: list[tuple[date, float]], since: date, until: date | None = None
) -> tuple[date, float] | None:
    """Indeksin nollakohta (päivä, arvo) 'jaksoa edeltävä pörssipäivä'
    -periaatteella — sama vertailukohta kuin salkun omalla TWR-viivalla
    (:func:`change_base`, :func:`values`in TWR-haara), muuten indeksiltä
    jäisi pois juuri se päivämuutos joka salkulla on mukana.

    Jos edeltävää pistettä ei ole (esim. indeksin dataa on haettu vain
    salkun alusta lähtien, jolloin ``since`` osuu koko haetun datan
    alkuun), käytetään ensimmäistä ``since``-päivänä tai sen jälkeen
    olevaa pistettä — rajattuna ``until``iin jos annettu, ettei kohdistus
    osu ikkunan ulkopuolelle.

    Tämä on ainoa paikka joka valitsee indeksin nollakohdan: sekä
    Kehitys-kaavion %-lukema (:func:`benchmark_base`) että KPI-korttien
    ``benchmarks.period_return`` kutsuvat tätä, joten ne eivät voi enää
    eriytyä hiljaa toisistaan (ks. moduulin docstring).
    """
    prior = [(d, v) for d, v in data if d < since and v > 0]
    if prior:
        return prior[-1]
    inside = [(d, v) for d, v in data
              if since <= d <= (until or date.max) and v > 0]
    return inside[0] if inside else None


def benchmark_base(
    data: list[tuple[date, float]], rows: list[DaySnapshot]
) -> float | None:
    """Indeksin nollakohdan arvo TWR-vertailulle — ks. :func:`benchmark_base_point`."""
    point = benchmark_base_point(data, rows[0].day, rows[-1].day)
    return point[1] if point else None


def benchmark_pct_points(
    data: list[tuple[date, float]], rows: list[DaySnapshot]
) -> list[tuple[date, float]]:
    """Indeksin kumulatiivinen tuotto-% (päivä, %) rivien ``rows`` ajalta,
    nollakohtana :func:`benchmark_base`. Tyhjä, jos pisteitä on alle kaksi
    tai nollakohtaa ei ole — viivaa ei silloin piirretä."""
    pts = [(d, v) for d, v in data if rows[0].day <= d <= rows[-1].day and v > 0]
    base = benchmark_base(data, rows) if len(pts) >= 2 else None
    if not base:
        return []
    return [(d, (v / base - 1.0) * 100.0) for d, v in pts]
