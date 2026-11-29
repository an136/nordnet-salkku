"""Hakujen muistimerkinnät kurssivaraston meta-taulussa.

Verkkohakuja ei toisteta joka latauksella: useimmat yritetään enintään
kerran per odotettu päätöskurssipäivä (:func:`salkku.market.latest_expected_close`),
ja "Päivitä kurssit" (F5) ohittaa eston. Kaikki merkinnät ja niiden
merkitys ovat tässä yhdessä paikassa; kukin haku päättää itse, milloin se
merkitsee yrityksen (tyypillisesti vain, kun lähde vastasi — verkkokatkon
jälkeen seuraava lataus yrittää heti uudelleen).

Avainmuoto ``<laji>:<tunnus>`` on talletettu käyttäjän kantaan: lajien nimiä
ei saa muuttaa. Välimuistit (``quote:``, ``fundamentals:``, ``notice:``,
``last_fetch``) eivät ole yritysmerkintöjä eivätkä kuulu tänne.
"""

from __future__ import annotations

from datetime import date, datetime

# --- Odotettu päivä (ISO), jolle haku on jo tehty -----------------------------
#: Yahoon päätöskurssit (:meth:`salkku.market.MarketData.plan`).
TRIED = "tried"
#: Kryptotunnuksen varmistamattoman rivin uudelleenhaku UTC-rajauksella.
UTC_TRIED = "utc_tried"
#: Hintalähteen haku uudelle instrumentille (tunnus = instrumentin avain,
#: :mod:`salkku.autoticker`).
AUTOTICKER = "autoticker_tried"
#: Nordnet vastasi rahastolle "ei arvoa" (rahasto ei ole Nordnetissa).
NORDNET_NONE = "nordnet_none"

# --- Muut päivämerkinnät ------------------------------------------------------
#: Aikaisin päivä, josta tunnuksen historiaa on koetettu hakea: välimuistin
#: myöhempi alku ei silloin ole puute (listautuminen tms.).
PROBED_FROM = "probed_from"
#: Valuuttaparin kesken päivän talletetun uusimman rivin päivä.
OPEN_ROW = "open_row"

# --- Yhdistelmäarvot ----------------------------------------------------------
#: ``n|päivä``: peräkkäiset tyhjät Yahoo-vastaukset eri odotetuille päiville.
EMPTY_STREAK = "empty_streak"
#: ``päivä|aikaleima``: viimeisin Nordnet-yritys (odotettu päivä ja hetki).
NORDNET_TRIED = "nordnet_tried"
#: Nasdaq Nordicin kirjan tunnus, tai ``-päivä``, jos sitä ei löytynyt
#: (yritetään uudelleen kerran päivässä).
NASDAQ_ORDERBOOK = "nasdaq_ob"
#: Aikaleima, jolloin tunnuslukujen haku epäonnistui (:mod:`salkku.fundamentals`:
#: uusi yritys vasta ``RETRY_AFTER``in jälkeen).
FUNDAMENTALS_FAILED = "fundamentals-failed"

# --- Liput --------------------------------------------------------------------
#: Kryptotunnuksen rivit on haettu UTC-vuorokausiin rajattuina.
UTC_ROWS = "utc_rows"


def parse_day(raw) -> date | None:
    """Talletettu päivä tai aikaleima (ISO) päiväksi; rikkinäinen arvo on
    None eikä kaada latausta — kutsuja tulkitsee sen "ei tiedossa"."""
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw).date()
    except ValueError:
        return None


class Marks:
    """Merkinnät yhden kurssivaraston (:class:`~salkku.pricestore.PriceStore`)
    meta-taulussa."""

    def __init__(self, store):
        self.store = store

    def get(self, kind: str, name: str) -> str | None:
        return self.store.get_meta(f"{kind}:{name}")

    def set(self, kind: str, name: str, value: str) -> None:
        self.store.set_meta(f"{kind}:{name}", value)

    def clear(self, kind: str, name: str) -> None:
        if self.get(kind, name) is not None:
            self.store.delete_meta(f"{kind}:{name}")

    def day(self, kind: str, name: str) -> date | None:
        return parse_day(self.get(kind, name))

    def done_for(self, kind: str, name: str, expected: date) -> bool:
        """Onko haku jo tehty odotetulle päivälle ``expected``?"""
        return self.get(kind, name) == expected.isoformat()

    def mark(self, kind: str, name: str, expected: date) -> None:
        """Merkitse haku tehdyksi odotetulle päivälle ``expected``."""
        self.set(kind, name, expected.isoformat())

    def keep_earliest(self, kind: str, name: str, day: date) -> None:
        """Talleta ``day``, jos se on aiempi kuin talletettu päivä (tai sitä
        ei ole tai se on rikki)."""
        old = self.day(kind, name)
        if old is None or day < old:
            self.mark(kind, name, day)

    def bump_streak(self, kind: str, name: str, expected: date) -> int:
        """Kasvata ja palauta peräkkäisten kertojen määrä. Sama odotettu päivä
        ei kasvata lukua (esim. F5 tai ajastettu päivitys)."""
        count, last = 0, None
        raw = self.get(kind, name)
        if raw:
            try:
                n, iso = raw.split("|", 1)
                count, last = int(n), date.fromisoformat(iso)
            except ValueError:
                count, last = 0, None
        if last is None or expected > last:
            count += 1
            self.set(kind, name, f"{count}|{expected.isoformat()}")
        return count
