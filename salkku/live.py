"""Kesken päivän kurssit ("live") Yahoo Financesta.

Haetaan käynnistyksessä, F5:llä ja ajastetusti ikkunan ollessa auki. Kurssit
pidetään **vain muistissa**: niitä ei koskaan kirjoiteta kurssivaraston
``prices``-tauluun, joka sisältää pelkkiä päätöskursseja — kesken päivän
kurssi jäisi muuten historiaan päätöskurssina (ks. :mod:`salkku.market`).

Ensisijainen lähde on Yahoon ``v7/finance/quote``-rajapinta: yksi pyyntö
enintään :data:`_BATCH` tunnukselle (mitattu ~0,4 s 60 tunnukselle). Se on
yfinancen sisäinen reitti, joten sen pettäessä käytetään julkista
``Ticker.history()``-reittiä rinnakkain ja luetaan sen metasta samat kentät.

Kummastakaan ei käytetä ``fast_info``a (ei aikaleimaa, vanhentuneet
valuuttakurssit) eikä minuuttidatan viimeistä palkkia (ei sisällä
päätöshuutokauppaa): ``regularMarketPrice`` + ``regularMarketTime`` ovat
pörssin virallinen viimeisin kurssi ja sen aika.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta

from . import background, kinds
from .market import QuoteInfo, is_minor_unit, session_day, ticker_meta, valid_price
from .yahoo import limited

#: Tunnuksia yhdessä v7-pyynnössä (Yahoo hyväksyy enemmänkin, mutta pitkä
#: URL ja yksittäisen virheen vaikutusalue kasvavat).
_BATCH = 50
_WORKERS = 8
_TIMEOUT = 10
#: Koko haun enimmäiskesto sekunteina. Pyyntökohtainen aikaraja ei rajaa
#: yhteyden muodostusta (verkon ollessa poikki ~21 s per pyyntö), ja lataus,
#: F5 ja ikkunan sulkeminen odottavat tätä hakua.
DEADLINE = 15.0


@dataclass(frozen=True)
class LiveQuote:
    """Yhden tunnuksen viimeisin kurssi pörssin omassa valuutassa."""

    ticker: str
    price: float
    #: Kurssin aika (UTC).
    time: datetime
    #: Kaupankäyntipäivä pörssin omassa aikavyöhykkeessä — se päivä, jonka
    #: kurssi tämä on (perjantain kurssi on perjantain myös lauantaina).
    session_day: date
    currency: str | None = None
    #: Yahoon ``marketState``: REGULAR, CLOSED, PRE, POST… (vain tiedoksi).
    state: str | None = None
    #: ``EQUITY``, ``INDEX``, ``CURRENCY``…
    kind: str | None = None
    #: Pörssin aikavyöhyke (``exchangeTimezoneName``).
    timezone: str | None = None
    #: Kryptovaluutan kurssi 24 tuntia ennen :attr:`time`a (noteerausvaluutassa),
    #: liukuvan 24 h muutoksen lähtöarvo. None = ei saatu / ei krypto.
    prev_24h: float | None = None

    def info(self) -> QuoteInfo | None:
        """Noteeraustiedot samassa muodossa kuin päätöskurssihaku tallettaa
        ne (``quote:``-meta) — vain metatietoa, ei kurssia."""
        if not self.currency and not self.timezone:
            return None
        return QuoteInfo(self.currency, self.timezone, self.kind)


def _quote_from(ticker: str, price, epoch, currency, tz_name, offset_s,
                state=None, kind=None) -> LiveQuote | None:
    """Kelvollinen LiveQuote raakakentistä, tai None."""
    if not valid_price(price) or not valid_price(epoch):
        return None
    if isinstance(currency, str) and is_minor_unit(currency):
        return None                   # pennihinta luettaisiin puntina
    tz_ok = tz_name if isinstance(tz_name, str) and tz_name else None
    try:
        ts = datetime.fromtimestamp(epoch, tz=UTC)
        day = session_day(ts, tz_ok, offset_s)
    except (OverflowError, OSError, ValueError):
        return None                   # mahdoton aikaleima tai aikaero
    return LiveQuote(
        ticker=ticker,
        price=float(price),
        time=ts,
        session_day=day,
        currency=currency if isinstance(currency, str) and currency else None,
        state=state if isinstance(state, str) else None,
        kind=kind if isinstance(kind, str) else None,
        timezone=tz_ok,
    )


def _parse_v7(result: list) -> dict[str, LiveQuote]:
    out: dict[str, LiveQuote] = {}
    for q in result or []:
        if not isinstance(q, dict) or not isinstance(q.get("symbol"), str):
            continue
        offset = q.get("gmtOffSetMilliseconds")
        quote = _quote_from(
            q["symbol"], q.get("regularMarketPrice"), q.get("regularMarketTime"),
            q.get("currency"), q.get("exchangeTimezoneName"),
            offset / 1000 if isinstance(offset, (int, float)) else None,
            q.get("marketState"), q.get("quoteType"),
        )
        if quote:
            out[quote.ticker] = quote
    return out


@limited
def _fetch_v7(symbols: list[str]) -> dict[str, LiveQuote]:
    """Yksi tai useampi v7-pyyntö. Nostaa poikkeuksen, jos rajapinta ei
    vastaa odotetusti — silloin kutsuja siirtyy varareittiin."""
    from yfinance.const import _QUERY1_URL_
    from yfinance.data import YfData

    data = YfData()
    out: dict[str, LiveQuote] = {}
    for i in range(0, len(symbols), _BATCH):
        chunk = symbols[i:i + _BATCH]
        try:
            j = data.get_raw_json(
                f"{_QUERY1_URL_}/v7/finance/quote",
                params={"symbols": ",".join(chunk), "formatted": "false"},
                timeout=_TIMEOUT,
            )
            resp = j.get("quoteResponse") if isinstance(j, dict) else None
            if not isinstance(resp, dict) or not isinstance(resp.get("result"), list):
                raise ValueError("odottamaton v7-vastaus")
        except Exception:
            if not out:
                raise
            break                     # aiemmat erät talteen, loput varareitille
        out.update(_parse_v7(resp["result"]))
    return out


@limited
def _fetch_chart_one(yf, ticker: str) -> LiveQuote | None:
    try:
        t = yf.Ticker(ticker)
        t.history(period="5d", interval="1d", auto_adjust=False, actions=False,
                  raise_errors=False, timeout=_TIMEOUT)
        meta = ticker_meta(t) or {}
        return _quote_from(
            ticker, meta.get("regularMarketPrice"), meta.get("regularMarketTime"),
            meta.get("currency"), meta.get("exchangeTimezoneName"), meta.get("gmtoffset"),
            None, meta.get("instrumentType"),
        )
    except Exception:  # noqa: BLE001
        return None


def _fetch_chart(yf, symbols: list[str]) -> dict[str, LiveQuote]:
    """Varareitti rinnakkain taustasäikeissä (:func:`background.run_all`)."""
    found = background.run_all(symbols, lambda s: _fetch_chart_one(yf, s),
                               _WORKERS, name="live-chart")
    return {q.ticker: q for q in found if q is not None}


#: Vertailukurssin haun palkin pituus ja suurin sallittu poikkeama tavoiteajasta.
_REF_BAR = timedelta(minutes=15)
_REF_TOLERANCE = timedelta(hours=2)


def _bars(df) -> list[tuple[datetime, float]]:
    """15 minuutin palkit listaksi (päättymisaika UTC, päätös), vanhin ensin.
    Kelvottomat kurssit ja NaN:t pois."""
    out: list[tuple[datetime, float]] = []
    for ts, px in df["Close"].dropna().items():
        end = ts.to_pydatetime() + _REF_BAR
        if end.tzinfo is None:
            end = end.replace(tzinfo=UTC)
        if valid_price(px):
            out.append((end, float(px)))
    out.sort(key=lambda bar: bar[0])
    return out


def _bar_from(bars: list[tuple[datetime, float]],
              at: datetime) -> tuple[datetime, float] | None:
    """Palkki hetkellä ``at − 24 h``: viimeinen palkki, joka on päättynyt
    viimeistään tavoiteaikaan, (päättymisaika, päätös). None, jos sellaista
    ei ole tai lähin on yli :data:`_REF_TOLERANCE` päässä (aukko datassa)."""
    target = at - timedelta(hours=24)
    best = None
    for bar in bars:
        if bar[0] > target:
            break
        best = bar
    if best is None or target - best[0] > _REF_TOLERANCE:
        return None
    return best


def _bar_24h_before(df, at: datetime) -> tuple[datetime, float] | None:
    """Kuten :func:`_bar_from`, suoraan Yahoon taulukosta."""
    try:
        bars = _bars(df)
    except Exception:  # noqa: BLE001
        return None
    return _bar_from(bars, at)


def _price_24h_before(df, at: datetime) -> float | None:
    """Kurssi hetkellä ``at − 24 h`` (ks. :func:`_bar_24h_before`)."""
    bar = _bar_24h_before(df, at)
    return None if bar is None else bar[1]


#: Viimeksi haetut 15 minuutin palkit tunnuksittain (ks. :func:`_bars`). Haku
#: kattaa kolme vuorokautta hakuhetkeen asti, joten seuraavien päivitysten
#: 24 h takainen hetki löytyy niistä ilman verkkohakua — myös silloin, kun
#: uuden päivityksen oma haku epäonnistuu tai jää aikarajaan. Lähtöarvo on
#: aina juuri sen kurssin ajasta laskettu, jolle sitä käytetään.
_bar_cache: dict[str, list[tuple[datetime, float]]] = {}
_bar_cache_lock = threading.Lock()


def cached_ref(ticker: str, at: datetime) -> float | None:
    """Lähtöarvo hetkelle ``at − 24 h`` muistissa olevista palkeista, jos ne
    kattavat sen: jokin palkki päättyy tavoiteajan jälkeen, joten valittu
    (viimeinen tavoiteaikaan mennessä päättynyt) palkki on lopullinen."""
    target = at - timedelta(hours=24)
    with _bar_cache_lock:
        bars = _bar_cache.get(ticker)
    if not bars or bars[-1][0] <= target:
        return None
    bar = _bar_from(bars, at)
    return None if bar is None else bar[1]


def _fetch_ref_one(yf, q: LiveQuote) -> float | None:
    cached = cached_ref(q.ticker, q.time)
    if cached is not None:
        return cached                 # muistista: ei odoteta Yahoo-paikkaa
    return _download_ref(yf, q)


@limited
def _download_ref(yf, q: LiveQuote) -> float | None:
    """:func:`_fetch_ref_one`in verkkohaku (yhteisen katon alla)."""
    try:
        # 3 vrk eikä 2: Yahoon jakso alkaa vuorokauden vaihteesta, joten
        # pian UTC-keskiyön jälkeen 2 vrk ei ulottuisi 24 h taaksepäin.
        df = yf.Ticker(q.ticker).history(period="3d", interval="15m",
                                         auto_adjust=False, actions=False,
                                         raise_errors=False, timeout=_TIMEOUT)
        bars = _bars(df)
    except Exception:  # noqa: BLE001
        return None
    bar = _bar_from(bars, q.time)
    if bar is None:
        return None
    with _bar_cache_lock:
        _bar_cache[q.ticker] = bars
    return bar[1]


def fetch_refs_24h(yf, quotes: dict[str, LiveQuote]) -> dict[str, LiveQuote]:
    """Täydennä kryptokursseille :attr:`LiveQuote.prev_24h` rinnakkain
    taustasäikeissä (:func:`background.run_all`). Epäonnistunut haku jättää kurssin
    ennalleen, jolloin päivän muutos lasketaan päätöksestä."""
    todo = [q for q in quotes.values() if q.kind == kinds.CRYPTO]
    if not todo:
        return {}
    refs = background.run_all(todo, lambda q: _fetch_ref_one(yf, q),
                              _WORKERS, name="live-ref24")
    return {q.ticker: replace(q, prev_24h=ref)
            for q, ref in zip(todo, refs, strict=True) if ref is not None}


def _http_status_error(exc: BaseException) -> bool:
    """Vastasiko palvelin HTTP-virheellä (401, 429, 5xx…)? ``requests``in ja
    ``curl_cffi``n HTTPError on OSError kuten yhteysvirhekin, mutta sen
    mukana on vastaus — verkko siis toimii, ja varareitti voi onnistua."""
    response = getattr(exc, "response", None)
    return isinstance(getattr(response, "status_code", None), int)


def fetch_live(tickers, v7=_fetch_v7, chart=None,
               deadline: float = DEADLINE, refs=None) -> tuple[dict[str, LiveQuote], list[str]]:
    """Hae tunnusten viimeisimmät kurssit. Palauttaa (kurssit, varoitukset).

    Kestää enintään ``deadline`` sekuntia: haku tehdään omassa säikeessään,
    ja aikarajaan mennessä saadut kurssit palautetaan (säie saa päättyä
    taustalla). Jos v7-pyyntö kaatuu yhteysvirheeseen, varareittiä ei
    yritetä — se tekisi saman virheen jokaiselle tunnukselle erikseen. Jos
    Yahoo vastaa v7:ään HTTP-virheellä (esim. 401 tai 429), verkko toimii ja
    varareitti yritetään.

    Ei kosketa kurssivarastoon eikä muuhun jaettuun tilaan, joten tätä voi
    kutsua taustasäikeestä."""
    symbols = sorted({t for t in tickers if t})
    if not symbols:
        return {}, []
    try:
        import yfinance as yf
    except ImportError:
        return {}, ["yfinance puuttuu — asenna: pip install yfinance"]
    lock = threading.Lock()
    found: dict[str, LiveQuote] = {}

    def work() -> None:
        try:
            got = v7(symbols)
        except (ValueError, KeyError, TypeError):
            got = {}                  # vastaus outo: varareitti
        except OSError as exc:
            # Yhteysvirheet ovat OSErroreita (requests, curl_cffi, socket).
            if not _http_status_error(exc):
                return                # verkko poikki: ei varareittiä
            got = {}                  # v7 torjui pyynnön (esim. 401/429): varareitti
        except Exception:  # noqa: BLE001
            # yfinancen sisäinen rakenne muuttunut (ImportError,
            # AttributeError): verkosta ei tiedetä mitään, ja julkinen
            # varareitti on juuri tätä varten.
            got = {}
        with lock:
            found.update(got)
            # v7 ei palauta tuntemattomia tunnuksia lainkaan; rahastoja ja
            # harvoin noteerattuja se voi jättää pois. Varareitti vain niille.
            missing = [s for s in symbols if s not in found]
        if missing:
            more = (chart or _fetch_chart)(yf, missing)
            with lock:
                found.update(more)
        # Varsinaiset kurssit on haettu; aikarajan ylitys tämän jälkeen
        # koskee vain 24 h -lähtöarvoja, ei kursseja (ks. timed_out alla).
        quotes_done.set()
        # Kryptojen liukuvan 24 h muutoksen lähtökurssi (ks. fetch_refs_24h).
        with lock:
            snapshot = dict(found)
        with_refs = (refs or fetch_refs_24h)(yf, snapshot)
        with lock:
            for t, q in with_refs.items():
                if t in found and found[t].time == q.time:
                    found[t] = q

    quotes_done = threading.Event()

    def run() -> None:
        try:
            work()
        except Exception:  # noqa: BLE001
            pass

    # Aikarajan ylittänyt haku saa jatkua taustalla (daemon-säie, ks.
    # salkku.background), mutta lataus ei odota sitä.
    finished = background.Task(run, name="live-quotes").wait(deadline)
    # Vain kurssihaun keskeytys on puute, josta varoitetaan. Jos aika loppui
    # kryptojen 24 h -haussa, kurssit ovat silti kaikki tässä; puuttuva
    # lähtöarvo luetaan aiemmin haetuista palkeista (LiveQuotes.merge) tai muutos
    # lasketaan päivän päätöksestä.
    # Haku, joka päättyi virheeseen ennen kurssien valmistumista, ei ole
    # aikarajan ylitys: siitä kerrotaan omalla viestillään, ettei vika näytä
    # hitaalta yhteydeltä.
    quotes_ok = quotes_done.is_set()
    failed = not quotes_ok and finished
    with lock:
        quotes = dict(found)
    warnings = []
    missing = len(symbols) - len(quotes)
    if not quotes:
        warnings.append("Päivän kursseja ei saatu Yahoo Financesta — "
                        "näytetään viimeisimmät päätöskurssit.")
    elif failed:
        warnings.append(f"Päivän kurssien haku keskeytyi virheeseen — "
                        f"{missing} tunnukselle käytetään päätöskurssia.")
    elif not quotes_ok:
        warnings.append(f"Päivän kurssien haku ei valmistunut ajoissa — "
                        f"{missing} tunnukselle käytetään päätöskurssia.")
    return quotes, warnings


class LiveQuotes:
    """Viimeisimmät hyvät live-kurssit muistissa.

    Epäonnistunut tai vajaa haku ei pyyhi aiempaa kurssia: vanha kurssi on
    parempi kuin päätöskurssiin putoaminen kesken päivän. Uudempi kurssi
    korvaa vanhemman, ei koskaan päinvastoin. Kryptokurssin 24 h -lähtöarvo
    (:attr:`LiveQuote.prev_24h`), jota ei tällä kertaa saatu, luetaan aiemmin
    haetuista palkeista uuden kurssin ajalle (:func:`cached_ref`)."""

    def __init__(self) -> None:
        self.quotes: dict[str, LiveQuote] = {}
        self.fetched_at: datetime | None = None

    def merge(self, new: dict[str, LiveQuote], now: datetime | None = None) -> None:
        for t, q in new.items():
            old = self.quotes.get(t)
            if old is None or q.time >= old.time:
                if q.prev_24h is None and q.kind == kinds.CRYPTO:
                    # Tämän haun 24 h -lähtöarvo jäi saamatta (aikaraja, 429):
                    # haetaan se aiemmin haetuista palkeista tämän kurssin
                    # ajalle, ettei kryptojen päivän muutos vaihda laskutapaa
                    # (24 h vs. UTC-päivän päätös) haku haulta. Edellisen
                    # kurssin lähtöarvoa ei käytetä: se on eri hetkeltä.
                    ref = cached_ref(t, q.time)
                    if ref is not None:
                        q = replace(q, prev_24h=ref)
                self.quotes[t] = q
        if new:
            self.fetched_at = now or datetime.now(UTC)

    def get(self, ticker: str) -> LiveQuote | None:
        return self.quotes.get(ticker)


#: Päivänsisäisen käyrän palkin pituus.
INTRADAY_INTERVAL = "5m"


@limited
def fetch_intraday(ticker: str, crypto: bool = False,
                   yf=None) -> list[tuple[datetime, float]]:
    """Omistusnäkymän "1 pv" -käyrä: viimeisimmän kaupankäyntipäivän
    5 minuutin palkkien päätökset (alkuaika UTC, kurssi noteerausvaluutan
    pääyksikössä — pennit muunnetaan punniksi), kryptolla viimeiset 24 h.
    Haetaan vain pyydettäessä eikä talleteta mihinkään (ks. moduulin
    ohje). Virheessä tyhjä lista."""
    try:
        if yf is None:
            import yfinance as yf
        t = yf.Ticker(ticker)
        df = t.history(period="2d" if crypto else "5d", interval=INTRADAY_INTERVAL,
                       auto_adjust=False, actions=False, prepost=False,
                       raise_errors=False, timeout=_TIMEOUT)
        if df is None or df.empty or "Close" not in df:
            return []
        meta = ticker_meta(t) or {}
        currency = meta.get("currency") or ""
        divisor = 100.0 if currency and is_minor_unit(currency) else 1.0
        local: list[tuple[datetime, float]] = []
        for ts, px in df["Close"].dropna().items():
            if valid_price(px):
                local.append((ts.to_pydatetime(), float(px) / divisor))
    except Exception:  # noqa: BLE001
        return []
    if not local:
        return []
    local.sort(key=lambda bar: bar[0])
    last = local[-1][0]
    if crypto:
        kept = [b for b in local if b[0] >= last - timedelta(hours=24)]
    else:
        # Pörssin oma päivä (indeksi on pörssin aikavyöhykkeessä).
        kept = [b for b in local if b[0].date() == last.date()]
    out = []
    for ts, px in kept:
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        out.append((ts.astimezone(UTC), px))
    return out
