"""Tietomallit: tapahtuma, positio, salkun tilannekuva.

Nämä ovat puhtaita dataluokkia ilman riippuvuuksia muualle — laskentalogiikka
on :mod:`salkku.engine`-moduulissa ja UI vain lukee näitä.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import NamedTuple

# Ei StrEnum: sen str() ja muotoilu antaisivat arvon ("BUY") eikä "Kind.BUY".
#: Määrien vertailun toleranssi (kpl): tätä pienempi määrä on nolla.
EPS = 1e-9
#: Puoli senttiä (€): tätä pienempi euromäärä on pyöristysnollaa (esim.
#: rahaton rivi, piilotettava yhteenvetorivi).
CENT = 0.005


class Kind(str, Enum):  # noqa: UP042
    """Tapahtuman normalisoitu laji.

    Nordnetin ``Tapahtumatyyppi`` on vapaamuotoinen ja kieliriippuvainen, joten
    se käännetään heti tuonnissa näihin lajeihin.
    """

    BUY = "BUY"                 # OSTO
    SELL = "SELL"               # MYYNTI
    DIVIDEND = "DIVIDEND"       # OSINKO
    TAX = "TAX"                 # ENNAKKOPIDÄTYS
    INTEREST = "INTEREST"       # LAINAKORKO (luoton korko)
    FEE = "FEE"                 # MAKSU (esim. palvelumaksu)
    VAT = "VAT"                 # ALV
    REBATE = "REBATE"           # HYVITYS
    DEPOSIT = "DEPOSIT"         # ulkoinen talletus
    WITHDRAWAL = "WITHDRAWAL"   # ulkoinen nosto
    INTERNAL = "INTERNAL"       # merkintäsitoumuksen varaus/palautus, ei ulkoista rahaa
    SEC_IN = "SEC_IN"           # arvopaperi sisään ilman rahaliikennettä
    SEC_OUT = "SEC_OUT"         # arvopaperi ulos ilman rahaliikennettä
    OTHER = "OTHER"

    @property
    def is_external_flow(self) -> bool:
        """Muuttaako tapahtuma omaa pääomaa *ilman* että kyse on tuotosta."""
        return self in (Kind.DEPOSIT, Kind.WITHDRAWAL)


@dataclass(frozen=True)
class Transaction:
    """Yksi rivi Nordnetin tapahtumaviennistä."""

    row_id: str
    date: date               # kauppapäivä (positioiden ja kassan ajoitus)
    booked: date             # kirjauspäivä
    kind: Kind
    raw_type: str
    security: str
    isin: str
    qty: float
    price: float
    fees: float
    amount: float            # vaikutus kassaan, etumerkillinen
    total_qty: float         # Nordnetin oma kokonaismäärä (täsmäytykseen)
    saldo: float             # Nordnetin oma saldo (täsmäytykseen)
    text: str
    #: Arvopaperin (ja siten ``price``-kentän) valuutta. ``Summa`` on aina
    #: tilivaluutassa (EUR), mutta ``Kurssi`` voi olla ulkomaan valuutassa.
    currency: str = "EUR"
    #: Nordnetin Vaihtokurssi kaupan hetkellä: 1 yksikkö ``currency`` = näin
    #: monta euroa. 0 jos ei tiedossa (kotimaan kauppa tai vanha vientimuoto).
    fx_rate: float = 0.0
    #: True jos rivi on käsin syötetty (ei tapahtumaviennistä).
    manual: bool = False
    #: True jos ``SEC_IN``/``SEC_OUT`` on arvopaperin vaihdon puolikas (esim.
    #: bonusosakkeiden yhdistely pääsarjaan): pari tunnistetaan samasta
    #: päivästä ja tekstistä, ja hankintameno siirtyy (ks.
    #: :meth:`salkku.ledger.Ledger.apply`). Välittäjäkohtainen tunnistus on
    #: tuontimoduulissa, ei laskennassa.
    exchange: bool = False
    #: Viennin ``Mitätöintipäivä``, jos Nordnet on mitätöinyt tapahtuman.
    #: Laskenta ei käsittele sitä (rivi on mukana sellaisenaan); rivi näytetään
    #: tunnistamattomana (:func:`salkku.nordnet.find_unrecognized`).
    cancelled: date | None = None
    #: Viennin Saldo-solu ei ollut tyhjä eikä rivi ole rahaton
    #: arvopaperisiirto (``SEC_IN``/``SEC_OUT`` ja Summa 0: Nordnet kirjoittaa
    #: niihin saldoksi 0 tilin kassasta riippumatta). Tyhjä ja 0 luetaan
    #: molemmat nollaksi; tällä erotetaan aito 0,00 € saldo (tili tyhjennetty)
    #: puuttuvasta täsmäytyksessä (:func:`salkku.engine.build_state`).
    saldo_known: bool = False

    @property
    def key(self) -> str:
        """Instrumentin tunniste: ISIN jos on, muuten nimi."""
        return self.isin or self.security

    @property
    def has_saldo(self) -> bool:
        """Onko rivillä täsmäytykseen kelpaava saldo: nollasta poikkeava, tai
        tiedossa oleva nolla (:attr:`saldo_known`)."""
        return bool(self.saldo) or self.saldo_known


def tx_sort_key(t: Transaction) -> tuple:
    """Tapahtumien vakiojärjestys: päivä, sitten tapahtumatunnus.

    Nordnetin ``Id`` on numero, joten se on verrattava numerona eikä
    merkkijonona — muuten 9- ja 10-numeroiset tunnukset menisivät samana
    päivänä väärään järjestykseen (``"999999999" > "1000000000"``). Saman
    päivän järjestys ratkaisee FIFO-erien kulutuksen, joten tällä on väliä.

    Omat kirjaukset (``journal.py`` antaa etuliitteen ``M``) eivät ole numeroita
    ja tulevat tarkoituksella saman päivän vientirivien jälkeen: vienti on
    ensisijainen lähde, käsin kirjattu täydentää sitä.
    """
    return (t.date, 0, int(t.row_id), "") if t.row_id.isdigit() else (t.date, 1, 0, t.row_id)


def held_after(held: float, t: Transaction) -> float:
    """Omistettu kappalemäärä tapahtuman ``t`` jälkeen, kun sitä ennen oli
    ``held``: osto ja arvopaperi sisään kasvattavat, myynti ja arvopaperi
    ulos vähentävät, muut lajit eivät muuta.

    Sama sääntö kuin :class:`salkku.ledger.Ledger`issä: enemmän kuin
    omistetaan vievä tapahtuma (puuttuva osto) jättää määrän nollaan, ei
    miinukselle, ja pyöristysjäännös on nolla. Yksi toteutus kaikille, jotka
    toistavat määrää ilman Ledgeriä (omistusnäkymän jaksot ja omistusjakso,
    kurssihaun tarve), jotta ne eivät eriydy laskennasta."""
    if t.kind in (Kind.BUY, Kind.SEC_IN):
        return held + t.qty
    if t.kind in (Kind.SELL, Kind.SEC_OUT):
        held = max(0.0, held - t.qty)
        return held if held > EPS else 0.0
    return held


@dataclass
class Lot:
    """Yksi FIFO-hankintaerä: osto, josta osa tai kaikki voi olla vielä
    jäljellä. Myynnit kuluttavat aina vanhinta jäljellä olevaa erää.

    ``unit_cost`` sisältää juuri tämän ostotapahtuman kulut (Nordnetin
    ``Summa`` on jo nettona, ks. :mod:`salkku.engine`in docstring) — ei koko
    position kulujen keskiarvoa. Tämä vastaa verottajan hankintameno-
    periaatetta: hankintameno = ostohinta + ko. oston kulut, erä kerrallaan.
    Myyntikulut taas eivät kohdistu erään vaan koko myyntitapahtumaan — ne
    ovat jo mukana SELL-tapahtuman ``amount``issa nettona (luovutushinta =
    myyntihinta − myyntikulut), joten realisoitunut tulos vähentää ne
    kertaalleen koko kaupasta, ei per erä (ks. ``Ledger.apply``)."""

    date: date
    qty: float
    unit_cost: float   # €/kpl, sisältää tämän ostoerän kulut
    #: Erän jäljellä oleville kappaleille maksetut osingot (brutto, €).
    #: Myynti vie myydyn osuuden osingot mukanaan, joten Omistukset-rivin
    #: osingot koskevat vain nykyisiä osakkeita (ks. Position.lot_dividends).
    dividends: float = 0.0
    #: Oston kulut kappaletta kohti (€/kpl, sisältyy ``unit_cost``iin).
    #: Siirretyllä erällä 0 (kuluja ei tiedetä erikseen).
    unit_fee: float = 0.0


def held_before(qty: float, lots: Iterable[tuple[date, float]], day: date) -> float:
    """Nykyisistä ``qty`` kappaleesta ne, jotka oli hankittu ennen päivää
    ``day`` (erät ``(hankintapäivä, kpl)``): ``qty`` − päivänä ``day`` tai
    myöhemmin hankitut erät, rajattuna välille 0…``qty``.

    Raja annetaan aina päivänä, jota ennen hankitut lasketaan:

    * osinkoon oikeutetut = hankittu ennen irtoamispäivää
      (:func:`salkku.dividends.forward_estimates`; sama sääntö kuin
      :meth:`salkku.ledger.Ledger._attach_dividend`in eräkohdistuksessa),
    * arvopäivän päättyessä omistetut = hankittu ennen seuraavaa päivää
      (:func:`salkku.engine._nav_lag_adjust`).

    Vähennyslasku eikä ennen hankittujen erien summa, jotta ilman eriä
    rakennettu positio saa koko määrän."""
    later = sum(n for lot_day, n in lots if lot_day >= day)
    return min(max(qty - later, 0.0), qty)


@dataclass(frozen=True)
class Sale:
    """Yksi myynti ja sen FIFO-tulos (ks. ``Ledger.apply``, SELL).

    ``proceeds`` on luovutushinta myyntikulujen jälkeen (viennin Summa),
    ``fees`` myyntikulut (viennin Kulut, euroina myös ulkomaisissa kaupoissa),
    ``cost`` myytyjen erien hankintameno kuluineen. Saman avaimen
    ``realized``ien summa on ``Position.realized``."""

    key: str
    date: date
    qty: float
    proceeds: float
    cost: float
    fees: float = 0.0

    @property
    def gross(self) -> float:
        """Myyntihinta ennen kuluja."""
        return self.proceeds + self.fees

    @property
    def realized(self) -> float:
        return self.proceeds - self.cost


@dataclass
class Position:
    """Avoin (tai suljettu) positio.

    ``cost``/``avg_price`` on keskihankintahintamenetelmällä laskettu
    informatiivinen keskiostohinta (näytetään Omistukset-taulukon
    "Keski-hinta €" -sarakkeessa). Realisoitunut ja realisoimaton tuotto
    sen sijaan lasketaan ``lots``in FIFO-järjestyksessä (ks. ``fifo_cost``
    ja :meth:`salkku.ledger.Ledger._consume_fifo`) — nämä kaksi tapaa
    antavat samat luvut vain jos positiolla on ollut yksi hankintaerä."""

    key: str
    name: str
    isin: str
    qty: float = 0.0
    #: Jäljellä olevan määrän keskihankinta-arvo kuluineen (ks. luokan
    #: docstring — ei käytetä enää tuottolaskennassa, vain avg_price:hen).
    cost: float = 0.0
    realized: float = 0.0
    #: Kaikki tälle arvopaperille koskaan maksetut osingot, myös jo myytyjen
    #: osakkeiden — suljetut positiot ja salkun summat. Nykyisen omistuksen
    #: osingot ovat :attr:`lot_dividends`.
    dividends: float = 0.0
    taxes: float = 0.0
    first_buy: date | None = None
    last_trade: date | None = None
    #: FIFO-hankintaerät, vanhin ensin. Summa vastaa aina ``qty``:tä.
    lots: list[Lot] = field(default_factory=list)

    @property
    def lot_dividends(self) -> float:
        """Nykyisille osakkeille (jäljellä oleville erille) maksetut osingot.

        Ei sisällä aiempien, jo myytyjen erien osinkoja — esim. vuosia
        sitten suljetun ja myöhemmin uudelleen avatun position vanhat
        osingot eivät kuulu nykyisen omistuksen kokonaistuottoon (niiden
        myyntivoittokaan ei kuulu)."""
        return sum(lot.dividends for lot in self.lots)

    @property
    def avg_price(self) -> float:
        """Keskihankintahinta kuluineen, €/kpl. Informatiivinen — ei
        realisoidun/realisoimattoman tuoton peruste, ks. ``fifo_cost``."""
        return self.cost / self.qty if self.qty else 0.0

    @property
    def fifo_cost(self) -> float:
        """Jäljellä olevan määrän FIFO-hankinta-arvo kuluineen — tätä
        käytetään realisoimattoman tuoton laskentaan (ks. luokan docstring)."""
        return sum(lot.qty * lot.unit_cost for lot in self.lots)

    @property
    def is_open(self) -> bool:
        return abs(self.qty) > EPS


@dataclass
class Holding:
    """Positio + markkinahinta = näkymärivi."""

    position: Position
    #: Nykyinen kurssi euroina: päivänsisäinen ("live"), kun sellainen on
    #: saatu, muuten viimeisin päätöskurssi (ks. :func:`salkku.engine.day_change`).
    price: float | None = None
    #: Viimeisimmän *päätös*kurssin päivä (markkinadata tai oma kauppa).
    price_date: date | None = None
    estimated: bool = False   # hinta johdettu kaupoista, ei markkinadataa
    approximate: bool = False # korvaava tunnus (eri pörssi / eri sarja)
    ticker: str | None = None
    #: Päivän muutos euroina edellisen kaupankäyntipäivän päätöksestä
    #: (:attr:`DayChange.ref_day`); tänään ostetuilla ostohinnasta. Laskuihin
    #: tulevien rivien (``change_counted``) arvo on :attr:`DayChange.by_key`ssä;
    #: odottavan rahaston rivi näyttää vain sen viimeisimmän oman muutoksen.
    day_change: float = 0.0
    day_change_pct: float = 0.0
    #: Instrumentin hinnanmuutos euroina yhtä kappaletta kohti samalta jaksolta
    #: kuin ``day_change`` (rahasto: edellinen julkaistu arvo, krypto: 24 h,
    #: muut: edellisen päivän päätös). Ei sisällä määrän muutosta eikä osinkoa.
    unit_change: float = 0.0
    #: Päivänsisäisen kurssin aika (UTC), None = päätöskurssi.
    quote_time: datetime | None = None
    #: Ulkomainen arvopaperi euroiksi päivänsisäisellä valuuttakurssilla
    #: (hinta ei siis ole sellaisenaan päätöskurssi × päätöksen valuuttakurssi).
    live_fx: bool = False
    #: Rahasto: päivä, jonka julkaistusta arvosta päivän muutos mitataan
    #: (viimeisin muutos, ks. :func:`salkku.engine.day_change`). None = muutos
    #: edellisen päivän päätöksestä kuten muillakin.
    change_from: date | None = None
    #: False: rahaston odotettu arvo puuttuu, joten rivin ``day_change`` on
    #: vain näytettävä viimeisin muutos — se ei ole mukana Päivän muutos
    #: -kortissa eikä "1 pv" -jaksossa (niissä rahaston muutos on nolla).
    change_counted: bool = True
    #: Krypto: ``day_change`` on liukuva 24 h muutos (ei edellisen päivän
    #: päätöksestä).
    change_24h: bool = False

    @property
    def uncertain(self) -> bool:
        return self.estimated or self.approximate

    @property
    def market_value(self) -> float:
        return self.position.qty * (self.price or 0.0)

    @property
    def gain(self) -> float:
        return self.market_value - self.position.fifo_cost

    @property
    def gain_pct(self) -> float:
        c = self.position.fifo_cost
        return self.gain / c if c else 0.0

    @property
    def live(self) -> bool:
        return self.quote_time is not None

    @property
    def total_return(self) -> float:
        """Kokonaistuotto: arvonmuutos + nykyisille osakkeille saadut osingot
        (brutto). Molemmat koskevat samoja eriä."""
        return self.gain + self.position.lot_dividends


class PositionDay(NamedTuple):
    """Avoimen position tila päivän lopussa (:attr:`DaySnapshot.positions`)."""

    qty: float
    #: Arvostuskurssi euroina (:func:`salkku.prices.price_or_next`), None =
    #: ei kurssia (arvo 0 €).
    price: float | None
    value: float
    #: FIFO-erät (hankintapäivä, kpl) — rahaston päivän muutos tarvitsee
    #: tiedon, mitkä osuudet omistettiin jo edellisen julkaistun arvon päivänä.
    lots: tuple[tuple[date, float], ...]


class DayTrades(NamedTuple):
    """Instrumentin päivän kaupat (:attr:`DaySnapshot.trades`), samoin säännöin
    kuin salkku-%:ssa: ``bought`` = ostot ja sisään tullut arvo, ``sold`` =
    myynnit ja ulos lähtenyt arvo (molemmat ≥ 0 €), ``dividends`` = osingot
    brutto, ``tax`` = niiden ennakonpidätykset (≤ 0 €)."""

    bought: float = 0.0
    sold: float = 0.0
    dividends: float = 0.0
    tax: float = 0.0

    @property
    def net_buys(self) -> float:
        """Nettoostot ``K``."""
        return self.bought - self.sold

    @property
    def income(self) -> float:
        """Nettosingot ``D``."""
        return self.dividends + self.tax


@dataclass
class DaySnapshot:
    """Salkun tila yhtenä päivänä — aikasarjan alkio."""

    day: date
    market_value: float
    cash: float
    external_flow: float      # päivän nettotalletukset (+) / nostot (-)
    cum_external: float       # kumulatiiviset nettotalletukset alusta
    twr_index: float = 1.0    # aikapainotettu tuottoindeksi, alussa 1.0
    #: Listautumisannin merkintämaksu, joka on hetkellisesti pois tililtä
    #: mutta yhä omaa varallisuutta (palautuu tai muuttuu osakkeiksi).
    reserved: float = 0.0
    #: Pelkkien arvopapereiden aikapainotettu tuottoindeksi ("salkku %"):
    #: ei kassaa, luottoa eikä korkoja — siis ilman vipua (ks.
    #: :func:`salkku.engine.build_history`). Alussa 1.0.
    holdings_index: float = 1.0
    #: Avoimien positioiden FIFO-hankinta-arvo päivän lopussa (sama luku kuin
    #: :attr:`PortfolioState.cost_basis` sinä päivänä). Tästä saadaan
    #: realisoitumattoman tuoton muutos jaksolla (:attr:`unrealized`).
    cost_basis: float = 0.0
    #: Avoimet positiot päivän lopussa: avain -> :class:`PositionDay`.
    #: Markkina-arvo on niiden arvojen summa.
    positions: dict[str, PositionDay] = field(default_factory=dict, repr=False)
    #: Päivän kaupat instrumenteittain (avain -> :class:`DayTrades`), samoin
    #: säännöin kuin salkku-%:ssa; arvopaperin vaihdossa vanhan omistuksen
    #: arvo siirtyy uudelle (ks. :func:`salkku.engine.build_history`). Päivän
    #: muutos (:func:`salkku.engine.day_change`) ja omistusnäkymän jaksotuotto
    #: (:func:`salkku.holding.period_rows`) ovat näiden ja kahden päivän
    #: :attr:`positions`in erotus.
    trades: dict[str, DayTrades] = field(default_factory=dict, repr=False)

    @property
    def unrealized(self) -> float:
        """Realisoitumaton tuotto päivän lopussa."""
        return self.market_value - self.cost_basis

    @property
    def equity(self) -> float:
        """Oma pääoma = markkina-arvo + kassa + merkintävaraukset."""
        return self.market_value + self.cash + self.reserved

    @property
    def credit(self) -> float:
        """Käytetty luotto positiivisena lukuna (0 jos kassa on plussalla)."""
        return -self.cash if self.cash < 0 else 0.0

    @property
    def profit(self) -> float:
        """Euromääräinen kertynyt tuotto = oma pääoma − nettotalletukset."""
        return self.equity - self.cum_external


@dataclass
class DayChange:
    """Päivän muutos: viimeisimmän kaupankäyntipäivän ``day`` tilanne nyt
    verrattuna edellisen päivän ``ref_day`` päätökseen.

    ``total`` = oman pääoman muutos − päivän nettotalletukset, eli sama luku
    kuin Tuottojaksot-taulukon "1 pv" -rivi. Se jakautuu omistusten
    muutokseen (``holdings``, rivikohtaisesti ``by_key``) ja muuhun
    (``other``: korot, palvelumaksut ja muut kassatapahtumat)."""

    day: date
    ref_day: date
    total: float = 0.0
    holdings: float = 0.0
    other: float = 0.0
    #: Nettotalletukset välillä (ref_day, as_of].
    flows: float = 0.0
    #: Tänään kokonaan myytyjen omistusten osuus ``holdings``ista (niillä ei
    #: ole enää riviä Omistukset-taulukossa).
    closed_today: float = 0.0
    ref_equity: float = 0.0
    ref_market_value: float = 0.0
    by_key: dict[str, float] = field(default_factory=dict)
    #: Montako omistusta arvostettiin päivänsisäisellä kurssilla.
    live_count: int = 0
    #: Uusimman kaupankäyntipäivän ``day`` päivänsisäisen kurssin aika (UTC);
    #: valuutta- ja kryptokurssit eivät kelpaa.
    quote_time: datetime | None = None
    #: Rahastojen vertailukohdan oikaisu euroina: edellinen julkaistu arvo
    #: miinus arvo päivän ``ref_day`` päätöksessä (ks.
    #: :func:`salkku.engine.day_change`). Sisältyy jo ``ref_equity``iin ja
    #: ``ref_market_value``en; :class:`salkku.performance.Performance` tekee
    #: saman oikaisun "1 pv" -jaksolle.
    nav_adjust: float = 0.0


@dataclass
class PortfolioState:
    """Kaikki mitä UI tarvitsee yhdellä kertaa."""

    as_of: date
    holdings: list[Holding] = field(default_factory=list)
    closed: list[Position] = field(default_factory=list)
    cash: float = 0.0
    reserved: float = 0.0
    history: list[DaySnapshot] = field(default_factory=list)
    #: Jokainen myynti ja sen FIFO-tulos (omistusnäkymän myyntierittely;
    #: päivätasolla :attr:`realized_events`).
    sales: list[Sale] = field(default_factory=list)
    #: Jokaisen osingon oma bruttosumma (päivä, €) — sama tx.key-vartija
    #: kuin Position.dividends, ks. :func:`sum_since`.
    dividend_events: list[tuple[date, float]] = field(default_factory=list)
    #: Arvopaperisiirroilla ulos viedyn omistuksen tulos (päivä, €) — ei
    #: myynti, joten ei realisoituneissa (ks. ``Ledger.transfer_events``).
    transfer_events: list[tuple[date, float]] = field(default_factory=list)
    #: Arvopaperina tullut (+) tai lähtenyt (−) arvo instrumenteittain
    #: (avain, päivä, €) — ks. ``Ledger.transfer_flows``.
    transfer_flows: list[tuple[str, date, float]] = field(default_factory=list)
    transactions: list[Transaction] = field(default_factory=list)
    benchmarks: dict[str, list[tuple[date, float]]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    #: Viimeisin *päätös*kurssipäivä — Kehitys-kaavio ja historia päättyvät
    #: tähän. Päivänsisäiset kurssit eivät koskaan siirrä tätä.
    price_asof: date | None = None
    day: DayChange | None = None
    #: Salkun tila nyt (päivänsisäisillä kursseilla, kun ne on saatu) —
    #: tuottojaksojen ja XIRR:n loppupiste (:class:`salkku.performance.Performance`).
    #: Sama kuin ``history_now[-1]``.
    now: DaySnapshot | None = None
    #: Historia, jonka päivät päivänsisäisen kurssin päivästä alkaen on
    #: laskettu päivänsisäisin kurssein (ilman niitä sama kuin ``history``).
    #: Tuottojaksot, kortit ja XIRR lasketaan tästä; Kehitys-kaavio
    #: ``history``stä (vain päätöskurssit).
    history_now: list[DaySnapshot] = field(default_factory=list)
    #: Vertailuindeksin päivänsisäinen arvo euroina: tunnus -> (päivä, arvo).
    benchmark_now: dict[str, tuple[date, float]] = field(default_factory=dict)

    # ------------------------------------------------------------ summat

    @property
    def market_value(self) -> float:
        return sum(h.market_value for h in self.holdings)

    @property
    def cost_basis(self) -> float:
        """FIFO-hankinta-arvo (ei keskihankintahinta, ks. Position.fifo_cost)."""
        return sum(h.position.fifo_cost for h in self.holdings)

    @property
    def equity(self) -> float:
        return self.market_value + self.cash + self.reserved

    @property
    def credit(self) -> float:
        return -self.cash if self.cash < 0 else 0.0

    @property
    def unrealized(self) -> float:
        return self.market_value - self.cost_basis

    @property
    def net_deposits(self) -> float:
        return self.history[-1].cum_external if self.history else 0.0

    @property
    def profit(self) -> float:
        return self.equity - self.net_deposits

    @property
    def realized_events(self) -> list[tuple[date, float]]:
        """Jokaisen myynnin oma realisoitunut tulos (päivä, €), tappiot
        negatiivisena — johdettu :attr:`sales`ista, joten ne eivät voi
        eriytyä (ks. :func:`realized_gains_losses`)."""
        return [(s.date, s.realized) for s in self.sales]

    @property
    def realized_total(self) -> float:
        """Sama luku kuin ``sum(p.realized for p in closed+holdings)``, mutta
        laskettu ``realized_events``istä — yksi lähde molemmille, jotta tämä
        ja voitot/tappiot-erittely (:func:`realized_gains_losses`) eivät voi
        eriytyä toisistaan."""
        return sum(a for _, a in self.realized_events)

    @property
    def dividends_total(self) -> float:
        """Sama luku kuin ``sum(p.dividends for p in closed+holdings)``, mutta
        laskettu ``dividend_events``istä — sama yksi lähde kuin jaksorajatulla
        (esim. YTD) summalla, ks. :func:`sum_since`."""
        return sum(a for _, a in self.dividend_events)


def sum_since(events: list[tuple[date, float]], since: date | None = None) -> float:
    """Tapahtumatason (päivä, €) -listan summa, valinnaisesti rajattuna
    ``since``-päivästä eteenpäin (esim. YTD-yhteenveto). ``None`` = koko
    historia. Yksi funktio sekä "Alusta"- että "YTD"-yhteenvedolle, jottei
    jaksorajaus voi laskea eri tavalla kuin kokonaissumma."""
    return sum(a for d, a in events if since is None or d >= since)


def realized_gains_losses(
    events: list[tuple[date, float]], since: date | None = None
) -> tuple[float, float]:
    """(voitot, tappiot) realisoiduista myynneistä — tappiot negatiivisena.

    ``since``: rajaa vain tästä päivästä eteenpäin (esim. YTD-välilehti);
    ``None`` = koko historia. Sama tapahtumatason data (``realized_events``)
    palvelee sekä "Alusta"- että "YTD"-yhteenvetoa, jottei jaksorajaus voi
    laskea eri lukua kuin kokonaissumma laskisi samalla rajauksella."""
    matched = [a for d, a in events if since is None or d >= since]
    gains = sum(a for a in matched if a > 0)
    losses = sum(a for a in matched if a < 0)
    return gains, losses
