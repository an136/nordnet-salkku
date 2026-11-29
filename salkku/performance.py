"""Tuottomittarit.

Oman pääoman muutosta *ei voi* lukea suoraan pääoman erotuksesta, koska
talletukset ja nostot muuttavat pääomaa ilman että mitään on tuotettu. Siksi
jokaisesta jaksosta lasketaan kolme lukua:

``tuotto_eur``
    Oman pääoman muutos jaksolla **miinus** jakson nettotalletukset.
    Tämä on aito euromääräinen tulos: arvonmuutos + osingot − kulut − korot.

``twr``
    Aikapainotettu tuotto (Time-Weighted Return). Päivätuotot ketjutetaan ja
    kassavirran vaikutus neutraloidaan. Vertailukelpoinen indeksin kanssa —
    tämä on se "salkun tuotto-%", jota rahastot raportoivat.

``simple``
    ``tuotto_eur`` suhteessa jakson alun omaan pääomaan. Havainnollinen, mutta
    vääristyy jos jaksolla on isoja talletuksia.

Lisäksi koko ajanjaksolle lasketaan **XIRR** (rahapainotettu, MWR), joka kertoo
oman ajoituksen onnistumisen vuosituottona.
"""

from __future__ import annotations

import bisect
import calendar
import math
from dataclasses import dataclass
from datetime import date, timedelta

from .models import DaySnapshot

#: Kynnys sille, milloin oma pääoma on niin pieni ettei sille kannata laskea
#: suhdelukua: alaraja on absoluuttinen euromäärä tai osuus salkun siihenastisesta
#: huipusta, kumpi suurempi — näin lähes tyhjä tili (tyhjennetty ja uudelleen
#: talletettu) ei tuota mielettömiä prosentteja. Käytetään sekä TWR-ketjutuksessa
#: (:func:`salkku.engine.build_history`) että ``Yksinkertainen %``:ssa (tässä).
MIN_EQUITY = 10.0
PEAK_FRACTION = 0.02

#: Ketjutettu indeksi (TWR, salkku-%), jota pienempää ei käytetä jakson
#: lähtötasona: nollaan pudonneesta indeksistä ei voi laskea suhdelukua.
#: Sama raja Tuottojaksoissa ja Kehitys-kaaviossa (:mod:`salkku.series`).
MIN_INDEX = 1e-12
#: Euromäärä, jota pienempi on liukulukunollaa (ei kassavirtaa, ei pääomaa).
_ZERO_EUR = 1e-9
#: XIRR-haarukoinnin lopetusehto: nykyarvo (€) riittävän lähellä nollaa.
_XIRR_NPV_TOL = 1e-9


def equity_floor(peak_equity: float) -> float:
    """Pienin oma pääoma, jolle suhdeluvun laskeminen on mielekästä."""
    return max(MIN_EQUITY, PEAK_FRACTION * peak_equity)


#: (tunnus, näyttönimi) — järjestys näkyy käyttöliittymässä.
PERIODS: list[tuple[str, str]] = [
    ("1PV", "1 pv"),
    ("1VK", "1 vk"),
    ("1KK", "1 kk"),
    ("3KK", "3 kk"),
    ("6KK", "6 kk"),
    ("YTD", "Vuoden alusta"),
    ("1V", "1 vuosi"),
    ("2V", "2 vuotta"),
    ("3V", "3 vuotta"),
    ("4V", "4 vuotta"),
    ("5V", "5 vuotta"),
    ("ALKU", "Alusta"),
]


#: Päiviin mitatut jaksot: jakson pituus päivinä (päättymispäivä mukaan).
_PERIOD_DAYS = {"1PV": 1, "1VK": 7, "2VK": 14}
#: Kuukausiin mitatut jaksot: jakso alkaa päivää myöhemmin kuin sama päivä
#: näin monta kuukautta aiemmin.
_PERIOD_MONTHS = {"1KK": 1, "3KK": 3, "6KK": 6,
                  "1V": 12, "2V": 24, "3V": 36, "4V": 48, "5V": 60}


def period_start(code: str, as_of: date, inception: date) -> date:
    """Jakson *ensimmäinen* päivä. Vertailukohta on tätä edeltävä päivä.
    Tuntematon koodi (``ALKU``) = salkun alku ``inception``."""
    if code in _PERIOD_DAYS:
        return as_of - timedelta(days=_PERIOD_DAYS[code] - 1)
    if code in _PERIOD_MONTHS:
        return _minus_months(as_of, _PERIOD_MONTHS[code]) + timedelta(days=1)
    if code == "YTD":
        return date(as_of.year, 1, 1)
    return inception


def _minus_months(d: date, months: int) -> date:
    """Sama päivä ``months`` kuukautta aiemmin; kuun viimeinen, jos päivää
    ei ole (31.3. − 1 kk = 29.2. karkausvuonna)."""
    y, m = divmod(d.year * 12 + d.month - 1 - months, 12)
    m += 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def prior_index(history: list[DaySnapshot], start_day: date) -> int:
    """``start_day``ta edeltävän päivän indeksi historiassa, tai -1 (tai
    pienempi) jos edeltävää päivää ei ole — esim. ikkuna alkaa historian
    alusta tai sitä ennen (osittainen jakso). Kutsujan on käsiteltävä kaikki
    negatiiviset arvot samalla tavalla ("ei edeltävää päivää"), ei vain -1:tä.

    Historia on yhtenäinen päiväsarja (yksi rivi per kalenteripäivä, ks.
    moduulin docstring), joten indeksi saadaan suoraan päivien erotuksesta
    ilman hakua. Tätä käyttävät sekä :meth:`Performance.period` että
    :mod:`salkku.series`in kaaviofunktiot (change_base, values,
    benchmark_window, benchmark_window_change) — sama ikkunan lähtöindeksi
    kahdesta eri näkymästä kysyttynä, joten se ei voi enää eriytyä
    hiljaisesti niiden välillä.
    """
    return (start_day - history[0].day).days - 1


@dataclass
class PeriodResult:
    code: str
    label: str
    start: date
    end: date
    profit_eur: float
    twr: float | None
    simple: float | None
    start_equity: float
    end_equity: float
    net_flow: float
    partial: bool = False   # jakso alkaa ennen salkun aloitusta
    #: Pelkkien arvopapereiden TWR ilman vipua ("salkku %", ks.
    #: :func:`salkku.engine.build_history`). ``twr`` on oman pääoman TWR.
    holdings_twr: float | None = None


class Performance:
    """Aikasarjan päälle rakennettu tuottolaskenta."""

    def __init__(self, history: list[DaySnapshot], as_of: date | None = None,
                 anchor: date | None = None, day_adjust: float = 0.0):
        """``as_of``: viimeisin päivä jolta on aidosti kurssidataa
        (``PortfolioState.price_asof``). Jaksot ja XIRR päättyvät tähän, eivät
        historian viimeiseen — mahdollisesti kurssittomaan — riviin, jottei
        tämän päivän tyhjä/toisteleva rivi venytä jaksoa yhdellä päivällä.

        Päivänsisäinen tila tulee historian viimeisenä rivinä
        (``PortfolioState.history_now``) ilman ``as_of``ia.

        ``anchor``: kaupankäyntipäivä (``DayChange.day``), josta jaksojen
        alku lasketaan — "1 pv" on silloin kaupankäyntipäivän muutos
        edellisen päivän päätöksestä täsmälleen kuten Päivän muutos
        -kortissa, myös viikonloppuna ja ennen pörssin avautumista. Vuoden
        alusta -jakso lasketaan kuitenkin loppupäivän vuodesta: ankkurista
        (31.12.) laskettuna se kattaisi tammikuun alussa koko edellisen
        vuoden.

        ``day_adjust``: :attr:`DayChange.nav_adjust` — "1 pv" -jakson
        lähtökohta oikaistaan samoin kuin Päivän muutos -kortin (rahastot
        edellisellä julkaistulla arvollaan), jotta ne pysyvät samana lukuna.
        Pidemmät jaksot mitataan päivämäärien mukaan ilman oikaisua."""
        self.history = history
        self._days = [s.day for s in history]
        self.end_snap = (
            self.snapshot_on_or_before(as_of) if as_of else
            (history[-1] if history else None)
        )
        self.anchor = anchor
        self.day_adjust = day_adjust

    def snapshot_on_or_before(self, day: date) -> DaySnapshot | None:
        if not self.history:
            return None
        i = bisect.bisect_right(self._days, day)
        return self.history[i - 1] if i else None

    def period(self, code: str, label: str) -> PeriodResult | None:
        # Yksikin päivä riittää: ilman edeltävää päivää jakso alkaa tyhjältä
        # tililtä (alla at_inception). Päivän muutos (engine.day_change)
        # käyttää tätä samaa laskentaa myös salkun ensimmäisenä päivänä.
        if not self.history or self.end_snap is None:
            return None
        inception = self.history[0].day
        end_snap = self.end_snap
        ref = end_snap.day if (code == "YTD" or not self.anchor) else self.anchor
        start_day = period_start(code, ref, inception)
        partial = start_day < inception
        # Ei aiempaa päivää: jakso ulottuu salkun alkuun, jolloin tiliä ei
        # ollut vielä olemassa. Lähtökohdaksi otetaan tyhjä tili (0 €) eikä
        # ensimmäisen päivän lopun pääoma, jolloin ensimmäisen päivän oma
        # talletus ja sen mahdolliset heti syntyneet kulut lasketaan mukaan
        # tuottoon — sama määritelmä kuin ``PortfolioState.profit``illa.
        i0 = prior_index(self.history, start_day)
        at_inception = i0 < 0
        base = self.history[0] if at_inception else self.history[i0]

        i1 = bisect.bisect_right(self._days, end_snap.day)
        window = self.history[0 if at_inception else i0 + 1:i1]
        if not window:
            return None
        net_flow = sum(s.external_flow for s in window)
        base_equity = 0.0 if at_inception else base.equity
        profit = (end_snap.equity - base_equity) - net_flow

        twr: float | None = None
        if base.twr_index > MIN_INDEX:
            twr = end_snap.twr_index / base.twr_index - 1.0
        holdings_twr: float | None = None
        if base.holdings_index > MIN_INDEX:
            holdings_twr = end_snap.holdings_index / base.holdings_index - 1.0
        if code == "1PV" and self.anchor and self.day_adjust and not at_inception:
            # Rahastot edellisellä julkaistulla arvollaan (ks. DayChange.
            # nav_adjust): lähtöpääoma ja -markkina-arvo kasvavat oikaisun
            # verran. Ensimmäisen päivän tuotto (E1 − F1)/E0 − 1 skaalautuu
            # suhteella E0/E0', joten indeksin tuotto saadaan samalla
            # kertoimella ilman koko ketjun uudelleenlaskentaa.
            adj = self.day_adjust
            profit -= adj
            twr = _rebase(twr, base_equity, adj)
            holdings_twr = _rebase(holdings_twr, base.market_value, adj)
            base_equity += adj
        # base_equity (0 € "alusta"-jaksolla) eikä base.equity: muuten
        # "Pääoma alussa" ja "Yksinkertainen %" eivät täsmäisi profit_eur:iin,
        # joka jo käyttää nollaa lähtökohtana tyhjälle tilille.
        #
        # Jakson alun pääoman on lisäksi oltava aidosti merkittävä. Tili on
        # ollut useaan otteeseen käytännössä tyhjä, ja parinkymmenen euron
        # nimittäjä tuottaa nelinumeroisia prosentteja, jotka näyttävät
        # taulukossa oikeilta luvuilta mutta eivät kerro mitään. Sama kynnys
        # kuin TWR-ketjutuksessa (ks. :func:`equity_floor`).
        floor = equity_floor(max((s.equity for s in self.history
                                  if s.day <= base.day), default=0.0))
        simple = profit / base_equity if base_equity >= floor else None

        return PeriodResult(
            code=code,
            label=label,
            start=window[0].day,
            end=end_snap.day,
            profit_eur=profit,
            twr=twr,
            simple=simple,
            start_equity=base_equity,
            end_equity=end_snap.equity,
            net_flow=net_flow,
            partial=partial,
            holdings_twr=holdings_twr,
        )

    def all_periods(self) -> list[PeriodResult]:
        out = []
        for code, label in PERIODS:
            r = self.period(code, label)
            if r:
                out.append(r)
        return out

    # ------------------------------------------------------------ XIRR

    def xirr(self, since: date | None = None) -> float | None:
        """Rahapainotettu vuosituotto (sisäinen korkokanta).

        ``since``: jos annettu (esim. YTD-yhteenveto), lasketaan vain tästä
        päivästä eteenpäin — sitä edeltävä oma pääoma (jaksoa edeltävän
        päivän arvo, sama periaate kuin :meth:`period`illa,
        :func:`prior_index`) käsitellään synteettisenä alkusijoituksena
        päivättynä ``since``-päivälle, samalle päivälle kuin ensimmäinen
        mahdollinen aito kassavirta — muuten yhden päivän ero vääristäisi
        vuosikorkoa systemaattisesti. ``None`` (oletus) = koko historia,
        kuten ennenkin.
        """
        if len(self.history) < 2 or self.end_snap is None:
            return None
        end = self.end_snap
        if since is None:
            base_equity, flow_start = 0.0, self.history[0].day
        else:
            i0 = prior_index(self.history, since)
            at_inception = i0 < 0
            base_equity = 0.0 if at_inception else self.history[i0].equity
            flow_start = since
        flows: list[tuple[date, float]] = []
        # abs(), ei > 0: vipusalkussa jakson alun oma pääoma voi olla
        # negatiivinen (luottoa enemmän kuin varallisuutta). Sekin on aito
        # lähtötila, ja sen pudottaminen kokonaan vääristäisi vuosikoron
        # hiljaa — etumerkki hoitaa suunnan kuten muillakin kassavirroilla.
        if abs(base_equity) > _ZERO_EUR:
            flows.append((flow_start, -base_equity))
        flows += [
            (s.day, -s.external_flow) for s in self.history
            if flow_start <= s.day <= end.day and abs(s.external_flow) > _ZERO_EUR
        ]
        flows.append((end.day, end.equity))
        if len(flows) < 2 or all(f >= 0 for _, f in flows) or all(f <= 0 for _, f in flows):
            return None
        return _xirr(flows)


def _rebase(ret: float | None, base: float, adj: float) -> float | None:
    """Tuotto, kun jakson lähtöarvo ``base`` vaihtuu arvoon ``base + adj``."""
    if ret is None or base <= _ZERO_EUR or base + adj <= _ZERO_EUR:
        return None
    return (1.0 + ret) * base / (base + adj) - 1.0


#: XIRR:n ratkaisuhaun yläraja (vuosikorko osuutena, 1e6 = 100 000 000 %).
#: Tätä suurempi luku ei kerro mitään, ja potenssi ylivuotaisi.
_XIRR_MAX = 1e6


#: Näytepisteitä :func:`_root_count`-tarkistuksessa.
_XIRR_SCAN_POINTS = 400


def _dips_across(g, u0: float, u1: float, u2: float) -> bool:
    """Käykö ``g`` (> 0 näytteissä u0, u1, u2; g(u1) pienin) alle nollan
    välillä (u0, u2)? Kultaisen leikkauksen haku minimiin: kaksi lähekkäistä
    juurta mahtuvat kahden näytteen väliin, jolloin näytteet eivät vaihda
    merkkiä, mutta minimi on negatiivinen."""
    inv_phi = (math.sqrt(5.0) - 1.0) / 2.0
    a, b = u0, u2
    c, d = b - inv_phi * (b - a), a + inv_phi * (b - a)
    gc, gd = g(c), g(d)
    for _ in range(60):
        if gc < 0 or gd < 0:
            return True
        if gc < gd:
            b, d, gd = d, c, gc
            c = b - inv_phi * (b - a)
            gc = g(c)
        else:
            a, c, gc = c, d, gd
            d = a + inv_phi * (b - a)
            gd = g(d)
    return gc < 0 or gd < 0


def _root_count(npv, lo: float, hi: float, f_lo: float, f_hi: float) -> int:
    """Montako kertaa ``npv`` vaihtaa merkkiä välillä [lo, hi] (alaraja).
    Näytteet tasavälein asteikolla log(1 + korko), joten pienet korot (missä
    juuret yleensä ovat) tulevat tiheästi. Näytteiden väliin jäävä
    lähekkäinen juuripari löydetään näytteiden paikallisesta minimistä
    (:func:`_dips_across`); se lasketaan kahdeksi juureksi."""
    a, b = math.log1p(lo), math.log1p(hi)
    step = (b - a) / _XIRR_SCAN_POINTS
    us = [a + step * i for i in range(_XIRR_SCAN_POINTS + 1)]
    fs = [f_lo, *(npv(math.expm1(u)) for u in us[1:-1]), f_hi]
    # Täsmälleen nollaan osuva näyte on itse juuri: merkkejä verrataan
    # nollan yli. Nolla, jonka molemmin puolin on sama merkki, on koskettava
    # (kaksois)juuri ja lasketaan kahdeksi; nolla välin päässä on juuri.
    nonzero = [(i, f) for i, f in enumerate(fs) if f != 0]
    count = (fs[0] == 0) + (fs[-1] == 0)
    for (i0, f0), (i1, f1) in zip(nonzero, nonzero[1:], strict=False):
        if f0 * f1 < 0:
            count += 1
        elif i1 - i0 > 1:
            count += 2
    for i in range(1, len(fs) - 1):
        if fs[i] == 0:
            continue
        s = math.copysign(1.0, fs[i])
        if not (fs[i - 1] * s > 0 and fs[i + 1] * s > 0):
            continue                     # merkki vaihtuu: jo laskettu
        local_min = abs(fs[i]) < abs(fs[i - 1]) and abs(fs[i]) <= abs(fs[i + 1])
        if local_min and _dips_across(lambda u, s=s: s * npv(math.expm1(u)),
                                      us[i - 1], us[i], us[i + 1]):
            count += 2
    return count


def _xirr(flows: list[tuple[date, float]], guess: float = 0.1) -> float | None:
    t0 = flows[0][0]
    years = [(d - t0).days / 365.0 for d, _ in flows]
    amounts = [a for _, a in flows]

    def npv(rate: float) -> float:
        return sum(a / (1.0 + rate) ** t for a, t in zip(amounts, years, strict=True))

    # Yläraja kasvaa tarvittaessa: lyhyellä jaksolla aito vuositettu tuotto
    # ylittää helposti 1000 % (+25 % kuukaudessa ≈ 1300 %/v), ja kiinteä
    # 1000 %:n katto palautti silloin None, vaikka ratkaisu on olemassa.
    # Laajennetaan vain, jos perusvälillä ei ole yhtään juurta. Jos juuria
    # on perusvälillä useampi kuin yksi (ostot ja myynnit vuorotellen),
    # tuottoa ei voi sanoa yksikäsitteisesti, eikä mikään niistä — tai kaukaa
    # löytyvä seuraava — kerro sitä: None. Muuten puolitushaku palauttaisi
    # sen juuren, johon se sattuu päätymään.
    lo, hi = -0.9999, 10.0
    try:
        f_lo, f_hi = npv(lo), npv(hi)
        if _root_count(npv, lo, hi, f_lo, f_hi) > 1:
            return None
        while f_lo * f_hi > 0 and hi < _XIRR_MAX:
            lo, f_lo = hi, f_hi
            hi *= 10.0
            f_hi = npv(hi)
    except (OverflowError, ZeroDivisionError):
        return None
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid)
        if abs(f_mid) < _XIRR_NPV_TOL:
            return mid
        if f_lo * f_mid < 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2
