"""Kokonaisen salkun invariantit ja eri koodipolkujen yhtäpitävyys.

Nämä testit eivät lukitse euromääriä — ne muuttuvat joka päivä kurssien
mukana. Ne lukitsevat sen, että **sama kysymys saa saman vastauksen riippumatta
siitä mistä näkymästä sitä kysyy**. Juuri se on ollut tämän ohjelman toistuvin
virhelähde: KPI-kortti, Tuottojaksot-taulukko ja Kehitys-kaavio laskevat
"tuoton" kolmea eri koodipolkua pitkin, ja ne ovat eriytyneet hiljaisesti.

Ajetaan keksittyä esimerkkisalkkua vasten (ks. ``conftest.portfolio``),
tai omaa salkkua vasten ``SALKKU_DATA_DIR``:n kanssa.
"""

from __future__ import annotations

from datetime import date

import pytest

from salkku import benchmarks, series
from salkku.config import BENCHMARK_CURRENCY
from salkku.models import Kind, PortfolioState
from salkku.performance import PERIODS
from salkku.ui.charts import CHART_PERIODS

EUR = 0.005          # puoli senttiä: näytön tarkkuus
PCT = 1e-9


# --------------------------------------------------------------- invariantit

def test_oma_paaoma_koostuu_osistaan(portfolio):
    _svc, r = portfolio
    st = r.state
    assert st.equity == pytest.approx(
        st.market_value + st.cash + st.reserved, abs=EUR
    )
    assert st.profit == pytest.approx(st.equity - st.net_deposits, abs=EUR)


def test_tuoton_identiteetti_jokaisella_jaksolla(portfolio):
    """Tuotto € = pääoma lopussa − (pääoma alussa + nettotalletukset)."""
    _svc, r = portfolio
    for p in r.performance.all_periods():
        assert p.profit_eur == pytest.approx(
            p.end_equity - (p.start_equity + p.net_flow), abs=EUR
        ), f"identiteetti ei päde jaksolla {p.label}"


def test_aikasarja_on_aukoton_paivasarja(portfolio):
    """Moni laskenta (mm. kaavion ikkunointi) luottaa siihen, että historiassa
    on täsmälleen yksi rivi jokaista kalenteripäivää kohti."""
    _svc, r = portfolio
    days = [s.day for s in r.state.history]
    assert days == sorted(days)
    assert (days[-1] - days[0]).days + 1 == len(days)


def test_kaikki_tapahtumat_on_luokiteltu(portfolio):
    """Tuntematon tapahtumatyyppi vaikuttaa kassaan mutta ei näy missään
    Yhteenvedon erittelyrivissä — se pitää huomata heti, ei kuukausien
    päästä."""
    _svc, r = portfolio
    tuntemattomat = [t for t in r.state.transactions if t.kind is Kind.OTHER]
    assert not tuntemattomat, (
        "luokittelemattomia tapahtumia: "
        + ", ".join(sorted({t.raw_type for t in tuntemattomat}))
    )


def test_osinkoerittely_tasmaa_kokonaissummaan(portfolio):
    """Osingot-sivun kaksi taulua (aiemmat vuodet + kuluvan vuoden "Mennyt")
    yhdessä sisältävät saman datan kuin 'Osingot (brutto)' — summien on
    täsmättävä senttiä myöten. Kuluva vuosi on siirretty omaan tauluunsa,
    joten täsmäytys vaatii nyt molemmat, ei enää pelkkää historiataulua."""
    svc, r = portfolio
    history, current_year = r.dividends
    # Historiataulu: viimeinen yhteenvetosarake on 'Netto', sitä ennen
    # 'Ennakonpidätys' ja 'Yhteensä'; 'Yhteensä'-rivi on ensimmäinen
    # yhteenvetorivi.
    hist_yhteensa_rivi = len(history.row_labels) - history.n_meta_rows
    brutto_aiemmat = history.values[hist_yhteensa_rivi][
        len(history.col_labels) - history.n_meta_cols
    ]
    # Kuluvan vuoden taulu: "Mennyt" on ensimmäinen (ei-yhteenveto)sarake.
    cy_yhteensa_rivi = len(current_year.row_labels) - current_year.n_meta_rows
    mennyt_kuluva = current_year.values[cy_yhteensa_rivi][0]
    assert brutto_aiemmat + mennyt_kuluva == pytest.approx(
        r.state.dividends_total, abs=EUR
    )


def test_osinkosivun_koko_historia_tasmaa_salkun_osinkoihin(portfolio):
    """Kuluvan vuoden taulun Yhteensä-rivi: Kaikki vuodet brutto − Tuleva on
    salkun osingot (brutto), ja Kaikki vuodet netto on sama pidätysten
    jälkeen — Muut-rivin ansiosta myös jo myydyt yhtiöt ovat mukana."""
    svc, r = portfolio
    _history, cy = r.dividends
    total = cy.values[-1]
    cols = cy.col_labels
    tuleva = total[cols.index("Tuleva (loppuvuosi)")]
    brutto = total[cols.index("Kaikki vuodet brutto")]
    netto = total[cols.index("Kaikki vuodet netto")]
    pidatys = sum(-t.amount for t in r.state.transactions
                  if t.kind is Kind.TAX and t.key)
    assert brutto - tuleva == pytest.approx(r.state.dividends_total, abs=EUR)
    assert netto == pytest.approx(r.state.dividends_total - pidatys, abs=EUR)


# ------------------------------------------------- kaavio vs. taulukko
#
# Vain kaavion omat jaksot (CHART_PERIODS): kaaviossa ei ole "1 pv" -jaksoa.
# Taulukon "1 pv" mittaa rahastot edellisestä julkaistusta arvostaan
# (DayChange.nav_adjust, kuten Päivän muutos -kortti), joten päivämäärien
# mukaan laskettu sarja ei täsmäisi siihen — eikä sen tarvitsekaan.

def test_kaavion_ja_taulukon_tuotto_euroina_tasmaa(portfolio):
    _svc, r = portfolio
    hist, as_of = r.state.history, r.state.price_asof
    for code, label in CHART_PERIODS:
        taulukko = r.performance.period(code, label)
        if taulukko is None:
            continue
        rows = series.window(hist, code, as_of)
        arvot, yksikko = series.values(hist, rows, "PROFIT")
        assert yksikko == "€"
        assert arvot[-1] == pytest.approx(taulukko.profit_eur, abs=EUR), (
            f"Tuotto € eroaa jaksolla {label}: kaavio {arvot[-1]:.2f} €, "
            f"taulukko {taulukko.profit_eur:.2f} €"
        )


def test_kaavion_ja_taulukon_twr_tasmaa(portfolio):
    """Tämä testi kirjoitettiin sen jälkeen kun '1 kk' näytti kaaviossa
    2,37 % ja taulukossa 4,49 % — kaavio mittasi ikkunan ensimmäisen päivän
    lopusta, taulukko sitä edeltävästä päivästä."""
    _svc, r = portfolio
    hist, as_of = r.state.history, r.state.price_asof
    for code, label in CHART_PERIODS:
        taulukko = r.performance.period(code, label)
        if taulukko is None or taulukko.twr is None:
            continue
        rows = series.window(hist, code, as_of)
        arvot, yksikko = series.values(hist, rows, "TWR")
        assert yksikko == "%"
        assert arvot[-1] / 100.0 == pytest.approx(taulukko.twr, abs=1e-9), (
            f"TWR eroaa jaksolla {label}: kaavio {arvot[-1]:.4f} %, "
            f"taulukko {taulukko.twr * 100:.4f} %"
        )


def test_kaavion_paaoman_muutoksen_lahtokohta_tasmaa_taulukkoon(portfolio):
    """Oma pääoma -mittarin 'muutos jaksolla' -lukeman (kaavion alla)
    lähtökohdan on oltava sama kuin taulukon 'Pääoma alussa' — muuten
    'Alusta'-jakson muutos ei sisällä ensimmäistä talletusta (havaittu
    käytännössä: kaavio näytti vertailukohdaksi ensimmäisen tapahtumapäivän
    lopun, taulukko oikein tyhjän tilin eli 0 €)."""
    _svc, r = portfolio
    hist, as_of = r.state.history, r.state.price_asof
    for code, label in CHART_PERIODS:
        taulukko = r.performance.period(code, label)
        if taulukko is None:
            continue
        rows = series.window(hist, code, as_of)
        base = series.change_base(hist, rows, "EQUITY")
        assert base == pytest.approx(taulukko.start_equity, abs=EUR), (
            f"Oma pääoma -muutoksen lähtökohta eroaa jaksolla {label}: "
            f"kaavio {base:.2f} €, taulukko {taulukko.start_equity:.2f} €"
        )


def test_kaavion_paatearvot_vastaavat_kpi_kortteja(portfolio):
    """'Alusta'-jakson päätearvojen on oltava samat kuin KPI-korttien luvut."""
    _svc, r = portfolio
    hist, as_of = r.state.history, r.state.price_asof
    rows = series.window(hist, "ALKU", as_of)
    alku = r.performance.period("ALKU", "Alusta")

    tuotto, _ = series.values(hist, rows, "PROFIT")
    assert tuotto[-1] == pytest.approx(alku.profit_eur, abs=EUR)

    paaoma, _ = series.values(hist, rows, "EQUITY")
    assert paaoma[-1] == pytest.approx(alku.end_equity, abs=EUR)


def test_jokainen_kaaviojakso_tuottaa_jarkevan_ikkunan(portfolio):
    _svc, r = portfolio
    hist, as_of = r.state.history, r.state.price_asof
    for code, label in CHART_PERIODS:
        rows = series.window(hist, code, as_of)
        assert len(rows) >= 2, f"jakso {label} jäi tyhjäksi"
        assert rows[-1].day <= as_of, f"jakso {label} ulottuu kurssidatan yli"
        for metric in ("EQUITY", "VALUE", "PROFIT", "TWR"):
            arvot, _ = series.values(hist, rows, metric)
            assert len(arvot) == len(rows)


# ------------------------------------------------------- vertailuindeksit

def test_vertailuindeksin_paivan_muutos_on_salkun_paivalta(portfolio):
    """Ilman rajausta kortti vertaisi salkun perjantaita indeksin torstaihin."""
    svc, r = portfolio
    st = r.state
    for code in st.benchmarks:
        tulos = benchmarks.day_change(st, code)
        if tulos is None:
            continue
        _muutos, paiva = tulos
        assert paiva <= st.price_asof, (
            f"{code}: päivän muutos mitattu {paiva}, salkun kurssit "
            f"{st.price_asof}"
        )


def test_vertailuviiva_alkaa_salkun_omasta_arvosta_jaksolla(portfolio):
    """Oma pääoma -mittarin vertailuviiva (samat talletukset -simulaatio) on
    kohdistettu alkamaan samasta arvosta kuin salkun oma Oma pääoma sinä
    päivänä kun indeksillä ensin on dataa ikkunassa — muuten käyrien muoto ei
    olisi silmämääräisesti vertailukelpoinen jaksoittain."""
    _svc, r = portfolio
    hist, as_of = r.state.history, r.state.price_asof
    for code, label in CHART_PERIODS:
        rows = series.window(hist, code, as_of)
        for bench_code, data in r.state.benchmarks.items():
            window = series.benchmark_window(hist, data, rows, "EQUITY")
            start_idx = next((i for i, v in enumerate(window) if v is not None), None)
            if start_idx is None:
                continue
            assert window[start_idx] == pytest.approx(rows[start_idx].equity, abs=EUR), (
                f"{bench_code} ei kohdistu jaksolla {label}: "
                f"{window[start_idx]:.2f} € vs. salkun {rows[start_idx].equity:.2f} €"
            )


def test_vertailuindeksi_on_euroistettu_jos_valuutta_ei_ole_euro(portfolio):
    """Muussa valuutassa noteerattu vertailuindeksi (esim. S&P 500, dollari)
    on euroistettu ennen kuin se päätyy state.benchmarksiin — ei raakana
    tietokannasta. Kirjoitettu sen jälkeen kun tämä puuttui kokonaan:
    dollarit ja eurot sekoittuivat 1:1 sekä %- että €-vertailussa."""
    svc, r = portfolio
    st = r.state
    for code, cur in BENCHMARK_CURRENCY.items():
        if cur == "EUR":
            continue
        rows = st.benchmarks.get(code)
        if not rows:
            continue                      # FX-dataa ei (vielä) välimuistissa
        raw = dict(svc.store.series(code))
        eroja = 0
        for d, eur_v in rows:
            raw_v = raw.get(d)
            if raw_v is None or raw_v <= 0:
                continue
            # Euroistettu arvo ei saa olla sama kuin raaka noteeraus (paitsi
            # sattumalta, jos kurssi olisi täsmälleen 1:1 — epätodennäköistä
            # oikealla FX-parilla), ja suunnan on oltava järkevä.
            if abs(eur_v - raw_v) > 1e-9:
                eroja += 1
        assert eroja > 0, f"{code} ({cur}): yksikään arvo ei muuttunut euroistuksessa"


def test_vertailuindeksin_tuotto_ei_ulotu_kurssidatan_yli(portfolio):
    svc, r = portfolio
    st = r.state
    since = st.history[0].day
    for code in st.benchmarks:
        tulos = benchmarks.period_return(st, code, since)
        if tulos is None:
            continue
        _tuotto, alku = tulos
        assert alku >= since


def test_benchmark_last_day_ei_ylita_price_asofia(portfolio):
    """Sama kuvio kuin päivämuutoksella
    (test_vertailuindeksin_paivan_muutos_on_salkun_paivalta) — vertailu-
    indeksin viimeisin tunnettu päivä ei saa ulottua price_asofin yli."""
    svc, r = portfolio
    st = r.state
    for code in st.benchmarks:
        last = benchmarks.last_day(st, code)
        if last is not None:
            assert last <= st.price_asof


def test_benchmark_last_day_suodattaa_price_asofiin():
    """Synteettinen state kolmella tapauksella: vanhentunut loppu, tuore
    data ja täysin puuttuva data — varmistaa benchmarks.points'in
    suodatuksen kaikki haarat yhdellä testillä. Funktio lukee vain tilaa,
    joten sen voi ajaa synteettisellä statella."""
    price_asof = date(2026, 1, 15)
    state = PortfolioState(
        as_of=price_asof,
        price_asof=price_asof,
        benchmarks={
            "GAP": [(date(2025, 12, 1), 10.0), (date(2025, 12, 20), 11.0)],
            "TUORE": [(date(2026, 1, 10), 5.0), (date(2026, 1, 15), 5.2)],
            "TYHJA": [],
        },
    )
    assert benchmarks.last_day(state, "GAP") == date(2025, 12, 20)
    assert benchmarks.last_day(state, "TUORE") == price_asof
    assert benchmarks.last_day(state, "TYHJA") is None
    assert benchmarks.last_day(state, "PUUTTUU") is None


def test_kpi_vertailuindeksin_tuotto_tasmaa_kaavion_prosenttiin(portfolio):
    """Tuotto kuukaudessa/vuodessa -korttien vertailuindeksin %-lukeman on
    täsmättävä Kehitys-kaavion %-lukemaan samalta jaksolta — molempien on
    käytettävä samaa lähtöpistettä (jaksoa edeltävä pörssipäivä, ks.
    series.benchmark_base). Kirjoitettu sen jälkeen kun benchmark_return
    (nyt benchmarks.period_return)
    käytti jakson ensimmäistä (tai myöhäisempää) pistettä lähtökohtana
    edeltävän pörssipäivän sijaan, mikä eriytti KPI-kortin luvun kaaviosta
    aina kun jakso ei alkanut salkun alusta (esim. Tuotto kuukaudessa/
    vuodessa, mutta ei Tuotto alusta -kortilla, jolle indeksidataa ei ole
    haettu ennen salkun alkua)."""
    svc, r = portfolio
    st = r.state
    hist, as_of = st.history, st.price_asof
    for code, label in PERIODS:
        p = r.performance.period(code, label)
        if p is None:
            continue
        rows = series.window(hist, code, as_of)
        for bench_code, data in st.benchmarks.items():
            card = benchmarks.period_return(st, bench_code, p.start)
            base = series.benchmark_base(data, rows)
            pts = [(d, v) for d, v in data
                   if rows[0].day <= d <= rows[-1].day and v > 0]
            if not pts or not base or card is None:
                continue
            chart_pct = pts[-1][1] / base - 1.0
            assert card[0] == pytest.approx(chart_pct, abs=1e-9), (
                f"{bench_code} jaksolla {label}: kortti {card[0] * 100:.2f} % "
                f"vs. kaavio {chart_pct * 100:.2f} %"
            )


# ------------------------------------------------------- päivän muutos (vaihe 3)

def test_paivan_muutoksen_rivit_summautuvat_korttiin(portfolio):
    """Omistukset-taulukon päivämuutokset + tänään suljetut = omistusten osuus,
    ja omistukset + muut (korot, kulut) = kortin luku = Tuottojaksot "1 pv"."""
    _svc, r = portfolio
    st = r.state
    if st.day is None:
        pytest.skip("ei historiaa")
    rows = sum(h.day_change for h in st.holdings)
    assert rows + st.day.closed_today == pytest.approx(st.day.holdings, abs=0.01)
    assert st.day.holdings + st.day.other == pytest.approx(st.day.total, abs=0.01)
    p = r.performance.period("1PV", "1 pv")
    assert p is not None and p.profit_eur == pytest.approx(st.day.total, abs=0.01)


def test_ilman_paivansisaisia_kursseja_nykytila_on_historiaa(portfolio):
    _svc, r = portfolio
    st = r.state
    assert st.now is not None and st.now.equity == pytest.approx(st.history[-1].equity)
    assert st.equity == pytest.approx(st.now.equity, abs=0.01)
