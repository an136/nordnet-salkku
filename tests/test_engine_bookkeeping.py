"""Kirjanpito laskentaytimessä: arvopaperisiirrot ulkoisena kassavirtana,
käsin kirjatun euromääräisen kauppahinnan valuuttamuunnos, Saldo-täsmäytyksen
kirjausjärjestys ja kauppahinnoista johdettu päivämuutos."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from fakes import DAY0, tx

from salkku.engine import build_state
from salkku.instruments import Instrument, Registry, Source
from salkku.ledger import Ledger
from salkku.models import Kind, tx_sort_key
from salkku.performance import Performance
from salkku.prices import PriceLookup
from salkku.pricestore import PriceStore


def _d(offset: int):
    return DAY0 + timedelta(days=offset)


def _ap(t):
    """Nordnetin arvopaperin talletus/otto: tyyppi AP PANO tai AP OTTO."""
    return replace(t, raw_type="AP PANO" if t.kind is Kind.SEC_IN else "AP OTTO")


# ------------------------------------------------- 1. arvopaperisiirrot


def test_siirto_ulos_ei_ole_tappio(history):
    """Koko omistus siirretään toiselle välittäjälle (AP OTTO), kurssi ei
    liiku: tuotto 0 €, TWR 0 %. Aiemmin siirretty arvo kirjautui tappioksi
    (−1000 €, TWR −100 %)."""
    txs = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1", security="Testi Oyj"),
        _ap(tx(2, Kind.SEC_OUT, 0.0, qty=10, isin="ISIN1", security="Testi Oyj")),
    ]
    h = history({0: 100.0, 1: 100.0, 2: 100.0, 3: 100.0}, txs, last_day=3)

    assert h[2].external_flow == pytest.approx(-1000.0)
    assert h[-1].cum_external == pytest.approx(0.0)
    assert h[-1].profit == pytest.approx(0.0)
    assert h[-1].twr_index == pytest.approx(1.0)
    assert h[-1].holdings_index == pytest.approx(1.0)
    # XIRR lukee samat virrat aikasarjasta: talletus sisään, siirto ulos,
    # ei tuottoa. Ennen korjausta virrat olivat pelkkää −1000 € → None.
    assert Performance(h).xirr() == pytest.approx(0.0, abs=1e-6)


def test_siirto_sisaan_on_talletus_ja_vain_kurssimuutos_on_tuottoa(history):
    """Toiselta välittäjältä tuodut osakkeet (AP PANO) kasvattavat
    nettotalletuksia siirtopäivän arvolla; tuottoa on vain sen jälkeinen
    kurssinousu."""
    txs = [
        tx(0, Kind.DEPOSIT, 1000.0),
        _ap(tx(1, Kind.SEC_IN, 0.0, qty=10, isin="ISIN1", security="Testi Oyj")),
    ]
    h = history({0: 100.0, 1: 100.0, 2: 110.0}, txs, last_day=2)

    assert h[1].external_flow == pytest.approx(1000.0)
    assert h[1].cum_external == pytest.approx(2000.0)
    assert h[1].profit == pytest.approx(0.0)
    assert h[1].twr_index == pytest.approx(1.0)
    assert h[2].profit == pytest.approx(100.0)
    assert h[2].twr_index == pytest.approx(2100.0 / 2000.0)
    assert h[2].holdings_index == pytest.approx(1.10)


def test_siirto_sisaan_ennen_ensimmaista_kurssia_on_talletus(history):
    """AP PANO 10 kpl päivänä 1, paperi noteerataan vasta päivästä 2 (100 €).
    Siirto arvostetaan samalla ensimmäisellä kurssilla kuin aikasarja:
    talletus 10 × 100 € = 1 000 €, tuotto 0 € ja TWR 1,0. Ennen: virta 0 €,
    ja siirron arvo 1 000 € kirjautui tuotoksi (TWR 2,0)."""
    txs = [
        tx(0, Kind.DEPOSIT, 1000.0),
        _ap(tx(1, Kind.SEC_IN, 0.0, qty=10, isin="ISIN1", security="Testi Oyj")),
    ]
    h = history({2: 100.0, 3: 100.0}, txs, last_day=3)

    assert h[1].external_flow == pytest.approx(1000.0)
    assert h[1].market_value == pytest.approx(1000.0)
    assert h[-1].profit == pytest.approx(0.0)
    assert h[-1].twr_index == pytest.approx(1.0)


def test_siirto_sisaan_hankintameno_on_siirron_arvo(priced):
    """Avoin tuotto ja tuotto kertovat saman: siirretty arvo on
    nettotalletuksissa, joten se on myös erän hankintameno. Aiemmin erä oli
    nollakustannuksinen ja avoin tuotto +1100 €, vaikka tuotto oli +100 €."""
    make, store, registry = priced
    txs = [
        tx(0, Kind.DEPOSIT, 1000.0),
        _ap(tx(1, Kind.SEC_IN, 0.0, qty=10, isin="ISIN1", security="Testi Oyj")),
    ]
    make({0: 100.0, 1: 100.0, 2: 110.0}, txs)
    state = build_state(txs, registry, store, DAY0, _d(2))

    assert state.profit == pytest.approx(100.0)
    assert state.net_deposits == pytest.approx(2000.0)
    assert state.cost_basis == pytest.approx(1000.0)
    assert state.unrealized == pytest.approx(state.profit)
    assert state.holdings[0].position.avg_price == pytest.approx(100.0)


def test_siirretyn_eran_myynnin_tulos_lasketaan_siirron_arvosta(priced):
    """Myöhempi myynti realisoi vain siirron jälkeisen nousun, joten
    realisoitunut tuotto täsmää tuottoon."""
    make, store, registry = priced
    txs = [
        _ap(tx(1, Kind.SEC_IN, 0.0, qty=10, isin="ISIN1", security="Testi Oyj")),
        tx(2, Kind.SELL, 1100.0, qty=10, price=110, isin="ISIN1", security="Testi Oyj"),
    ]
    make({1: 100.0, 2: 110.0}, txs)
    state = build_state(txs, registry, store, DAY0, _d(2))

    assert sum(v for _d_, v in state.realized_events) == pytest.approx(100.0)
    assert state.profit == pytest.approx(100.0)


@pytest.mark.parametrize("kind, amount, buy_first", [
    # Maksullinen toimitus: osakkeet 1000 €:lla, kurssi 100 → ei tuottoa.
    (Kind.SEC_IN, -1000.0, False),
    # Käteisellä lunastettu: osakkeet pois, 1000 € kassaan.
    (Kind.SEC_OUT, 1000.0, True),
])
def test_rahaa_liikuttava_siirto_ei_ole_ulkoinen_virta(history, kind, amount, buy_first):
    """Rivillä liikkuva raha on jo kassassa; siirron arvon kirjaaminen
    talletukseksi tai nostoksi laski sen kahteen kertaan (tuotto ±1000 €,
    TWR 0 tai 2)."""
    txs = [tx(0, Kind.DEPOSIT, 1000.0)]
    if buy_first:
        txs.append(tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1",
                      security="Testi Oyj"))
    txs.append(tx(1, kind, amount, qty=10, isin="ISIN1", security="Testi Oyj"))
    h = history({0: 100.0, 1: 100.0, 2: 100.0}, txs, last_day=2)

    assert h[1].external_flow == pytest.approx(0.0)
    assert h[-1].cum_external == pytest.approx(1000.0)
    assert h[-1].profit == pytest.approx(0.0)
    assert h[-1].twr_index == pytest.approx(1.0)


def test_maksullisen_toimituksen_hankintameno_on_maksettu_summa(priced):
    make, store, registry = priced
    txs = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(1, Kind.SEC_IN, -1000.0, qty=10, isin="ISIN1", security="Testi Oyj"),
    ]
    make({0: 100.0, 1: 100.0, 2: 110.0}, txs)
    state = build_state(txs, registry, store, DAY0, _d(2))

    assert state.cost_basis == pytest.approx(1000.0)
    assert state.unrealized == pytest.approx(state.profit) == pytest.approx(100.0)


def test_siirto_ilman_kurssia_ei_tuota_virtaa(priced):
    """Kurssiton arvopaperi arvostetaan nollaan, joten sen siirtokaan ei
    ole ulkoinen virta — muuten virta ei kumoaisi arvostuksen muutosta."""
    make, _store, _registry = priced
    t = tx(0, Kind.SEC_IN, 0.0, qty=10, isin="TUNTEMATON", security="Tuntematon")
    ledger = Ledger(make({}, [t]))
    assert ledger.apply(t) == 0.0
    assert ledger.cum_external == 0.0


def test_lisaosakkeet_vaihto_ja_paikanpitaja_eivat_ole_ulkoista_virtaa(priced):
    """Lisäosakejako, arvopaperin vaihto ja merkintäsitoumus pysyvät
    ennallaan: ne eivät tuo eivätkä vie varallisuutta tililtä."""
    make, _store, _registry = priced
    lookup = make({0: 7.5, 10: 7.5}, [])
    ledger = Ledger(lookup)
    ledger.apply(tx(0, Kind.BUY, -750.0, qty=100, price=7.5, isin="ISIN1",
                    security="Testi Oyj"))

    bonus = replace(tx(10, Kind.SEC_IN, 0.0, qty=10, isin="ISIN1", security="Testi Oyj"),
                    text="YHTIÖ BONUS SHARE DELIVERY 10:1")
    assert ledger.apply(bonus) == 0.0

    vaihto = "BONUS -> PÄÄSARJA YHDISTELY"
    ulos = replace(tx(10, Kind.SEC_OUT, 0.0, qty=110, isin="ISIN1",
                      security="Testi Oyj", row_id="1"),
                   raw_type="VAIHTO AP-OTTO", text=vaihto, exchange=True)
    sisaan = replace(tx(10, Kind.SEC_IN, 0.0, qty=110, isin="ISIN1",
                        security="Testi Oyj", row_id="2"),
                     raw_type="VAIHTO AP-JÄTTÖ", text=vaihto, exchange=True)
    assert ledger.apply(ulos) == 0.0
    assert ledger.apply(sisaan) == 0.0

    sitoumus = tx(10, Kind.SEC_IN, 0.0, qty=1, security="YHTIÖ MERKINTÄSITOUMUS")
    assert ledger.apply(sitoumus) == 0.0
    assert ledger.cum_external == 0.0


def test_siirto_yli_omistuksen_virtana_vain_omistettu_maara(priced):
    """Ylimenevä osa ei ollut arvostuksessa, joten se ei ole virrassakaan."""
    make, _store, _registry = priced
    ledger = Ledger(make({0: 100.0}, []))
    ledger.apply(tx(0, Kind.BUY, -500.0, qty=5, price=100, isin="ISIN1",
                    security="Testi Oyj"))
    flow = ledger.apply(_ap(tx(0, Kind.SEC_OUT, 0.0, qty=8, isin="ISIN1",
                               security="Testi Oyj")))
    assert flow == pytest.approx(-500.0)


# ------------------------- 1b. siirto vai yhtiötapahtuma, erittelyn täsmäys


def test_jatto_siirto_ei_ole_talletus(history):
    """Kokonaistarkastuksen löydös: Nordnet toimittaa yhtiötapahtumien
    osakkeet (spin-off, jako) tyypillä JÄTTÖ SIIRTO. Niiden arvo syntyi
    emoyhtiöstä — talletukseksi tulkittuna emon kurssilasku näkyisi
    tappiona (tuotto 20 €, TWR 1,2 oikean 50 €:n ja 1,5:n sijaan)."""

    txs = [
        tx(0, Kind.DEPOSIT, 100.0),
        tx(0, Kind.BUY, -100.0, qty=10, price=10, isin="ISIN1", security="Testi Oyj"),
        replace(tx(2, Kind.SEC_IN, 0.0, qty=10, isin="ISIN1", security="Testi Oyj"),
                raw_type="JÄTTÖ SIIRTO", text="SPIN DEMERGER 1:1"),
    ]
    h = history({0: 10.0, 1: 15.0, 2: 6.0}, txs, last_day=2)
    # 20 osaketta × 6 € = 120 € = talletus 100 + tuotto 20; ei virtaa.
    assert h[2].external_flow == 0.0
    assert h[2].cum_external == pytest.approx(100.0)


def test_poistettu_osake_vanhalla_kurssilla_on_tappio(history):
    """Kokonaistarkastuksen löydös: arvottoman osakkeen poisto (AP OTTO)
    viimeisellä, kuukausia vanhalla kurssilla kirjasi menetetyn arvon
    nostoksi — tappio katosi. Vanhalla kurssilla siirtoa ei arvosteta."""
    txs = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1000.0, qty=100, price=10, isin="ISIN1", security="Testi Oyj"),
        _ap(tx(300, Kind.SEC_OUT, 0.0, qty=100, isin="ISIN1", security="Testi Oyj")),
    ]
    h = history({0: 10.0, 5: 10.0}, txs, last_day=300)
    assert h[-1].external_flow == 0.0
    assert h[-1].profit == pytest.approx(-1000.0)


def test_siirto_ulos_tulos_summautuu_erittelyyn(priced):
    """Kokonaistarkastuksen löydös: nousseen omistuksen siirto ulos jätti
    nousun tuottoon, mutta ei mihinkään erittelyriviin. Tulos on nyt
    transfer_events-tapahtumana (Yhteenvedon Muut erät)."""
    make, store, registry = priced
    txs = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1", security="Testi Oyj"),
        _ap(tx(2, Kind.SEC_OUT, 0.0, qty=4, isin="ISIN1", security="Testi Oyj")),
    ]
    make({0: 100.0, 1: 150.0, 2: 150.0}, txs)
    state = build_state(txs, registry, store, DAY0, _d(2))

    transferred = sum(v for _d_, v in state.transfer_events)
    realized = sum(v for _d_, v in state.realized_events)
    assert transferred == pytest.approx(4 * 50.0)
    assert state.unrealized + realized + transferred == pytest.approx(state.profit)
    assert any("AP OTTO" in w and "nostona" in w for w in state.warnings)


def test_kateisella_lunastettu_siirto_summautuu_ja_salkkuprosentti_neutraali(priced):
    """Kokonaistarkastuksen löydös: rahaa liikuttava SEC_OUT/SEC_IN näkyi
    salkku-%:ssa tuottona (0,5 / 2,0) eikä sen tulos ollut erittelyssä."""
    make, store, registry = priced
    txs = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1", security="Testi Oyj"),
        tx(1, Kind.SEC_OUT, 1100.0, qty=10, isin="ISIN1", security="Testi Oyj"),
    ]
    make({0: 100.0, 1: 110.0, 2: 110.0}, txs)
    state = build_state(txs, registry, store, DAY0, _d(2))
    assert sum(v for _d_, v in state.transfer_events) == pytest.approx(100.0)
    assert state.profit == pytest.approx(100.0)

    paid = [
        tx(0, Kind.DEPOSIT, 2000.0),
        tx(0, Kind.BUY, -1000.0, qty=10, price=100, isin="ISIN1", security="Testi Oyj"),
        tx(1, Kind.SEC_IN, -1000.0, qty=10, isin="ISIN1", security="Testi Oyj"),
    ]
    make({0: 100.0, 1: 100.0, 2: 100.0}, paid)
    h = build_state(paid, registry, store, DAY0, _d(2)).history
    assert h[-1].holdings_index == pytest.approx(1.0)


# ------------------------------------- 2. euromääräinen käsin kirjattu kurssi


def test_kasin_kirjatun_euromaaraisen_kurssin_muunnos_vain_kerran(tmp_path):
    """Dollarimääräinen arvopaperi ilman markkinadataa: Nordnetin osto
    108 $ (0,925 €/$), sitten oma kirjaus 100 € (journal = aina EUR).
    Kurssin on oltava 100 €, ei 100 × 0,925 = 92,50 €."""
    store = PriceStore(tmp_path / "usd.db")
    registry = Registry(items={
        "US1": Instrument("US1", "Test Inc", None, "USD", Source.TRANSACTIONS),
    })
    nordnet = replace(tx(0, Kind.BUY, -999.0, qty=10, price=108.0, isin="US1",
                         security="Test Inc", row_id="1"),
                      currency="USD", fx_rate=0.925)
    oma = replace(tx(5, Kind.BUY, -1000.0, qty=10, price=100.0, isin="US1",
                     security="Test Inc", row_id="M1"),
                  manual=True)
    lookup = PriceLookup(registry, store, [nordnet, oma])

    assert lookup.price("US1", _d(0)) == pytest.approx(108.0 * 0.925)
    assert lookup.price("US1", _d(5)) == pytest.approx(100.0)

    state = build_state([nordnet, oma], registry, store, DAY0, _d(5))
    assert state.holdings[0].price == pytest.approx(100.0)
    store.close()


def test_vientirivin_oletusvaluutta_ei_muuta_kurssia(tmp_path):
    """Nordnetin rivin currency on "EUR" myös tyhjillä Valuutta-sarakkeilla,
    vaikka Kurssi on dollareissa. Vain oma kirjaus tulkitaan euroiksi;
    vientirivin kurssi euroistetaan kuten ennenkin (108 $ × 0,925)."""
    store = PriceStore(tmp_path / "oletus.db")
    store.upsert("EURUSD=X", [(_d(0), 1 / 0.925)])
    registry = Registry(items={
        "US1": Instrument("US1", "Test Inc", None, "USD", Source.TRANSACTIONS),
    })
    nordnet = tx(0, Kind.BUY, -999.0, qty=10, price=108.0, isin="US1",
                 security="Test Inc", row_id="1")
    assert nordnet.currency == "EUR" and not nordnet.manual
    lookup = PriceLookup(registry, store, [nordnet])
    assert lookup.price("US1", _d(0)) == pytest.approx(108.0 * 0.925)
    store.close()


def test_euromaaraisen_instrumentin_kurssi_ei_muutu(tmp_path):
    """Kotimaan arvopaperin oma kirjaus kulkee muuttumattomana."""
    store = PriceStore(tmp_path / "eur.db")
    registry = Registry(items={
        "FI1": Instrument("FI1", "Koti Oyj", None, "EUR", Source.TRANSACTIONS),
    })
    oma = replace(tx(0, Kind.BUY, -420.0, qty=10, price=42.0, isin="FI1",
                     security="Koti Oyj", row_id="M1"), manual=True)
    lookup = PriceLookup(registry, store, [oma])
    assert lookup.price("FI1", _d(0)) == pytest.approx(42.0)
    store.close()


# --------------------------------------------- 3. Saldo-täsmäytys


def _saldo_rivit(viimeinen_saldo: float):
    """Talletus, kaksi ostoa ja niiden väliin irtoamispäivälle päivätty,
    mutta myöhemmin maksettu (suurempi Id) osinko."""
    return [
        replace(tx(0, Kind.DEPOSIT, 1000.0, row_id="1"), saldo=1000.0),
        replace(tx(5, Kind.BUY, -500.0, qty=5, price=100, isin="ISIN1",
                   security="Testi Oyj", row_id="2"), saldo=500.0),
        replace(tx(15, Kind.BUY, -100.0, qty=1, price=100, isin="ISIN1",
                   security="Testi Oyj", row_id="3"), saldo=400.0),
        replace(tx(11, Kind.DIVIDEND, 10.0, qty=5, isin="ISIN1",
                   security="Testi Oyj", row_id="4"),
                booked=_d(20), saldo=viimeinen_saldo),
    ]


def _saldo_varoitukset(tmp_path, rows):
    store = PriceStore(tmp_path / "saldo.db")
    try:
        # Sama vakiojärjestys (kauppapäivä, Id) kuin tuonnissa.
        state = build_state(sorted(rows, key=tx_sort_key), Registry(items={}),
                            store, DAY0, _d(25))
    finally:
        store.close()
    return [w for w in state.warnings if "saldosta" in w]


def test_myohemmin_maksettu_osinko_ei_anna_aiheetonta_saldovaroitusta(tmp_path):
    """Osinkorivi on päivätty irtoamispäivälle (11), mutta sen Id ja saldo
    (410 €) ovat maksupäivältä — päivän 15 osto sisältyy siihen. Aiemmin
    toisto kauppapäivän järjestyksessä päättyi osinkoon ja vertasi 400 €
    saldoon 410 €."""
    assert _saldo_varoitukset(tmp_path, _saldo_rivit(410.0)) == []


def test_aito_saldoero_varoittaa_yha(tmp_path):
    varoitukset = _saldo_varoitukset(tmp_path, _saldo_rivit(999.0))
    assert len(varoitukset) == 1
    assert "410.00" in varoitukset[0] and "999.00" in varoitukset[0]


# (4. kauppahinnoista johdettu päivämuutos: ks. test_day_change.py)


# ------------------------------------------- 5. yksi lähde, yksi läpikäynti


def test_realisoidut_tapahtumat_johdetaan_myynneista(priced):
    """Myyntikohtainen tulos (realized_events) luetaan myynneistä (sales),
    joten erittely, kokonaissumma ja positioiden summa eivät voi eriytyä.
    FIFO: 2 kpl à 100 € (kuluineen 101 €) ja 2 kpl à 120 €; myydään 3 kpl
    à 130 € (summa 385 €) → hankintameno 2 × 101 + 120 = 322 €, tulos 63 €."""
    make, store, registry = priced
    txs = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(0, Kind.BUY, -202.0, qty=2, price=100, fees=2.0, isin="ISIN1",
           security="Testi Oyj"),
        tx(1, Kind.BUY, -240.0, qty=2, price=120, isin="ISIN1", security="Testi Oyj"),
        tx(2, Kind.SELL, 385.0, qty=3, price=130, fees=5.0, isin="ISIN1",
           security="Testi Oyj"),
    ]
    make({0: 100.0, 1: 120.0, 2: 130.0}, txs)
    state = build_state(txs, registry, store, DAY0, _d(2))

    assert [s.realized for s in state.sales] == [pytest.approx(63.0)]
    assert state.realized_events == [(s.date, s.realized) for s in state.sales]
    assert state.realized_total == pytest.approx(63.0)
    positions = state.closed + [h.position for h in state.holdings]
    assert sum(p.realized for p in positions) == pytest.approx(63.0)


def test_tila_ilman_historiaa_kirjaa_silti_tapahtumat(priced):
    """Aloituspäivä tilannepäivän jälkeen: historia on tyhjä, mutta kassa ja
    omistukset ovat päivän ``as_of`` mukaiset (replay kirjaa aloituspäivää
    edeltävät tapahtumat). Päivän as_of jälkeistä tapahtumaa ei kirjata."""
    make, store, registry = priced
    txs = [
        tx(0, Kind.DEPOSIT, 1000.0),
        tx(1, Kind.BUY, -500.0, qty=5, price=100, isin="ISIN1", security="Testi Oyj"),
        tx(4, Kind.DEPOSIT, 300.0),
    ]
    make({0: 100.0, 1: 100.0, 2: 110.0}, txs)
    state = build_state(txs, registry, store, _d(5), _d(2))

    assert state.history == []
    assert state.cash == pytest.approx(500.0)
    assert [h.position.qty for h in state.holdings] == [pytest.approx(5.0)]
    assert state.holdings[0].market_value == pytest.approx(550.0)



# ------------------------------------------------ 6. suunnittelun rajapinnat


def test_ennen_paivaa_hankitut_rajana_paiva():
    """held_before: päivänä ``day`` tai myöhemmin hankitut vähennetään,
    tulos rajataan välille 0…qty, ja ilman eriä saadaan koko määrä."""
    from salkku.models import held_before

    lots = [(_d(0), 2.0), (_d(3), 3.0), (_d(5), 1.0)]
    assert held_before(6.0, lots, _d(3)) == pytest.approx(2.0)   # _d(3) ei mukana
    assert held_before(6.0, lots, _d(4)) == pytest.approx(5.0)   # "päivän _d(3) lopussa"
    assert held_before(6.0, lots, _d(0)) == pytest.approx(0.0)
    assert held_before(4.0, [], _d(0)) == pytest.approx(4.0)
    assert held_before(1.0, lots, _d(9)) == pytest.approx(1.0)   # katto qty


def test_omistukset_sarakkeet_tunnisteella():
    """Sarakkeeseen viitataan tunnisteella: otsikot, vihjeet ja arvot tulevat
    samasta määrittelystä, joten ne eivät voi mennä ristiin."""
    from salkku.ui.tables import HOLDING_COLUMNS, HoldingsModel

    assert HoldingsModel.headers == [c.header for c in HOLDING_COLUMNS]
    assert len(HoldingsModel.tooltips) == len(HOLDING_COLUMNS)
    assert len({c.id for c in HOLDING_COLUMNS}) == len(HOLDING_COLUMNS)
    assert HoldingsModel.headers[HoldingsModel.column("value")].startswith("Markkina-")
    assert HoldingsModel.headers[HoldingsModel.column("weight")].startswith("Osuus")


def test_nykyhinnat_rajapinta_on_nakyva(priced):
    """NowPrices toteuttaa Valuation-rajapinnan omilla metodeillaan eikä
    välitä muita kutsuja hiljaa päätöskursseille."""
    from salkku.prices import NowPrices, Valuation

    make, store, registry = priced
    txs = [tx(0, Kind.BUY, -100.0, qty=1, price=100, isin="ISIN1", security="Testi Oyj")]
    make({0: 100.0, 1: 101.0}, txs)
    closes = PriceLookup(registry, store, txs)
    key = txs[0].key
    now = NowPrices(closes, {key: 105.0}, {}, _d(2))

    for name in ("closes", "price", "price_date", "next_date"):
        assert hasattr(Valuation, name) and name in vars(NowPrices)
    assert now.price(key, _d(2)) == pytest.approx(105.0)
    assert now.price_date(key, _d(2)) == closes.price_date(key, _d(2))
    with pytest.raises(AttributeError):
        now.market_date  # noqa: B018


# ------------------------------------------------------------- 7. selkeys


def test_paivan_kaupat_kirjataan_nimettyihin_kenttiin():
    """Päivän kaupat kerätään nimettyihin kenttiin: + nettoostot ostoihin,
    − myynteihin; osinko osinkoihin ja pidätys veroihin."""
    from salkku.engine import _TradeTally
    from salkku.models import DayTrades

    t = _TradeTally()
    t.add_net_buys(100.0)
    t.add_net_buys(-30.0)
    t.add_income(tx(0, Kind.DIVIDEND, 10.0), 10.0)
    t.add_income(tx(0, Kind.TAX, -3.0), -3.0)
    assert t.done() == DayTrades(bought=100.0, sold=30.0, dividends=10.0, tax=-3.0)
    assert t.done().net_buys == pytest.approx(70.0)
    assert t.done().income == pytest.approx(7.0)


# ------------------------------------------------------------ 8. toimivuus


def test_yahoon_luku_ei_hyvaksy_totuusarvoa():
    """Molemmat Yahoo-lukujen lukijat (tunnusluvut ja tuleva osinko) käyttävät
    samaa sääntöä: totuusarvo ja NaN eivät ole lukuja."""
    import types

    from salkku import forward_dividends
    from salkku.yahoo import number

    assert number(True) is None and number(float("nan")) is None
    assert number("1.5") is None and number(2) == 2.0
    info = {"dividendRate": True, "lastDividendValue": 0.5}
    yf = types.SimpleNamespace(Ticker=lambda t: types.SimpleNamespace(info=info))
    got = forward_dividends._fetch_forward(yf, "TEST.HE")
    assert got.rate is None and got.last_value == pytest.approx(0.5)
