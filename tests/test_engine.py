"""Laskentaytimen perussäännöt: hankinta-arvo kuluineen, realisoitunut tulos,
kassa ja TWR-ketjutus."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from fakes import DAY0, tx

from salkku.engine import build_state, equity_floor
from salkku.instruments import Registry
from salkku.ledger import Ledger
from salkku.models import Holding, Kind
from salkku.prices import PriceLookup
from salkku.pricestore import PriceStore


def test_osto_kirjaa_hankinta_arvon_kuluineen():
    ledger = Ledger()
    # Nordnetin Summa sisältää välityspalkkion: 10 kpl × 100 € + 5 € = 1005 €.
    ledger.apply(tx(0, Kind.BUY, -1005.0, qty=10, price=100, fees=5, isin="ISIN1"))

    p = ledger.positions["ISIN1"]
    assert p.qty == 10
    assert p.cost == 1005.0
    assert p.avg_price == 100.5      # kulut mukana keskihinnassa
    assert ledger.cash == -1005.0


def test_osittainen_myynti_yhdesta_erasta_tasmaa_seka_fifoon_etta_keskihintaan():
    """Yhden hankintaerän tapauksessa FIFO ja keskihinta antavat saman
    luvun — tämä testi ei siis yksin todista FIFO:n toimivan oikein
    (ks. test_fifo_kuluttaa_vanhimman_eran_ensin), mutta lukitsee
    p.cost/avg_price-kirjanpidon (informatiivinen keskihinta) ennalleen."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1005.0, qty=10, price=100, fees=5, isin="ISIN1"))
    # Myynti 5 kpl × 120 € − 5 € kuluja = 595 €.
    ledger.apply(tx(1, Kind.SELL, 595.0, qty=5, price=120, fees=5, isin="ISIN1"))

    p = ledger.positions["ISIN1"]
    assert p.qty == 5
    assert p.cost == 502.5                    # puolet hankinta-arvosta jäljellä
    assert p.fifo_cost == 502.5               # yksi erä: FIFO == keskihinta
    assert p.realized == 595.0 - 502.5        # = 92,50 €
    assert ledger.cash == -410.0


def test_position_sulkeutuminen_nollaa_hankinta_arvon():
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"))
    ledger.apply(tx(1, Kind.SELL, 1200.0, qty=10, price=120, isin="ISIN1"))

    p = ledger.positions["ISIN1"]
    assert not p.is_open
    assert p.qty == 0.0
    assert p.cost == 0.0
    assert p.realized == 200.0
    assert p.lots == []
    assert p.fifo_cost == 0.0


def test_fifo_kuluttaa_vanhimman_eran_ensin():
    """Kaksi hankintaerää eri hinnoin, osittainen myynti joka ulottuu
    molempiin — FIFO ja keskihinta antavat eri realisoidun tuloksen,
    mikä osoittaa että FIFO todella kuluttaa vanhimman erän ensin eikä
    laske avg_price:tä vastaan."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"))   # erä 1: 100 €/kpl
    ledger.apply(tx(1, Kind.BUY, -2000.0, qty=10, price=200, isin="ISIN1"))   # erä 2: 200 €/kpl
    # Myynti 15 kpl: koko erä 1 (10 kpl à 100 €) + 5 kpl erästä 2 (à 200 €).
    ledger.apply(tx(2, Kind.SELL, 2250.0, qty=15, price=150, isin="ISIN1"))

    p = ledger.positions["ISIN1"]
    assert p.qty == 5
    # FIFO: kogs = 10*100 + 5*200 = 2000 € -> realisoitu 2250 - 2000 = 250 €.
    assert p.realized == pytest.approx(250.0)
    # Keskihinnalla (avg = 3000/20 = 150) tulos olisi ollut 2250-15*150=0 € —
    # eri luku, mikä todistaa ettei realisointi enää käytä keskihintaa.
    assert p.realized != pytest.approx(2250.0 - 150.0 * 15)
    # Jäljellä 5 kpl toisesta erästä, à 200 €/kpl.
    assert p.fifo_cost == pytest.approx(1000.0)
    assert len(p.lots) == 1
    assert p.lots[0].unit_cost == pytest.approx(200.0)
    # Keskihinta-kirjanpito (avg_price-näyttöä varten) elää rinnalla omaa
    # elämäänsä: kokonaiskulusta jäljellä oleva osuus, avg=150 koko ajan.
    assert p.cost == pytest.approx(750.0)
    assert p.avg_price == pytest.approx(150.0)


def test_fifo_realisoimaton_tuotto_laskee_jaljella_olevasta_erasta():
    """Holding.gain käyttää fifo_cost:ia, ei keskihintaa — kahden erän
    jälkeen jäljellä olevan erän hinta ratkaisee, ei koko position
    keskihinta."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"))
    ledger.apply(tx(1, Kind.BUY, -2000.0, qty=10, price=200, isin="ISIN1"))
    ledger.apply(tx(2, Kind.SELL, 2250.0, qty=15, price=150, isin="ISIN1"))
    p = ledger.positions["ISIN1"]

    h = Holding(position=p, price=180.0)
    # market_value = 5*180 = 900; fifo_cost = 1000 -> gain = -100.
    assert h.gain == pytest.approx(-100.0)
    # Keskihinnalla (avg=150, cost=750) gain olisi ollut +150 — eri luku.
    assert h.gain != pytest.approx(900.0 - 750.0)


def test_sec_in_kirjaa_nollakustannuksisen_eran():
    """Arvopaperisiirto sisään ei tuo mukanaan tunnettua hankintahintaa —
    sama nollakustannus-periaate kuin keskihinta-kirjanpidossa jo nykyisin
    (p.cost ei kasva), joten koko myöhempi myyntitulo realisoituu voittona."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.SEC_IN, 0.0, qty=10, isin="ISIN1", security="Testi"))
    ledger.apply(tx(1, Kind.SELL, 1000.0, qty=10, price=100, isin="ISIN1"))

    p = ledger.positions["ISIN1"]
    assert p.realized == pytest.approx(1000.0)
    assert p.qty == 0.0
    assert p.lots == []


def test_sec_out_kuluttaa_fifo_eran_eika_jata_erasummaa_jalkeen():
    """Arvopaperisiirto ulos vähentää kappalemäärää ilman myyntituloa, joten
    sen on kulutettava FIFO-erät samalla — muuten ``lots`` jäisi kuvaamaan
    kappaleita joita ei enää omisteta ja ``fifo_cost`` (= realisoimattoman
    tuoton peruste) yliarvioisi jäljellä olevan hankinta-arvon."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"))
    ledger.apply(tx(1, Kind.BUY, -2000.0, qty=10, price=200, isin="ISIN1"))
    # Siirretään 12 kpl ulos: koko erä 1 (10 kpl) + 2 kpl erästä 2.
    ledger.apply(tx(2, Kind.SEC_OUT, 0.0, qty=12, isin="ISIN1", security="Testi"))

    p = ledger.positions["ISIN1"]
    assert p.qty == pytest.approx(8.0)
    assert sum(lot.qty for lot in p.lots) == pytest.approx(8.0)
    # Jäljellä 8 kpl toisesta erästä à 200 € — ei 10 kpl eikä alkuperäinen 3000 €.
    assert p.fifo_cost == pytest.approx(1600.0)
    # Siirto ei ole myynti: realisoitunutta tulosta ei synny.
    assert p.realized == pytest.approx(0.0)


def _vaihto(t, raw_type):
    return replace(t, raw_type=raw_type, text="BONUS -> PÄÄSARJA YHDISTELY",
                   exchange=True)


def _vaihtopari(ledger_order):
    """Bonus (100 à 7,50) -> pääsarja; ``ledger_order`` = 'ulos-ensin' tai
    'sisään-ensin' (Nordnetin tunnusten järjestys samana päivänä)."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -750.0, qty=100, price=7.5, isin="BONUS"))
    ledger.apply(tx(1, Kind.BUY, -800.0, qty=100, price=8.0, isin="MAIN"))
    ulos = _vaihto(tx(10, Kind.SEC_OUT, 0.0, qty=100, isin="BONUS",
                      security="Bonus", row_id="1"), "VAIHTO AP-OTTO")
    sisaan = _vaihto(tx(10, Kind.SEC_IN, 0.0, qty=100, isin="MAIN",
                        security="Pääsarja", row_id="2"), "VAIHTO AP-JÄTTÖ")
    for t in ([ulos, sisaan] if ledger_order == "ulos-ensin" else [sisaan, ulos]):
        ledger.apply(t)
    return ledger


@pytest.mark.parametrize("jarjestys", ["ulos-ensin", "sisään-ensin"])
def test_vaihto_toimii_kummassakin_rivijarjestyksessa(jarjestys):
    """Saman päivän rivit järjestetään Nordnetin tunnuksen mukaan, joten
    vastaanotto voi tulla ennen ulosottoa — hankintameno ei saa kadota."""
    ledger = _vaihtopari(jarjestys)
    main = ledger.positions["MAIN"]
    assert main.qty == pytest.approx(200.0)
    assert main.fifo_cost == pytest.approx(1550.0)
    assert [lot.unit_cost for lot in main.lots] == pytest.approx([7.5, 8.0])
    assert ledger.unmatched_exchanges() == []


def test_pariton_vaihto_raportoidaan():
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -750.0, qty=100, price=7.5, isin="BONUS"))
    ledger.apply(_vaihto(tx(10, Kind.SEC_OUT, 0.0, qty=100, isin="BONUS",
                            security="Bonus"), "VAIHTO AP-OTTO"))
    msgs = ledger.unmatched_exchanges()
    assert len(msgs) == 1 and "ulosotto ilman vastaanottoa" in msgs[0]


def test_vaihto_siirtaa_hankintameno_ja_paivat_uudelle_arvopaperille():
    """Bonusosakkeiden yhdistely (VAIHTO AP-OTTO + AP-JÄTTÖ): kappaleet
    siirtyvät pääsarjaan hankintamenoineen ja -päivineen. Nollakustannus-
    periaatteella pääsarjan realisoimaton tuotto yliarvioituisi koko
    bonuserän hankintamenon verran."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -750.0, qty=100, price=7.5, isin="BONUS"))
    ledger.apply(tx(1, Kind.BUY, -800.0, qty=100, price=8.0, isin="MAIN"))
    ledger.apply(tx(5, Kind.BUY, -900.0, qty=100, price=9.0, isin="MAIN"))
    ledger.apply(_vaihto(tx(10, Kind.SEC_OUT, 0.0, qty=100, isin="BONUS",
                            security="Bonus", row_id="1"), "VAIHTO AP-OTTO"))
    ledger.apply(_vaihto(tx(10, Kind.SEC_IN, 0.0, qty=100, isin="MAIN",
                            security="Pääsarja", row_id="2"), "VAIHTO AP-JÄTTÖ"))

    bonus, main = ledger.positions["BONUS"], ledger.positions["MAIN"]
    assert bonus.qty == 0.0 and bonus.lots == [] and bonus.cost == 0.0
    assert bonus.realized == 0.0                 # vaihto ei ole luovutus
    assert main.qty == pytest.approx(300.0)
    assert main.fifo_cost == pytest.approx(2450.0)
    assert main.cost == pytest.approx(2450.0)
    # Bonuserä on vanhin, joten FIFO-myynti kuluttaa sen ensin.
    assert main.lots[0].unit_cost == pytest.approx(7.5)
    ledger.apply(tx(20, Kind.SELL, 1200.0, qty=100, price=12, isin="MAIN"))
    assert main.realized == pytest.approx(1200.0 - 750.0)
    assert ledger.cash == pytest.approx(-2450.0 + 1200.0)


def test_lisaosakkeet_jakavat_ansaitsevien_hankintamenon():
    """Ketju: 100 kpl à 7,50 € + lisäosakejako 10:1 → 110 kpl à
    750/110 € (Nordnet näyttää pyöristettynä 6,82) ansaitsevien
    hankintapäivällä. Nollakustannuserä antaisi saman kokonaishankintamenon,
    mutta osittaisessa myynnissä FIFO-tulos olisi väärä."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -750.0, qty=100, price=7.5, isin="MAIN"))
    ledger.apply(tx(5, Kind.BUY, -900.0, qty=100, price=9.0, isin="MAIN"))
    ledger.apply(replace(tx(2, Kind.SEC_IN, 0.0, qty=10, price=6.82, isin="MAIN",
                            security="Pääsarja"),
                         text="YHTIÖ BONUS SHARE DELIVERY 10:1"))

    p = ledger.positions["MAIN"]
    assert p.qty == pytest.approx(210.0)
    assert sum(lot.qty for lot in p.lots) == pytest.approx(210.0)
    assert p.fifo_cost == pytest.approx(1650.0)
    assert p.lots[0].date == DAY0
    assert p.lots[0].qty == pytest.approx(110.0)
    assert p.lots[0].unit_cost == pytest.approx(750.0 / 110)
    ledger.apply(tx(10, Kind.SELL, 1100.0, qty=110, price=10, isin="MAIN"))
    assert p.realized == pytest.approx(1100.0 - 750.0)


def test_lisaosakkeet_ilman_ansaitsevia_eria_ovat_nollakustannuksisia():
    ledger = Ledger()
    ledger.apply(replace(tx(0, Kind.SEC_IN, 0.0, qty=10, isin="MAIN", security="X"),
                         text="YHTIÖ BONUS SHARE DELIVERY 10:1"))
    p = ledger.positions["MAIN"]
    assert p.qty == pytest.approx(10.0)
    assert p.fifo_cost == pytest.approx(0.0)


def test_vaihto_suhteella_skaalaa_kappaleet_ja_yksikkohinnan():
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=100, price=10, isin="A"))
    ledger.apply(_vaihto(tx(1, Kind.SEC_OUT, 0.0, qty=100, isin="A",
                            security="A", row_id="1"), "VAIHTO AP-OTTO"))
    ledger.apply(_vaihto(tx(1, Kind.SEC_IN, 0.0, qty=50, isin="B",
                            security="B", row_id="2"), "VAIHTO AP-JÄTTÖ"))
    b = ledger.positions["B"]
    assert b.qty == pytest.approx(50.0)
    assert b.fifo_cost == pytest.approx(1000.0)
    assert b.lots[0].unit_cost == pytest.approx(20.0)


@pytest.mark.parametrize("myyntilaji", [Kind.SELL, Kind.SEC_OUT])
def test_erasumma_vastaa_aina_kappalemaaraa(myyntilaji):
    """``Position.lots``in dokumentoitu invariantti: erien yhteenlaskettu
    kappalemäärä on aina sama kuin ``qty``. Jos tämä rikkoutuu, fifo_cost ja
    siten koko realisoimaton tuotto ajautuvat hiljaa väärään lukuun."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"))
    ledger.apply(tx(1, Kind.SEC_IN, 0.0, qty=5, isin="ISIN1", security="Testi"))
    ledger.apply(tx(2, Kind.BUY, -600.0, qty=3, price=200, isin="ISIN1"))
    p = ledger.positions["ISIN1"]
    assert sum(lot.qty for lot in p.lots) == pytest.approx(p.qty) == 18.0

    ledger.apply(tx(3, myyntilaji, 700.0, qty=7, price=100, isin="ISIN1",
                    security="Testi"))
    assert sum(lot.qty for lot in p.lots) == pytest.approx(p.qty) == 11.0


def test_vain_talletus_ja_nosto_ovat_ulkoista_kassavirtaa():
    ledger = Ledger()
    assert ledger.apply(tx(0, Kind.DEPOSIT, 1000.0)) == 1000.0
    assert ledger.apply(tx(1, Kind.WITHDRAWAL, -200.0)) == -200.0
    # Osinko, korko ja kaupat ovat tuottoa tai kulua, eivät oman rahan siirtoa.
    assert ledger.apply(tx(2, Kind.DIVIDEND, 50.0, isin="ISIN1")) == 0.0
    assert ledger.apply(tx(3, Kind.INTEREST, -10.0)) == 0.0
    assert ledger.apply(tx(4, Kind.BUY, -500.0, qty=5, price=100, isin="ISIN1")) == 0.0
    assert ledger.cum_external == 800.0


def test_merkintamaksun_varaus_ei_pienenna_omaa_paaomaa():
    """Listautumisannin varaus vie rahat tililtä mutta ne ovat yhä omia."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.DEPOSIT, 1000.0))
    ledger.apply(tx(1, Kind.INTERNAL, -300.0))   # merkintämaksun varaus

    assert ledger.cash == 700.0
    assert ledger.reserved == 300.0
    assert ledger.cash + ledger.reserved == 1000.0
    assert ledger.cum_external == 1000.0         # varaus ei ole ulkoinen virta


def test_kohdistamaton_osinko_ja_vero_eivat_luo_nimetonta_positiota():
    """Ilman arvopaperia rivi jää kassaan mutta ei muodosta ghost-positiota."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.DIVIDEND, 25.0))     # ei ISINiä eikä nimeä
    ledger.apply(tx(1, Kind.TAX, -7.5))

    assert ledger.positions == {}
    assert ledger.cash == 17.5                   # raha on silti tallessa


def test_twr_ei_reagoi_talletukseen(history):
    """Talletus kasvattaa pääomaa tuottamatta mitään — juuri tämän TWR neutraloi."""
    transactions = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"),
        tx(2, Kind.DEPOSIT, 1000.0),
    ]
    # Kurssi nousee 100 -> 110 päivänä 1, pysyy sitten paikallaan.
    rows = history({0: 100.0, 1: 110.0, 2: 110.0, 3: 110.0}, transactions, 3)

    assert rows[0].equity == 1000.0
    assert rows[1].equity == 1100.0
    assert rows[2].equity == 2100.0              # talletus kasvatti pääomaa
    # ...mutta tuotto on yhä sama 10 %, koska talletus ei ole tuottoa.
    assert rows[1].twr_index == 1.1
    assert rows[2].twr_index == 1.1
    assert rows[3].twr_index == 1.1
    assert rows[3].profit == 100.0               # pääoma − nettotalletukset


def test_twr_ohittaa_lahes_tyhjan_tilin_paivat(history):
    """Tyhjennetty ja uudelleen talletettu tili ei saa räjäyttää tuottoa."""
    transactions = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(1, Kind.WITHDRAWAL, -999.5),          # tili käytännössä tyhjä
        tx(2, Kind.DEPOSIT, 1000.0),
    ]
    rows = history({0: 100.0}, transactions, 3)

    assert rows[1].equity == 0.5
    # Ilman kynnystä päivän 2 tuotto olisi (1000,5 − 1000) / 0,5 = +100 %.
    assert rows[3].twr_index == 1.0


def test_equity_floor_skaalautuu_salkun_huipun_mukaan():
    assert equity_floor(0.0) == 10.0             # absoluuttinen alaraja
    assert equity_floor(100.0) == 10.0
    assert equity_floor(50_000.0) == 1000.0      # 2 % huipusta


def test_price_lookup_euroistaa_extra_tunnuksen(tmp_path):
    """``extra``-parametri euroistaa instrumenttirekisterin ulkopuolisen
    tunnuksen (vertailuindeksi) samalla koneistolla kuin omistukset — sama
    :class:`PriceLookup` sekä hinnan- että FX-haulle, jottei muunnos eriydy
    omaksi, mahdollisesti unohtuvaksi toteutuksekseen. Kirjoitettu sen
    jälkeen kun vertailuindeksin €-vertailu (S&P 500 ym.) sekoitti dollarit
    euroihin 1:1, koska sitä ei euroistettu lainkaan."""
    store = PriceStore(tmp_path / "fx.db")
    day1 = DAY0 + timedelta(days=1)
    store.upsert("^TESTUSD", [(DAY0, 100.0), (day1, 110.0)])
    # EURUSD=X: dollaria per euro (Yahoon oma suunta).
    store.upsert("EURUSD=X", [(DAY0, 1.10), (day1, 1.10)])

    fx = PriceLookup(Registry(items={}), store, [], extra={"^TESTUSD": "USD"})
    assert fx.price("^TESTUSD", DAY0) == pytest.approx(100.0 / 1.10)
    assert fx.price("^TESTUSD", day1) == pytest.approx(110.0 / 1.10)


def test_price_lookup_extra_euromaarainen_tunnus_ei_muutu(tmp_path):
    """Euromääräinen vertailuindeksi (esim. OMX Helsinki) kulkee muuttumattomana
    — ``extra``-mekanismi ei saa vaikuttaa tunnuksiin joiden valuutta on jo
    perusvaluutta."""
    store = PriceStore(tmp_path / "fx_eur.db")
    store.upsert("^TESTEUR", [(DAY0, 42.0)])

    fx = PriceLookup(Registry(items={}), store, [], extra={"^TESTEUR": "EUR"})
    assert fx.price("^TESTEUR", DAY0) == pytest.approx(42.0)


def test_salkku_twr_on_ilman_vipua_ja_opo_twr_vivun_kanssa(history):
    """1000 € omaa + 1000 € luottoa osakkeisiin, kurssi +10 %:
    arvopaperit +10 % (salkku %), oma pääoma +20 % (opo %, vipu 2x)."""
    txs = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -2000.0, qty=20, price=100, isin="ISIN1"),
    ]
    h = history({0: 100.0, 1: 110.0}, txs, last_day=1)
    assert h[-1].holdings_index / h[0].holdings_index - 1 == pytest.approx(0.10)
    assert h[-1].twr_index / h[0].twr_index - 1 == pytest.approx(0.20)


def test_salkku_twr_ei_muutu_ostosta_mutta_huomioi_osingon(history):
    """Lisäosto ei ole tuottoa; nettosinko on (sama kuin Nordnetin %-tuotossa)."""
    txs = [
        tx(0, Kind.DEPOSIT, 2000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"),
        tx(1, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"),
        tx(2, Kind.DIVIDEND, 40.0, isin="ISIN1"),
        tx(2, Kind.TAX, -10.0, isin="ISIN1"),
    ]
    h = history({0: 100.0, 1: 100.0, 2: 100.0}, txs, last_day=2)
    assert h[1].holdings_index == pytest.approx(1.0)
    assert h[2].holdings_index == pytest.approx(1.0 + 30.0 / 2000.0)


def test_myynti_yli_omistuksen_varoittaa_eika_jata_negatiivista_positiota():
    """Puuttuva historia: myydään 15 kpl, kirjanpidossa 10. Positio ei saa
    jäädä −5 kappaleeseen (arvostettaisiin miinusmerkkisenä), ja ylitys on
    sanottava ääneen, koska sen hankintameno puuttuu."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1",
                    security="Testi Oyj"))
    ledger.apply(tx(1, Kind.SELL, 1800.0, qty=15, price=120, isin="ISIN1",
                    security="Testi Oyj"))

    p = ledger.positions["ISIN1"]
    assert p.qty == 0.0 and not p.is_open
    assert p.realized == pytest.approx(800.0)   # vain 10 kpl:n hankintameno
    assert len(ledger.shortfalls) == 1
    assert "Testi Oyj" in ledger.shortfalls[0]


def test_normaali_myynti_ei_varoita():
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1"))
    ledger.apply(tx(1, Kind.SELL, 1200.0, qty=10, price=120, isin="ISIN1"))
    assert ledger.shortfalls == []


def test_siirto_ulos_purkaa_keskihinnan_ja_fifo_erat():
    """10 kpl à 100 € + 10 kpl à 200 €, siirto ulos 10 kpl (ei vaihto):
    keskihinta pysyy 150 €:ssa (ennen 300 €, koska hankinta-arvo ei
    pienentynyt), FIFO-erästä jää jäljelle uudempi 200 €:n erä."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1",
                    security="Testi Oyj"))
    ledger.apply(tx(1, Kind.BUY, -2000.0, qty=10, price=200, isin="ISIN1",
                    security="Testi Oyj"))
    ledger.apply(tx(2, Kind.SEC_OUT, 0.0, qty=10, isin="ISIN1", security="Testi Oyj"))

    p = ledger.positions["ISIN1"]
    assert p.qty == 10
    assert p.avg_price == pytest.approx(150.0)
    assert p.fifo_cost == pytest.approx(2000.0)
    assert p.realized == 0.0
    assert ledger.shortfalls == []


def test_tunnistamaton_tapahtumatyyppi_tuottaa_varoituksen(tmp_path):
    """Esim. splitti ("SPLIT…") luokittuu lajiksi OTHER eikä muuta
    kappalemäärää — sen on näyttävä varoituksena eikä vaikuttaa hiljaa."""
    store = PriceStore(tmp_path / "other.db")
    txs = [
        tx(0, Kind.DEPOSIT, 1000.0),
        replace(tx(1, Kind.OTHER, 0.0, qty=100, isin="ISIN1", security="Testi Oyj"),
                raw_type="SPLIT AP-JÄTTÖ"),
    ]
    state = build_state(txs, Registry(items={}), store, DAY0,
                        DAY0 + timedelta(days=2))
    assert any("SPLIT AP-JÄTTÖ" in w for w in state.warnings)
    store.close()


def test_tunnetut_tyypit_eivat_varoita(tmp_path):
    store = PriceStore(tmp_path / "known.db")
    txs = [tx(0, Kind.DEPOSIT, 1000.0), tx(1, Kind.WITHDRAWAL, -100.0)]
    state = build_state(txs, Registry(items={}), store, DAY0,
                        DAY0 + timedelta(days=2))
    assert state.warnings == []
    store.close()


# ------------------------------------------------------------ osingot erittäin


def test_myydyn_omistuksen_osinko_ei_kuulu_nykyiselle_omistukselle():
    """Osakkeet myytiin kokonaan ja ostettiin vuosia
    myöhemmin uudelleen — vanha osinko näkyi nykyisen rivin osingoissa ja
    kokonaistuotossa, vaikka saman kierroksen myyntivoitto ei näkynyt."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1750.0, qty=175, price=10, isin="ISIN1"))
    ledger.apply(tx(5, Kind.DIVIDEND, 120.75, qty=175, price=0.69, isin="ISIN1"))
    ledger.apply(tx(10, Kind.SELL, 1800.0, qty=175, price=10.3, isin="ISIN1"))
    ledger.apply(tx(400, Kind.BUY, -1500.0, qty=95, price=15.8, isin="ISIN1"))
    ledger.apply(tx(410, Kind.DIVIDEND, 91.20, qty=95, price=0.96, isin="ISIN1"))

    p = ledger.positions["ISIN1"]
    assert p.lot_dividends == pytest.approx(91.20)
    assert p.dividends == pytest.approx(211.95)       # salkun summiin kaikki
    h = Holding(p, price=16.0)
    assert h.total_return == pytest.approx(95 * 16.0 - 1500.0 + 91.20)


def test_osittainen_myynti_vie_myytyjen_osakkeiden_osingot():
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=100, price=10, isin="ISIN1"))
    ledger.apply(tx(5, Kind.DIVIDEND, 100.0, qty=100, price=1.0, isin="ISIN1"))
    ledger.apply(tx(6, Kind.BUY, -1000.0, qty=100, price=10, isin="ISIN1"))
    ledger.apply(tx(7, Kind.SELL, 600.0, qty=50, price=12, isin="ISIN1"))   # FIFO: vanhin

    p = ledger.positions["ISIN1"]
    assert [round(lot.dividends, 2) for lot in p.lots] == [50.0, 0.0]
    assert p.lot_dividends == pytest.approx(50.0)


def test_irtoamispaivana_ostettu_era_ei_saa_osinkoa():
    """Osinkorivin kauppapäivä on irtoamispäivä. Samana päivänä ostettu erä
    ei ole osinkoon oikeutettu, vaikka se käsitellään ennen osinkoriviä."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=100, price=10, isin="ISIN1"))
    ledger.apply(tx(5, Kind.BUY, -500.0, qty=50, price=10, isin="ISIN1"))
    ledger.apply(tx(5, Kind.DIVIDEND, 100.0, qty=100, price=1.0, isin="ISIN1"))

    p = ledger.positions["ISIN1"]
    assert [lot.dividends for lot in p.lots] == [pytest.approx(100.0), 0.0]
    ledger.apply(tx(9, Kind.SELL, 1100.0, qty=100, price=11, isin="ISIN1"))
    assert p.lot_dividends == pytest.approx(0.0)      # jäljellä vain uusi erä


def test_irtoamispaivan_myynti_ja_osto_eivat_siirra_osinkoa_uudelle_eralle():
    """Rajatapaus: irtoamispäivänä myydään 40 ja ostetaan 40. Myydyt saivat
    osinkonsa (Määrä = 100), mutta se lähti niiden mukana — samana päivänä
    ostettu erä ei saa sitä, vaikka vanhimmasta alkaen jaettuna saisi."""
    ledger = Ledger()
    ledger.apply(tx(0, Kind.BUY, -1000.0, qty=100, price=10, isin="ISIN1"))
    ledger.apply(tx(5, Kind.SELL, 440.0, qty=40, price=11, isin="ISIN1"))
    ledger.apply(tx(5, Kind.BUY, -440.0, qty=40, price=11, isin="ISIN1"))
    ledger.apply(tx(5, Kind.DIVIDEND, 100.0, qty=100, price=1.0, isin="ISIN1"))

    p = ledger.positions["ISIN1"]
    assert [round(lot.dividends, 2) for lot in p.lots] == [60.0, 0.0]
    assert p.lot_dividends == pytest.approx(60.0)
    assert p.dividends == pytest.approx(100.0)        # salkun summissa kaikki
