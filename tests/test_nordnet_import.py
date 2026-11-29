"""Nordnet-viennin luku: tapahtumatyypit, luvut, päällekkäiset
viennit ja saldon täsmäytys."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from fakes import DAY0, tx

from salkku.engine import build_state
from salkku.instruments import Registry
from salkku.models import Kind, tx_sort_key
from salkku.nordnet import _num, _parse_num, classify, load_many, load_transactions
from salkku.pricestore import PriceStore

_HEADER = "Kauppapäivä\tTapahtumatyyppi\tArvopaperi\tMäärä\tKurssi\tSumma\n"


_HEADER_ID = "Id\tKauppapäivä\tKirjauspäivä\tTapahtumatyyppi\tArvopaperi\tMäärä\tKurssi\tSumma\n"


_INTERNAL = r"MERKINT[ÄA]SITOUMUS|MERK\.?\s*MAKSUN"


def _export(tmp_path, rows):
    header = ["Id", "Kirjauspäivä", "Kauppapäivä", "Tapahtumatyyppi", "Arvopaperi",
              "ISIN", "Määrä", "Kurssi", "Kokonaiskulut", "Summa"]
    path = tmp_path / "vienti.csv"
    path.write_text("\n".join("\t".join(r) for r in [header, *rows]), encoding="utf-16")
    return path


def _d(n: int):
    return DAY0 + timedelta(days=n)


def _saldo_varoitukset(tmp_path, rows):
    store = PriceStore(tmp_path / "saldo.db")
    try:
        state = build_state(sorted(rows, key=tx_sort_key), Registry(items={}),
                            store, DAY0, _d(5))
    finally:
        store.close()
    return [w for w in state.warnings if "saldosta" in w]


_HEADER_SALDO = ("Id\tKauppapäivä\tKirjauspäivä\tTapahtumatyyppi\tArvopaperi\tISIN"
           "\tMäärä\tKurssi\tSumma\tSaldo\n")


@pytest.mark.parametrize("raw, comma, expected", [
    ("1.234", True, 1234.0),        # pilkkudesimaalinen vienti: piste on tuhaterotin
    ("1.234", False, 1.234),        # pistedesimaalinen: desimaali
    ("1.234,5", True, 1234.5),
    ("12,345", True, 12.345),
])
def test_luku_tiedoston_desimaalierottimella(raw, comma, expected):
    assert _num(raw, comma) == pytest.approx(expected)


def test_samat_rivit_samassa_tiedostossa_ovat_eri_kauppoja(tmp_path):
    """Ilman Id:tä kaksi identtistä kauppaa samassa viennissä säilyvät,
    mutta toisen viennin samat rivit karsitaan päällekkäisinä."""
    row = "2026-01-02\tOSTO\tAAA\t10\t1.234\t-12340,00\n"
    a = tmp_path / "a.csv"
    b = tmp_path / "b.csv"
    a.write_text(_HEADER + row + row, encoding="utf-8")
    b.write_text(_HEADER + row + row + row.replace("02", "03", 1), encoding="utf-8")
    merged, detail, errors = load_many([a, b], "x")
    assert errors == []
    assert [n for _p, _rows, n in detail] == [2, 1]
    buys = [t for t in merged if t.kind is Kind.BUY]
    assert len(buys) == 3
    assert buys[0].price == pytest.approx(1234.0)


def test_uudempi_vienti_voittaa_saman_tunnuksen_rivin(tmp_path):
    """Vanhin vienti voitti aiemmin: Nordnetin jälkikäteen korjaama
    tapahtuma jäi vanhaan muotoonsa."""
    header = "Id\tKauppapäivä\tTapahtumatyyppi\tArvopaperi\tMäärä\tKurssi\tSumma\n"
    old = tmp_path / "vienti1.csv"
    new = tmp_path / "vienti2.csv"
    old.write_text(header
                   + "100\t2026-01-02\tOSTO\tAAA\t10\t5,00\t-50,00\n"
                   + "101\t2026-01-03\tOSTO\tBBB\t1\t7,00\t-7,00\n", encoding="utf-8")
    new.write_text(header
                   + "100\t2026-01-02\tOSTO\tAAA\t10\t5,10\t-51,00\n"
                   + "101\t2026-01-03\tOSTO\tBBB\t1\t7,00\t-7,00\n"
                   + "102\t2026-01-04\tOSTO\tCCC\t2\t3,00\t-6,00\n", encoding="utf-8")
    merged, detail, messages = load_many([old, new], "x")
    assert [t.row_id for t in merged] == ["100", "101", "102"]
    assert merged[0].amount == pytest.approx(-51.0)        # uudemman viennin tieto
    assert [n for _p, _rows, n in detail] == [2, 1]        # muuttunut rivi ei ole uusi
    assert len(messages) == 1 and "vienti2.csv: 1 tapahtuman" in messages[0]
    # Sama sisältö molemmissa: ei viestiä.
    assert load_many([old, old], "x")[2] == []


def test_myohemmin_tuotu_vanha_vienti_ei_kumoa_korjausta(tmp_path):
    new = tmp_path / "vienti.csv"
    old = tmp_path / "vienti (2).csv"         # tuotu myöhemmin, suurempi numero
    new.write_text(_HEADER_ID
                   + "100\t2026-01-02\t2026-01-02\tOSTO\tAAA\t10\t5,10\t-51,00\n"
                   + "101\t2026-01-20\t2026-01-20\tOSTO\tBBB\t1\t7,00\t-7,00\n",
                   encoding="utf-8")
    old.write_text(_HEADER_ID
                   + "100\t2026-01-02\t2026-01-02\tOSTO\tAAA\t10\t5,00\t-50,00\n",
                   encoding="utf-8")

    merged, detail, _ = load_many([new, old], "x")

    aaa = next(t for t in merged if t.row_id == "100")
    assert aaa.amount == -51.0                        # uudemman viennin tieto
    # Erittely pysyy annetussa järjestyksessä.
    assert [p.name for p, _r, _n in detail] == ["vienti.csv", "vienti (2).csv"]


def test_muuttuneen_rivin_ilmoitus_erikseen(tmp_path):
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    a.write_text(_HEADER_ID + "100\t2026-01-02\t2026-01-02\tOSTO\tAAA\t10\t5,00\t-50,00\n",
                 encoding="utf-8")
    b.write_text(_HEADER_ID + "100\t2026-01-02\t2026-01-03\tOSTO\tAAA\t10\t5,10\t-51,00\n",
                 encoding="utf-8")
    notices: list[str] = []
    _m, _d, errors = load_many([a, b], "x", notices)
    assert errors == []
    assert len(notices) == 1 and "b.csv" in notices[0]


@pytest.mark.parametrize("raw, kind", [
    # Oikean viennin tyypit sellaisinaan.
    ("OSTO", Kind.BUY),
    ("MYYNTI", Kind.SELL),
    ("TALLETUS", Kind.DEPOSIT),
    ("NOSTO", Kind.WITHDRAWAL),
    ("MAKSU", Kind.FEE),
    ("PER MAKSU", Kind.FEE),
    ("KORJ ALV", Kind.VAT),
    ("AP OTTO", Kind.SEC_OUT),
    ("VAIHTO AP-JÄTTÖ", Kind.SEC_IN),
    # Jatkuu sanan rajalla: kuuluu yhä tyyppiin.
    ("PÄÄOMIT YLIT.KORKO", Kind.INTEREST),
    ("SPLIT AP-JÄTTÖ", Kind.OTHER),
    # Viennin kesken sanan katkaisema tyyppi, myös katkaisemattomana.
    ("Reaaliaikainen talle", Kind.DEPOSIT),
    ("Reaaliaikainen talletus", Kind.DEPOSIT),
])
def test_tunnettu_tyyppi_tunnistetaan(raw, kind):
    assert classify(raw, "", _INTERNAL) is kind


@pytest.mark.parametrize("raw", [
    "TALLETUSKORKO",      # ei talletus: korko jäisi pois tuotosta
    "NOSTOPALKKIO",
    "MAKSUTON ANTI",      # MAKSU + kirjain: eri sana
    "OSTOTARJOUS",
    "OSINKOKORJAUS",
])
def test_tunnetulla_alkava_tuntematon_tyyppi_jaa_tunnistamattomaksi(raw):
    """Tuntematon tyyppi ei saa luokittua hiljaa talletukseksi, kuluksi tai
    kaupaksi vain siksi, että se alkaa tunnetulla tyypillä: OTHER-rivistä
    varoitetaan ja se näkyy Tiedot-välilehdellä."""
    assert classify(raw, "", _INTERNAL) is Kind.OTHER


def test_luvun_jasennys():
    assert _parse_num("1 234,56", True) == pytest.approx(1234.56)
    assert _parse_num("−1 234,56", True) == pytest.approx(-1234.56)   # U+2212
    assert _parse_num("", True) == 0.0
    assert _parse_num("-", True) == 0.0
    assert _parse_num("n/a", True) is None
    assert _num("n/a", True) == 0.0


def test_lukukelvoton_luku_naytetaan_tunnistamattomana(tmp_path):
    """Summa, jota ei voi lukea, ei muutu hiljaa nollaksi: rivi on yhä
    laskennassa (arvolla 0), mutta se listataan sarakkeineen."""
    path = _export(tmp_path, [
        ["1", "2026-01-05", "2026-01-02", "OSTO", "Testi Oyj", "FI0000000001",
         "10", "12,50", "1,00", "abc"],
        ["2", "2026-01-06", "2026-01-05", "OSTO", "Testi Oyj", "FI0000000001",
         "5", "13,00", "1,00", "-66,00"],
    ])
    skipped = []

    txs = load_transactions(path, skipped=skipped)

    assert [t.amount for t in txs] == [0.0, -66.0]
    assert len(skipped) == 1
    bad = skipped[0]
    assert "Summa (abc)" in bad.reason and "arvona on 0" in bad.reason
    assert bad.raw_type == "OSTO" and bad.security == "Testi Oyj"
    assert "Summa: abc" in bad.details


def test_kelvollinen_vienti_ei_tuota_huomautuksia(tmp_path):
    path = _export(tmp_path, [
        ["1", "2026-01-05", "2026-01-02", "OSTO", "Testi Oyj", "FI0000000001",
         "10", "12,50", "1,00", "-126,00"],
        ["2", "2026-01-06", "2026-01-06", "TALLETUS", "", "", "", "", "", "1 000,00"],
    ])
    skipped = []

    txs = load_transactions(path, skipped=skipped)

    assert [t.amount for t in txs] == [-126.0, 1000.0]
    assert skipped == []


def test_tyhjennetyn_tilin_saldo_nolla_tasmaytetaan(tmp_path):
    """Viimeinen rivi vei tilin nollaan (Saldo 0,00). Aiemmin se ohitettiin
    falsy-tarkistuksessa ja verrattiin edelliseen riviin, jolloin viimeisen
    rivin virhe ei näkynyt."""
    rows = [replace(tx(0, Kind.DEPOSIT, 1000.0, row_id="1"), saldo=1000.0),
            replace(tx(1, Kind.WITHDRAWAL, -990.0, row_id="2"),
                    saldo=0.0, saldo_known=True)]
    varoitukset = _saldo_varoitukset(tmp_path, rows)
    assert len(varoitukset) == 1 and "10.00" in varoitukset[0]

    rows[1] = replace(rows[1], amount=-1000.0)
    assert _saldo_varoitukset(tmp_path, rows) == []


def test_tyhja_saldo_solu_ei_ole_nolla_saldo(tmp_path):
    header = ("Id\tKauppapäivä\tKirjauspäivä\tTapahtumatyyppi\tArvopaperi\tISIN"
              "\tMäärä\tKurssi\tSumma\tSaldo\n")
    f = tmp_path / "vienti.csv"
    f.write_text(header
                 + "1\t2026-01-02\t2026-01-02\tTALLETUS\t\t\t\t\t100\t0\n"
                 + "2\t2026-01-03\t2026-01-03\tTALLETUS\t\t\t\t\t50\t\n",
                 encoding="utf-8")
    first, second = sorted(load_transactions(f, "x"), key=tx_sort_key)
    assert first.saldo == 0.0 and first.saldo_known
    assert second.saldo == 0.0 and not second.saldo_known


def test_arvopaperisiirron_saldo_nolla_ei_ole_tiedossa(tmp_path):
    """Nordnet kirjoittaa rahattoman siirron Saldo-soluun 0, vaikka tilillä on
    rahaa tai luottoa (oikeassa viennissä 0, kun kassa oli miinuksella)."""
    f = tmp_path / "vienti.csv"
    f.write_text(_HEADER_SALDO
                 + "1\t2026-01-02\t2026-01-02\tTALLETUS\t\t\t\t\t100\t100\n"
                 + "2\t2026-01-03\t2026-01-03\tJÄTTÖ SIIRTO\tX\tFI0001\t5\t\t0\t0\n"
                 + "3\t2026-01-04\t2026-01-04\tAP OTTO\tX\tFI0001\t5\t\t\t0\n"
                 + "4\t2026-01-05\t2026-01-05\tNOSTO\t\t\t\t\t-100\t0\n",
                 encoding="utf-8")
    rows = sorted(load_transactions(f, "x"), key=tx_sort_key)
    kinds = {t.row_id: (t.kind, t.saldo_known) for t in rows}
    assert kinds["2"] == (Kind.SEC_IN, False)
    assert kinds["3"] == (Kind.SEC_OUT, False)
    assert kinds["4"] == (Kind.WITHDRAWAL, True)        # aito 0,00 € säilyy


def test_siirto_viimeisena_rivina_ei_anna_saldovaroitusta(tmp_path):
    store = PriceStore(tmp_path / "saldo.db")
    rows = [replace(tx(0, Kind.DEPOSIT, 1000.0, row_id="1"), saldo=1000.0,
                    saldo_known=True),
            # Saldo-solu "0" mutta rahaton siirto: luettuna saldo_known=False.
            replace(tx(1, Kind.SEC_IN, 0.0, row_id="2"), saldo=0.0)]
    state = build_state(rows, Registry(), store, DAY0, DAY0 + timedelta(days=1), "EUR")
    assert [w for w in state.warnings if "saldosta" in w] == []
