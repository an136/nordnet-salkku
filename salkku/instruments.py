"""Instrumenttirekisteri: ISIN -> Yahoo Finance -tunnus.

yfinance ei osaa hakea ISIN-tunnuksella luotettavasti, joten kartta pidetään
tiedostossa ``data/instruments.json``. Siihen lisätään automaattisesti rivi
jokaisesta uudesta instrumentista, joka tapahtumaviennistä löytyy, ja sille
etsitään hintalähde (:mod:`salkku.autoticker`). Käyttäjä voi täydentää
puuttuvat tunnukset joko käsin tai ohjelman ikkunasta.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from .config import INSTRUMENTS_PATH
from .storage import keep_copy, read_json, warn, write_json


class Source:
    """Mistä instrumentin hinta haetaan."""

    YAHOO = "yahoo"          # markkinadata Yahoo Financesta
    TRANSACTIONS = "transactions"  # johdetaan omista kauppahinnoista
    NONE = "none"            # ei arvoa (esim. merkintäsitoumus)
    #: Rahaston päivittäinen arvo Nordnetista (ks. :mod:`salkku.nordnet_funds`);
    #: ``ticker`` on kurssivaraston avain :func:`nordnet_ticker`. Nordnet antaa
    #: vain viimeisimmän arvon, joten sarja alkaa ensimmäisestä hausta ja sitä
    #: ennen käytetään omia kauppahintoja.
    NORDNET = "nordnet"


#: Tuonnissa automaattisesti lisätyn rivin huomautus — tunnistaa rivit, joille
#: :mod:`salkku.autoticker` saa etsiä hintalähteen itse.
AUTO_NOTE = "Lisätty automaattisesti — täydennä Yahoo-tunnus jos haluat markkinadatan."


def nordnet_ticker(isin: str) -> str:
    return f"NORDNET:{isin}"


@dataclass
class Instrument:
    key: str                 # ISIN, tai nimi jos ISIN puuttuu
    name: str
    ticker: str | None = None
    currency: str = "EUR"
    source: str = Source.YAHOO
    #: True jos tunnus on korvike (eri pörssi tai eri osakesarja) — arvo on
    #: oikeansuuntainen mutta ei täsmää Nordnetin arvostukseen sentilleen.
    approximate: bool = False
    #: Vapaaehtoinen huomautus, näkyy vain tiedostossa.
    note: str = ""
    #: Osinkonäkymissä tämän instrumentin osingot näytetään avaimen
    #: ``dividends_with`` rivillä (esim. omana ISIN-koodinaan kirjattu
    #: bonusosake saman yhtiön tavallisen osakkeen rivillä). Tyhjä = oma rivi.
    #: Omistukset ja allokaatio pitävät instrumentit edelleen erillään.
    dividends_with: str = ""

    @property
    def resolved_source(self) -> str:
        if self.source == Source.YAHOO and not self.ticker:
            return Source.TRANSACTIONS
        return self.source

    @property
    def yahoo_ticker(self) -> str | None:
        """Yahoo-tunnus, jos hinta haetaan Yahoosta; muuten None."""
        return self.ticker if self.resolved_source == Source.YAHOO else None

    @property
    def market_ticker(self) -> str | None:
        """Kurssivaraston tunnus, jos instrumentilla on markkinadataa (Yahoo
        tai Nordnetin rahastoarvo); muuten None (omat kauppahinnat)."""
        if self.resolved_source in (Source.YAHOO, Source.NORDNET):
            return self.ticker or None
        return None

    def with_quote(self, ticker: str | None, currency: str) -> Instrument:
        """Kopio, jonka hinta haetaan Yahoo-tunnuksella ``ticker`` (noteerattu
        valuutassa ``currency``) — tai tyhjällä tunnuksella johdetaan omista
        kauppahinnoista. Käyttäjän valitsema tunnus ei ole korvike."""
        return replace(self, ticker=ticker or None, currency=currency,
                       source=Source.YAHOO if ticker else Source.TRANSACTIONS,
                       approximate=False)


_SOURCES = {Source.YAHOO, Source.TRANSACTIONS, Source.NONE, Source.NORDNET}
_FIELDS = frozenset(Instrument.__dataclass_fields__)


def _row(inst: Instrument) -> dict:
    """Instrumentti tiedostoriviksi. Tyhjä ``dividends_with`` jätetään pois,
    jottei jokaiselle riville tule kenttää, jota harva tarvitsee."""
    row = asdict(inst)
    if not row["dividends_with"]:
        del row["dividends_with"]
    return row


#: Valuuttakoodi: kolme isoa kirjainta (ISO 4217). Pienillä kirjoitettu "eur"
#: haki valuuttakurssia EUReur=X, jota ei ole, ja omistus arvostettiin nollaan.
_CURRENCY_CODE = re.compile(r"[A-Z]{3}")


def _instrument_fields(row) -> tuple[dict | None, str | None]:
    """Tarkista ``instruments.json``-rivi: (kentät Instrumentille tai None jos
    riviä ei voi käyttää, ongelman kuvaus tai None).

    Väärän tyyppinen kenttä (esim. ``"ticker": 123`` tai ``"currency": null``)
    kaatuisi muuten vasta kaukana tästä, kesken latauksen — ja puuttuva nimi
    jo Instrumentin luonnissa, jolloin ohjelma ei käynnistyisi lainkaan.
    Kelvoton kenttä korvataan oletuksella; rivi ohitetaan vain, jos avain
    puuttuu."""
    if not isinstance(row, dict):
        return None, "ei ole olio {…}"
    key = row.get("key")
    if not isinstance(key, str) or not key.strip():
        return None, "avain \"key\" puuttuu"
    bad: list[str] = []
    if key != key.strip():
        # Välilyönneillä ympäröity avain ei osuisi yhteenkään tapahtumaan.
        key = key.strip()
        bad.append("key")
    fields: dict = {"key": key}
    name = row.get("name")
    if isinstance(name, str):
        fields["name"] = name
    else:
        fields["name"] = key
        bad.append("name")
    if "ticker" in row:
        ticker = row["ticker"]
        if ticker is None:
            fields["ticker"] = None
        elif isinstance(ticker, str):
            fields["ticker"] = ticker.strip() or None
        else:
            bad.append("ticker")
    if "currency" in row:
        cur = row["currency"]
        code = cur.strip().upper() if isinstance(cur, str) else ""
        if _CURRENCY_CODE.fullmatch(code):
            fields["currency"] = code
            if code != cur:
                bad.append("currency")        # kirjoitusasu korjattu
        else:
            bad.append("currency")
    unknown = sorted(k for k in row if k not in _FIELDS)
    if unknown:
        # Esim. "Ticker" isolla: tieto katoaisi seuraavassa tallennuksessa.
        bad.extend(f"tuntematon {k!r}" for k in unknown)
    if "source" in row:
        src = row["source"]
        norm = src.strip().casefold() if isinstance(src, str) else None
        if norm in _SOURCES:
            fields["source"] = norm
            if norm != src:
                bad.append("source")          # kirjoitusasu korjattu
        else:
            # Ei Yahoo-oletusta: tuntematon arvo tarkoitti ennen "ei
            # markkinadataa" (hinta omista kaupoista), eikä kirjoitusvirhe saa
            # kytkeä verkosta haettua kurssia päälle.
            fields["source"] = Source.TRANSACTIONS
            bad.append("source")
    if "approximate" in row:
        if isinstance(row["approximate"], bool):
            fields["approximate"] = row["approximate"]
        else:
            bad.append("approximate")
    if "note" in row:
        if isinstance(row["note"], str):
            fields["note"] = row["note"]
        else:
            bad.append("note")
    if "dividends_with" in row:
        target = row["dividends_with"]
        if isinstance(target, str) and target.strip() != key:
            fields["dividends_with"] = target.strip()
            if target != target.strip():
                bad.append("dividends_with")  # kirjoitusasu korjattu
        else:
            bad.append("dividends_with")
    problem = (f"{key}: kelvoton kenttä {', '.join(bad)} — käytetään oletusta tai korjattua"
               if bad else None)
    return fields, problem


@dataclass
class Registry:
    items: dict[str, Instrument] = field(default_factory=dict)
    path: Path = INSTRUMENTS_PATH

    # ------------------------------------------------------------ IO

    #: True kun tiedosto on olemassa mutta sitä ei saatu luettua edes
    #: varmuuskopiota varten — silloin sen päälle ei kirjoiteta.
    save_blocked: bool = False
    #: Levyllä oleva sisältö viimeisimmän luvun tai kirjoituksen jälkeen, ja
    #: tiedoston muutosaika silloin (ks. :meth:`save`, :meth:`changed_on_disk`).
    _disk_rows: list | None = field(default=None, repr=False, compare=False)
    #: Tiedoston (muokkausaika ns, koko) luettaessa/kirjoitettaessa. Koko
    #: mukana, koska Windowsin aikaleima päivittyy karkealla tarkkuudella:
    #: heti tallennuksen perään tehty muokkaus voi saada saman ajan.
    _mtime: tuple[int, int] | None = field(default=None, repr=False, compare=False)

    @classmethod
    def load(cls, path: Path = INSTRUMENTS_PATH) -> Registry:
        reg = cls(path=path)
        reg._mtime = reg._stat_mtime()        # ennen lukua: kesken muokkaus näkyy
        # Rikkinäinen tiedosto otetaan talteen (storage.read_json) ennen kuin
        # seuraava tallennus kirjoittaa tyhjän kartan sen päälle.
        res = read_json(path, list, "Instrumenttikartta")
        reg.save_blocked = res.save_blocked
        reg._disk_rows = res.data if isinstance(res.data, list) else None
        problems: list[str] = []
        seen: set[str] = set()
        for i, row in enumerate(res.data or [], start=1):
            fields, problem = _instrument_fields(row)
            if problem:
                problems.append(f"rivi {i}: {problem}")
            if fields is None:
                continue
            if fields["key"] in seen:
                # Myöhempi voittaa; aiempi katoaisi seuraavassa tallennuksessa
                # huomaamatta, joten alkuperäinen talteen.
                problems.append(f"rivi {i}: {fields['key']}: avain esiintyy useammin "
                                f"kuin kerran — viimeinen jää voimaan")
            seen.add(fields["key"])
            inst = Instrument(**fields)
            reg.items[inst.key] = inst
        if problems:
            # Käsin muokatessa rikkoutunut rivi: kelvoton kenttä korvataan
            # oletuksella tai rivi ohitetaan, jottei yksi kirjoitusvirhe estä
            # koko ohjelman käynnistystä. Seuraava tallennus kirjoittaisi
            # korjatun version alkuperäisen päälle, joten alkuperäinen talteen
            # — ja jos talteenotto ei onnistu, tiedostoon ei kirjoiteta.
            backup = keep_copy(path, "Instrumenttikartta",
                               "kelvottomia rivejä (" + "; ".join(problems) + ")")
            if backup is None:
                reg.save_blocked = True
                warn("Instrumenttikartassa (" + path.name + ") on kelvottomia rivejä ("
                     + "; ".join(problems) + "), eikä siitä saatu varmuuskopiota. "
                     "Tiedostoon ei kirjoiteta ennen kuin se on korjattu.")
        return reg

    def save(self) -> None:
        """Kirjoita kartta levylle — vain jos sisältö on muuttunut.

        Lataus kutsuu tätä joka kerta; ilman vertailua jokainen päivitys
        kirjoittaisi tiedoston uudelleen ja käsin tehty muokkaus, joka on tehty
        ohjelman ollessa auki, jäisi muistissa olevan version alle."""
        if self.save_blocked:
            return
        rows = [_row(i) for i in sorted(self.items.values(), key=lambda x: x.name)]
        if rows == self._disk_rows:
            # Ei omia muutoksia. Jos tiedostoa on sillä välin muokattu käsin,
            # seuraava lataus lukee sen (PortfolioService.load).
            return
        write_json(self.path, rows)
        self._disk_rows = rows
        self._mtime = self._stat_mtime()

    def _stat_mtime(self) -> tuple[int, int] | None:
        try:
            st = self.path.stat()
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size

    def put(self, inst: Instrument) -> None:
        """Lisää tai korvaa instrumentti ja tallenna kartta. Epäonnistunut
        tallennus (OSError) jättää muutoksen muistiin, ja seuraava lataus
        yrittää tallennusta uudelleen."""
        self.items[inst.key] = inst
        self.save()

    def changed_on_disk(self) -> bool:
        """Onko tiedosto muuttunut (esim. käsin) sen jälkeen kun se luettiin
        tai kirjoitettiin?"""
        return self._stat_mtime() != self._mtime

    # ------------------------------------------------------------ käyttö

    def ensure(self, key: str, name: str, currency: str = "") -> Instrument:
        """Palauta instrumentti, luo puuttuva rivi automaattisesti.

        ``currency`` on tapahtumasta luettu kaupan valuutta. Instrumentin
        ``currency`` taas on *hintalähteen* valuutta: kurssit tulkitaan siinä
        ennen euroistusta. Ne ovat sama asia vain, kun hinta johdetaan omista
        kaupoista. Siksi ei-euro-valuutta talletetaan vain riville, jolla ei
        ole markkinadataa (johdettu hinta tai ei arvoa) — näin myös
        tunnukseton ulkomaan instrumentti osataan muuntaa euroiksi. Tunnuksen
        saaneen rivin valuutta on noteerausvaluutta (käyttäjän rivi tai
        :mod:`salkku.autoticker`, joka vaatii valuuttojen täsmäävän),
        eikä Tukholmassa tehty kauppa saa muuttaa Helsingin EUR-noteerausta
        kruunuiksi.
        """
        inst = self.items.get(key)
        if inst is None:
            placeholder = not key.isalnum() or len(key) != 12
            inst = Instrument(
                key=key,
                name=name,
                ticker=None,
                currency=currency or "EUR",
                source=Source.NONE if placeholder and is_placeholder(name)
                else Source.TRANSACTIONS,
                note=AUTO_NOTE,
            )
            self.items[key] = inst
        else:
            if name and not inst.name:
                inst.name = name
            if (currency and currency != "EUR"
                    and inst.resolved_source in (Source.TRANSACTIONS, Source.NONE)):
                inst.currency = currency
        return inst

    def get(self, key: str) -> Instrument | None:
        return self.items.get(key)

    def dividend_key(self, key: str) -> str:
        """Osinkonäkymien yhtiöavain: ``dividends_with``, jos se on annettu,
        muuten ``key`` sellaisenaan. Vain yksi taso: ketjua ei seurata."""
        inst = self.items.get(key)
        return inst.dividends_with if inst and inst.dividends_with else key

    def dividend_name(self, canon: str) -> str | None:
        """Yhdistetyn osinkorivin nimi: kohdeinstrumentin nimi kartassa, jos
        jokin rivi ohjaa osinkonsa avaimelle ``canon``; muuten None."""
        if not any(i.dividends_with == canon for i in self.items.values()):
            return None
        inst = self.items.get(canon)
        return inst.name if inst else None


#: Valuutat, joita tarjotaan, kun noteerausvaluuttaa ei voitu tarkistaa
#: Yahoosta (offline). Muitakin kolmikirjaimisia koodeja voi kirjoittaa.
QUOTE_CURRENCIES = ["EUR", "USD", "SEK", "NOK", "DKK", "GBP", "CHF", "CAD", "JPY", "HKD"]


def is_placeholder(name: str) -> bool:
    """Merkintäsitoumukset yms. eivät ole arvostettavia arvopapereita.

    Mukana myös ``INTRADAY LIMIT`` — Nordnetin intraday-luottomarkkeri, joka
    siirtyy salkkuun ja pois yhtenä kappaleena ilman kurssia tai rahaa.
    """
    up = name.upper()
    return (
        "MERKINTÄSITOUMUS" in up
        or "MERKINTASITOUMUS" in up
        or "INTRADAY LIMIT" in up
    )
