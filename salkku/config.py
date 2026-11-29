"""Sovelluksen polut ja asetukset.

Kaikki muuttuva tila (hintavälimuisti, instrumenttikartta, asetukset) menee
``data/``-hakemistoon, jotta ohjelman koodihakemisto pysyy puhtaana ja koko
tilan voi nollata poistamalla yhden kansion.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import time
from pathlib import Path

from .storage import keep_copy, read_json, warn, write_json

APP_NAME = "Salkku"
APP_VERSION = "1.0"

BASE_DIR = Path(__file__).resolve().parent.parent
#: Datakansio. Oletuksena ``data/`` ohjelman vieressä; ympäristömuuttuja
#: ``SALKKU_DATA_DIR`` vaihtaa sen — esim. esimerkkisalkun kokeiluun tai
#: testeihin, jotka eivät saa koskea käyttäjän omaan dataan.
DATA_DIR = (Path(os.environ["SALKKU_DATA_DIR"]).resolve()
            if os.environ.get("SALKKU_DATA_DIR") else BASE_DIR / "data")
#: Tänne kopioidaan jokainen tuotu Nordnet-vienti. Kaikki kansion tiedostot
#: luetaan ja yhdistetään, joten aikarajatutkin viennit voi tuoda peräkkäin
#: ilman että vanhaa historiaa menetetään.
IMPORT_DIR = DATA_DIR / "import"
DB_PATH = DATA_DIR / "salkku.db"
INSTRUMENTS_PATH = DATA_DIR / "instruments.json"
SETTINGS_PATH = DATA_DIR / "settings.json"

#: Vertailuindeksit: yahoo-tunnus -> näyttönimi. Järjestys näkyy valikoissa.
#: Kaikki nämä haetaan ja pidetään välimuistissa, joten valinnan voi vaihtaa
#: ilman uutta verkkohakua.
DEFAULT_BENCHMARKS: dict[str, str] = {
    "^OMXHGI": "OMX Helsinki GI (osingot mukana)",
    "^OMXHCAPGI": "OMX Helsinki Cap GI (osingot mukana)",
    "^OMXH25": "OMX Helsinki 25",
    "^OMXH25GI": "OMX Helsinki 25 GI (osingot mukana)",
    "^OMXSPI": "OMX Tukholma",
    "^STOXX50E": "Euro Stoxx 50",
    "^STOXX": "Stoxx Europe 600",
    "^GDAXI": "DAX",
    "^GSPC": "S&P 500",
    "^IXIC": "Nasdaq Composite",
    "URTH": "MSCI World",
    "IS3N.DE": "MSCI kehittyvät markkinat",
    # Nordnetin omat rahastot, ei perinteisiä indeksejä mutta hyödyllinen
    # vertailu "olisiko sama raha ollut parempi näissä". 0P000134K9.F:n data
    # alkaa Yahoossa vasta 7.3.2022, joten sitä vanhemmalla salkulla
    # "Alusta"-vertailu on osittainen; 0P0001K6NI.F:n historia on pidempi.
    "0P000134K9.F": "Nordnet Suomi Indeksi",
    "0P0001K6NI.F": "Nordnet Maailma Indeksi",
}

#: Vertailuindeksin noteerausvaluutta ennen ensimmäistä hakua. Varsinainen
#: valuutta tulee Yahoon kurssihaun metasta (ks.
#: ``FetchTargets.benchmark_currency``); tämä taulukko ja EUR-oletus
#: ovat vain varalla siihen asti, eikä uusia indeksejä tarvitse lisätä tähän.
#: Ilman valuuttaa muun kuin euromääräisen indeksin €-vertailu sekoittaisi
#: dollarit/kruunut euroihin 1:1 (havaittu: S&P 500, Nasdaq, MSCI World,
#: OMX Tukholma).
BENCHMARK_CURRENCY: dict[str, str] = {
    "^OMXSPI": "SEK",
    "^GSPC": "USD",
    "^IXIC": "USD",
    "URTH": "USD",
}

#: Noteerausvaluutat, joiden pörssi sulkeutuu vasta Suomen illalla: NYSE ja
#: Nasdaq sulkevat klo 16 New Yorkin aikaa eli klo 23 Suomen aikaa (22,
#: niinä parina viikkona keväällä ja syksyllä, kun kesäaika vaihtuu eri
#: päivänä). Näille tunnuksille päivän rivi on Yahoossa yleisen raja-ajan
#: (``close_cutoff_hour``, oletus 19) jälkeenkin vielä kesken päivän kurssi —
#: jos se talletettaisiin päätöskurssiksi, sitä ei korjattaisi ennen
#: seuraavaa odotettua päivää. Valuuttakurssit (``=X``) pitävät yleisen rajan.
US_CLOSE_CURRENCIES = frozenset({"USD"})
#: Näiden tunnusten raja-aika (paikallista aikaa): klo 23:n sulkemisen päälle
#: puoli tuntia Yahoon julkaisuviiveelle.
US_CLOSE_CUTOFF = time(23, 30)

#: Lyhyet nimet KPI-korttien ahtaille riveille.
BENCHMARK_SHORT: dict[str, str] = {
    "^OMXHGI": "OMXH GI",
    "^OMXHCAPGI": "OMXH Cap GI",
    "^OMXH25": "OMXH25",
    "^OMXH25GI": "OMXH25 GI",
    "^OMXSPI": "OMX STO",
    "^STOXX50E": "EuroStoxx50",
    "^STOXX": "Stoxx 600",
    "^GDAXI": "DAX",
    "^GSPC": "S&P 500",
    "^IXIC": "Nasdaq",
    "URTH": "MSCI World",
    "IS3N.DE": "MSCI EM",
    "0P000134K9.F": "NN Suomi",
    "0P0001K6NI.F": "NN Maailma",
}

#: Indeksit, joiden historia haetaan Nasdaq Nordicista Yahoon sijaan
#: (tunnus -> Nasdaqin orderbookId, ks. :mod:`salkku.nasdaq`). Yahoo tuntee
#: ^OMXH25GI:n, mutta antaa siitä vain päivän viimeisimmän arvon, ei
#: historiaa (todettu 20.10.2026); Nasdaqin päätöskurssi 10 505,31 täsmäsi
#: Yahoon arvoon.
NASDAQ_INDEXES: dict[str, str] = {
    "^OMXH25GI": "IX14238",       # OMX Helsinki 25 GI, ISIN FI4000090410
}

#: Enintään näin monta vertailuindeksiä yhteen KPI-korttiin.
MAX_KPI_BENCHMARKS = 3

#: Kentät jotka ovat vain ajonaikaisia (komentoriviltä) eivätkä saa päätyä
#: levylle. Ilman tätä kertaluonteinen ``--offline`` jäisi pysyväksi heti kun
#: käyttöliittymä tallentaa asetukset — esim. välilehteä vaihtaessa — ja
#: ohjelma olisi sen jälkeen hiljaa offline-tilassa ilman lippuakin.
RUNTIME_ONLY_FIELDS = frozenset({"offline_override"})


@dataclass
class Settings:
    """Käyttäjän muokattavat asetukset (``data/settings.json``)."""

    # Tapahtumaviennit luetaan aina kansiosta IMPORT_DIR (data/import/).
    # Vanha csv_path-asetus poistettiin: se oli toinen, ohjelmakansioon
    # osoittava reitti, joka sekoitti vientejä eri datakansioiden välillä.
    # load() pudottaa sen vanhasta settings.jsonista automaattisesti.
    base_currency: str = "EUR"

    #: Verkkohaun raja-aika: päivän päätöskurssi katsotaan saatavaksi vasta
    #: tämän kellonajan jälkeen (paikallista aikaa, ma-pe).
    close_cutoff_hour: int = 19
    close_cutoff_minute: int = 0

    #: Jos True, verkkohakua ei tehdä lainkaan (vain välimuisti). Tämä on
    #: käyttäjän pysyvä valinta; kertaluonteinen ``--offline`` menee
    #: ``offline_override``en, ks. :data:`RUNTIME_ONLY_FIELDS`.
    offline: bool = False
    #: Komentorivin ``--offline``. Ei tallennu levylle — lue aina
    #: :attr:`is_offline`, älä kumpaakaan kenttää erikseen.
    offline_override: bool = False
    #: Kuinka monta päivää taaksepäin haetaan, kun tunnus on jo välimuistissa.
    refresh_overlap_days: int = 5

    benchmarks: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_BENCHMARKS))
    #: Kehitys-kaaviossa näkyvät vertailuindeksit (voi olla useita).
    active_benchmarks: list[str] = field(
        default_factory=lambda: ["^OMXHGI", "^OMXHCAPGI"]
    )
    #: Päivän muutos -kortin vertailuindeksit (enintään MAX_KPI_BENCHMARKS).
    kpi_day_benchmarks: list[str] = field(
        default_factory=lambda: ["^OMXHGI"]
    )
    #: Tuotto alusta -kortin vertailuindeksit (enintään MAX_KPI_BENCHMARKS).
    kpi_total_benchmarks: list[str] = field(
        default_factory=lambda: ["^OMXHGI", "^GSPC"]
    )
    #: Tuotto kuukaudessa -kortin vertailuindeksit (enintään MAX_KPI_BENCHMARKS).
    kpi_month_benchmarks: list[str] = field(
        default_factory=lambda: ["^OMXHGI"]
    )
    #: Tuotto vuodessa -kortin vertailuindeksit (enintään MAX_KPI_BENCHMARKS).
    kpi_year_benchmarks: list[str] = field(
        default_factory=lambda: ["^OMXHGI"]
    )
    #: Tuotto YTD -kortin vertailuindeksit (enintään MAX_KPI_BENCHMARKS).
    kpi_ytd_benchmarks: list[str] = field(
        default_factory=lambda: ["^OMXHGI"]
    )

    #: Nordnetin talletus/nosto-riveistä nämä ovat *sisäisiä* siirtoja
    #: (merkintäsitoumusten varaus ja palautus), eivät oikeaa rahaliikennettä.
    internal_flow_pattern: str = r"MERKINT[ÄA]SITOUMUS|MERK\.?\s*MAKSUN"

    #: Kaaviossa oletuksena näytettävä jakso.
    default_period: str = "1V"
    #: Kaaviossa oletuksena näytettävä mittari (EQUITY/VALUE/PROFIT/TWR).
    default_metric: str = "TWR"
    #: Viimeksi avoinna ollut välilehti (näyttönimi, esim. "Kehitys") —
    #: palautetaan seuraavalla käynnistyskerralla.
    default_tab: str = "Kehitys"
    #: Viimeksi avoinna ollut Yhteenveto-välilehti ("Alusta" tai "YTD").
    default_summary_tab: str = "Alusta"
    #: Taulukoiden viimeksi valittu lajittelu: taulukko -> "sarakkeen otsikko:asc|desc"
    #: (vanha muoto: sarakkeen numero, esim. ``"6:desc"``), palautetaan käynnistyksessä.
    table_sorts: dict[str, str] = field(default_factory=dict)
    #: Avataanko ikkuna maksimoituna koko ruudulle.
    start_maximized: bool = True

    # ---------------------------------------------------------------- IO

    @property
    def is_offline(self) -> bool:
        """Ollaanko offline-tilassa: pysyvä asetus TAI komentorivin lippu.

        Kaikki verkkohaun estot lukevat tätä, eivät :attr:`offline`ia — niin
        ajonaikainen ohitus ei voi vahingossa tallentua pysyväksi."""
        return self.offline or self.offline_override

    @classmethod
    def load(cls) -> Settings:
        if SETTINGS_PATH.exists():
            # Rikkinäinen tiedosto (esim. käsin muokatessa jäänyt pilkku)
            # otetaan talteen ennen kuin oletusarvot tallennetaan sen päälle.
            res = read_json(SETTINGS_PATH, dict, "Asetustiedosto")
            raw = res.data or {}
            # Ajonaikaiset kentät eivät kuulu tiedostoon kumpaankaan suuntaan:
            # niitä ei lueta levyltä eikä niiden puuttuminen saa laukaista
            # turhaa uudelleentallennusta joka käynnistyksellä (ks. alla).
            known = {f for f in cls.__dataclass_fields__} - RUNTIME_ONLY_FIELDS
            fields, rejected = _valid_fields(cls, raw, known)
            s = cls(**fields)
            s._save_blocked = res.save_blocked
            # Tuntematon kenttä (esim. "Benchmarks" isolla) jäisi pois
            # seuraavasta tallennuksesta, joka tehdään heti alla.
            unknown = sorted(set(raw) - known - _LEGACY_FIELDS - RUNTIME_ONLY_FIELDS)
            if unknown:
                warn("Asetustiedostossa on tuntemattomia kenttiä ("
                     + ", ".join(map(repr, unknown)) + ") — ne jätetään pois.")
                rejected = rejected + unknown
            if rejected:
                # Oletus korvaa hylätyn kentän levyllä seuraavassa
                # tallennuksessa — käyttäjän alkuperäinen arvo (esim. kymmenen
                # omaa vertailuindeksiä, joista yhdessä kirjoitusvirhe) talteen.
                backup = keep_copy(
                    SETTINGS_PATH, "Asetustiedosto",
                    "virheellisiä kenttiä (" + ", ".join(rejected)
                    + ") korvattiin oletuksilla")
                if backup is None:
                    s._save_blocked = True
            # Päivän muutos -kortti salli aiemmin vain yhden indeksin. Siirretään
            # vanha yksittäisvalinta listaksi, jotta asetus ei katoa. Jos
            # kumpaakaan kenttää ei ole (esim. esimerkkisalkun suppea
            # settings.json), oletus jää voimaan kuten muillakin korteilla.
            if "kpi_day_benchmarks" not in raw and "kpi_day_benchmark" in raw:
                old = raw.get("kpi_day_benchmark")
                s.kpi_day_benchmarks = [old] if isinstance(old, str) and old else []
            # Vertailuindeksit ovat luettelo, eivät valinta: uudet oletukset
            # lisätään käyttäjän omien perään ilman että omia poistetaan.
            missing = {k: v for k, v in DEFAULT_BENCHMARKS.items()
                       if k not in s.benchmarks}
            # Järjestys ratkaisee valikoiden ja kaavion värien järjestyksen, joten
            # oletusindeksit pidetään luettelon järjestyksessä ja käyttäjän omat
            # lisäykset niiden perässä — uusi oletus ei siis päädy hännille.
            s.benchmarks = {
                **{k: s.benchmarks.get(k, v) for k, v in DEFAULT_BENCHMARKS.items()},
                **{k: v for k, v in s.benchmarks.items() if k not in DEFAULT_BENCHMARKS},
            }
            # Kirjoita takaisin, jotta uudet asetukset ilmestyvät tiedostoon
            # oletusarvoineen eikä niitä tarvitse arvata.
            if set(raw) != known or missing:
                s.save()
            return s
        s = cls()
        s.save()
        return s

    def save(self) -> None:
        if getattr(self, "_save_blocked", False):
            return            # ks. storage.ReadResult.save_blocked
        rows = {k: v for k, v in asdict(self).items()
                if k not in RUNTIME_ONLY_FIELDS}
        try:
            write_json(SETTINGS_PATH, rows)
        except OSError as exc:
            # Asetukset tallennetaan käynnistyksessä ja jokaisesta valinnan
            # vaihdosta (välilehti, jakso, vertailuindeksi). Lukittu tai
            # kirjoitussuojattu tiedosto (OneDrive, virustorjunta) ei saa
            # kaataa käynnistystä eikä jäädä hiljaiseksi: valinta on voimassa
            # tämän käynnistyksen ajan, ja syy kerrotaan käyttäjälle.
            warn(f"Asetuksia ({SETTINGS_PATH.name}) ei voitu tallentaa: "
                 f"{exc.strerror or exc}. Valinnat ovat voimassa tämän "
                 f"käynnistyksen ajan; tallennusta yritetään uudelleen "
                 f"seuraavasta muutoksesta.")


#: Kokonaislukukenttien sallitut välit (molemmat päät mukaan). Oikean tyyppinen
#: mutta mahdoton arvo — esim. ``"close_cutoff_hour": 24`` keskiyöksi
#: tarkoitettuna — menisi muuten läpi ja kaataisi jokaisen latauksen vasta
#: ``MarketData.cutoff``issa (``time(24, 0)`` → ValueError), kunnes tiedoston
#: korjaa käsin.
_FIELD_RANGES: dict[str, tuple[int, int]] = {
    "close_cutoff_hour": (0, 23),
    "close_cutoff_minute": (0, 59),
    # Vähennetään päivämäärästä (MarketData.plan): miljoona päivää kaatoi
    # jokaisen latauksen date-ylivuotoon.
    "refresh_overlap_days": (1, 3650),
}

#: Merkkijonokenttien sallitut arvot. Käyttöliittymä näyttää kaiken euroina,
#: eikä muuta perusvaluuttaa tueta: "eur" tai "USD" nollasi koko salkun arvon
#: (valuuttakurssia EUReur=X ei ole).
_FIELD_CHOICES: dict[str, tuple[str, ...]] = {
    "base_currency": ("EUR",),
}

#: Vanhojen versioiden kentät, jotka load() siirtää tai jättää tarkoituksella
#: pois — niistä ei huomauteta.
_LEGACY_FIELDS = frozenset({"kpi_day_benchmark", "csv_path"})


#: Säännöllisinä lausekkeina käytettävät kentät — tarkistetaan kääntämällä.
_REGEX_FIELDS = frozenset({"internal_flow_pattern"})


def _valid_fields(cls, raw: dict, known: set[str]) -> tuple[dict, list[str]]:
    """(kentät joiden tyyppi vastaa oletusarvon tyyppiä, hylättyjen nimet).

    Väärän tyyppinen arvo (esim. ``"benchmarks": null`` tai luku
    merkkijonona) kaataisi ohjelman myöhemmin jossain kaukana tästä, joten se
    hylätään heti ja tilalle tulee oletus. Sama koskee sallitun välin
    (:data:`_FIELD_RANGES`) ylittävää lukua. Hylätystä kerrotaan käyttäjälle.
    """
    defaults = cls()
    out: dict = {}
    rejected: list[str] = []
    for k, v in raw.items():
        if k not in known:
            continue
        default = getattr(defaults, k)
        if isinstance(default, bool):
            ok = isinstance(v, bool)
        elif isinstance(default, int):
            ok = isinstance(v, int) and not isinstance(v, bool)
        elif isinstance(default, dict):
            ok = isinstance(v, dict) and all(
                isinstance(a, str) and isinstance(b, str) for a, b in v.items())
        elif isinstance(default, list):
            ok = isinstance(v, list) and all(isinstance(a, str) for a in v)
        else:
            ok = isinstance(v, type(default))
        reason = "väärää tyyppiä"
        if ok and k in _FIELD_CHOICES:
            ok = v in _FIELD_CHOICES[k]
            reason = "muu kuin " + " / ".join(_FIELD_CHOICES[k])
        if ok and k in _FIELD_RANGES:
            lo, hi = _FIELD_RANGES[k]
            ok = lo <= v <= hi
            reason = f"sallitun välin {lo}–{hi} ulkopuolella"
        if ok and k in _REGEX_FIELDS:
            # Kelvoton lauseke kaatuisi vasta jokaisessa tapahtumaviennin
            # luvussa (nordnet.classify) eikä kertoisi, että vika on täällä.
            try:
                re.compile(v)
            except (re.error, OverflowError, RecursionError) as exc:
                # OverflowError: liian suuri toistomäärä (a{4294967296});
                # RecursionError: tuhansia sisäkkäisiä sulkeita.
                ok = False
                reason = f"kelvoton säännöllinen lauseke ({exc})"
        if ok:
            out[k] = v
        else:
            rejected.append(k)
            warn(f"Asetustiedoston kenttä {k!r} on {reason} "
                 f"({json.dumps(v, ensure_ascii=False)[:60]}) — käytetään oletusta.")
    return out, rejected
