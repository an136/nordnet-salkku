"""Omat tapahtumat: käsin lisätyt kaupat, kassavirrat ja kulut.

Nordnetin tapahtumavienti on muuttumaton lähde, jota ohjelma ei koskaan
kirjoita. Kaikki käsin syötetty menee tänne omaan päiväkirjaansa
(``data/journal.json``) ja yhdistetään vientiin vasta laskennassa. Näin
uuden viennin voi tuoda milloin tahansa ilman että käsin syötetty katoaa.

**Kaksoiskirjaus.** Kun Nordnetista viedään uusi tiedosto, se sisältää myös ne
kaupat, jotka on ehditty syöttää käsin. Ohjelma ei yritä tunnistaa niitä:
käyttäjä näkee Tapahtumat-välilehdellä omat kirjaukset vientirivien rinnalla ja
voi poistaa kahteen kertaan kirjatun oman kirjauksen sieltä.
"""

from __future__ import annotations

import math
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from pathlib import Path

from .config import DATA_DIR
from .models import CENT, Kind, Transaction
from .storage import keep_copy, read_json, warn, write_json

JOURNAL_PATH = DATA_DIR / "journal.json"

#: Käyttöliittymässä tarjottavat lajit: (Kind, näyttönimi, tarvitseeko arvopaperin)
ENTRY_KINDS: list[tuple[Kind, str, bool]] = [
    (Kind.BUY, "Osto", True),
    (Kind.SELL, "Myynti", True),
    (Kind.DIVIDEND, "Osinko", True),
    (Kind.TAX, "Ennakonpidätys", True),
    (Kind.DEPOSIT, "Talletus", False),
    (Kind.WITHDRAWAL, "Nosto", False),
    (Kind.INTEREST, "Luoton korko", False),
    (Kind.FEE, "Palvelumaksu", False),
    (Kind.VAT, "Arvonlisävero", False),
    (Kind.REBATE, "Hyvitys", False),
]

KIND_LABEL = {k.value: label for k, label, _ in ENTRY_KINDS}
NEEDS_SECURITY = {k.value for k, _, needs in ENTRY_KINDS if needs}


@dataclass
class Entry:
    """Yksi käsin syötetty tapahtuma."""

    date: str                      # ISO-muodossa
    kind: str                      # Kind-arvo
    security: str = ""
    isin: str = ""
    qty: float = 0.0
    price: float = 0.0
    fees: float = 0.0
    #: Rahamäärä ilman etumerkkiä. Kaupoissa jätetään tyhjäksi, jolloin se
    #: lasketaan kaavalla kpl × hinta ± kulut.
    amount: float | None = None
    note: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    # ------------------------------------------------------------ laskenta

    @property
    def day(self) -> date:
        return date.fromisoformat(self.date)

    @property
    def kind_enum(self) -> Kind:
        try:
            return Kind(self.kind)
        except ValueError:
            return Kind.OTHER

    def cash_effect(self) -> float:
        """Vaikutus kassaan etumerkillisenä."""
        k = self.kind_enum
        gross = abs(self.qty * self.price)
        if k is Kind.BUY:
            return -(gross + abs(self.fees))
        if k is Kind.SELL:
            return gross - abs(self.fees)
        if k is Kind.DIVIDEND:
            return abs(self.amount) if self.amount is not None else gross
        given = abs(self.amount) if self.amount is not None else gross
        if k in (Kind.TAX, Kind.INTEREST, Kind.FEE, Kind.VAT, Kind.WITHDRAWAL):
            return -given
        return given          # DEPOSIT, REBATE, muut tulot

    def to_transaction(self) -> Transaction:
        return Transaction(
            row_id=ROW_PREFIX + self.id,
            date=self.day,
            booked=self.day,
            kind=self.kind_enum,
            raw_type="Oma kirjaus: " + KIND_LABEL.get(self.kind, self.kind),
            security=self.security,
            isin=self.isin,
            qty=abs(self.qty),
            price=abs(self.price),
            fees=abs(self.fees),
            amount=self.cash_effect(),
            total_qty=0.0,
            saldo=0.0,
            text=self.note,
            manual=True,
        )

    def describe(self) -> str:
        """Lyhyt kuvaus taulukkoon ja virheilmoituksiin."""
        label = KIND_LABEL.get(self.kind, self.kind)
        if self.kind in NEEDS_SECURITY and self.security:
            return f"{label}: {self.security}"
        return label

    def validate(self) -> str | None:
        """Palauta virheteksti tai None jos merkintä kelpaa."""
        # Samat rajat kuin luettaessa (_valid_row): muuten tallennettu kirjaus
        # merkittäisiin seuraavalla käynnistyksellä kelvottomaksi.
        d = _parse_day(self.date)
        if d is None or not _in_range(d):
            return (f"Päivämäärä puuttuu tai on virheellinen (sallittu "
                    f"{FIRST_DAY:%d.%m.%Y} – {last_day():%d.%m.%Y}).")
        for v in (self.qty, self.price, self.fees,
                  *(() if self.amount is None else (self.amount,))):
            if not _is_number(v):
                return "Luku on liian suuri."
        if self.kind not in KIND_LABEL:
            return "Tuntematon tapahtumalaji."
        if self.kind in NEEDS_SECURITY and not self.security.strip():
            return "Anna arvopaperin nimi."
        if self.kind in (Kind.BUY.value, Kind.SELL.value):
            if self.qty <= 0:
                return "Määrän on oltava suurempi kuin nolla."
            if self.price <= 0:
                return "Anna hinta per kappale."
        elif abs(self.cash_effect()) < CENT:
            return "Anna summa."
        return None


#: Suurin hyväksytty itseisarvo lukukentissä. Yksittäin äärellinenkin arvo voi
#: tuottaa äärettömän tulon (kpl × hinta = 1e200 × 1e200) tai kaatua liian
#: suurena kokonaislukuna liukulukulaskentaan; biljoona riittää kaikkeen
#: todelliseen.
MAX_ABS = 1e12


def _is_number(v) -> bool:
    """Äärellinen, järkevän kokoinen luku (ks. :data:`MAX_ABS`)."""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    try:
        return math.isfinite(float(v)) and abs(v) <= MAX_ABS
    except OverflowError:
        return False


#: Kirjauspäivän sallittu väli. Ennen tätä ei ole pörssikauppaa sähköisessä
#: muodossa. Tulevaisuuteen päivätty kirjaus on kirjoitusvirhe (2027 vs.
#: 2026): se siirtäisi koko salkun päivämäärän (``as_of``) eteenpäin, jolloin
#: tuleva kauppa laskettaisiin omistuksiin jo nyt ja vuoden alusta -jakso,
#: XIRR ja otsikon päivä vääristyisivät (ääripäissä laskenta kaatuisi:
#: ``date.max``-ylivuoto, XIRR:n nollalla jako). Aiempi versio salli vuoden
#: eteenpäin, jolloin yhden vuoden kirjoitusvirhe meni läpi.
FIRST_DAY = date(1970, 1, 1)
_FUTURE_DAYS = 0
_ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def last_day() -> date:
    """Myöhäisin sallittu kirjauspäivä (tämä päivä)."""
    return date.today() + timedelta(days=_FUTURE_DAYS)


def _parse_day(text) -> date | None:
    # Python 3.11+ hyväksyy myös muodot "20260101" ja "2026-W01-1", mutta
    # kirjaukset järjestetään merkkijonona — vain VVVV-KK-PP lajittuu oikein.
    if not isinstance(text, str) or not _ISO_DAY.fullmatch(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _in_range(d: date) -> bool:
    return FIRST_DAY <= d <= last_day()


_KNOWN_FIELDS = frozenset(Entry.__dataclass_fields__)


def _valid_row(row) -> bool:
    """Kelpaako ``journal.json``in rivi kirjaukseksi?

    Pelkkä tyyppitarkistus ei riitä: merkkijonona kelvoton päivämäärä
    ("2026-13-01") tai luku merkkijonona ("5") menisi läpi ja kaataisi
    jokaisen latauksen vasta laskennassa — eikä kirjausta voisi korjata
    Omat tapahtumat -ikkunastakaan, koska sen taulukko kaatuu samaan.

    Laji tarkistetaan samoin kuin syöttöikkunassa (:meth:`Entry.validate`):
    ohjelma ei ole koskaan kirjoittanut muita lajeja, ja esim. "SEC_IN"
    laskettaisiin sekä osakkeeksi että kassaksi. Tuntematon kenttä (esim.
    "Amount" isolla) hylkää rivin: muuten sen arvo katoaisi hiljaa
    seuraavassa tallennuksessa.

    Päivämäärän *väliä* ei tarkisteta täällä: aiempi versio salli minkä
    tahansa päivän, ja sellainen kirjaus luetaan, jotta sen voi korjata
    ikkunassa — laskennasta se jätetään pois (:meth:`Journal.transactions`)."""
    if not isinstance(row, dict) or not set(row) <= _KNOWN_FIELDS:
        return False
    if row.get("kind") not in KIND_LABEL or _parse_day(row.get("date")) is None:
        return False
    for k in ("qty", "price", "fees"):
        if k in row and not _is_number(row[k]):
            return False
    if row.get("amount") is not None and not _is_number(row["amount"]):
        return False
    return all(isinstance(row[k], str) for k in ("security", "isin", "note", "id") if k in row)


#: Oman kirjauksen tapahtumarivin tunnisteen etuliite (``Transaction.row_id``).
#: 'M' > numerot, joten omat rivit tulevat saman päivän vientirivien jälkeen.
ROW_PREFIX = "M"


class JournalUnavailable(OSError):
    """``journal.json`` on olemassa mutta lukukelvoton — sen päälle ei
    kirjoiteta, koska omia tapahtumia ei ole tallessa missään muualla."""


class Journal:
    """Omien tapahtumien lista levyllä."""

    def __init__(self, entries: list[Entry] | None = None, path: Path = JOURNAL_PATH,
                 broken: str | None = None):
        self.entries: list[Entry] = entries or []
        self.path = path
        #: Syy, miksi tiedostoa ei voitu lukea; None kun kaikki kunnossa.
        #: Rikkinäistä päiväkirjaa ei tallenneta: tyhjäksi luettu lista
        #: kirjoitettuna levylle hävittäisi kaikki aiemmat merkinnät.
        self.broken = broken

    # ------------------------------------------------------------ IO

    @classmethod
    def load(cls, path: Path = JOURNAL_PATH) -> Journal:
        res = read_json(path, list, "Omat tapahtumat")
        if res.broken:
            where = (f"Alkuperäinen on tallessa tiedostossa {res.backup.name}."
                     if res.backup else "")
            return cls(path=path, broken=(
                f"Omien tapahtumien tiedostoa {path.name} ei voitu lukea. {where} "
                f"Korjaa tai palauta tiedosto ennen uusia kirjauksia — muuten "
                f"aiemmat kirjaukset katoaisivat."
            ).replace("  ", " "))
        raw = res.data or []
        entries: list[Entry] = []
        bad: list[int] = []
        ids: set[str] = set()
        for i, row in enumerate(raw, start=1):
            if not _valid_row(row):
                bad.append(i)
                continue
            entry = Entry(**row)
            if not entry.id or entry.id in ids:
                # remove()/replace() käyttävät tunnistetta — kaksoiskappaleen
                # poisto veisi molemmat. Käsin kopioitu rivi saa oman
                # tunnisteen; tieto ei muutu, joten tiedostoa ei lukita.
                entry.id = uuid.uuid4().hex[:12]
            ids.add(entry.id)
            entries.append(entry)
            if not _in_range(entry.day):
                warn(f"Omat tapahtumat: kirjauksen {entry.describe()} päivämäärä "
                     f"{entry.day:%d.%m.%Y} on sallitun välin {FIRST_DAY:%d.%m.%Y} – "
                     f"{last_day():%d.%m.%Y} ulkopuolella, eikä kirjaus ole mukana "
                     f"laskennassa. Korjaa tai poista se Omat tapahtumat -ikkunassa.")
        if bad:
            # Käsin muokatessa rikkoutunut rivi (esim. "pvm" kentän "date"
            # tilalla). Pelkkä ohittaminen hävittäisi sen seuraavassa
            # tallennuksessa — luetaan ehjät, mutta tiedostoon ei kirjoiteta.
            backup = keep_copy(path, "Omat tapahtumat",
                               f"kelvottomia kirjauksia (nro {', '.join(map(str, bad))})")
            where = f" Alkuperäinen on tallessa tiedostossa {backup.name}." if backup else ""
            broken = (
                f"Tiedostossa {path.name} on kelvottomia kirjauksia "
                f"(järjestysnumero {', '.join(map(str, bad))}; jokaisella pitää olla "
                f"kelvollinen päivämäärä \"date\" muodossa VVVV-KK-PP ja tunnettu "
                f"laji \"kind\", lukukenttien on oltava lukuja (enintään "
                f"{MAX_ABS:.0e}) eikä tuntemattomia kenttiä saa olla).{where} "
                f"Korjaa tiedosto ennen uusia "
                f"kirjauksia — muuten kelvottomat kirjaukset katoaisivat."
            )
            if backup is None:
                warn(broken)          # keep_copy kertoo vain onnistuneesta
        else:
            broken = None
        entries.sort(key=lambda e: (e.date, e.id))
        return cls(entries, path, broken=broken)

    def save(self) -> None:
        self._write(self.entries)

    def _write(self, entries: list[Entry]) -> None:
        """Tallenna ``entries`` ja ota se käyttöön. Epäonnistunut tallennus
        (OSError, esim. levy täynnä) jättää muistiin levyn mukaisen listan,
        eikä näkyviin jää kirjausta, jota ei ole tallessa. Toisen ohjelman
        lukitsema tiedosto ei ole virhe: muutos jää odottamaan muistiin
        (:func:`salkku.storage.write_text_atomic`), ja lopetettaessa
        käyttäjältä kysytään, mitä sille tehdään."""
        if self.broken:
            raise JournalUnavailable(self.broken)
        entries = sorted(entries, key=lambda e: (e.date, e.id))
        write_json(self.path, [asdict(e) for e in entries])
        self.entries = entries

    # ------------------------------------------------------------ muokkaus

    def add(self, entry: Entry) -> None:
        self._write([*self.entries, entry])

    def replace(self, entry: Entry) -> None:
        entries = list(self.entries)
        for i, e in enumerate(entries):
            if e.id == entry.id:
                entries[i] = entry
                break
        else:
            entries.append(entry)
        self._write(entries)

    def remove(self, entry_id: str) -> None:
        self._write([e for e in self.entries if e.id != entry_id])

    # ------------------------------------------------------------ käyttö

    def entry_for(self, row_id: str) -> Entry | None:
        """Tapahtumarivin (``Transaction.row_id``) kirjaus, tai None jos rivi
        ei ole oma kirjaus tai kirjausta ei enää ole."""
        if not row_id.startswith(ROW_PREFIX):
            return None
        entry_id = row_id[len(ROW_PREFIX):]
        return next((e for e in self.entries if e.id == entry_id), None)

    def transactions(self) -> list[Transaction]:
        # Sallitun välin ulkopuolinen kirjaus (aiemman version tallentama,
        # ks. _valid_row) näkyy ikkunassa korjattavaksi, mutta laskenta
        # kaatuisi siihen tai siirtäisi salkun päivämäärän.
        return [e.to_transaction() for e in self.entries if _in_range(e.day)]

    def securities(self) -> set[str]:
        return {e.security for e in self.entries if e.security}

    def __len__(self) -> int:
        return len(self.entries)
