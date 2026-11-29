"""Tulevat osingot (Osingot-välilehden "Tuleva") Yahoon ennustekentistä.

Kolme vaihetta kuten :mod:`salkku.fundamentals`issa: :func:`due` valitsee
haettavat (lukee kantaa), :func:`download` hakee verkosta (voi ajaa
taustasäikeessä, ei koske kantaan) ja :func:`save` kirjaa tulokset
kutsuvassa säikeessä. Offline-tilan tarkistaa kutsuja
(:class:`salkku.service.PortfolioService`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time

from . import background
from .market import FETCH_WORKERS, latest_expected_close
from .marks import parse_day
from .pricestore import PriceStore
from .yahoo import limited, number


@dataclass
class ForwardFetch:
    """Yhden tunnuksen tuleva-osinkohaun tulos — Ticker.info, ei .history()."""

    ticker: str
    ex_date: date | None = None
    pay_date: date | None = None
    rate: float | None = None
    last_value: float | None = None
    warning: str | None = None
    #: Verkko/parsinta epäonnistui kokonaan — tulosta EI saa kirjoittaa
    #: kantaan, koska kaikki kentät ovat tyhjiä ja ne pyyhkisivät edellisen
    #: onnistuneen haun tuloksen (sama erottelu kuin
    #: :class:`salkku.market._TickerFetch`in ``failed`` vs. ``no_data``).
    failed: bool = False


def parse_yf_date(value) -> date | None:
    """Ticker.info palauttaa nämä epäluotettavasti (Unix-aikaleima, joskus
    puuttuu, ei dokumentoitua muotoa) — jäsennetään puolustavasti."""
    if isinstance(value, (int, float)) and value > 0:
        try:
            # Aikaleima on päivän keskiyö UTC:ssä: paikallisessa ajassa
            # tulkittuna päivä olisi UTC:n länsipuolella edellinen.
            return datetime.fromtimestamp(value, tz=UTC).date()
        except (OverflowError, OSError, ValueError):
            return None
    return None


def due(store: PriceStore, tickers: list[str], cutoff: time,
        now: datetime | None = None) -> list[str]:
    """Tunnukset joiden tulevan osingon välimuisti puuttuu tai on
    vanhentunut — enintään yksi haku per odotettu päätöskurssipäivä.

    Käyttää samaa :func:`~salkku.market.latest_expected_close`ia (ja raja-aikaa
    ``cutoff``) kuin kurssihaku (:meth:`salkku.market.MarketData.plan`), ei omaa
    kalenterivuorokausiajastintaan: osinkoennuste (irtoamispäivä, vuosiosinko)
    muuttuu vain kun yhtiö tiedottaa, eli pörssipäivinä. Raaka "24 h vanha"
    -kynnys teki turhan haun joka viikonloppu, vaikka kurssipuoli jo tiesi
    ettei uutta päätöskurssia ole odotettavissa ennen maanantaita.
    """
    now = now or datetime.now()
    expected = latest_expected_close(now, cutoff)
    stale = []
    for t in sorted(tickers):
        row = store.forward_dividend(t)
        fetched = parse_day(row[-1]) if row is not None else None
        if fetched is None or fetched < expected:
            stale.append(t)
    return stale


def download(tickers: list[str]) -> list[ForwardFetch] | str:
    """Hae Yahoon Ticker.info-ennustekentät rinnakkain. Pelkkä verkkohaku,
    ei kantaa: voidaan ajaa taustasäikeessä; tallennus :func:`save`lla
    kutsuvassa säikeessä. Palauttaa tulokset tai varoitustekstin, jos
    yfinance puuttuu."""
    if not tickers:
        return []
    try:
        import yfinance as yf
    except ImportError:
        return "yfinance puuttuu — asenna: pip install yfinance"
    return background.run_all(sorted(tickers), lambda t: _fetch_forward(yf, t),
                              FETCH_WORKERS, name="osinkoennusteet")


def save(store: PriceStore, results: list[ForwardFetch] | str) -> list[str]:
    """Talleta :func:`download`in tulokset kutsuvassa säikeessä. Palauttaa
    varoitukset. Kirjoitetaan jokaiselle yritetylle tunnukselle myös
    silloin kun mitään ennustetta ei löytynyt — muuten samaa tunnusta
    yritettäisiin joka käynnistyksellä (ks. :func:`due`)."""
    if isinstance(results, str):
        return [results]
    warnings: list[str] = []
    for result in results:
        if result.warning:
            warnings.append(result.warning)
        if result.failed:
            # Verkkovirhe: jätetään edellinen (mahdollisesti hyvä) rivi
            # rauhaan. Ilman tätä yksikin ohimenevä timeout nollaisi
            # "Tuleva"-sarakkeen seuraavaan onnistuneeseen hakuun asti.
            continue
        store.upsert_forward_dividend(
            result.ticker, result.ex_date, result.pay_date,
            result.rate, result.last_value,
        )
    return warnings


@limited
def _fetch_forward(yf, ticker: str) -> ForwardFetch:
    """Työsäikeessä: yf.Ticker(ticker).info, puolustavasti jäsennettynä.
    Ei koske kantaan — kirjoitus tehdään kutsuvassa säikeessä (:func:`save`),
    sama periaate kuin :meth:`salkku.market.MarketData.fetch`issä."""
    try:
        info = yf.Ticker(ticker).info or {}
    except Exception as exc:  # noqa: BLE001
        return ForwardFetch(
            ticker,
            warning=f"{ticker}: tulevan osingon haku epäonnistui ({exc.__class__.__name__})",
            failed=True,
        )

    def _num(key: str) -> float | None:
        v = number(info.get(key))
        return v if v is not None and v > 0 else None

    return ForwardFetch(
        ticker,
        ex_date=parse_yf_date(info.get("exDividendDate")),
        pay_date=parse_yf_date(info.get("dividendDate")),
        rate=_num("dividendRate"),
        last_value=_num("lastDividendValue"),
    )
