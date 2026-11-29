"""Tunnistamattomat vientirivit: tuntematon tyyppi, mitätöinti, puuttuvat
tiedot ja lukukelvoton päivämäärä (nordnet.find_unrecognized, load_many)."""

from __future__ import annotations

from datetime import date

from salkku.journal import Entry
from salkku.nordnet import find_unrecognized, load_many, load_transactions

_HEADER = ("Id\tKauppapäivä\tKirjauspäivä\tTapahtumatyyppi\tArvopaperi\tISIN\tMäärä"
           "\tKurssi\tSumma\tMitätöintipäivä\n")


def _write(path, *rows):
    path.write_text(_HEADER + "".join(r + "\n" for r in rows), encoding="utf-8")
    return path


def test_tunnistetut_rivit_eivat_ole_tunnistamattomia(tmp_path):
    f = _write(tmp_path / "v.csv",
               "1\t2026-01-02\t2026-01-02\tOSTO\tAAA\tFI0001\t10\t5,00\t-50,00\t",
               "2\t2026-01-03\t2026-01-03\tTALLETUS\t\t\t\t\t100,00\t")
    assert find_unrecognized(load_transactions(f, "x")) == []


def test_tuntematon_tyyppi_ja_mitatointi_ja_puuttuva_maara(tmp_path):
    f = _write(tmp_path / "v.csv",
               "1\t2026-01-02\t2026-01-02\tOUTO TYYPPI\tAAA\t\t\t\t-3,00\t",
               "2\t2026-01-05\t2026-01-05\tOSTO\tBBB\t\t10\t2,00\t-20,00\t2026-01-07",
               "3\t2026-01-06\t2026-01-06\tMYYNTI\tCCC\t\t\t\t15,00\t",
               "4\t2026-01-07\t2026-01-07\tOSINKO\t\t\t\t\t4,00\t")
    found = {u.raw_type: u for u in find_unrecognized(load_transactions(f, "x"))}

    assert set(found) == {"OUTO TYYPPI", "OSTO", "MYYNTI", "OSINKO"}
    assert "Tuntematon tapahtumatyyppi" in found["OUTO TYYPPI"].reason
    assert "mitätöinyt tapahtuman 07.01.2026" in found["OSTO"].reason
    assert "Mitätöintipäivä: 07.01.2026" in found["OSTO"].details
    assert "kappalemäärä" in found["MYYNTI"].reason
    assert "Arvopaperi puuttuu" in found["OSINKO"].reason
    assert found["OUTO TYYPPI"].day == date(2026, 1, 2)
    assert found["OUTO TYYPPI"].amount == -3.0


def test_mitatoity_rivi_on_yha_laskennassa(tmp_path):
    """Laskentaa ei muuteta: mitätöity rivi luetaan tapahtumaksi."""
    f = _write(tmp_path / "v.csv",
               "2\t2026-01-05\t2026-01-05\tOSTO\tBBB\t\t10\t2,00\t-20,00\t2026-01-07")
    (t,) = load_transactions(f, "x")
    assert t.qty == 10 and t.amount == -20.0
    assert t.cancelled == date(2026, 1, 7)


def test_omat_kirjaukset_ohitetaan():
    e = Entry(date="2026-01-02", kind="BUY", security="AAA", qty=0, price=0, fees=0)
    assert find_unrecognized([e.to_transaction()]) == []


def test_lukukelvoton_paiva_kerran_vaikka_kahdessa_viennissa(tmp_path):
    bad = "9\tei päivää\t\tOSTO\tAAA\t\t1\t1,00\t-1,00\t"
    a = _write(tmp_path / "a.csv", bad, "1\t2026-01-02\t2026-01-02\tTALLETUS\t\t\t\t\t5,00\t")
    b = _write(tmp_path / "b.csv", bad, "1\t2026-01-02\t2026-01-02\tTALLETUS\t\t\t\t\t5,00\t")
    skipped = []
    merged, _detail, errors = load_many([a, b], "x", [], skipped)

    assert errors == []
    assert len(merged) == 1                   # päivätön rivi ei ole laskennassa
    assert len(skipped) == 1
    assert "ei ole mukana laskennassa" in skipped[0].reason
    assert "Tapahtumatyyppi: OSTO" in skipped[0].details
    assert skipped[0].day is None


def test_uudemman_viennin_mitatointi_kerrotaan_korjauksena(tmp_path):
    old = _write(tmp_path / "a.csv",
                 "2\t2026-01-05\t2026-01-05\tOSTO\tBBB\t\t10\t2,00\t-20,00\t")
    new = _write(tmp_path / "b.csv",
                 "2\t2026-01-05\t2026-01-05\tOSTO\tBBB\t\t10\t2,00\t-20,00\t2026-01-07",
                 "3\t2026-01-08\t2026-01-08\tTALLETUS\t\t\t\t\t1,00\t")
    notices = []
    merged, _detail, _errors = load_many([old, new], "x", notices)

    assert next(t for t in merged if t.row_id == "2").cancelled == date(2026, 1, 7)
    assert len(notices) == 1 and "b.csv" in notices[0]
