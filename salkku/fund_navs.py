"""Rahastojen kurssisarjan kärki Nordnetin viimeisimmällä arvolla.

Rahastojen (Yahoon Morningstar-tunnukset ``0P…``) arvo tulee Yahooon usein
päivien viiveellä; Nordnetilla se on jo seuraavana aamuna. Kolme vaihetta:
:func:`todo` valitsee haettavat rahastot (lukee kantaa), verkkohaku
(:func:`salkku.nordnet_funds.fetch_fund_navs`) voi ajaa taustalla, ja
:func:`save` kirjaa tulokset kutsuvassa säikeessä. Offline-tilan tarkistaa
kutsuja (:class:`salkku.service.PortfolioService`).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time, timedelta

from .marks import NORDNET_NONE, NORDNET_TRIED, Marks
from .pricestore import PriceStore

#: Kuinka usein rahaston puuttuvaa arvoa yritetään Nordnetista uudelleen
#: (ks. :func:`todo`). Rahastot julkaisevat arvonsa yöllä tai aamulla,
#: joten illan haku ei saa estää aamun käynnistyksen hakua.
_RETRY = timedelta(minutes=30)
#: Aamun julkaisuikkunan jälkeen arvo tulee harvoin (esim. päivän myöhässä
#: julkaiseva rahasto), joten sitä yritetään enää harvakseltaan.
_RETRY_LATE = timedelta(hours=3)
_MORNING_END = time(12, 0)

#: Odotettu päivä, tai funktio tunnus -> tunnuksen oma odotettu päivä
#: (:meth:`salkku.market.FetchPlan.expected_for`).
Expected = date | Callable[[str], date]


def _expected_for(expected: Expected) -> Callable[[str], date]:
    return expected if callable(expected) else (lambda _t: expected)


def todo(store: PriceStore, targets: dict[str, tuple[str, str]], expected: Expected,
         retry_stale: bool = False, now: datetime | None = None,
         ) -> dict[str, tuple[str, str]]:
    """Rahastot, joiden arvo haetaan nyt Nordnetista.

    ``targets``: Yahoo-tunnus -> (ISIN, valuutta). Haetaan vain tunnuksille,
    joilta puuttuu odotetun päivän (``expected``) kurssi. Rahasto julkaisee
    arvonsa usein vasta seuraavana yönä tai aamuna, joten puuttuvaa arvoa
    yritetään uudelleen, kun edellisestä yrityksestä on kulunut
    :data:`_RETRY` (myös seuraavan aamun käynnistyksessä, vaikka odotettu
    päivä olisi sama kuin illalla); puoliltapäivin jälkeen
    :data:`_RETRY_LATE`. Tämän päivän arvoa (illalla raja-ajan jälkeen)
    yritetään vain kerran, koska se julkaistaan aikaisintaan yöllä.
    Lopullinen "ei arvoa" -vastaus (rahasto ei ole Nordnetissa) yritetään
    vain kerran per odotettu päivä. ``retry_stale`` = "Päivitä kurssit"
    hakee aina.

    "Yritetty"-merkintä (``nordnet_tried:<tunnus>`` = odotettu päivä ja
    hakuhetki) tehdään vain, jos Nordnet vastasi kyseiselle rahastolle
    (:func:`save`) — verkkovirheen jälkeen seuraava lataus yrittää heti
    uudelleen.
    """
    now = now or datetime.now()
    expected_for = _expected_for(expected)
    marks = Marks(store)
    out: dict[str, tuple[str, str]] = {}
    for ticker, (isin, currency) in sorted(targets.items()):
        last = store.last_day(ticker)
        if last is not None and last >= expected_for(ticker):
            continue
        if not retry_stale and not _due(marks, ticker, expected_for(ticker), now):
            continue
        out[ticker] = (isin, currency)
    return out


def save(store: PriceStore, todo: dict[str, tuple[str, str]], navs: dict,
         expected: Expected, now: datetime | None = None) -> int:
    """:func:`todo`n viimeinen vaihe: talleta verkkohaun
    (:func:`salkku.nordnet_funds.fetch_fund_navs`) tulokset kutsuvassa
    säikeessä. Palauttaa kirjoitettujen rivien määrän.

    Arvo kirjoitetaan vain jos se on *uudempi* kuin sarjan viimeisin päivä:
    Yahoon tarkempaa arvoa ei koskaan korvata, ja kun Yahoo myöhemmin saa
    saman päivän, sen oma arvo korvaa Nordnetin (normaali päällekkäishaku).
    """
    now = now or datetime.now()
    expected_for = _expected_for(expected)
    written = 0
    marks = Marks(store)
    for ticker, (isin, _cur) in todo.items():
        if isin not in navs:
            continue                      # haku epäonnistui: yritä myöhemmin
        want = expected_for(ticker)
        nav = navs[isin]
        if nav is None:
            marks.mark(NORDNET_NONE, ticker, want)
        else:
            marks.clear(NORDNET_NONE, ticker)
            day, value = nav
            last = store.last_day(ticker)
            if (last is None or day > last) and day <= want:
                written += store.upsert(ticker, [(day, value)])
        marks.set(NORDNET_TRIED, ticker,
                  f"{want.isoformat()}|{now.isoformat(timespec='seconds')}")
    return written


def _due(marks: Marks, ticker: str, expected: date, now: datetime) -> bool:
    """Yritetäänkö rahaston puuttuvaa arvoa nyt Nordnetista?"""
    if marks.done_for(NORDNET_NONE, ticker, expected):
        return False                      # ei Nordnetissa: kerran per päivä
    raw = marks.get(NORDNET_TRIED, ticker) or ""
    day, _, at_raw = raw.partition("|")
    if day != expected.isoformat():
        return True
    try:
        at = datetime.fromisoformat(at_raw) if at_raw else None
    except ValueError:
        at = None
    if at is None or at > now:            # vanha merkintä tai kello siirtynyt
        return True
    if expected >= now.date():
        return False                      # tämän päivän arvo: aikaisintaan yöllä
    late = now.time() >= _MORNING_END
    return now - at >= (_RETRY_LATE if late else _RETRY)
