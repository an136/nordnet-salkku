"""Instrumenttilajit — yksi paikka säännöille, jotka tunnistavat kryptot ja
rahastot.

Laji on Yahoon ilmoittama ``quoteType`` (talletetaan kurssihaussa, ks.
:class:`salkku.market.QuoteInfo`, ja tulee päivänsisäisen kurssin mukana,
ks. :class:`salkku.live.LiveQuote`). Ennen ensimmäistä hakua lajia ei tiedetä,
jolloin se päätellään tunnuksen muodosta.
"""

from __future__ import annotations

import re

EQUITY = "EQUITY"
ETF = "ETF"
FUND = "MUTUALFUND"
CRYPTO = "CRYPTOCURRENCY"
INDEX = "INDEX"
CURRENCY = "CURRENCY"

#: Lajit, joilla käydään kauppaa ympäri vuorokauden ja viikon.
ROUND_THE_CLOCK = frozenset({CURRENCY, CRYPTO})

#: Laji -> nimi omistusnäkymässä.
NAMES = {
    EQUITY: "Osake", ETF: "ETF", FUND: "Rahasto",
    CRYPTO: "Kryptovaluutta", INDEX: "Indeksi", CURRENCY: "Valuutta",
}

#: Yahoon kryptotunnuksen muoto (``BTC-EUR``, ``ETH-USD``). Käytetään vain
#: kunnes Yahoon ilmoittama laji on talletettu ensimmäisessä haussa; pörssi-
#: tunnuksissa on pääte (``NDA-FI.HE``) tai yksikirjaiminen sarja (``BRK-B``).
_CRYPTO_TICKER = re.compile(r"[A-Z0-9]{2,10}-[A-Z]{3,4}")    # BTC-EUR, XRP-USDT


def looks_like_crypto(ticker: str) -> bool:
    return _CRYPTO_TICKER.fullmatch(ticker) is not None


def is_crypto(ticker: str, kind: str | None) -> bool:
    """Kryptovaluutta: Yahoon ilmoittama laji ratkaisee; ennen ensimmäistä
    hakua (laji tuntematon) päätellään tunnuksen muodosta."""
    return kind == CRYPTO if kind else looks_like_crypto(ticker)


def is_morningstar(ticker: str) -> bool:
    """Yahoon Morningstar-rahastotunnus (``0P…``): rahasto lajista riippumatta."""
    return ticker.startswith("0P")


def is_fund(ticker: str, kind: str | None) -> bool:
    """Yahoo-rahasto: Morningstar-tunnus tai laji ``MUTUALFUND``."""
    return is_morningstar(ticker) or kind == FUND


def fx_ticker(base: str, currency: str) -> str:
    """Yahoon valuuttapari, jonka kurssi on ``currency``a per ``base``
    (``fx_ticker("EUR", "SEK")`` = ``EURSEK=X``, kruunua per euro)."""
    return f"{base}{currency}=X"


def is_fx_ticker(ticker: str) -> bool:
    """Yahoon valuuttapari (``EURSEK=X``, ks. :func:`fx_ticker`)."""
    return ticker.endswith("=X")


def round_the_clock(kind: str | None) -> bool:
    """Noteerataanko lajia myös viikonloppuisin ja öisin (krypto, valuutta)?"""
    return kind in ROUND_THE_CLOCK
