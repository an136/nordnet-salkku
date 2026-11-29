"""Päätöskurssit Nasdaq Nordicin julkisesta rajapinnasta.

Kaksi käyttöä: indeksien päivähistoria indekseille, joiden historiaa
Yahoossa ei ole (:func:`fetch_index_history`, ks. ``config.NASDAQ_INDEXES``),
ja Helsingin, Tukholman ja Kööpenhaminan osakkeiden uusimmat pörssin
päätöskurssit Yahoon kurssien korvaajiksi (:class:`NasdaqShares`; käyttö ja
oikaisujen tunnistus :mod:`salkku.market`issa). Sama rajapinta, jota
nasdaq.com/european-market-activity käyttää; ei vaadi kirjautumista. Luvut
tulevat englantilaisessa muodossa ("10,505.31").
"""

from __future__ import annotations

from datetime import date

from .kinds import is_morningstar

_URL = "https://api.nasdaq.com/api/nordic/instruments/{id}/chart/download"
_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}


def parse_rows(payload: dict) -> list[tuple[date, float]]:
    """Poimi (päivä, päätöskurssi) vastauksesta vanhimmasta uusimpaan."""
    rows = (((payload.get("data") or {}).get("charts") or {}).get("rows")) or []
    out: dict[date, float] = {}
    for row in rows:
        try:
            day = date.fromisoformat(row["dateTime"])
            close = float(str(row["close"]).replace(",", ""))
        except (KeyError, TypeError, ValueError):
            continue
        if close > 0:
            out[day] = close
    return sorted(out.items())


def fetch_index_history(
    orderbook_id: str, start: date, end: date, timeout: float = 30.0
) -> list[tuple[date, float]]:
    """Hae indeksin päätöskurssit väliltä [start, end]. Verkkovirhe nostetaan
    kutsujalle (:meth:`salkku.market.MarketData._fetch_one` käsittelee sen
    kuten Yahoon virheen)."""
    import requests

    resp = requests.get(
        _URL.format(id=orderbook_id),
        params={"assetClass": "INDEXES", "fromDate": start.isoformat(),
                "toDate": end.isoformat()},
        headers=_HEADERS, timeout=timeout,
    )
    resp.raise_for_status()
    return parse_rows(resp.json())


# ------------------------------------------------------------------ osakkeet
#
# Helsingin, Tukholman ja Kööpenhaminan osakkeiden viralliset päätöskurssit.
# Pörssin päätöskurssi on päätöshuutokaupan hinta; Yahoon päivähistoriasta on
# havaittu (2026) kokonaisia päiviä, joilta se puuttuu ja tilalla on
# jatkuvan kaupankäynnin viimeinen kauppa (esim. pörssi 12,24, Yahoo
# 12,14). Siksi uusimmat päätöskurssit haetaan Nasdaqista.

_SEARCH_URL = "https://api.nasdaq.com/api/nordic/search"

#: Yahoon tunnuksen pääte -> Nasdaq Nordicin pörssi.
EXCHANGE_SUFFIXES = (".HE", ".ST", ".CO")


def is_exchange_ticker(ticker: str | None) -> bool:
    """Onko tunnus Nasdaq Nordicin osake (Helsinki, Tukholma, Kööpenhamina)?"""
    return bool(ticker) and ticker.endswith(EXCHANGE_SUFFIXES) and not is_morningstar(ticker)


def pick_orderbook(payload: dict, isin: str, symbol: str, currency: str) -> str | None:
    """Poimi hakuvastauksesta osakkeen kirjan tunnus (esim. ``TX50063``).

    Ensisijaisesti ISIN ja valuutta; varalla lyhenne ja valuutta, koska
    ISIN voi vaihtua (havaittu useilla yhtiöillä: Salkun ISIN on
    tapahtumaviennistä, Nasdaqissa uusi)."""
    shares = [x for g in payload.get("data") or [] for x in g.get("instruments") or []
              if x.get("assetClass") == "SHARES" and x.get("currency") == currency]
    for x in shares:
        if isin and x.get("isin") == isin:
            return x.get("orderbookId")
    for x in shares:
        if x.get("symbol") == symbol:
            return x.get("orderbookId")
    return None


def yahoo_symbol(ticker: str) -> str:
    """Yahoon tunnus -> Nasdaqin lyhenne: ``KINV-B.ST`` -> ``KINV B``."""
    return ticker.rsplit(".", 1)[0].replace("-", " ")


class NasdaqShares:
    """Verkkohaku; erillään :class:`salkku.market.MarketData`sta, jotta testit
    voivat antaa oman toteutuksensa ilman verkkoa."""

    def __init__(self, timeout: float = 20.0):
        self.timeout = timeout

    def _get(self, url: str, params: dict) -> dict:
        import requests

        resp = requests.get(url, params=params, headers=_HEADERS, timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    def orderbook(self, isin: str, ticker: str, currency: str) -> str | None:
        """Kirjan tunnus ISINillä, varalla lyhenteellä; None = ei löytynyt."""
        symbol = yahoo_symbol(ticker)
        for query in (isin, symbol):
            if not query:
                continue
            found = pick_orderbook(self._get(_SEARCH_URL, {"searchText": query}),
                                   isin, symbol, currency)
            if found:
                return found
        return None

    def closes(self, orderbook_id: str, start: date, end: date) -> list[tuple[date, float]]:
        """Päätöskurssit väliltä [start, end] vanhimmasta uusimpaan."""
        payload = self._get(_URL.format(id=orderbook_id),
                            {"assetClass": "SHARES", "fromDate": start.isoformat(),
                             "toDate": end.isoformat()})
        return [(d, v) for d, v in parse_rows(payload) if start <= d <= end]
