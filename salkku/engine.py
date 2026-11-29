"""Salkun laskentaydin: tapahtumista positioihin, kassaan ja aikasarjaan.

Menetelmävalinnat (nämä ratkaisevat kaikki luvut, joten ne on kirjattu tähän):

* **Hankintameno**: FIFO *kuluineen*. Jokainen osto kirjautuu omaksi eräkseen
  (:class:`~salkku.models.Lot`) hintaan ``|Summa|/kpl``, joka Nordnetin
  viennissä sisältää välityspalkkion. Myynti kuluttaa vanhinta jäljellä olevaa
  erää; realisoitunut tulos on ``nettomyyntitulo − kulutettujen erien
  hankintameno`` (ks. :meth:`salkku.ledger.Ledger._consume_fifo`). Sama FIFO-jäännös
  (``Position.fifo_cost``) on myös realisoimattoman tuoton peruste.
* **Keskihankintahinta** (``Position.cost``/``avg_price``) lasketaan rinnalla
  omana kirjanpitonaan, mutta se on vain Omistukset-taulukon näyttöluku — ei
  minkään tuottoluvun peruste. Kahdella eri hintaan ostetulla erällä nämä
  kaksi antavat eri realisoituneen tuloksen.
* **Ajoitus**: kauppapäivä (ei maksupäivä). Näin arvopaperi ja raha vaihtavat
  paikkaa samana päivänä eikä oma pääoma heilahda selvitysviiveen takia.
* **Oma pääoma** = arvopapereiden markkina-arvo + kassa. Kassa on negatiivinen
  kun luottoa on käytössä, joten ``oma pääoma = markkina-arvo − luotto``.
* **Ulkoinen kassavirta** = aidot talletukset ja nostot sekä rahattomat
  arvopapereiden talletukset ja otot (AP PANO / AP OTTO) siirtopäivän
  markkina-arvolla, kun tuore kurssi (enintään viikon vanha) on tiedossa.
  Sama arvo on sisään siirretyn erän hankintameno — siirto toisen
  välittäjän tai tilin kanssa muuttaa salkun arvoa tuottamatta mitään,
  aivan kuten rahan talletus tai nosto. Yhtiötapahtumien toimitukset
  (JÄTTÖ SIIRTO), vanhalla kurssilla tehdyt poistot (esim. listalta
  poistettu osake), listautumisantien merkintämaksujen varaukset ja
  palautukset (ks. :func:`salkku.nordnet.classify`), arvopaperin vaihto
  (VAIHTO), lisäosakkeiden jako ja merkintäsitoumuksen kaltainen
  paikanpitäjä eivät ole ulkoisia virtoja.

Kirjanpito on :mod:`salkku.ledger`issä ja kurssihaku :mod:`salkku.prices`issa;
tässä ovat aikasarja (:func:`replay`), päivän muutos (:func:`day_change`) ja
salkun tila (:func:`build_state`).
"""

from __future__ import annotations

import bisect
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import TYPE_CHECKING

from . import kinds
from .instruments import Registry
from .ledger import Ledger
from .models import (
    EPS,
    DayChange,
    DaySnapshot,
    DayTrades,
    Holding,
    Kind,
    PortfolioState,
    PositionDay,
    Transaction,
    held_before,
)
from .performance import Performance, equity_floor
from .prices import (
    LISTING_LAG_DAYS,
    LivePricer,
    NowPrices,
    PriceLookup,
    Valuation,
    price_or_next,
)
from .pricestore import PriceStore
from .weekdays import last_weekday

if TYPE_CHECKING:
    from .live import LiveQuote


def _booking_order(t: Transaction) -> tuple:
    """Nordnetin kirjausjärjestys, jossa viennin Saldo on juokseva summa:
    numeerinen tapahtumatunnus (Id annetaan kirjattaessa, joten myöhemmin
    maksettu osinko saa suuremman Id:n kuin irtoamispäivän jälkeiset
    kaupat). Ei-numeeriset tunnukset (ei Nordnetin viennistä) kirjauspäivän
    mukaan perään."""
    if t.row_id.isdigit():
        return (0, int(t.row_id), t.booked, "")
    return (1, 0, t.booked, t.row_id)


@dataclass
class _TradeTally:
    """Instrumentin päivän kaupat kirjauksen aikana; valmiina
    :class:`~salkku.models.DayTrades` (:meth:`done`)."""
    bought: float = 0.0
    sold: float = 0.0
    dividends: float = 0.0
    tax: float = 0.0

    def add_net_buys(self, net_buys: float) -> None:
        """Nettoostot ``K``: + ostoihin, − myynteihin."""
        if net_buys > 0:
            self.bought += net_buys
        elif net_buys < 0:
            self.sold -= net_buys

    def add_income(self, tx: Transaction, income: float) -> None:
        """Nettosinko ``D``: osinko osinkoihin, muu (pidätys) veroihin."""
        if tx.kind is Kind.DIVIDEND:
            self.dividends += income
        else:
            self.tax += income

    def done(self) -> DayTrades:
        return DayTrades(self.bought, self.sold, self.dividends, self.tax)


def _apply_counted(ledger: Ledger, tx: Transaction) -> tuple[float, float, float]:
    """Kirjaa tapahtuma ja palauta (ulkoinen virta F, nettoostot K,
    nettosingot D) — :func:`build_history`n kaavojen osat.

    Historia tallettaa nämä myös instrumenteittain
    (:attr:`DaySnapshot.trades`), joista päivän muutos lasketaan."""
    trade_before = ledger.trade_flow
    external = ledger.apply(tx)
    net_buys = income = 0.0
    if tx.kind in (Kind.BUY, Kind.SELL):
        net_buys = -tx.amount
    elif tx.kind in (Kind.SEC_IN, Kind.SEC_OUT):
        # Siirron arvo kuin osto (sisään) tai myynti (ulos), samoin
        # rahaa liikuttavan siirron summa (maksullinen toimitus,
        # käteisellä lunastettu sertifikaatti) — muuten salkku-%
        # näkisi tilille tulleen tai lähteneen arvon tuottona.
        net_buys = external + (ledger.trade_flow - trade_before)
    elif tx.kind in (Kind.DIVIDEND, Kind.TAX) and tx.key:
        income = tx.amount
    return external, net_buys, income


def _crypto_ref_24h(transactions: list[Transaction], key: str, qty_ref: float,
                    ref_px: float, window: date, ref_day: date,
                    as_of: date) -> float | None:
    """Kryptorivin vertailuarvo liukuvaan 24 h muutokseen (ks.
    :func:`day_change`): ``q_W · p_24h + K_W − K``.

    ``qty_ref``: määrä päivän ``ref_day`` (R) lopussa. ``window``: 24 h
    takaisen hetken päivä W. ``K_W`` = nettoostot päivästä W alkaen, ``K`` =
    nettoostot R:n jälkeen (sama kuin :func:`_apply_counted`in K). None, jos
    instrumenttia ei omistettu W:n alussa eikä sillä ole kauppoja R:n tai W:n
    jälkeen (ei mitään laskettavaa)."""
    qty_w = qty_ref
    k_window = k_after_ref = 0.0
    touched = False
    # Vain päivästä min(W, R + 1) alkaen olevat kaupat vaikuttavat (ks. ehdot
    # alla); tapahtumat ovat päiväjärjestyksessä, joten aiemmat ohitetaan
    # haulla eikä koko historiaa käydä läpi joka päivityksellä.
    first = bisect.bisect_left(transactions, min(window, ref_day + timedelta(days=1)),
                               key=lambda t: t.date)
    for t in transactions[first:]:
        if t.date > as_of:
            break
        if t.key != key or t.kind not in (Kind.BUY, Kind.SELL):
            continue
        cash = -t.amount                      # nettoosto: osto +, myynti −
        dq = t.qty if t.kind is Kind.BUY else -t.qty
        if t.date >= window:
            k_window += cash
            touched = True
            if t.date <= ref_day:
                qty_w -= dq                   # W:n ja R:n välissä: ei vielä W:n alussa
        if t.date > ref_day:
            k_after_ref += cash
            touched = True
            if t.date < window:
                qty_w += dq                   # R:n ja W:n välissä: jo W:n alussa
    qty_w = max(0.0, qty_w)
    if qty_w <= EPS and not touched:
        return None
    return qty_w * ref_px + k_window - k_after_ref


def build_history(
    transactions: list[Transaction],
    prices: Valuation,
    start: date,
    end: date,
    prefix: list[DaySnapshot] | None = None,
) -> list[DaySnapshot]:
    """Päiväkohtainen aikasarja välille [start, end] (ks. :func:`replay`)."""
    return replay(transactions, prices, start, end, prefix)[0]


def replay(
    transactions: list[Transaction],
    prices: Valuation,
    start: date,
    end: date,
    prefix: list[DaySnapshot] | None = None,
) -> tuple[list[DaySnapshot], Ledger]:
    """Rakenna päiväkohtainen aikasarja välille [start, end]. Palauttaa
    (aikasarja, kirjanpito päivän ``end`` lopussa) — yksi kirjanpidon läpikäynti
    sekä historialle että nykytilalle (:func:`build_state`).

    ``prefix``: valmis historia välille [alku, start − 1], samoista
    tapahtumista ja samoilla kursseilla laskettuna. Laskenta jatkuu sen
    viimeisestä päivästä täsmälleen kuin koko sarja olisi laskettu alusta
    (ketjutettavat indeksit, huiput ja kirjanpito), mutta ilman aiempien
    päivien uudelleenarvostusta. Palautetaan vain päivät [start, end].

    Aikapainotettu tuotto (TWR) ketjutetaan päivittäin kaavalla

        r_t = (E_t − F_t) / E_(t−1) − 1

    missä ``E`` on oma pääoma päivän lopussa ja ``F`` päivän nettotalletus.
    Näin talletukset ja nostot eivät sekoitu tuottoon — juuri siksi tämä on
    ainoa mittari, jota voi verrata suoraan indeksiin.

    Rinnalla ketjutetaan pelkkien arvopapereiden tuotto ("salkku %",
    ``holdings_index``):

        h_t = (M_t − K_t + D_t) / M_(t−1) − 1

    missä ``M`` on markkina-arvo, ``K`` päivän nettoostot kuluineen (ostot −
    myyntitulot) ja ``D`` nettosingot (osinko − ennakonpidätys). Kassa, luotto
    ja korot eivät ole mukana, joten luku on ilman vipua — sama periaate kuin
    Nordnetin tilin %-tuotolla ("vain tilillä olevien instrumenttien
    kehitys, ei käteissaldon muutoksia").

    Arvopapereiden siirrot tilille ja pois ovat ``F``:ssä siirtopäivän
    arvollaan (ks. :meth:`Ledger._transfer_flow`) ja samalla arvolla
    ``K``:ssa: siirto muuttaa sekä oman pääoman että markkina-arvon, muttei
    ole kummankaan tuottoa.

    Jokaiselle päivälle talletetaan myös instrumenttikohtainen tila
    (:attr:`DaySnapshot.positions`) ja päivän ``K`` ja ``D`` instrumenteittain
    (:attr:`DaySnapshot.trades`). Arvopaperin vaihdossa (VAIHTO) vanha omistus
    "myydään" ja uusi "ostetaan" vanhan omistuksen vaihtopäivän arvolla
    (:attr:`Ledger.exchange_values`), jaettuna kuten kirjanpidossa
    (:attr:`Ledger.exchange_links`: myös N → 1 ja 1 → N), jotta kumpikin rivi
    näyttää vain kurssimuutoksen. Summa ei muutu.
    """
    ledger = Ledger(prices)
    out: list[DaySnapshot] = []
    i = 0
    n = len(transactions)

    # Ennen aloituspäivää sattuneet tapahtumat kirjataan aloituspäivään (ilman
    # prefixiä ei pitäisi olla). Prefixin kanssa ne ovat jo sen päivissä, ja
    # tämä vain palauttaa kirjanpidon tilan start − 1 -päivän loppuun.
    while i < n and transactions[i].date < start and transactions[i].date <= end:
        ledger.apply(transactions[i])
        i += 1
    ledger.settle_exchanges()

    chain = _Chain.after(prefix, start)
    day = start
    while day <= end:
        i, flow, net_buys, income, trades = _book_day(ledger, transactions, i, day)
        mv, cost, positions = _value_positions(ledger, prices, day)
        equity = mv + ledger.cash + ledger.reserved
        chain.step(equity, flow, mv, net_buys, income)
        out.append(
            DaySnapshot(
                day=day,
                market_value=mv,
                cash=ledger.cash,
                external_flow=flow,
                cum_external=ledger.cum_external,
                twr_index=chain.twr,
                reserved=ledger.reserved,
                holdings_index=chain.hidx,
                cost_basis=cost,
                positions=positions,
                trades={key: tally.done() for key, tally in trades.items()},
            )
        )
        day += timedelta(days=1)

    return out, ledger


def _book_day(ledger: Ledger, transactions: list[Transaction], i: int, day: date,
              ) -> tuple[int, float, float, float, dict[str, _TradeTally]]:
    """Kirjaa päivän ``day`` tapahtumat indeksistä ``i`` alkaen (ks.
    :func:`replay`). Palauttaa (seuraava indeksi, ulkoinen virta F,
    nettoostot K, nettosingot D, instrumenttien päivän kaupat).

    Arvopaperin vaihdossa (VAIHTO) vanha omistus "myydään" ja uusi
    "ostetaan" vanhan vaihtopäivän arvolla (:attr:`Ledger.exchange_values`,
    jaettuna :attr:`Ledger.exchange_links`in mukaan); summa ei muutu."""
    flow = net_buys = income = 0.0
    trades: dict[str, _TradeTally] = {}
    swaps: set[tuple[date, str]] = set()
    n = len(transactions)
    while i < n and transactions[i].date <= day:
        tx = transactions[i]
        external, k, inc = _apply_counted(ledger, tx)
        flow += external
        net_buys += k
        income += inc
        if tx.key:
            tally = trades.setdefault(tx.key, _TradeTally())
            tally.add_net_buys(k)
            tally.add_income(tx, inc)
        if tx.exchange and tx.kind in (Kind.SEC_IN, Kind.SEC_OUT):
            swaps.add((tx.date, tx.text))
        i += 1
    # Päivän vaihtoryhmät ovat nyt kokonaan kirjattu (ks. settle_exchanges).
    ledger.settle_exchanges()
    for pair in sorted(swaps):
        values = ledger.exchange_values.get(pair, {})
        for out_key, in_key, share in ledger.exchange_links.get(pair, []):
            if out_key in values and out_key != in_key:
                moved = values[out_key] * share
                trades.setdefault(out_key, _TradeTally()).add_net_buys(-moved)
                trades.setdefault(in_key, _TradeTally()).add_net_buys(moved)
    return i, flow, net_buys, income, trades


def _value_positions(ledger: Ledger, prices: Valuation, day: date,
                     ) -> tuple[float, float, dict[str, PositionDay]]:
    """Avoimet positiot päivän ``day`` kurssilla: (markkina-arvo M,
    FIFO-hankintameno, instrumenttikohtainen tila). Kurssitonta positiota ei
    lasketa markkina-arvoon."""
    mv = 0.0
    cost = 0.0
    positions: dict[str, PositionDay] = {}
    for p in ledger.positions.values():
        if not p.is_open:
            continue
        cost += p.fifo_cost
        px = price_or_next(prices, p.key, day)
        value = p.qty * px if px is not None else 0.0
        if px is not None:
            mv += value
        positions[p.key] = PositionDay(p.qty, px, value,
                                       tuple((lot.date, lot.qty) for lot in p.lots))
    return mv, cost, positions


@dataclass
class _Chain:
    """Päivästä toiseen ketjutettavat indeksit ja huiput (ks. :func:`replay`):
    TWR oman pääoman ``E`` ja salkku-% markkina-arvon ``M`` mukaan."""

    twr: float = 1.0
    hidx: float = 1.0
    prev_equity: float | None = None
    prev_mv: float | None = None
    peak_equity: float = 0.0
    peak_mv: float = 0.0

    @classmethod
    def after(cls, prefix: list[DaySnapshot] | None, start: date) -> _Chain:
        """Ketju valmiin historian ``prefix`` viimeisen päivän jälkeen —
        täsmälleen kuin koko sarja olisi laskettu alusta."""
        if not prefix:
            return cls()
        if prefix[-1].day != start - timedelta(days=1):
            raise ValueError("prefix ei pääty aloituspäivää edeltävään päivään")
        last = prefix[-1]
        return cls(twr=last.twr_index, hidx=last.holdings_index,
                   prev_equity=last.equity, prev_mv=last.market_value,
                   peak_equity=max(0.0, max(s.equity for s in prefix)),
                   peak_mv=max(0.0, max(s.market_value for s in prefix)))

    def step(self, equity: float, flow: float, mv: float, net_buys: float,
             income: float) -> None:
        """Ketjuta yksi päivä: ``r = (E − F) / E_eilen − 1`` ja
        ``h = (M − K + D) / M_eilen − 1``."""
        # TWR-ketjutus vain kun eilinen pääoma oli aidosti merkittävä. Jos tili
        # oli käytännössä tyhjä (esim. tyhjennetty ja sitten talletettu
        # uudelleen), päivätuotto jaettaisiin lähes nollalla ja luku räjähtäisi.
        # Tällainen päivä aloittaa uuden TWR-jakson: pieni jäännös ei määrää
        # tuottoa. Kynnys on osuus salkun siihenastisesta huipusta, jotta se
        # skaalautuu eikä hylkää aitoja pieniä alkupäiviä.
        floor = equity_floor(self.peak_equity)
        if self.prev_equity is not None and self.prev_equity >= floor:
            self.twr *= (equity - flow) / self.prev_equity
        self.prev_equity = equity
        self.peak_equity = max(self.peak_equity, equity)
        # Sama kynnysperiaate markkina-arvolle: lähes tyhjä salkku aloittaa
        # uuden jakson eikä räjäytä suhdelukua.
        if self.prev_mv is not None and self.prev_mv >= equity_floor(self.peak_mv):
            self.hidx *= (mv - net_buys + income) / self.prev_mv
        self.prev_mv = mv
        self.peak_mv = max(self.peak_mv, mv)


def _close_days(keys, prices: PriceLookup, as_of: date,
                round_the_clock) -> tuple[date | None, date | None]:
    """Uusin markkinadatan päätöskurssipäivä enintään ``as_of``:
    (pörssissä noteeratut, ympäri vuorokauden noteeratut eli kryptot).

    Sama sääntö sekä päivän muutoksen kaupankäyntipäivälle
    (:func:`_trading_day`) että "päätöskurssit"-päivälle
    (``PortfolioState.price_asof``): kryptojen lauantairivi ei siirrä
    pörssipäivää, jos pörssissä noteerattuja on. Omien kauppojen päivä
    (johdettu hinta) ei ole päätöskurssi."""
    exchange: date | None = None
    rtc: date | None = None
    for key in keys:
        md = prices.market_date(key, as_of)
        if md is None:
            continue
        if key in round_the_clock:
            rtc = md if rtc is None or md > rtc else rtc
        else:
            exchange = md if exchange is None or md > exchange else exchange
    return exchange, rtc


def _trading_day(anchors: list[date], as_of: date, expected_close: date | None) -> date:
    """Salkun kaupankäyntipäivä (ks. :func:`day_change`): uusin datapäivä
    enintään ``as_of``. Jos kaikki data on vanhaa (esim. pitkään offline),
    näytetään viimeisen datapäivän muutos päivämäärineen, ei nollaa.
    Viikonlopun päivä (esim. kryptovaluutan talletettu päätös) ei ole
    kaupankäyntipäivä: viikonloppuna näytetään perjantain muutos."""
    anchors = [a for a in anchors if a <= as_of]
    if anchors:
        return last_weekday(max(anchors))
    if expected_close is not None:
        return last_weekday(min(expected_close, as_of))
    return last_weekday(as_of)


def _nav_reference(prices: PriceLookup, key: str, quote,
                   as_of: date, fx_day: date) -> tuple[date, date, float] | None:
    """Rahaston uusimman arvon päivä sekä sitä edeltävä julkaistu arvo
    (uusin päivä, edellinen päivä, edellinen arvo euroina), tai None, jos
    edellistä arvoa ei ole.

    Uusin arvo on päivänsisäinen kurssi, jos sellainen on käytössä, muuten
    viimeisin talletettu; edellinen on sitä edeltävä talletettu arvo.

    Edellinen arvo euroistetaan vertailupäivän (``fx_day``, päivä R)
    valuuttakurssilla, ei oman arvopäivänsä: muuten valuutan muutos arvopäivän
    ja päivän R välillä tulisi sekä eilisen että tämän päivän muutokseen, eikä
    peräkkäisten päivien muutokset summautuisi. Löydös 12.11.: SEK-rahasto
    +1,01 % kruunuina, mutta päivän muutos +0,23 %, koska mukana oli kahden
    päivän kruunun heikkeneminen (10.11.–12.11.) yhden sijaan."""
    last = prices.market_date(key, as_of)
    if quote is not None:
        latest, before = quote.session_day, last
    elif last is not None:
        latest, before = last, prices.market_date(key, last - timedelta(days=1))
    else:
        return None
    if before is None:
        return None
    px = prices.price(key, before)
    if px is None:
        return None
    fx_own, fx_ref = prices.eur_per_unit(key, before), prices.eur_per_unit(key, fx_day)
    if fx_own and fx_ref:
        px = px / fx_own * fx_ref
    return latest, before, px


def day_change(
    transactions: list[Transaction],
    prices: PriceLookup,
    pricer: LivePricer,
    history: list[DaySnapshot],
    as_of: date,
    holdings: list[Holding],
    expected_close: date | None = None,
    nav_lag: set[str] | frozenset[str] = frozenset(),
    round_the_clock: set[str] | frozenset[str] = frozenset(),
) -> tuple[DayChange, list[Holding], list[DaySnapshot]]:
    """Päivän muutos, omistusten nykyarvot ja historia nykyhetkeen asti.

    **Kaupankäyntipäivä** ``D`` on uusin päivä, jolta jollakin
    markkinadatallisella omistuksella on kurssi (päivänsisäinen tai
    päätös), enintään ``as_of`` ja aina arkipäivä. Viikonloppuna se on
    perjantai, ennen pörssin avautumista edellinen pörssipäivä. Valuutta- ja
    kryptokurssit eivät määrää sitä, koska niillä käydään kauppaa
    sunnuntainakin. Ilman markkinadataa käytetään odotettua päätöspäivää
    (``expected_close``). ``round_the_clock``: omistukset (avaimet), joilla
    käydään kauppaa ympäri vuorokauden (kryptot) — niiden talletettu
    päätöskurssipäivä ei määrää kaupankäyntipäivää, muuten pörssin arkipyhä
    (esim. 25.12.) olisi kaupankäyntipäivä ja osakkeiden muutos nolla.

    Nykyhetken historia (``history_now``) on päätöskurssien historia, jonka
    päivät on laskettu uudelleen päivänsisäisin kurssein niiden päivästä
    alkaen (:class:`NowPrices`) — sama kirjanpito ja samat TWR-kaavat kuin
    :func:`build_history`issa, joten talletukset ja kaupat eivät sotke
    nykyhetken tuottoindeksejä. Ilman päivänsisäisiä hintoja se on
    ``history`` sellaisenaan.

    **Kryptot** mitataan liukuvasti 24 tunnin takaa: lähtöarvo on live-kurssin
    aikaa 24 h edeltänyt kurssi (:attr:`LiveQuote.prev_24h`), ei päivän ``R``
    päätös. Oikaisu menee ``nav_adjust``iin rahastojen tapaan. Ilman 24 h
    kurssia (haku epäonnistui) krypto mitataan päivän ``R`` päätöksestä.
    Ikkunan aikana (24 h takaisen hetken päivästä alkaen) tehty kauppa
    mitataan kaupan hinnasta (maksettu tai saatu summa), sitä aiemmat 24 h
    takaisesta kurssista — myös viikonloppuna, kun päivä ``R`` on ennen
    ikkunaa (:func:`_crypto_ref_24h`).

    Vertailukohta on päivän ``R = D − 1`` päätös nykyhetken historiassa — sama
    lähtökohta kuin Tuottojaksot-taulukon "1 pv" -rivillä. Jokaiselle
    instrumentille

        ΔH = q_nyt · p_nyt − q_R · p_R − K + D

    missä ``K`` on välin (R, as_of] nettoostot ja ``D`` nettosingot samoin
    säännöin kuin :func:`build_history`n salkku-%:ssa (:func:`_apply_counted`).
    Tänään ostettu mitataan siis ostohinnasta, myyty myyntihintaan asti, ja
    arvopaperin vaihdossa uusi omistus vanhan vaihtopäivän arvosta. Kaikki
    nämä luetaan nykyhetken historiasta (:attr:`DaySnapshot.positions`,
    :attr:`DaySnapshot.trades`) — kirjanpitoa ei käydä uudelleen läpi. Rivien
    summa on omistusten osuus päivän muutoksesta, eikä se voi erota kortin
    luvusta.

    **Rahastot** (``nav_lag``: viiveellä julkaistavat arvot, esim. Nordnetin
    indeksirahastot) mitataan *viimeisimmästä omasta muutoksestaan*: uusin
    julkaistu arvo miinus sitä edeltävä. Perjantain arvo julkaistaan vasta
    perjantain jälkeen, joten päivän R päätöksessä se olisi jo mukana eikä
    sen muutos näkyisi koskaan päivän muutoksena. Kuten Nordnetissa,
    odotettu arvo on edellisen arkipäivän (``D − 1``) arvo: jos rahaston uusin
    arvo on siltä päivältä tai uudempi, vertailukohdan ``p_R`` tilalla on
    edellinen julkaistu arvo (joka voi olla useamman päivän takaa). Oikaisu
    (``nav_adjust``) lisätään vertailupäivän omaan pääomaan ja
    markkina-arvoon, joten kortti, rivit ja Tuottojaksot-taulukon "1 pv"
    pysyvät samoina lukuina. Jos odotettua arvoa ei vielä ole, rahaston
    muutos laskuissa on nolla, mutta Omistukset-rivi näyttää silti sen
    viimeisimmän oman muutoksen (``Holding.change_counted`` = False).
    """
    now = _now_quotes(holdings, pricer, prices, as_of, round_the_clock)
    d = _trading_day(now.anchors, as_of, expected_close)
    ref_day = d - timedelta(days=1)
    now_prices, history_now = _history_now(transactions, prices, history, now, as_of)

    # Vertailupäivän R tila ja välin (R, as_of] kaupat suoraan nykyhetken
    # historiasta: sama kirjanpito ja samat arvostukset kuin kortilla ja
    # Tuottojaksot-taulukon "1 pv" -rivillä, joten ne eivät voi eriytyä.
    idx = (ref_day - history_now[0].day).days
    ref = history_now[idx] if 0 <= idx < len(history_now) else None
    base = _RefValues.of(ref)
    if ref is None:
        # Ei vertailupäivää (salkku alkaa päivästä D): kortti mittaa tyhjältä
        # tililtä (Performance ohittaa oikaisun), joten rivitkin mitataan
        # ostohinnasta ilman rahasto- ja kryptaoikaisua — muuten erotus
        # näkyisi aiheettomasti Muissa erissä.
        nav, crypto_adjust, rolling_24h = _NavAdjust(), 0.0, set()
    else:
        nav = _nav_lag_adjust(base, nav_lag, prices, now.used, d, ref_day, as_of)
        crypto_adjust, rolling_24h = _crypto_24h_adjust(base, transactions, now,
                                                        ref_day, as_of)
    nav_adjust = nav.adjust + crypto_adjust
    net_buys, income = _interval_trades(history_now, ref_day, as_of)

    last = history_now[-1]
    open_value = {k: pd.value for k, pd in last.positions.items()}
    ref_value = base.value
    by_key: dict[str, float] = {}
    for key in set(ref_value) | set(open_value) | set(net_buys) | set(income):
        by_key[key] = (open_value.get(key, 0.0) - ref_value.get(key, 0.0)
                       - net_buys.get(key, 0.0) + income.get(key, 0.0))

    # Kokonaismuutos samalla laskennalla kuin Tuottojaksot-taulukon "1 pv":
    # oma pääoma nyt − päivän R oma pääoma (rahastot edellisellä julkaistulla
    # arvollaan, kryptot 24 h takaa: + nav_adjust) − välin (R, as_of] talletukset.
    one_day = Performance(history_now, anchor=d, day_adjust=nav_adjust).period("1PV", "1 pv")
    total = one_day.profit_eur
    held = sum(by_key.values())
    # Kellonaika vain tämän kaupankäyntipäivän pörssikursseista: valuutta- ja
    # kryptokurssi tai rahaston eilinen arvo antaisi väärän kuvan.
    times = [q.time for q in now.used.values()
             if q.session_day == d and not kinds.round_the_clock(q.kind)]
    change = DayChange(
        day=d,
        ref_day=ref_day,
        total=total,
        holdings=held,
        other=total - held,
        flows=one_day.net_flow,
        closed_today=sum(v for k, v in by_key.items() if k not in open_value),
        ref_equity=one_day.start_equity,
        ref_market_value=(ref.market_value + nav_adjust) if ref else 0.0,
        by_key=by_key,
        live_count=len(now.used),
        quote_time=max(times) if times else None,
        nav_adjust=nav_adjust,
    )

    now_holdings = [
        _holding_now(h, now, now_prices, base, nav, by_key, net_buys,
                     rolling_24h, ref_day)
        for h in holdings
    ]
    return change, now_holdings, history_now


@dataclass
class _NowQuotes:
    """Omistusten nykyhinnat (:meth:`LivePricer.now`): ``price`` €/kpl (None
    = ei hintaa), ``used`` käytetyt päivänsisäiset kurssit, ``live_fx``
    omistukset, joilla on päivänsisäinen valuuttakurssi, ja ``anchors``
    kaupankäyntipäivän ehdokkaat (:func:`_trading_day`)."""
    price: dict[str, float | None] = field(default_factory=dict)
    used: dict[str, LiveQuote] = field(default_factory=dict)
    live_fx: set[str] = field(default_factory=set)
    anchors: list[date] = field(default_factory=list)


def _now_quotes(holdings: list[Holding], pricer: LivePricer, prices: PriceLookup,
                as_of: date, round_the_clock) -> _NowQuotes:
    now = _NowQuotes()
    for h in holdings:
        key = h.position.key
        px, q, fx = pricer.now(key)
        now.price[key] = px
        if fx:
            now.live_fx.add(key)
        if q is not None:
            now.used[key] = q
            if not kinds.round_the_clock(q.kind):
                now.anchors.append(q.session_day)
    exchange, _rtc = _close_days((h.position.key for h in holdings), prices, as_of,
                                 round_the_clock)
    if exchange is not None:
        now.anchors.append(exchange)
    return now


def _history_now(transactions: list[Transaction], prices: PriceLookup,
                 history: list[DaySnapshot], now: _NowQuotes,
                 as_of: date) -> tuple[Valuation, list[DaySnapshot]]:
    """Nykyhetken hinnat ja historia (ks. :func:`day_change`): ilman
    päivänsisäisiä hintoja päätöskurssien historia sellaisenaan."""
    if not (now.used or now.live_fx):
        return prices, history
    override = {k: v for k, v in now.price.items() if v is not None}
    live_from = {k: q.session_day for k, q in now.used.items()}
    now_prices = NowPrices(prices, override, live_from, as_of)
    # Ennen ensimmäistä päivänsisäistä päivää NowPrices antaa samat
    # kurssit kuin päätöskurssien historia, joten ne päivät otetaan siitä
    # sellaisenaan ja vain häntä lasketaan uudelleen. Häntä alkaa
    # LISTING_LAG_DAYS aiemmin: vasta listautuva paperi arvostetaan
    # ensimmäisellä tulevalla kurssilla (price_or_next), joka voi olla
    # tämän päivän live-kurssi — muuten vertailupäivän pääoma tulisi
    # historiasta (arvo 0 €) ja rivit live-kurssista.
    first_live = min([*live_from.values(), as_of])
    first = max(first_live - timedelta(days=LISTING_LAG_DAYS), history[0].day)
    kept = history[:(first - history[0].day).days]
    return now_prices, kept + build_history(transactions, now_prices, first, as_of,
                                            prefix=kept)


@dataclass
class _RefValues:
    """Vertailupäivän R positiot ja niiden vertailuarvot. Rahaston ja kryptan
    oikaisut (:func:`_nav_lag_adjust`, :func:`_crypto_24h_adjust`) päivittävät
    ``value``- ja ``unit``-arvoja."""
    positions: dict[str, PositionDay]
    #: Vertailuarvo € per omistus.
    value: dict[str, float]
    #: Vertailuhinta €/kpl (sama, josta ``value`` on laskettu), Omistukset-
    #: taulukon "instrumentin muutos €" -sarakkeelle: rahaston edellinen julkaistu
    #: arvo ja kryptolla 24 h takainen kurssi korvaavat päivän R päätöksen.
    unit: dict[str, float]

    @classmethod
    def of(cls, ref: DaySnapshot | None) -> _RefValues:
        positions = ref.positions if ref is not None else {}
        return cls(positions,
                   {k: pd.value for k, pd in positions.items()},
                   {k: pd.price for k, pd in positions.items() if pd.price is not None})


@dataclass
class _NavAdjust:
    """Viiveellä julkaistavien rahastojen oikaisu (ks. :func:`day_change`)."""
    #: Laskuihin otettu oikaisu yhteensä (lisätään päivän R pääomaan).
    adjust: float = 0.0
    #: Edellisen julkaistun arvon päivä per rahasto.
    change_from: dict[str, date] = field(default_factory=dict)
    #: Odotettua arvoa vanhemmat: rivillä näytettävä viimeisin oma muutos ja
    #: sen lähtöarvo. Ne eivät tule laskuihin (oikaisu, jota ei tehty).
    shown_only: dict[str, tuple[float, float]] = field(default_factory=dict)


def _nav_lag_adjust(base: _RefValues, nav_lag, prices: PriceLookup, used: dict,
                    d: date, ref_day: date, as_of: date) -> _NavAdjust:
    """Viiveellä julkaistavat rahastoarvot: vertailukohta on edellinen
    julkaistu arvo, ei arvo päivän R kohdalla (ks. :func:`_nav_reference`)."""
    out = _NavAdjust()
    expected_nav = last_weekday(d - timedelta(days=1))
    for key in nav_lag or ():
        pd = base.positions.get(key)
        if pd is None:
            continue
        found = _nav_reference(prices, key, used.get(key), as_of, ref_day)
        if found is None:
            continue
        latest, before, px = found
        # Vain arvopäivänä ``before`` jo omistetut osuudet: myöhemmin ostetut
        # (tai siirretyt) hankittiin myöhemmällä arvolla, eikä niille kuulu
        # muutos edellisestä julkaistusta arvosta. Ne pysyvät päivän R
        # arvossa kuten muillakin omistuksilla.
        held = held_before(pd.qty, pd.lots, before + timedelta(days=1))
        if held <= EPS:
            continue
        ref_px = base.value[key] / pd.qty if pd.qty > EPS else 0.0
        adjust = held * (px - ref_px)
        out.change_from[key] = before
        base.unit[key] = px
        if latest < expected_nav:
            out.shown_only[key] = (-adjust, held * px)
            continue
        out.adjust += adjust
        base.value[key] += adjust
    return out


def _crypto_24h_adjust(base: _RefValues, transactions: list[Transaction],
                       now: _NowQuotes, ref_day: date,
                       as_of: date) -> tuple[float, set[str]]:
    """Kryptojen 24 h oikaisu yhteensä ja oikaistut omistukset.

    Kryptot: liukuva 24 h muutos suoraan 24 h takaa, ei päivästä R::

        ΔH = q_nyt · p_nyt − q_W · p_24h − K_W

    missä W on 24 h takaisen hetken päivä, q_W määrä ennen W:n kauppoja,
    p_24h kurssi 24 h ennen live-kurssin aikaa ja K_W nettoostot
    kauppahinnoin päivästä W alkaen (ostot kuluineen, myynnit saadulla
    summalla). Kauppojen kellonaikaa ei tiedetä, joten W:n päivän kaupat
    lasketaan ikkunaan. Rahaton siirto ei muuta q_W:tä (arvostuu 24 h
    takaiseen kurssiin).

    Yleinen kaava (:func:`day_change`) on ΔH = q_nyt · p_nyt − ref_value − K,
    jossa K on päivän R jälkeiset nettoostot. Kryptolle asetetaan siksi
    ref_value = q_W · p_24h + K_W − K, ja erotus menee nav_adjustiin
    rahastojen tapaan, jotta rivi, kortti ja "1 pv" -jakso pysyvät samoina.
    Arkena W = R; viikonloppuna ja maanantaiaamuna R (torstai/sunnuntai) on
    ennen W:tä, ja silloin välin kaupat kuuluvat lähtöpositioon."""
    total = 0.0
    rolling_24h: set[str] = set()
    for key, q in now.used.items():
        px_now = now.price.get(key)
        if (q.kind != kinds.CRYPTO or q.prev_24h is None
                or not px_now or q.price <= 0):
            continue
        pd = base.positions.get(key)
        qty_ref = pd.qty if pd is not None else 0.0
        # 24 h takainen kurssi euroina: sama suhde kuin noteerausvaluutassa.
        ref_px = q.prev_24h / q.price * px_now
        target = _crypto_ref_24h(
            transactions, key, qty_ref,
            ref_px=ref_px,
            window=(q.time - timedelta(hours=24)).astimezone().date(),
            ref_day=ref_day, as_of=as_of)
        if target is None:
            continue
        total += target - base.value.get(key, 0.0)
        base.value[key] = target
        base.unit[key] = ref_px
        rolling_24h.add(key)
    return total, rolling_24h


def _interval_trades(history_now: list[DaySnapshot], ref_day: date,
                     as_of: date) -> tuple[dict[str, float], dict[str, float]]:
    """Välin (R, as_of] nettoostot K ja nettosingot D per omistus (vaihdot
    mukaan lukien, ks. replay) nykyhetken historiasta."""
    net_buys: dict[str, float] = defaultdict(float)
    income: dict[str, float] = defaultdict(float)
    for snap in history_now:
        if not ref_day < snap.day <= as_of:
            continue
        for key, tr in snap.trades.items():
            net_buys[key] += tr.net_buys
            income[key] += tr.income
    return net_buys, income


def _holding_now(h: Holding, now: _NowQuotes, now_prices: Valuation,
                 base: _RefValues, nav: _NavAdjust, by_key: dict[str, float],
                 net_buys: dict[str, float], rolling_24h: set[str],
                 ref_day: date) -> Holding:
    """Omistusrivi nykyhinnalla ja päivän muutoksella."""
    key = h.position.key
    own = nav.shown_only.get(key)
    if own is not None:
        # Vain rahaston oma muutos: by_key sisältää myös tämän päivän
        # valuuttaliikkeen ja ostot, jotka eivät kuulu viimeisimpään muutokseen.
        shown, start = own
    else:
        shown = by_key.get(key, 0.0)
        start = base.value.get(key, 0.0) + max(0.0, net_buys.get(key, 0.0))
    q = now.used.get(key)
    px_now = now.price.get(key)
    px_ref = base.unit.get(key)
    if px_ref is None:                    # tänään hankittu: päivän R hinta, jos on
        px_ref = now_prices.price(key, ref_day)
    return replace(
        h,
        price=px_now,
        unit_change=(px_now - px_ref) if px_now is not None and px_ref is not None else 0.0,
        day_change=shown,
        day_change_pct=shown / start if start > EPS else 0.0,
        quote_time=q.time if q is not None else None,
        live_fx=key in now.live_fx,
        change_from=nav.change_from.get(key),
        change_counted=key not in nav.shown_only,
        change_24h=key in rolling_24h,
    )


#: Tapahtumalajit, joiden arvopaperi tarvitsee instrumenttirekisterin rivin.
_INSTRUMENT_KINDS = (Kind.BUY, Kind.SELL, Kind.DIVIDEND, Kind.SEC_IN, Kind.SEC_OUT)


def ensure_instruments(transactions: list[Transaction], registry: Registry) -> None:
    """Varmista, että jokaisella tapahtuman instrumentilla on rekisteririvi —
    myös pelkällä arvopaperisiirrolla (AP PANO) salkkuun tulleella. Yksi
    toteutus latauksen alkuun (hintalähteen haku, kurssitarve) ja
    :func:`build_state`ille, jotta ne eivät näe eri instrumentteja."""
    for tx in transactions:
        if tx.key and tx.kind in _INSTRUMENT_KINDS:
            registry.ensure(tx.key, tx.security, tx.currency)


def build_state(
    transactions: list[Transaction],
    registry: Registry,
    store: PriceStore,
    start: date,
    as_of: date,
    base_currency: str = "EUR",
    quotes: dict | None = None,
    expected_close: date | None = None,
    prices: PriceLookup | None = None,
    nav_lag: set[str] | None = None,
    round_the_clock: set[str] | None = None,
) -> PortfolioState:
    """Kokoa koko salkun tilannekuva.

    ``nav_lag``: instrumentit (avaimet), joiden arvo julkaistaan viiveellä
    (rahastot) — niiden päivän muutos on viimeisin muutos (ks.
    :func:`day_change`). ``round_the_clock``: kryptot (avaimet), joiden
    kurssipäivä ei määrää kaupankäyntipäivää (ks. :func:`day_change`).

    ``prices``: valmiiksi rakennettu :class:`PriceLookup` (palvelukerros
    käyttää samaa myös vertailuindekseihin ja osinkoihin). Kutsuja on
    silloin jo ajanut :func:`ensure_instruments`in samoille tapahtumille
    ennen sen rakentamista; oletuksena tämä tekee molemmat.

    ``quotes``: päivänsisäiset kurssit (Yahoo-tunnus -> LiveQuote). Ne
    vaikuttavat vain nykyhetkeen (omistusten hinnat, ``state.now``,
    ``state.history_now``, ``state.day``), eivät päätöskurssien historiaan
    eivätkä ``price_asof``iin. ``expected_close``: viimeisin odotettu
    päätöskurssipäivä (kaupankäyntipäivä, jos omistuksilla ei ole
    markkinadataa)."""
    if prices is None:
        ensure_instruments(transactions, registry)
        prices = PriceLookup(registry, store, transactions, base_currency)

    # Sama kirjanpito kuin aikasarjassa (hinnoin, jotta tilille siirretyn
    # arvopaperin hankintameno on sen siirtopäivän arvo samoin kuin
    # nettotalletuksissa) — avoin tuotto ja tuotto eivät voi eriytyä. Kun
    # start > as_of, historia on tyhjä, mutta kirjanpito on silti päivään
    # as_of asti (replay kirjaa ennen aloituspäivää sattuneet tapahtumat).
    history, ledger = replay(transactions, prices, start, as_of)

    warnings = _ledger_warnings(transactions, ledger, as_of)
    positions = sorted(ledger.open_positions(), key=lambda x: x.name.casefold())
    holdings, derived_asof, missing = _holdings_at(positions, registry, prices, as_of)
    warnings.extend(missing)
    rtc = round_the_clock or frozenset()
    market_asof, rtc_asof = _close_days((p.key for p in positions), prices, as_of, rtc)
    price_asof = market_asof or rtc_asof or derived_asof

    pricer = LivePricer(prices, registry, quotes or {}, as_of)
    day: DayChange | None = None
    history_now = history
    if history:
        day, holdings, history_now = day_change(transactions, prices, pricer, history,
                                                as_of, holdings, expected_close,
                                                nav_lag or frozenset(), rtc)
    warnings.extend(dict.fromkeys(pricer.rejected))

    saldo = _saldo_warning(transactions, as_of)
    if saldo:
        warnings.append(saldo)

    return PortfolioState(
        as_of=as_of,
        holdings=holdings,
        closed=sorted(ledger.closed_positions(), key=lambda x: x.name.casefold()),
        cash=ledger.cash,
        reserved=ledger.reserved,
        history=history,
        sales=ledger.sales,
        dividend_events=ledger.dividend_events,
        transfer_events=ledger.transfer_events,
        transfer_flows=ledger.transfer_flows,
        transactions=[t for t in transactions if t.date <= as_of],
        warnings=warnings,
        price_asof=price_asof,
        day=day,
        now=history_now[-1] if history_now else None,
        history_now=history_now,
    )


def _ledger_warnings(transactions: list[Transaction], ledger: Ledger,
                     as_of: date) -> list[str]:
    """Kirjanpidon laatuvaroitukset päivään ``as_of`` asti: kohdistamattomat
    osingot, parittomat vaihdot, ylimyynnit, siirtojen huomautukset ja
    tunnistamattomat tapahtumatyypit (ks. :func:`build_state`)."""
    warnings: list[str] = []
    # Osinko- tai veroriviä ilman arvopaperia ei voi kohdistaa yhtiölle, joten
    # se puuttuu Osingot-taulukoista ja "Osingot (brutto)" -summasta, vaikka
    # raha on mukana kassassa ja tuotossa. Sanotaan se ääneen: hiljainen ero
    # kahden luvun välillä olisi juuri se, mitä tästä ohjelmasta ei haluta.
    orphan = [t for t in transactions
              if t.kind in (Kind.DIVIDEND, Kind.TAX) and not t.key and t.date <= as_of]
    if orphan:
        warnings.append(
            f"{len(orphan)} osinko-/verorivillä ei ole arvopaperia "
            f"({sum(t.amount for t in orphan):.2f} €) — mukana tuotossa, mutta "
            f"ei osinkoerittelyssä."
        )
    for msg in ledger.unmatched_exchanges():
        warnings.append(f"Arvopaperin vaihto ilman paria: {msg}.")
    warnings.extend(ledger.shortfalls)
    warnings.extend(ledger.transfer_notes)
    # Tunnistamaton tapahtumatyyppi ei muuta positioita, mutta sen summa on
    # kassassa ja siten tuotossa (ei talletuksena). Esim. splitti ("SPLIT…")
    # kuuluu tänne, kunnes sen rivimuoto on nähty oikeassa viennissä:
    # kappalemäärä jäisi muuttumatta, vaikka kurssi on jo jaettu.
    unknown = [t for t in transactions if t.kind is Kind.OTHER and t.date <= as_of]
    if unknown:
        types = ", ".join(sorted({t.raw_type or "(tyhjä)" for t in unknown}))
        warnings.append(
            f"{len(unknown)} tapahtumariviä tunnistamattomalla tyypillä ({types}) "
            f"— eivät muuta positioita; summa {sum(t.amount for t in unknown):.2f} € "
            f"on mukana kassassa ja tuotossa. Rivit näkyvät kohdassa "
            f"Tunnistamattomat vientirivit."
        )
    return warnings


def _holdings_at(positions, registry: Registry, prices: PriceLookup, as_of: date,
                 ) -> tuple[list[Holding], date | None, list[str]]:
    """Avointen positioiden omistusrivit päätöskurssein päivänä ``as_of``.

    Palauttaa (omistukset, uusin kurssipäivä omistuksista, varoitukset
    kurssittomista). Uusin kurssipäivä voi olla omien kauppojen päivä
    (johdettu hinta); se kelpaa "päätöskurssit"-päiväksi vain, jos millään
    omistuksella ei ole markkinadataa: tänään kirjattu rahasto-osto siirtäisi
    sen muuten tähän päivään (ks. :func:`_close_days`)."""
    holdings: list[Holding] = []
    warnings: list[str] = []
    derived_asof: date | None = None
    for p in positions:
        inst = registry.get(p.key)
        px = prices.price(p.key, as_of)
        pd = prices.price_date(p.key, as_of)
        if pd and (derived_asof is None or pd > derived_asof):
            derived_asof = pd
        if px is None:
            warnings.append(f"{p.name}: kurssia ei löytynyt — arvo 0 €")
        holdings.append(
            Holding(
                position=p,
                price=px,
                price_date=pd,
                estimated=prices.is_estimated(p.key, as_of),
                approximate=bool(inst and inst.approximate),
                ticker=inst.ticker if inst else None,
            )
        )
    return holdings, derived_asof, warnings


#: Nordnetin saldon täsmäytyksen sallittu ero (€): yli 2 sentin ero varoittaa
#: (pienempi on pyöristystä riveittäin).
_SALDO_TOLERANCE = 0.02


def _saldo_warning(transactions: list[Transaction], as_of: date) -> str | None:
    """Täsmäytys Nordnetin omaa saldoa vastaan; varoitus, jos ero on yli 2 senttiä.

    Käsin syötetyt rivit jätetään pois, koska vienti ei tunne niitä — muuten
    oma kirjaus näyttäisi virheeltä.

    Saldo on juokseva summa Nordnetin kirjausjärjestyksessä eli
    tapahtumatunnuksen (Id) mukaan, ei kauppapäivän: osinkorivi on päivätty
    irtoamispäivälle, mutta sen Id ja saldo ovat vasta maksupäivältä.
    Kauppapäivän järjestyksessä toistettuna viimeinen saldollinen rivi
    (osinko) sisältäisi saldossaan myöhemmin päivättyjä kauppoja, joita
    toisto ei vielä ole kirjannut — ja varoitus olisi aiheeton. Siksi
    verrataan kaikkien viimeistä saldollista riviä edeltävien (Id:n mukaan)
    vientirivien summaa, kauppapäivästä riippumatta: juuri ne ovat mukana
    Nordnetin saldossa."""
    exported = sorted((t for t in transactions if not t.manual), key=_booking_order)
    last_index = next((i for i in range(len(exported) - 1, -1, -1)
                       if exported[i].has_saldo
                       and exported[i].date <= as_of), None)
    if last_index is None:
        return None
    last_with_saldo = exported[last_index]
    replayed = sum(t.amount for t in exported[: last_index + 1])
    if abs(replayed - last_with_saldo.saldo) > _SALDO_TOLERANCE:
        return (f"Viennistä laskettu kassa {replayed:.2f} € poikkeaa viennin "
                f"omasta saldosta {last_with_saldo.saldo:.2f} €")
    return None
