"""Nordnetin tapahtumaviennin (``transactions-and-notes-export.csv``) luku.

Vienti on UTF-16LE, sarkaineroteltu, ja siinä on useita samannimisiä
``Valuutta``-sarakkeita — siksi sarakkeet haetaan järjestysnumerolla eikä
pelkällä nimellä. Luvut ovat suomalaisessa muodossa (``1 234,56``).
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from .models import Kind, Transaction, tx_sort_key

#: Nordnetin tapahtumatyyppi -> normalisoitu laji. Tyyppi täsmää, kun se on
#: sama kuin tässä tai jatkuu sanan rajalla (välilyönti, piste, väliviiva):
#: "PÄÄOMIT YLIT.KORKO" on PÄÄOMIT, mutta "TALLETUSKORKO" ei ole TALLETUS
#: (ks. :func:`_type_matches`).
_TYPE_MAP: list[tuple[str, Kind]] = [
    ("OSTO", Kind.BUY),
    ("MYYNTI", Kind.SELL),
    ("OSINKO", Kind.DIVIDEND),
    ("ENNAKKOPIDÄTYS", Kind.TAX),
    ("LÄHDEVERO", Kind.TAX),
    ("LAINAKORKO", Kind.INTEREST),
    ("YLIYÖKORKO", Kind.INTEREST),
    # Tilin ylityksestä pääomitettu korko ("PÄÄOMIT YLIT.KORKO") on korkokulu
    # siinä missä lainakorkokin.
    ("PÄÄOMIT", Kind.INTEREST),
    ("ALV", Kind.VAT),
    # ALV:n ja palvelumaksun jälkikäteiset korjaukset (etumerkki hoitaa
    # suunnan): ilman näitä ne jäisivät luokittelematta eivätkä kuittaisi
    # alkuperäistä veloitusta kuluerittelyssä.
    ("KORJ ALV", Kind.VAT),
    ("PER MAKSU", Kind.FEE),
    ("MAKSU", Kind.FEE),
    ("PALKKIO", Kind.FEE),
    ("HYVITYS", Kind.REBATE),
    ("REAALIAIKAINEN TALLE", Kind.DEPOSIT),
    ("TALLETUS", Kind.DEPOSIT),
    ("NOSTO", Kind.WITHDRAWAL),
    # Arvopaperin vaihto toiseen (esim. bonusosakkeiden yhdistely
    # pääsarjaan): pari OTTO + JÄTTÖ samalla päivällä ja tekstillä. Merkitään
    # lisäksi Transaction.exchange-kentällä (ks. _EXCHANGE_PREFIX).
    ("VAIHTO AP-OTTO", Kind.SEC_OUT),
    ("VAIHTO AP-JÄTTÖ", Kind.SEC_IN),
    ("AP OTTO", Kind.SEC_OUT),
    ("AP PANO", Kind.SEC_IN),
    ("JÄTTÖ SIIRTO", Kind.SEC_IN),
    ("SPLIT", Kind.OTHER),
]

#: Tyypit, jotka vienti katkaisee kesken sanan ("Reaaliaikainen
#: talle[tus]"): ne saavat jatkua millä tahansa merkillä.
_TRUNCATED_TYPES = frozenset({"REAALIAIKAINEN TALLE"})


def _type_matches(up: str, prefix: str) -> bool:
    """Onko tapahtumatyyppi ``up`` (isoin kirjaimin) taulukon tyyppi ``prefix``?

    Pelkkä alkuliite ei riitä: tuntematon tyyppi, joka sattuu alkamaan
    tunnetulla (esim. "TALLETUSKORKO"), luokittuisi hiljaa talletukseksi ja
    jäisi pois tuotosta. Sellainen jää tunnistamattomaksi (``Kind.OTHER``),
    jolloin siitä varoitetaan ja se näkyy Tiedot-välilehdellä."""
    if not up.startswith(prefix):
        return False
    return (len(up) == len(prefix) or prefix in _TRUNCATED_TYPES
            or not up[len(prefix)].isalnum())


#: Vaihdon puolikkaiden tyyppien alku (VAIHTO AP-OTTO / VAIHTO AP-JÄTTÖ).
_EXCHANGE_PREFIX = "VAIHTO AP-"

_ENCODINGS = ("utf-16", "utf-16-le", "utf-8-sig", "cp1252")


class ParseError(Exception):
    pass


def _decode(path: Path) -> str:
    raw = path.read_bytes()
    for enc in _ENCODINGS:
        try:
            text = raw.decode(enc)
        except (UnicodeDecodeError, UnicodeError):
            continue
        if "\t" in text or ";" in text:
            return text.lstrip("﻿")
    raise ParseError(f"Tiedoston merkistöä ei tunnistettu: {path}")


def _parse_num(s: str, comma_decimal: bool = False) -> float | None:
    """'1 234,56' -> 1234.56. Tyhjä tai '-' -> 0.0. None, jos solussa on
    jotain, mitä ei voi lukea luvuksi.

    ``comma_decimal``: tiedoston desimaalierotin on pilkku, joten pilkuttoman
    luvun pisteet ovat tuhaterottimia ('1.234' -> 1234). Muuten yksittäinen
    piste on desimaali. Typografinen miinus (U+2212) luetaan miinukseksi."""
    s = s.strip().replace("\xa0", "").replace(" ", "").replace(" ", "")
    s = s.replace("\u2212", "-")
    if not s or s in {"-", "--"}:
        return 0.0
    if comma_decimal and "," not in s:
        s = s.replace(".", "")
    s = s.replace(",", ".")
    # Jos jäljelle jää useampi piste, ensimmäiset ovat tuhaterottimia.
    if s.count(".") > 1:
        head, _, tail = s.rpartition(".")
        s = head.replace(".", "") + "." + tail
    try:
        return float(s)
    except ValueError:
        return None


def _num(s: str, comma_decimal: bool = False) -> float:
    """Kuten :func:`_parse_num`, mutta lukukelvoton solu on 0.0."""
    value = _parse_num(s, comma_decimal)
    return 0.0 if value is None else value


def _date(s: str) -> date | None:
    s = s.strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def classify(raw_type: str, text: str, internal_pattern: str) -> Kind:
    """Päättele tapahtuman laji tyypistä ja tapahtumatekstistä.

    Tärkeä erikoistapaus: listautumisantien merkintäsitoumukset näkyvät
    viennissä NOSTO- ja TALLETUS-riveinä (merkintämaksun varaus tilille ja sen
    palautus), vaikka rahaa ei todellisuudessa liiku salkun ulkopuolelle. Jos
    nämä laskettaisiin ulkoisiksi kassavirroiksi, tuottolaskenta vääristyisi
    tuhansilla euroilla. Ne merkitään siksi lajilla ``INTERNAL``.
    """
    up = raw_type.strip().upper()
    kind = Kind.OTHER
    for prefix, k in _TYPE_MAP:
        if _type_matches(up, prefix):
            kind = k
            break
    if kind in (Kind.DEPOSIT, Kind.WITHDRAWAL) and re.search(
        internal_pattern, text.upper()
    ):
        return Kind.INTERNAL
    return kind


#: Kun rahaton arvopaperisiirto kirjataan tätä enemmän kauppapäivän jälkeen,
#: se ajoitetaan kirjauspäivään (ks. :func:`timing_date`).
LATE_TRANSFER_DAYS = 7


def timing_date(kind: Kind, trade: date, booked: date, amount: float) -> date:
    """Päivä, jolle tapahtuma ajoitetaan positioissa ja kassassa.

    Normaalisti kauppapäivä. Poikkeus: rahaton arvopaperisiirto (``SEC_IN``/
    ``SEC_OUT``, Summa 0), jonka Nordnet on kirjannut selvästi kauppapäivän
    jälkeen. Esim. listautumisannin lisäosakkeet (``BONUS SHARE DELIVERY
    10:1``) voivat tulla tilille noin vuoden kuluttua, vaikka kauppapäiväksi on
    merkitty alkuperäinen merkintäpäivä — kauppapäivän mukaan ajoitettuna osakkeet
    olisivat salkussa vuoden etuajassa, ja esim. vuodenvaihteen oma pääoma
    (YTD:n lähtökohta) olisi lisäosakkeiden arvon verran Nordnetin silloista
    lukua suurempi. Verotuksellinen hankintapäivä säilyy erässä erikseen
    (:meth:`salkku.ledger.Ledger._spread_bonus_delivery`).
    """
    if (kind in (Kind.SEC_IN, Kind.SEC_OUT) and amount == 0
            and (booked - trade).days > LATE_TRANSFER_DAYS):
        return booked
    return trade


def _column_index(header: list[str], name: str, occurrence: int = 0) -> int | None:
    seen = 0
    for i, h in enumerate(header):
        if h.strip().casefold() == name.casefold():
            if seen == occurrence:
                return i
            seen += 1
    return None


@dataclass(frozen=True)
class Unrecognized:
    """Vientirivi, jota ohjelma ei osaa käsitellä täysin (ks.
    :func:`find_unrecognized`). Näytetään Tiedot-välilehdellä, jotta sille
    voidaan rakentaa tunnistus."""
    #: Miksi rivi on tunnistamaton ja miten se nyt vaikuttaa laskentaan.
    reason: str
    day: date | None
    raw_type: str
    security: str
    amount: float | None
    #: Rivin kaikki ei-tyhjät kentät muodossa "Sarake: arvo; …" (kopioitavaksi).
    details: str


#: Lajit, joilla on aina arvopaperi.
_NEEDS_SECURITY = (Kind.BUY, Kind.SELL, Kind.DIVIDEND, Kind.SEC_IN, Kind.SEC_OUT)


def _tx_details(t: Transaction) -> str:
    fields = [
        ("Id", t.row_id), ("Kauppapäivä", f"{t.date:%d.%m.%Y}"),
        ("Kirjauspäivä", f"{t.booked:%d.%m.%Y}"), ("Tapahtumatyyppi", t.raw_type),
        ("Arvopaperi", t.security), ("ISIN", t.isin),
        ("Määrä", f"{t.qty:g}" if t.qty else ""), ("Kurssi", f"{t.price:g}" if t.price else ""),
        ("Kokonaiskulut", f"{t.fees:g}" if t.fees else ""),
        ("Summa", f"{t.amount:g}" if t.amount else ""), ("Valuutta", t.currency),
        ("Vaihtokurssi", f"{t.fx_rate:g}" if t.fx_rate else ""),
        ("Kokonaismäärä", f"{t.total_qty:g}" if t.total_qty else ""),
        ("Saldo", f"{t.saldo:g}" if t.has_saldo else ""),
        ("Tapahtumateksti", t.text),
        ("Mitätöintipäivä", f"{t.cancelled:%d.%m.%Y}" if t.cancelled else ""),
    ]
    return "; ".join(f"{k}: {v}" for k, v in fields if v)


def find_unrecognized(transactions: list[Transaction]) -> list[Unrecognized]:
    """Vientirivit, joita laskenta ei osaa käsitellä oikein:

    * tuntematon tapahtumatyyppi (``Kind.OTHER``) — vaikuttaa vain kassaan,
    * mitätöity tapahtuma (``Mitätöintipäivä``) — mukana sellaisenaan,
    * osto tai myynti ilman kappalemäärää,
    * arvopaperitapahtuma ilman arvopaperia (nimi ja ISIN puuttuvat).

    Laskentaa ei muuteta: rivit näytetään, jotta niille voidaan rakentaa
    tunnistus. Omat kirjaukset eivät ole vientirivejä."""
    out: list[Unrecognized] = []
    for t in transactions:
        if t.manual:
            continue
        reasons = []
        if t.kind is Kind.OTHER:
            reasons.append("Tuntematon tapahtumatyyppi — rivi vaikuttaa vain kassaan "
                           "(summa), ei omistuksiin.")
        if t.cancelled is not None:
            reasons.append(f"Nordnet on mitätöinyt tapahtuman {t.cancelled:%d.%m.%Y} — "
                           f"rivi on silti mukana laskennassa sellaisenaan.")
        if t.kind in (Kind.BUY, Kind.SELL) and not t.qty:
            reasons.append("Kaupalta puuttuu kappalemäärä — omistus ei muutu.")
        if t.kind in _NEEDS_SECURITY and not (t.security or t.isin):
            reasons.append("Arvopaperi puuttuu (nimi ja ISIN tyhjiä).")
        if reasons:
            out.append(Unrecognized(
                reason=" ".join(reasons), day=t.date, raw_type=t.raw_type,
                security=t.security, amount=t.amount, details=_tx_details(t)))
    return out


def load_transactions(
    path: Path, internal_pattern: str = r"MERKINT[ÄA]SITOUMUS|MERK\.?\s*MAKSUN",
    skipped: list[Unrecognized] | None = None,
) -> list[Transaction]:
    """Lue vienti ja palauta tapahtumat aikajärjestyksessä (vanhin ensin).

    ``skipped``: tähän lisätään rivit, joita ei voitu lukea kokonaan:
    kelvoton päivämäärä (rivi ei ole laskennassa mukana) tai lukukelvoton
    luku (rivi on mukana, mutta sen kentän arvo on 0)."""
    text = _decode(path)
    delim = "\t" if text.count("\t") >= text.count(";") else ";"
    rows = [r for r in csv.reader(io.StringIO(text), delimiter=delim) if any(c.strip() for c in r)]
    if not rows:
        raise ParseError("Tyhjä tapahtumavienti.")

    header = [h.strip() for h in rows[0]]
    col = {
        "id": _column_index(header, "Id"),
        "booked": _column_index(header, "Kirjauspäivä"),
        "trade": _column_index(header, "Kauppapäivä"),
        "type": _column_index(header, "Tapahtumatyyppi"),
        "sec": _column_index(header, "Arvopaperi"),
        "isin": _column_index(header, "ISIN"),
        "qty": _column_index(header, "Määrä"),
        "price": _column_index(header, "Kurssi"),
        "fees": _column_index(header, "Kokonaiskulut"),
        "amount": _column_index(header, "Summa"),
        "totqty": _column_index(header, "Kokonaismäärä"),
        "saldo": _column_index(header, "Saldo"),
        "text": _column_index(header, "Tapahtumateksti"),
        # Arvopaperin valuutta = Hankinta-arvon valuutta (2. "Valuutta"-sarake).
        # Tulos-sarakkeen valuutta (3.) on varalla, jos hankinta-arvo puuttuu.
        "currency": _column_index(header, "Valuutta", occurrence=2),
        "currency2": _column_index(header, "Valuutta", occurrence=3),
        "fx": _column_index(header, "Vaihtokurssi"),
        "cancelled": _column_index(header, "Mitätöintipäivä"),
    }
    if col["type"] is None or col["trade"] is None:
        raise ParseError(
            "Tiedostosta ei löydy sarakkeita 'Tapahtumatyyppi'/'Kauppapäivä'. "
            "Onko kyseessä Nordnetin tapahtumavienti?"
        )

    def cell(row: list[str], key: str) -> str:
        i = col[key]
        return row[i] if i is not None and i < len(row) else ""

    # Desimaalierotin päätellään koko tiedostosta: yksittäinen "1.234" on
    # pilkkudesimaalisessa viennissä tuhat, pistedesimaalisessa 1,234.
    numeric = ("qty", "price", "fees", "amount", "totqty", "saldo", "fx")
    comma = any("," in cell(row, k) for row in rows[1:] for k in numeric)

    #: Käsiteltävän rivin sarakkeet, joiden lukua ei voitu lukea.
    unreadable: list[str] = []

    def num(key: str, row: list[str]) -> float:
        value = _parse_num(cell(row, key), comma)
        if value is None:
            # Ei hiljaa nollaksi: 0 € summana tai 0 kpl määränä vääristäisi
            # hankintamenon tai omistuksen huomaamatta.
            unreadable.append(f"{header[col[key]]} ({cell(row, key).strip()})")
            return 0.0
        return value

    def details(row: list[str]) -> str:
        return "; ".join(f"{h}: {v.strip()}" for h, v in zip(header, row, strict=False)
                         if h and v.strip())

    out: list[Transaction] = []
    for row in rows[1:]:
        unreadable.clear()
        trade = _date(cell(row, "trade")) or _date(cell(row, "booked"))
        if trade is None:
            if skipped is not None:
                skipped.append(Unrecognized(
                    reason=f"Kauppa- ja kirjauspäivä puuttuvat tai ovat kelvottomia "
                           f"({path.name}) — rivi ei ole mukana laskennassa.",
                    day=None, raw_type=cell(row, "type").strip(),
                    security=cell(row, "sec").strip(), amount=None,
                    details=details(row)))
            continue
        raw_type = cell(row, "type").strip()
        txt = cell(row, "text").strip()
        currency = (cell(row, "currency").strip() or cell(row, "currency2").strip()
                    or "EUR").upper()
        booked = _date(cell(row, "booked")) or trade
        kind = classify(raw_type, txt, internal_pattern)
        amount = num("amount", row)
        out.append(
            Transaction(
                row_id=cell(row, "id").strip(),
                date=timing_date(kind, trade, booked, amount),
                booked=booked,
                kind=kind,
                raw_type=raw_type,
                security=cell(row, "sec").strip(),
                isin=cell(row, "isin").strip(),
                qty=num("qty", row),
                price=num("price", row),
                fees=num("fees", row),
                amount=amount,
                total_qty=num("totqty", row),
                saldo=num("saldo", row),
                text=txt,
                currency=currency,
                fx_rate=num("fx", row),
                exchange=(kind in (Kind.SEC_IN, Kind.SEC_OUT)
                          and raw_type.upper().startswith(_EXCHANGE_PREFIX)),
                cancelled=_date(cell(row, "cancelled")),
                # Rahaton arvopaperisiirto (JÄTTÖ SIIRTO, AP OTTO) saa viennissä
                # Saldo-soluun 0 tilin todellisesta kassasta riippumatta
                # (havaittu oikeassa viennissä, kun kassa oli miinuksella),
                # joten sen nolla ei ole tiedossa oleva saldo.
                saldo_known=(cell(row, "saldo").strip() not in ("", "-", "--")
                             and not (kind in (Kind.SEC_IN, Kind.SEC_OUT)
                                      and not amount)),
            )
        )
        if unreadable and skipped is not None:
            skipped.append(Unrecognized(
                reason=f"Lukua ei voitu lukea: {', '.join(unreadable)} ({path.name}) — "
                       f"rivi on mukana laskennassa, mutta kentän arvona on 0.",
                day=trade, raw_type=raw_type, security=cell(row, "sec").strip(),
                amount=amount, details=details(row)))

    # Vienti on uusin ensin; käännä ja säilytä alkuperäinen sisäjärjestys
    # (sama päivä, sama sekunti) Id:n mukaan nousevasti.
    out.sort(key=tx_sort_key)
    return out


def _dedupe_key(t: Transaction) -> tuple:
    """Tapahtuman tunniste päällekkäisyyksien karsintaan.

    Nordnetin ``Id`` on pysyvä tapahtumatunnus, joten sama kauppa saa saman
    tunnuksen jokaisessa viennissä. Jos tunnus puuttuu, verrataan sisältöä
    (saman tiedoston identtiset rivit lasketaan erikseen, ks. :func:`load_many`).
    Tunnuksellisesta rivistä jää voimaan uusimman viennin versio.
    """
    if t.row_id:
        return ("id", t.row_id)
    return ("row", t.date, t.raw_type, t.security, t.qty, t.price, t.amount)


def _essentials(t: Transaction) -> tuple:
    """Rivin laskentaan vaikuttavat kentät (ks. :func:`load_many`)."""
    return (t.date, t.kind, t.key, t.qty, t.amount, t.cancelled)


def _export_end(rows: list[Transaction]) -> date | None:
    """Viennin viimeinen kirjauspäivä: kuinka tuore vienti on."""
    return max((t.booked for t in rows), default=None)


def load_many(
    paths: list[Path], internal_pattern: str,
    notices: list[str] | None = None,
    skipped: list[Unrecognized] | None = None,
) -> tuple[list[Transaction], list[tuple[Path, int, int]], list[str]]:
    """Lue useita vientejä ja yhdistä ne päällekkäisyydet karsien.

    Palauttaa (tapahtumat, tiedostokohtainen erittely, virheet), missä
    erittelyn alkio on ``(polku, rivejä, uusia rivejä)`` ``paths``in
    järjestyksessä.

    Saman tapahtumatunnuksen rivistä jää voimaan *tuoreimman* viennin versio:
    jos Nordnet korjaa tapahtuman jälkikäteen, uudempi vienti tietää sen ja
    vanhempi ei.
    Tuoreus ratkaistaan viennin viimeisestä kirjauspäivästä, ei tiedoston
    nimestä: myöhemmin tuotu vanha vienti saa kansiossa suuremman numeron,
    mutta se ei saa kumota uudemman viennin korjausta. Tasatilanteessa
    ratkaisee ``paths``in järjestys.

    Muuttunut rivi ei ole uusi rivi, mutta siitä kerrotaan viestillä:
    ``notices``-listaan, jos se annetaan (kutsuja voi näyttää sen kerran),
    muuten virheiden joukossa.

    ``skipped``: lukukelvottomat rivit (ks. :func:`load_transactions`), sama
    rivi useasta viennistä vain kerran.
    """
    errors: list[str] = []
    loaded: list[tuple[int, Path, list[Transaction]]] = []
    for n, path in enumerate(paths):
        bad: list[Unrecognized] = []
        try:
            rows = load_transactions(path, internal_pattern, bad)
        except (ParseError, OSError) as exc:
            errors.append(f"{path.name}: {exc}")
            continue
        loaded.append((n, path, rows))
        if skipped is not None:
            known = {u.details for u in skipped}
            skipped.extend(u for u in bad if u.details not in known)
    # Vanhimmasta tuoreimpaan: myöhemmin käsitelty versio voittaa.
    loaded.sort(key=lambda item: (_export_end(item[2]) or date.min, item[0]))

    # Avain -> suurin esiintymismäärä yhdessä tiedostossa. Saman tiedoston
    # identtiset rivit (esim. kaksi samanlaista kauppaa ilman Id:tä) ovat eri
    # tapahtumia; toisesta viennistä tulevat samat rivit ovat päällekkäisiä.
    seen: dict[tuple, int] = {}
    #: Avain -> rivin paikat ``merged``issä esiintymisjärjestyksessä.
    where: dict[tuple, list[int]] = {}
    merged: list[Transaction] = []
    detail_at: dict[int, tuple[Path, int, int]] = {}
    changed: list[str] = []

    for n, path, rows in loaded:
        added = 0
        updated = 0
        in_file: dict[tuple, int] = {}
        for t in rows:
            key = _dedupe_key(t)
            in_file[key] = in_file.get(key, 0) + 1
            if in_file[key] <= seen.get(key, 0):
                # Jo aiemmassa viennissä. Tunnuksellisen rivin uudempi versio
                # korvaa vanhan; tunnukseton rivi on sisällöltään sama.
                i = where[key][in_file[key] - 1]
                if key[0] == "id" and merged[i] != t:
                    # Viesti vain laskentaan vaikuttavasta erosta: vienneissä
                    # on myös merkityksettömiä eroja (osakevaihdon
                    # riveillä Kurssi annettu yhdessä viennissä ja tyhjä
                    # toisessa), joista varoitettaisiin joka latauksella.
                    if _essentials(merged[i]) != _essentials(t):
                        updated += 1
                    merged[i] = t
                continue
            where.setdefault(key, []).append(len(merged))
            merged.append(t)
            added += 1
        for key, count in in_file.items():
            seen[key] = max(seen.get(key, 0), count)
        detail_at[n] = (path, len(rows), added)
        if updated:
            changed.append(
                f"{path.name}: {updated} tapahtuman tiedot poikkeavat aiemmasta "
                f"viennistä (esim. Nordnetin korjaus) — käytetään "
                f"tämän uudemman viennin tietoja.")

    (notices if notices is not None else errors).extend(changed)
    detail = [detail_at[n] for n in sorted(detail_at)]
    merged.sort(key=tx_sort_key)
    return merged, detail, errors
