"""Testien ympäristö ja yhteiset fixturet (apufunktiot ovat fakes.py:ssä).

Testit jakautuvat kahteen lajiin:

* **synteettiset** — pieni käsin rakennettu tapahtumajoukko, jonka oikean
  vastauksen voi laskea päässä. Nämä toimivat aina.
* **täsmäytys** — kokonainen salkku offline-tilassa (``portfolio``). Ne
  eivät lukitse euromääriä vaan *invariantit* ja eri koodipolkujen
  yhtäpitävyyden. Oletuksena salkku on keksitty esimerkkisalkku
  (:mod:`salkku.sample`) väliaikaisessa kansiossa, joten testit eivät koskaan
  koske käyttäjän omaan ``data/``-kansioon. Omaa salkkua vasten ne ajetaan
  asettamalla ``SALKKU_DATA_DIR`` ennen pytestiä (ohitetaan, jos siellä ei
  ole tapahtumavientiä tai kurssivälimuistia).
"""

from __future__ import annotations

import os
import tempfile
from datetime import timedelta
from pathlib import Path

# Datakansio on valittava ennen kuin salkku.config tuodaan (polut lasketaan
# tuonnin yhteydessä).
_SAMPLE_DIR: Path | None = None
if not os.environ.get("SALKKU_DATA_DIR"):
    _SAMPLE_DIR = Path(tempfile.mkdtemp(prefix="salkku-test-"))
    os.environ["SALKKU_DATA_DIR"] = str(_SAMPLE_DIR)

import pytest

# fakes.py:n apurit (esim. check_day_invariants) käyttävät assertia: ilman
# tätä pytest näyttäisi niiden virheissä pelkän AssertionErrorin ilman arvoja.
pytest.register_assert_rewrite("fakes")

from fakes import DAY0

from salkku.config import DB_PATH, IMPORT_DIR, Settings
from salkku.engine import build_history
from salkku.instruments import Instrument, Registry, Source
from salkku.models import Transaction
from salkku.prices import PriceLookup
from salkku.pricestore import PriceStore


@pytest.fixture
def store(tmp_path):
    """Tyhjä kurssivarasto väliaikaisessa kansiossa."""
    s = PriceStore(tmp_path / "p.db")
    yield s
    s.close()


@pytest.fixture(autouse=True)
def _erillinen_huomautusjono():
    """Tallennushuomautukset (salkku.storage) ovat moduulitason jono: yhden
    testin jättämä huomautus ei saa vuotaa seuraavaan — käyttöliittymätestissä
    se avaisi modaalisen ikkunan, joka jää odottamaan ikuisesti. Sama koskee
    lukituksen takia odottavia tallennuksia (sulku kysyisi niistä)."""
    from salkku import storage

    storage.drain_warnings()
    storage._pending.clear()
    yield
    storage.drain_warnings()
    storage._pending.clear()


@pytest.fixture
def priced(tmp_path):
    """(PriceLookup-tehdas, PriceStore, Registry) yhdelle testi-instrumentille.

    Tehdas ottaa päiväkohtaiset kurssit ja tapahtumat, jotta testi voi
    määrätä salkun arvon täsmälleen.
    """
    store = PriceStore(tmp_path / "test.db")
    registry = Registry(items={
        "ISIN1": Instrument("ISIN1", "Testi Oyj", "TEST.HE", "EUR", Source.YAHOO),
    })

    def make(prices: dict[int, float], transactions: list[Transaction]) -> PriceLookup:
        store.upsert("TEST.HE", [(DAY0 + timedelta(days=d), v)
                                 for d, v in sorted(prices.items())])
        return PriceLookup(registry, store, transactions)

    yield make, store, registry
    store.close()


@pytest.fixture
def history(priced):
    """Tehdas, joka rakentaa aikasarjan annetuista kursseista ja tapahtumista."""
    make, _store, _registry = priced

    def build(prices: dict[int, float], transactions: list[Transaction],
              last_day: int):
        lookup = make(prices, transactions)
        return build_history(transactions, lookup, DAY0,
                             DAY0 + timedelta(days=last_day))

    return build


@pytest.fixture(scope="session")
def portfolio():
    """Kokonainen salkku offline-tilassa: oletuksena keksitty esimerkkisalkku,
    ``SALKKU_DATA_DIR``:n kanssa käyttäjän oma (ohitus, jos dataa ei ole)."""
    if _SAMPLE_DIR is not None and not DB_PATH.exists():
        from salkku import sample

        sample.write(_SAMPLE_DIR)
    settings = Settings.load()
    has_export = any(IMPORT_DIR.glob("*.csv"))
    if not has_export or not DB_PATH.exists():
        pytest.skip("tapahtumavientiä tai kurssivälimuistia ei ole")
    settings.offline = True
    from salkku.service import PortfolioService

    service = PortfolioService(settings)
    result = service.load()
    yield service, result
    service.close()
