"""Uuden instrumentin hintalähteen automaattinen haku.

Tuonnissa automaattisesti lisätty instrumentti (``instruments.AUTO_NOTE``)
saa ensin vain omat kauppahintansa. Tämä moduuli kokeilee latauksen
yhteydessä, kerran per odotettu päätöskurssipäivä:

1. **Yahoo ISIN-tunnuksella.** Yahoon haku palauttaa ehdokkaat, ja ehdokas
   hyväksytään vain, jos valuutta täsmää ja *jokainen* (enintään viisi
   viimeisintä) kauppahinta osuu kauppapäivän oikaisemattoman alimman ja
   ylimmän kurssin väliin :data:`MAX_DEVIATION`-väljyydellä. Rahastolla
   alin = ylin = päivän arvo, joten sääntö vaatii sille tarkan täsmäyksen
   (havaittu 0,000 % kaikille tarkistetuille Nordnet-rahastoille); väärä
   osuussarja tai rahasto ei täsmää (Maailma Indeksi vs. Maailma Indeksi 125:
   ~28 %). Kaupat ennen Yahoon ensimmäistä kurssiriviä (listautumisannin
   merkintä) ohitetaan, mutta vähintään yhden kaupan on tultava tarkistetuksi.
   Testattu joukolla käsin varmistettuja instrumentteja: ei yhtään väärää
   hyväksyntää; hylätyiksi jäivät vain osakkeet, joiden vanhaa historiaa
   Yahoo on oikaissut yhtiötapahtumalla (esim. käänteinen splitti).
2. **Muuten Nordnet**, jos Nordnetin rahastohaku löytää ISINin samalla
   valuutalla: instrumentti saa lähteen ``nordnet`` (päivittäinen arvo
   eteenpäin, sitä ennen kauppahinnat). Yahoo-hakua jatketaan, ja kun se
   onnistuu, instrumentti siirtyy Yahooon täyden historian vuoksi.
"""

from __future__ import annotations

from datetime import date, timedelta

from .instruments import AUTO_NOTE, Instrument, Source, nordnet_ticker
from .market import QuoteInfo, is_minor_unit, ticker_meta, yahoo_reachable
from .models import Kind, Transaction
from .yahoo import limited

#: Väljyys päivän alimman/ylimmän kurssin ympärillä (pyöristykset).
MAX_DEVIATION = 0.002
#: Montako viimeisintä kauppaa tarkistetaan.
MAX_TRADES = 5


def is_candidate(inst: Instrument) -> bool:
    """Saako tälle instrumentille etsiä hintalähteen automaattisesti?"""
    isin_like = len(inst.key) == 12 and inst.key.isalnum()
    if not isin_like:
        return False
    if inst.resolved_source == Source.NORDNET:
        return True
    return inst.resolved_source == Source.TRANSACTIONS and inst.note == AUTO_NOTE


def trade_prices(transactions: list[Transaction], key: str) -> list[tuple[date, float]]:
    """Instrumentin viimeisimmät kauppahinnat (päivä, hinta omassa valuutassa)."""
    rows = sorted({t.date: t.price for t in transactions
                   if t.key == key and t.kind in (Kind.BUY, Kind.SELL) and t.price > 0}.items())
    return rows[-MAX_TRADES:]


def verify(ranges: dict[date, tuple[float, float]],
           trades: list[tuple[date, float]]) -> int | None:
    """Tarkistettujen kauppojen määrä, tai None jos ehdokas hylätään.

    ``ranges``: päivä -> (alin, ylin). Kauppa ennen ensimmäistä riviä
    ohitetaan (merkintä ennen listautumista); kauppapäivä, jolta rivi puuttuu
    listautumisen jälkeen, hylkää ehdokkaan.
    """
    if not ranges:
        return None
    first = min(ranges)
    checked = 0
    for day, price in trades:
        if day < first:
            continue
        rng = ranges.get(day)
        if rng is None:
            return None
        low, high = rng
        if not (low * (1 - MAX_DEVIATION) <= price <= high * (1 + MAX_DEVIATION)):
            return None
        checked += 1
    return checked or None


class YahooUnavailable(Exception):
    """Yahoon hakua ei saatu tehtyä (verkko, palvelinvirhe) — eri asia kuin
    "tunnusta ei löytynyt", jota saa uskoa koko odotetun päivän ajan."""


@limited
def _search(yf, isin: str) -> list:
    """Yahoon ISIN-haku (yhteisen katon alla, ks. :mod:`salkku.yahoo`)."""
    return yf.Search(isin, max_results=10).quotes or []


@limited
def _candidate(yf, symbol: str, start: date, end: date):
    """Ehdokastunnuksen päätöskurssit ja noteeraustiedot kauppojen ajalta."""
    t = yf.Ticker(symbol)
    df = t.history(start=start.isoformat(), end=end.isoformat(),
                   interval="1d", auto_adjust=False, actions=False,
                   raise_errors=False)
    return df, QuoteInfo.from_meta(ticker_meta(t))


def yahoo_lookup(isin: str, currency: str, trades: list[tuple[date, float]]
                 ) -> tuple[str, int] | None:
    """Etsi Yahoo-tunnus ISINillä ja varmista se kauppahintoja vasten.
    Palauttaa (tunnus, tarkistettujen kauppojen määrä) tai None (ei
    löytynyt). Nostaa :class:`YahooUnavailable`, jos haku tai jonkin
    ehdokkaan kurssihaku kaatui eikä mikään ehdokas täsmännyt.

    yfinance nielee verkkovirheet: kurssihaku palauttaa silloin tyhjän
    taulukon ja haku tyhjän ehdokaslistan, aivan kuin tunnusta ei olisi.
    Tyhjä vastaus uskotaan siksi vasta, kun Yahoo todetaan tavoitettavaksi
    (:func:`~salkku.market.yahoo_reachable`) — muuten verkkokatko kuluttaisi
    koko päivän yrityksen."""
    try:
        import yfinance as yf
        quotes = _search(yf, isin)
    except Exception as exc:
        raise YahooUnavailable(isin) from exc
    failed = False
    empty = not quotes
    start = trades[0][0] - timedelta(days=3)
    end = trades[-1][0] + timedelta(days=3)
    for q in quotes:
        symbol = q.get("symbol")
        if not symbol:
            continue
        try:
            df, info = _candidate(yf, symbol, start, end)
        except Exception:  # noqa: BLE001
            failed = True
            continue
        # Kirjainkoko on merkitsevä: Lontoon pennikurssi "GBp" ei ole puntia
        # "GBP", vaikka isoiksi kirjaimiksi muutettuna ne näyttävät samalta.
        if df is None or df.empty:
            empty = True
            continue
        meta_cur = info.currency if info else None
        if (not {"Low", "High"} <= set(df.columns)
                or not meta_cur or is_minor_unit(meta_cur)
                or meta_cur != currency.strip().upper()):
            continue
        ranges = {ts.date(): (float(lo), float(hi))
                  for ts, lo, hi in zip(df.index, df["Low"], df["High"], strict=True)
                  if lo == lo and hi == hi and lo > 0}
        checked = verify(ranges, trades)
        if checked:
            return symbol, checked
    if failed or (empty and not yahoo_reachable(yf)):
        raise YahooUnavailable(isin)
    return None


def resolve(
    instruments: list[Instrument],
    transactions: list[Transaction],
    today: date,
    yahoo=yahoo_lookup,
    nordnet=None,
    answered: set[str] | None = None,
) -> list[str]:
    """Kokeile hintalähdettä annetuille instrumenteille ja päivitä ne
    paikallaan. Palauttaa käyttäjälle näytettävät viestit muutoksista.

    ``answered`` saa niiden instrumenttien avaimet, joiden haku sai
    lopullisen vastauksen (löytyi tai ei löytynyt). Verkkovirheeseen
    kaatunutta hakua ei lisätä: kutsuja yrittää sitä uudelleen eikä merkitse
    sitä tälle päivälle yritetyksi."""
    if answered is None:
        answered = set()
    messages: list[str] = []
    to_nordnet: list[Instrument] = []
    for inst in instruments:
        trades = trade_prices(transactions, inst.key)
        try:
            found = yahoo(inst.key, inst.currency, trades) if trades else None
            yahoo_ok = True
        except YahooUnavailable:
            found, yahoo_ok = None, False
        if found:
            symbol, checked = found
            inst.ticker, inst.source = symbol, Source.YAHOO
            inst.note = (f"Tunnus haettu automaattisesti ISINillä {today:%d.%m.%Y}: "
                         f"{checked} kauppahintaa osuu Yahoon päivän "
                         f"alin–ylin-väliin.")
            messages.append(f"{inst.name}: Yahoo-tunnus {symbol} löytyi ja täsmää "
                            f"kauppahintoihin.")
            answered.add(inst.key)
        elif inst.resolved_source == Source.TRANSACTIONS:
            to_nordnet.append(inst)
            if yahoo_ok:
                answered.add(inst.key)        # poistetaan, jos Nordnet ei vastaa
        elif yahoo_ok:
            answered.add(inst.key)

    if to_nordnet:
        if nordnet is None:
            from .nordnet_funds import fetch_fund_navs as nordnet
        navs, _warnings = nordnet({i.key: i.currency for i in to_nordnet})
        for inst in to_nordnet:
            if inst.key not in navs:
                answered.discard(inst.key)  # Nordnetin haku epäonnistui
            if not navs.get(inst.key):      # ei rahasto tai haku epäonnistui
                continue
            inst.ticker, inst.source = nordnet_ticker(inst.key), Source.NORDNET
            inst.note = (f"Rahaston arvo Nordnetista {today:%d.%m.%Y} alkaen (ISIN ja "
                         f"valuutta täsmäävät); Yahoo-tunnusta haetaan edelleen.")
            messages.append(f"{inst.name}: Yahoo-tunnusta ei löytynyt — arvo "
                            f"haetaan Nordnetista.")
    return messages
