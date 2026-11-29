"""Kehityskaavion sarjalaskenta: change_base ja benchmark_window.

Muut series.py-funktiot (window, values, benchmark_curve, benchmark_base)
katetaan täsmäytystesteillä tests/test_consistency.py:ssä kaaviota ja
taulukkoa vasten. change_base ja benchmark_window eivät vielä olleet siellä
samalla tavalla, joten niille synteettiset testit tässä.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from fakes import DAY0, tx

from salkku import series
from salkku.models import Kind


def test_change_base_on_nolla_kun_ikkuna_ulottuu_salkun_alkuun(history):
    """'Alusta'-jakson Oma pääoma -muutoksen lähtökohta on 0 €, ei
    ensimmäisen päivän jo kertynyttä (talletuksen jälkeistä) arvoa —
    muuten ensimmäinen talletus katoaisi näytetystä muutoksesta."""
    transactions = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"),
    ]
    rows = history({0: 100.0, 5: 110.0}, transactions, 5)
    assert series.change_base(rows, rows, "EQUITY") == 0.0
    assert series.change_base(rows, rows, "VALUE") == 0.0


def test_change_base_kayttaa_ikkunaa_edeltavaa_paivaa(history):
    """Kun ikkuna ei ulotu salkun alkuun, lähtökohta on ikkunaa edeltävän
    päivän oma pääoma — ei ikkunan ensimmäisen päivän omaa (jo sen päivän
    oman talletuksen sisältävää) arvoa."""
    transactions = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"),
        tx(3, Kind.DEPOSIT, 500.0),
    ]
    rows = history({0: 100.0, 10: 100.0}, transactions, 10)
    window = rows[4:]                       # ikkuna alkaa päivästä 4
    base = series.change_base(rows, window, "EQUITY")
    assert base == rows[3].equity == 1500.0


def test_change_base_arvo_mittarille_kayttaa_markkina_arvoa(history):
    """VALUE-mittarin (Salkun arvo) lähtökohta on markkina-arvo, ei koko
    oma pääoma — kassa ei kuulu tähän mittariin."""
    transactions = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -900.0, qty=9, price=100, isin="ISIN1"),
    ]
    rows = history({0: 100.0, 5: 100.0}, transactions, 5)
    window = rows[2:]
    assert series.change_base(rows, window, "VALUE") == rows[1].market_value
    assert rows[1].market_value == 900.0


def test_window_change_profit_ei_vahenna_ikkunan_ensimmaisen_paivan_tuottoa(history):
    """'Muutos jaksolla' (Tuotto €) on values()in viimeinen piste sellaisenaan
    — ei viimeinen miinus ensimmäinen, mikä poistaisi ikkunan ensimmäisen
    päivän oman tuoton näkyvistä toiseen kertaan (values on jo suhteutettu
    ikkunaa edeltävään päivään). Ikkuna alkaa tässä päivästä jolla on oma,
    nollasta poikkeava kurssiliike (100 -> 105), jotta bugi näkyisi jos se
    palaisi: väärä versio antaisi 150 €, ei 200 €."""
    transactions = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"),
    ]
    rows = history({0: 100.0, 3: 100.0, 4: 105.0, 5: 110.0, 10: 120.0},
                    transactions, 10)
    window = rows[4:]                       # ikkuna alkaa päivästä 4 (oma nousu)
    assert series.window_change(rows, window, "PROFIT") == pytest.approx(200.0)
    values, _ = series.values(rows, window, "PROFIT")
    assert values[0] == pytest.approx(50.0)     # päivän 4 oma tuotto, ei nolla
    assert values[-1] == pytest.approx(200.0)


def test_window_change_equity_kayttaa_change_basea(history):
    """Oma pääoma / Salkun arvo -mittarilla 'muutos jaksolla' on viimeinen
    piste miinus ikkunaa edeltävän päivän arvo (change_base) — sarja on
    raaka, ei valmiiksi suhteutettu kuten PROFIT/TWR."""
    transactions = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"),
    ]
    rows = history({0: 100.0, 3: 100.0, 4: 105.0, 10: 120.0}, transactions, 10)
    window = rows[4:]
    assert series.window_change(rows, window, "EQUITY") == pytest.approx(
        window[-1].equity - series.change_base(rows, window, "EQUITY")
    )
    assert series.window_change(rows, window, "EQUITY") == pytest.approx(200.0)


def test_benchmark_window_kohdistaa_oman_paaoman_ikkunan_alkuun(history):
    """Oma pääoma -mittarin vertailuviiva on siirretty niin että se alkaa
    samasta arvosta kuin salkun oma Oma pääoma jaksolla — muuten käyrien
    muoto ei olisi silmämääräisesti vertailukelpoinen."""
    transactions = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"),
    ]
    # Kurssi nousee 100:sta 120:aan päivänä 5 — salkun oma pääoma poikkeaa
    # siis indeksisimulaation arvosta ikkunan alkaessa, jotta siirto ei jää
    # sattumalta nollaksi (heikko testi, jos molemmat olisivat aina 1000).
    rows = history({0: 100.0, 5: 120.0, 10: 120.0}, transactions, 10)
    index_data = [(DAY0 + timedelta(days=d), price)
                  for d, price in [(0, 10.0), (5, 16.0), (10, 20.0)]]

    window = rows[5:]
    aligned = series.benchmark_window(rows, index_data, window, "EQUITY")
    assert aligned[0] == pytest.approx(window[0].equity) == 1200.0

    # Jakson muutos (viimeinen - ensimmäinen) ei muutu siirrosta huolimatta:
    # 100 yksikköä (1000 € / 10 €) * (20 - 16) = 400 € nousu indeksissä.
    assert aligned[-1] - aligned[0] == pytest.approx(400.0)


def test_benchmark_window_kohdistuu_indeksin_omaan_alkupaivaan_partial_kattavuudella(history):
    """Jos indeksin oma data alkaa vasta kesken ikkunan (esim. myöhemmin
    listautunut rahasto), kohdistuspäivä on se päivä jolloin indeksillä
    ensin on dataa — ei ikkunan ensimmäinen päivä — muuten kohdistus
    osuisi salkun väärälle päivälle."""
    transactions = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"),
    ]
    rows = history({0: 100.0, 5: 120.0, 10: 150.0}, transactions, 10)
    # Indeksillä ei dataa ennen päivää 5.
    index_data = [(DAY0 + timedelta(days=d), price)
                  for d, price in [(5, 40.0), (6, 48.0), (7, 56.0),
                                    (8, 64.0), (9, 72.0), (10, 80.0)]]

    window = series.benchmark_window(rows, index_data, rows, "EQUITY")
    assert window[:5] == [None, None, None, None, None]
    assert window[5] == pytest.approx(rows[5].equity) == 1200.0
    assert window[10] == pytest.approx(2200.0)


def test_benchmark_base_point_kayttaa_edeltavaa_pistetta_jos_sita_on():
    """Indeksin nollakohta on jaksoa edeltävä pörssipäivä, ei jakson oma
    ensimmäinen piste — sama periaate kuin change_base'lla salkun omalle
    lukemalle. Tämä on ainoa paikka joka valitsee nollakohdan sekä Kehitys-
    kaavion %-lukemalle (benchmark_base) että KPI-korttien
    benchmarks.period_return'ille, joten niiden ei enää tarvitse eriytyä."""
    data = [(DAY0 + timedelta(days=d), price)
            for d, price in [(0, 10.0), (3, 11.0), (5, 12.0), (7, 13.0)]]
    since = DAY0 + timedelta(days=5)
    assert series.benchmark_base_point(data, since) == (DAY0 + timedelta(days=3), 11.0)


def test_benchmark_base_point_kayttaa_ensimmaista_pistetta_jos_ei_edeltavaa():
    """Jos indeksillä ei ole dataa ennen since-päivää (esim. dataa on
    haettu vain salkun alusta lähtien), käytetään ensimmäistä since-
    päivänä tai sen jälkeen olevaa pistettä."""
    data = [(DAY0 + timedelta(days=d), price) for d, price in [(5, 12.0), (7, 13.0)]]
    since = DAY0 + timedelta(days=3)
    assert series.benchmark_base_point(data, since) == (DAY0 + timedelta(days=5), 12.0)


def test_benchmark_base_point_ei_yleta_until_rajan_yli():
    """Kun edeltävää pistettä ei ole, fallback ei saa osua ikkunan
    ulkopuolelle vaikka indeksillä olisi dataa myöhemminkin — muuten
    kohdistus osuisi salkun väärälle päivälle (ks. benchmark_window'in
    vastaava, jo testattu tapaus)."""
    data = [(DAY0 + timedelta(days=d), price)
            for d, price in [(5, 12.0), (7, 13.0), (20, 99.0)]]
    since = DAY0 + timedelta(days=3)
    assert series.benchmark_base_point(data, since, DAY0 + timedelta(days=6)) == (
        DAY0 + timedelta(days=5), 12.0
    )
    assert series.benchmark_base_point(data, since, DAY0 + timedelta(days=4)) is None


def test_benchmark_base_point_ei_dataa():
    assert series.benchmark_base_point([], DAY0) is None


def test_benchmark_window_change_ei_sama_kuin_kohdistetun_kayran_erotus(history):
    """'Muutos jaksolla' -lukeman on käytettävä ikkunaa edeltävää päivää
    lähtökohtana, ei ikkunan ensimmäistä (visuaalisesti kohdistettua)
    pistettä — muuten talletus juuri ikkunan alkupäivänä katoaisi
    vertailuindeksin muutoksesta, vaikka se on mukana salkun omassa
    (havaittu käytännössä: 'Alusta'-jaksolla näytetty
    vertailuindeksin muutos oli n. puolet oikeasta)."""
    transactions = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"),
        tx(5, Kind.DEPOSIT, 1000.0),           # talletus ikkunan alkupäivänä
    ]
    rows = history({0: 100.0, 5: 100.0, 10: 100.0}, transactions, 10)
    index_data = [(DAY0 + timedelta(days=d), 10.0) for d in range(11)]  # tasainen kurssi

    window = rows[5:]
    # Kohdistettu käyrä alkaa salkun omasta arvosta (2000 €) päivänä 5 —
    # sen ja viimeisen pisteen erotus olisi 0, koska kurssi ei muutu.
    aligned = series.benchmark_window(rows, index_data, window, "EQUITY")
    assert aligned[0] == pytest.approx(2000.0)
    assert aligned[-1] - aligned[0] == pytest.approx(0.0)

    # Oikea muutos ottaa huomioon myös päivän 5 talletuksen: indeksissä
    # 100 (vanhaa) + 100 (uutta) yksikköä koko ajan 10 €:n kurssilla, joten
    # arvo nousee 1000 €:sta (päivä 4) 2000 €:oon (päivä 10) = +1000 €.
    change = series.benchmark_window_change(rows, index_data, window, "EQUITY")
    assert change == pytest.approx(1000.0)

    # Salkun oma muutos samalla ikkunalla on sama luku (sama lähtöpiste-
    # periaate) — juuri tämä yhtäpitävyys oli rikki.
    own_base = series.change_base(rows, window, "EQUITY")
    own_change = window[-1].equity - own_base
    assert change == pytest.approx(own_change)


def test_benchmark_window_change_alusta_jaksolla_on_koko_kayran_arvo(history):
    """'Alusta'-jaksolla vertailun lähtökohta on 0 € (kuten salkunkin), joten
    muutos on koko indeksisimulaation loppuarvo — ei arvo miinus ensimmäisen
    päivän jo sisältämä talletus."""
    transactions = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"),
    ]
    rows = history({0: 100.0, 10: 150.0}, transactions, 10)
    index_data = [(DAY0 + timedelta(days=d), 10.0 + d) for d in range(11)]

    change = series.benchmark_window_change(rows, index_data, rows, "EQUITY")
    raw = series.benchmark_curve(rows, index_data, "EQUITY")
    assert change == pytest.approx(raw[-1])
    assert change == pytest.approx(raw[-1] - 0.0)


def test_benchmark_window_profit_nollakohta_ennallaan(history):
    """PROFIT-mittarin nollakohtalogiikka (ikkunaa edeltävä päivä, tai 0 €
    salkun alusta) ei muuttunut kun se siirrettiin charts.py:stä tänne."""
    transactions = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"),
    ]
    rows = history({0: 100.0, 10: 100.0}, transactions, 10)
    index_data = [(DAY0 + timedelta(days=d), 10.0 + d) for d in range(11)]

    # Alusta-jakso: nollakohta on 0 €, ei ensimmäisen päivän arvoa.
    aligned = series.benchmark_window(rows, index_data, rows, "PROFIT")
    assert aligned[0] == pytest.approx(0.0)

    # Ikkuna ei ulotu alkuun: nollakohta on edeltävän päivän arvo.
    window = rows[6:]
    aligned2 = series.benchmark_window(rows, index_data, window, "PROFIT")
    raw = series.benchmark_curve(rows, index_data, "PROFIT")
    assert aligned2[0] == pytest.approx(raw[6] - raw[5])


def _d(n: int) -> date:
    return DAY0 + timedelta(days=n)


def _snaps(equities_flows):
    from salkku.models import DaySnapshot
    out, cum = [], 0.0
    for i, (eq, flow) in enumerate(equities_flows):
        cum += flow
        out.append(DaySnapshot(day=_d(i), market_value=eq, cash=0.0,
                               external_flow=flow, cum_external=cum))
    return out


def test_vertailun_eurot_omasta_paaomasta_ei_indeksisalkusta():
    """Päivän muutos: oma pääoma × indeksin muutos. Ennen: salkun alusta
    simuloidun indeksisalkun muutos, joka oli indeksin aiemman nousun
    verran suurempi (talletus 1000 €, indeksi 100 → 150 → 153)."""
    from salkku import series

    hist = _snaps([(1000.0, 1000.0), (1100.0, 0.0), (1120.0, 0.0)])
    data = [(_d(0), 100.0), (_d(1), 150.0), (_d(2), 153.0)]
    day = hist[2:]
    assert series.benchmark_period_profit(data, day, 1100.0) == pytest.approx(22.0)
    assert series.benchmark_window_change(hist, data, day, "PROFIT") == pytest.approx(30.0)


def test_vertailun_eurot_alusta_ennallaan_ja_talletukset_mukana():
    from salkku import series

    hist = _snaps([(1000.0, 1000.0), (1100.0, 0.0), (1700.0, 500.0), (1800.0, 0.0)])
    data = [(_d(0), 100.0), (_d(1), 110.0), (_d(2), 125.0), (_d(3), 120.0)]
    assert (series.benchmark_period_profit(data, hist, 0.0)
            == pytest.approx(series.benchmark_window_change(hist, data, hist, "PROFIT")))
    # Jakso päivät 2–3: alku 1100 € indeksiin 110:llä, talletus 500 € 125:llä.
    got = series.benchmark_period_profit(data, hist[2:], 1100.0)
    assert got == pytest.approx(1100 / 110 * 120 + 500 / 125 * 120 - 1100 - 500)
    assert series.benchmark_period_profit(data, hist[2:], -5.0) is None
    assert series.benchmark_period_profit([(_d(3), 1.0)], hist[2:], 1100.0) is None


def test_vertailun_prosenttipisteet_nollakohdasta():
    """Kehitys-kaavion %-vertailuviiva: tuotto jaksoa edeltävästä pisteestä,
    ikkunan ulkopuoliset ja nollat pois; alle kaksi pistettä = ei viivaa."""
    rows = _snaps([(1000.0, 1000.0), (1100.0, 0.0), (1120.0, 0.0)])[1:]
    data = [(_d(0), 100.0), (_d(1), 110.0), (_d(2), 0.0), (_d(2), 121.0), (_d(5), 1.0)]
    got = series.benchmark_pct_points(data, rows)
    assert [d for d, _ in got] == [_d(1), _d(2)]
    assert [v for _, v in got] == pytest.approx([10.0, 21.0])
    assert series.benchmark_pct_points(data[:2], rows) == []
