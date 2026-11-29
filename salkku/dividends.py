"""Osinkoanalyysi: toteutunut historia (aiemmat vuodet) ja kuluva vuosi.

Kaksi eri kysymystä, kaksi eri taulukkoa:

``build_history_grid``
    Mitä osinkoja on oikeasti saatu, milloin — vain päättyneiltä vuosilta
    (kuluva vuosi ei koskaan mukana, ks. ``build_current_year_grid``). Lähde
    on tapahtumavienti (``Kind.DIVIDEND``/``Kind.TAX``) — sama euromäärä
    joka on jo mukana ``Position.dividends``/``.taxes``issa, vain vuosittain
    ja yhtiöittäin eriteltynä. Solut ovat bruttosinkoa; ennakonpidätys ja
    netto näkyvät vain yhteenvetorivillä/-sarakkeessa.

``build_current_year_grid``
    Kuluva vuosi: "Mennyt" brutto/ennakonpidätys/netto (toteutunut,
    tapahtumista, sama lähde kuin yllä) + "Tuleva" (Yahoon
    ``Ticker.info``-ennuste loppuvuodelle sekä jo irronneet mutta vielä
    maksamattomat, vain nykyisille avoimille Yahoo-positioille, vain brutto)
    + vuoden yhteissumma + koko historian brutto (tiedossa olevat, Tuleva
    mukana) ja netto (vain maksetut).

Vuosi määräytyy osinkorivin kauppapäivästä, joka Nordnetin viennissä on
irtoamispäivä (kirjauspäivä on maksupäivä). Myös "Tuleva" kohdistetaan
vuoteen irtoamispäivän mukaan, jotta osinko ei maksun saapuessa siirry
vuodesta toiseen eikä katoa irtoamis- ja maksupäivän väliin.

Instrumentti, jonka kartan rivillä on ``dividends_with`` (esim. omana
ISIN-koodinaan kirjattu bonusosake), yhdistetään molemmissa tauluissa
kohteensa riviksi (:meth:`Registry.dividend_key`). Omistukset ja allokaatio
pitävät ne edelleen erillään, koska arvostustapa voi olla aidosti eri.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from .instruments import Registry
from .models import EPS, Kind, PortfolioState, Position, Transaction, held_before
from .prices import PriceLookup
from .pricestore import PriceStore

#: Yhteenvetorivien/-sarakkeiden nimet, tässä järjestyksessä.
META_LABELS = ("Yhteensä", "Ennakonpidätys", "Netto")

#: Kuluvan vuoden taulun sarakkeet. Ennakonpidätys ja netto vain
#: toteutuneelle (Mennyt) — tulevan pidätystä ei vielä tiedetä. Koko
#: historian brutto = tiedossa olevat (maksetut + Tuleva), netto = maksetut.
CURRENT_YEAR_COLS = (
    "Mennyt brutto", "Ennakonpidätys", "Mennyt netto", "Tuleva (loppuvuosi)",
    "Vuosi yhteensä", "Kaikki vuodet brutto", "Kaikki vuodet netto",
)
#: Rivi yhtiöille, joilta ei kuluvana vuonna ole osinkoa (vain koko historia).
OTHERS_LABEL = "Muut yhtiöt (aiemmat vuodet)"

#: Kuinka monta päivää Nordnetin osinkorivin päivä saa poiketa Yahoon
#: irtoamispäivästä, jotta ne tulkitaan samaksi osingoksi. Päivät ovat
#: tarkistetusti samat, mutta pieni toleranssi estää saman osingon
#: laskemisen kahteen kertaan (Mennyt + Tuleva), jos lähteet joskus eroavat
#: päivällä. Neljästi vuodessakin maksavilla maksujen väli on kuukausia.
_MATCH_DAYS = 5


@dataclass
class Grid:
    """Rivi × sarake -taulukko osinkonäkymiin.

    Viimeiset ``n_meta_rows`` riviä ja ``n_meta_cols`` saraketta ovat
    yhteenvetoja, eivät arvopapereita/vuosia — UI erottaa ne visuaalisesti.
    ``None``-solu = ei sovellettavissa (esim. "Ennakonpidätys"-rivillä ei ole
    enää omaa ennakonpidätys- tai netto-erittelyä, koska se rivi itsessään
    jo on sellainen).
    """

    row_labels: list[str]
    col_labels: list[str]
    values: list[list[float | None]]
    n_meta_rows: int
    n_meta_cols: int
    #: (rivi, sarake) -> lisähuomautus solun arvon perään (esim. osinkotuotto-%
    #: suhteessa hankinta-arvoon). UI vastaa muotoilusta.
    notes: dict[tuple[int, int], float] = field(default_factory=dict)
    #: Sarakeindeksit (``col_labels``issa), joista alkaa uusi sarakeryhmä —
    #: UI erottaa ryhmät sävytetyllä kaistalla ja reunaviivalla (esim.
    #: kuluvan vuoden luvut | koko historian luvut).
    group_starts: tuple[int, ...] = ()
    #: Historian vuodet, joilta ei tullut yhtään osinkoa (ei omaa saraketta,
    #: ks. :func:`build_history_grid`). UI mainitsee ne otsikossa.
    empty_years: tuple[int, ...] = ()


def _group_dividends(
    transactions: list[Transaction], registry: Registry,
) -> tuple[dict[tuple[str, int], float], dict[tuple[str, int], float], dict[str, str]]:
    """(brutto per (kanoninen avain, vuosi), vero per sama, näyttönimi per
    kanoninen avain). Sama vartija kuin Ledgerissä: rivi ilman tx.keytä
    ohitetaan. Käytetään sekä ``build_history_grid``in että
    ``build_current_year_grid``in "Mennyt"-sarakkeen laskentaan — yksi
    lähde, jottei osinkorivien yhdistäminen voi unohtua toisesta."""
    gross: dict[tuple[str, int], float] = defaultdict(float)
    tax: dict[tuple[str, int], float] = defaultdict(float)
    names: dict[str, str] = {}

    for tx in transactions:
        # Sama vartija kuin Ledgerissä: ilman arvopaperia riviä ei voi
        # kohdistaa yhtiölle, eikä se saa muodostaa nimetöntä riviä taulukkoon.
        # build_state varoittaa tällaisista riveistä.
        if not tx.key:
            continue
        canon = registry.dividend_key(tx.key)
        if tx.kind is Kind.DIVIDEND:
            gross[(canon, tx.date.year)] += tx.amount
        elif tx.kind is Kind.TAX:
            tax[(canon, tx.date.year)] += -tx.amount
        else:
            continue
        # Kohteen nimi kartassa voittaa aina kohtaamisjärjestyksestä
        # riippumatta — muuten yhdistetyn rivin (esim. bonusosakkeen) nimi
        # voisi lukkiutua, jos sen tapahtuma osuu ennen kohteen tapahtumaa.
        merged = registry.dividend_name(canon)
        if merged:
            names[canon] = merged
        else:
            names.setdefault(canon, tx.security)

    return gross, tax, names


def build_history_grid(transactions: list[Transaction], as_of: date,
                       registry: Registry) -> Grid:
    """Toteutunut osinkohistoria, vain päättyneiltä vuosilta (``< as_of.year``)
    — kuluva vuosi näkyy ``build_current_year_grid``issa."""
    gross, tax, names = _group_dividends(transactions, registry)

    years_with_data = sorted(
        {y for (_, y), v in gross.items() if y < as_of.year and v}
        | {y for (_, y), v in tax.items() if y < as_of.year and v}
    )
    # Vain vuodet, joilta tuli osinkoja. Salkun vuosi ilman osinkoja (myös
    # ennen ensimmäistä osinkoa) ei saa omaa tyhjää saraketta; se kerrotaan
    # otsikossa (Grid.empty_years).
    # Jos aiempaa historiaa ei ole lainkaan (kaikki osingot kuluvalta
    # vuodelta), näytetään yksi tyhjä edellisvuosisarake kaatumatta.
    years = years_with_data or [as_of.year - 1]
    first_year = min((t.date.year for t in transactions), default=as_of.year)
    empty_years = tuple(
        y for y in range(first_year, as_of.year) if y not in years_with_data
    ) if years_with_data else ()

    # Vain yhtiöt joilla on jotain aiempien vuosien dataa — yhtiö jonka koko
    # osinkohistoria on kuluvalta vuodelta ei saa näkyä tyhjänä (kaikki
    # nollaa) rivinä täällä, se näkyy build_current_year_gridissä.
    keys = sorted(
        (k for k in names
         if any(gross.get((k, y), 0.0) or tax.get((k, y), 0.0) for y in years)),
        key=lambda k: -sum(gross.get((k, y), 0.0) for y in years),
    )

    row_labels = [names[k] for k in keys] + list(META_LABELS)
    col_labels = [str(y) for y in years] + list(META_LABELS)

    values: list[list[float | None]] = []
    year_gross = {y: 0.0 for y in years}
    year_tax = {y: 0.0 for y in years}

    for k in keys:
        row = [gross.get((k, y), 0.0) for y in years]
        for y, g in zip(years, row, strict=True):
            year_gross[y] += g
            year_tax[y] += tax.get((k, y), 0.0)
        g_total = sum(row)
        t_total = sum(tax.get((k, y), 0.0) for y in years)
        values.append(row + [g_total, t_total, g_total - t_total])

    grand_gross = sum(year_gross.values())
    grand_tax = sum(year_tax.values())

    # "Yhteensä"-rivi: bruttoa, siis samaa lajia kuin yhtiörivit — saa siksi
    # täyden Yhteensä/Ennakonpidätys/Netto-erittelyn yhteenvetosarakkeisiin.
    values.append(
        [year_gross[y] for y in years]
        + [grand_gross, grand_tax, grand_gross - grand_tax]
    )
    # "Ennakonpidätys"- ja "Netto"-rivit ovat jo itsessään johdettuja lukuja
    # — niillä ei ole enää omaa veroerittelyä, joten loput solut jäävät None.
    values.append([year_tax[y] for y in years] + [grand_tax, None, None])
    values.append(
        [year_gross[y] - year_tax[y] for y in years]
        + [grand_gross - grand_tax, None, None]
    )

    return Grid(row_labels, col_labels, values, n_meta_rows=3, n_meta_cols=3,
                empty_years=empty_years)


def _remaining_per_share(
    store: PriceStore, ticker: str, rate: float | None,
    last_value: float | None, as_of: date,
    gone_ex: tuple[date, float] | None = None,
) -> float:
    """Loppuvuoden osinko per osake, kun seuraava irtoamispäivä on tiedossa.

    Yahoon ``dividendRate`` on **koko vuoden** osinko per osake, joten
    loppuvuodelle jää se miinus tänä vuonna jo irronneet osingot
    (paikallinen ``dividends``-taulu = Yahoon oma irtoamispäivähistoria).
    Näin useasti vuodessa maksava yhtiö ei jää yhden maksun varaan: Kesko
    maksaa neljästi vuodessa (``rate`` 0,90, yksi maksu ~0,22), joten pelkkä
    ``lastDividendValue`` aliarvioisi tammikuussa loppuvuoden nelinkertaisesti.

    Vähennys vaatii, että paikallinen historia kattaa koko kuluvan vuoden.
    Kesken vuotta ostetulla osakkeella kurssi- (ja siten osinko-)historiaa on
    vasta ostopäivästä, jolloin alkuvuoden maksut puuttuisivat ja loppuvuosi
    *yli*arvioituisi — silloin palataan yhden seuraavan maksun arvioon.

    Vähennys tehdään irtoamispäivän mukaan, ja taulukon "Mennyt" käyttää
    samaa päivää: Nordnetin osinkorivin kauppapäivä on irtoamispäivä
    (tarkistettu Yahoon irtoamispäiviä vasten). "Tuleva" on silti arvio,
    ei kirjanpitoa.

    ``gone_ex`` = (irtoamispäivä, määrä per osake) Yahoon ilmoittamalle
    osingolle, joka on jo irronnut tänä vuonna — se on jo laskettu joko
    "Mennyt"iin (Nordnet-rivi) tai maksamattomana "Tulevaan", joten se ei
    saa tulla tästä toiseen kertaan:

    * Varapolun "seuraava maksu" (``last_value``/``rate``) olisi juuri tämä
      osinko, sillä Yahoo siirtyy seuraavaan vasta maksun jälkeen —
      myöhemmistä maksuista ei silloin tiedetä mitään, joten 0.
    * Vähennykseen se lisätään, jos paikallinen osinkohistoria ei sitä vielä
      sisällä: ennuste ja historia haetaan erikseen, joten historia voi
      jäädä ennusteesta jälkeen.
    """
    fallback = 0.0 if gone_ex else (last_value or rate or 0.0)
    if not rate:
        return fallback
    first = store.first_day(ticker)
    if first is None or first > date(as_of.year, 1, 1):
        return fallback
    this_year = [
        (day, amount) for day, amount in store.dividends(ticker)
        if day.year == as_of.year and day <= as_of
    ]
    paid = sum(amount for _, amount in this_year)
    if gone_ex and not _near(gone_ex[0], [day for day, _ in this_year]):
        paid += gone_ex[1]
    remaining = rate - paid
    return remaining if remaining > 0 else 0.0


def _near(day: date, days) -> bool:
    """Onko ``days``issa päivä enintään :data:`_MATCH_DAYS` päivän päässä."""
    return any(abs((day - d).days) <= _MATCH_DAYS for d in days)


def _ex_amount(store: PriceStore, ticker: str, ex_date: date) -> float | None:
    """Yahoon osinkohistorian määrä per osake irtoamispäivälle, jos tiedossa
    — tarkempi kuin ``lastDividendValue``, joka voi olla jo toisen maksun
    arvo."""
    for day, amount in store.dividends(ticker):
        if abs((day - ex_date).days) <= _MATCH_DAYS:
            return amount
    return None


def _held_on(p: Position, ex_date: date) -> float:
    """Irtoamispäivänä osinkoon oikeutetut nykyiset osakkeet: hankittu
    ennen irtoamispäivää (:func:`~salkku.models.held_before`).

    RAJOITUS: irtoamispäivän jälkeen myydyt osakkeet eivät ole enää
    ``lots``issa, joten niiden maksamaton osinko jää arviosta pois.
    """
    return held_before(p.qty, ((lot.date, lot.qty) for lot in p.lots), ex_date)


def _more_this_year(
    ex_date: date | None, pay_date: date | None, as_of: date,
) -> bool:
    """Kytkin "irtoaako loppuvuonna vielä osinkoja" Yahoon seuraavan
    osingon päivistä — vuosi irtoamispäivän mukaan, kuten "Mennyt"issä.

    * Irtoamispäivä tulevaisuudessa tänä vuonna: kyllä, vaikka maksu
      osuisi vasta ensi vuoteen (joulukuun irtoaminen, tammikuun maksu) —
      maksun jälkeen se näkyy tämän vuoden "Mennyt"-sarakkeessa.
    * Irronnut tänä vuonna, maksu vielä tulossa tänä vuonna: Yahoo ei ole
      vielä siirtynyt seuraavaan osinkoon, joten useasti vuodessa maksavan
      loppuvuoden muut maksut arvioidaan edelleen (``_remaining_per_share``
      rajaa jo irronneen pois ``gone_ex``illä, joten se ei tule kahdesti).
    * Irronnut edellisenä vuonna: tämän vuoden puolelle osuva maksu ei tee
      siitä tämän vuoden osinkoa.
    * Irtoamispäivä tuntematon: ainoa vihje on maksupäivä loppuvuonna.
    """
    year_end = date(as_of.year, 12, 31)
    if ex_date is not None:
        if as_of < ex_date <= year_end:
            return True
        return (ex_date.year == as_of.year and pay_date is not None
                and as_of < pay_date <= year_end)
    return pay_date is not None and as_of < pay_date <= year_end


@dataclass
class ForwardDividends:
    """Yahoon tulevat osingot avoimille Yahoo-omistuksille, luettu kerran
    (:func:`forward_estimates`): Osingot-välilehden Tuleva-sarake ja
    omistusnäkymä samasta laskennasta."""
    #: Kuluvan vuoden vielä saamatta olevat osingot euroina yhtiöittäin
    #: (``dividend_key``-avain).
    estimates: dict[str, float] = field(default_factory=dict)
    #: Yhtiöavain -> näyttönimi.
    names: dict[str, str] = field(default_factory=dict)
    #: Instrumenttiavain -> Yahoon seuraava osinkotieto euroina:
    #: (irtoamispäivä, maksupäivä, vuosiosinko €/kpl, viimeisin osinko €/kpl).
    info: dict[str, tuple] = field(default_factory=dict)


def forward_estimates(
    state: PortfolioState,
    store: PriceStore,
    registry: Registry,
    fx: PriceLookup,
    transactions: list[Transaction],
    as_of: date,
) -> ForwardDividends:
    """Tulevat osingot (:class:`ForwardDividends`). Ks.
    :func:`build_current_year_grid`."""
    # Nordnetin osinkorivien päivät (= irtoamispäivät) yhtiöittäin: näistä
    # nähdään, onko irronnut osinko jo "Mennyt"-sarakkeessa.
    paid_days: dict[str, list[date]] = defaultdict(list)
    for t in transactions:
        if t.kind is Kind.DIVIDEND and t.key:
            paid_days[registry.dividend_key(t.key)].append(t.date)

    tuleva: dict[str, float] = defaultdict(float)
    display_names: dict[str, str] = {}
    info: dict[str, tuple] = {}
    for h in state.holdings:
        p = h.position
        if abs(p.qty) < EPS:
            continue
        inst = registry.get(p.key)
        if not inst or not inst.yahoo_ticker:
            continue
        canon = registry.dividend_key(p.key)
        display_names.setdefault(canon, registry.dividend_name(canon) or p.name)

        fwd = store.forward_dividend(inst.ticker)
        if fwd is None:
            continue
        ex_date, pay_date, rate, last_value, _fetched_at = fwd
        eur_rate = fx.eur_per_unit(p.key, as_of)
        if not eur_rate:
            continue
        info[p.key] = (ex_date, pay_date,
                       rate * eur_rate if rate else None,
                       last_value * eur_rate if last_value else None)

        # 1) Tänä vuonna jo irronnut, mutta Nordnetin osinkoriviä ei vielä
        #    ole (maksu tulossa): kuuluu irtoamispäivän mukaan tälle vuodelle,
        #    mutta "Mennyt" näkee sen vasta maksun jälkeen — ilman tätä se
        #    puuttuisi molemmista irtoamis- ja maksupäivän välillä. Kun rivi
        #    tulee, se on vain "Mennyt"issä. Vain Yahoon ilmoittama viimeisin
        #    osinko: vanhemmista historian osingoista ilman riviä ei tiedetä,
        #    onko niitä omistettu (ne on yleensä jo maksettu).
        gone_ex: tuple[date, float] | None = None
        if (ex_date is not None and ex_date.year == as_of.year
                and ex_date <= as_of):
            # Ei ``rate``-varaa: se on koko vuoden osinko, ei yksi maksu
            # (Kesko 0,90 vs. ~0,22). Ilman irronneen osingon määrää ei
            # voida arvioida sitä eikä loppuvuotta (vähennys puuttuisi, ja
            # sama osinko tulisi kohdassa 2 toiseen kertaan) — ei arviota.
            per_share = _ex_amount(store, inst.ticker, ex_date) or last_value
            if not per_share:
                continue
            gone_ex = (ex_date, per_share)
            held = _held_on(p, ex_date)
            if (held > EPS
                    and not _near(ex_date, paid_days.get(canon, ()))):
                tuleva[canon] += per_share * eur_rate * held

        # 2) Loppuvuonna vielä irtoavat osingot (arvio vuosiosingosta). Jo
        #    irronnut (kohta 1 tai Mennyt) rajataan pois ``gone_ex``illä —
        #    myös silloin, kun arvio ei voi vähentää vuosiosingosta.
        if _more_this_year(ex_date, pay_date, as_of):
            per_share = _remaining_per_share(
                store, inst.ticker, rate, last_value, as_of, gone_ex
            )
            if per_share:
                tuleva[canon] += per_share * eur_rate * p.qty

    return ForwardDividends(dict(tuleva), display_names, info)


def build_current_year_grid(
    state: PortfolioState,
    store: PriceStore,
    registry: Registry,
    fx: PriceLookup,
    transactions: list[Transaction],
    as_of: date,
    forward: ForwardDividends | None = None,
) -> Grid:
    """Kuluva vuosi, sarakkeet :data:`CURRENT_YEAR_COLS`:

    * Mennyt brutto / Ennakonpidätys / Mennyt netto — toteutunut, tapahtumista
    * Tuleva (loppuvuosi) — Yahoon Ticker.info-ennuste, vain nykyisille
      avoimille Yahoo-positioille; vain brutto, pidätystä ei vielä tiedetä.
      Vuosi irtoamispäivän mukaan kuten Mennyt: tänä vuonna irronnut osinko,
      jonka Nordnet-riviä ei vielä ole, on Tulevassa; ensi vuonna maksettava
      joulukuun osinko on tämän vuoden Tulevassa.
    * Vuosi yhteensä = Mennyt brutto + Tuleva
    * Kaikki vuodet brutto = koko historian maksetut + Tuleva (tiedossa olevat)
    * Kaikki vuodet netto = koko historian maksetut − pidätykset (ei Tulevaa)

    Rivit ovat yhtiöt, joilla on kuluvana vuonna osinkoa (mennyt tai tuleva);
    muut yhtiöt yhdistetään riviksi :data:`OTHERS_LABEL`, jolloin Yhteensä-
    rivin koko historian sarakkeet kattavat koko salkun.

    RAJOITUS: Yahoon päivämääräkentät kertovat vain SEURAAVAN irtoamispäivän,
    eivät koko loppuvuoden maksuaikataulua. Määrä saadaan silti oikein myös
    useasti vuodessa maksavilta (esim. Kesko 4×/v, Huhtamäki 2×/v): ``_remaining_per_share``
    vähentää vuosiosingosta tänä
    vuonna jo irronneet. Irtoamispäivä toimii siis vain kytkimenä "tuleeko
    loppuvuonna vielä maksuja", ei määrän lähteenä.

    ``forward``: latauksen jo laskemat tulevat osingot
    (:func:`forward_estimates`); oletuksena lasketaan tässä.
    """
    gross, tax, names = _group_dividends(transactions, registry)
    mennyt: dict[str, float] = {
        k: v for (k, y), v in gross.items() if y == as_of.year
    }
    mennyt_tax: dict[str, float] = {
        k: v for (k, y), v in tax.items() if y == as_of.year
    }
    # Koko historia (myös kuluva vuosi), vain toteutunut — Tuleva lisätään
    # bruttoon alempana, nettoon ei (pidätystä ei vielä tiedetä).
    all_gross: dict[str, float] = defaultdict(float)
    all_tax: dict[str, float] = defaultdict(float)
    for (k, _y), v in gross.items():
        all_gross[k] += v
    for (k, _y), v in tax.items():
        all_tax[k] += v

    if forward is None:
        forward = forward_estimates(state, store, registry, fx, transactions, as_of)
    tuleva = forward.estimates
    display_names = dict(names)
    for canon, name in forward.names.items():
        display_names.setdefault(canon, name)

    this_year = (
        {k for k, v in mennyt.items() if v}
        | {k for k, v in mennyt_tax.items() if v}
        | {k for k, v in tuleva.items() if v}
    )
    rows = sorted(
        this_year,
        key=lambda k: -(mennyt.get(k, 0.0) + tuleva.get(k, 0.0)),
    )

    row_labels = [display_names.get(k, k) for k in rows]
    values: list[list[float | None]] = []
    for k in rows:
        m, mt, t = mennyt.get(k, 0.0), mennyt_tax.get(k, 0.0), tuleva.get(k, 0.0)
        values.append([
            m, mt, m - mt, t, m + t,
            all_gross.get(k, 0.0) + t,                    # tiedossa olevat
            all_gross.get(k, 0.0) - all_tax.get(k, 0.0),  # maksetut, netto
        ])

    # Yhtiöt, joilta ei tänä vuonna tule osinkoa (esim. jo myydyt), yhdeksi
    # riviksi: vain koko historian sarakkeet. Näin Yhteensä-rivin koko
    # historian luvut kattavat koko salkun ilman pitkää nollarivistöä.
    others = [k for k in set(all_gross) | set(all_tax) if k not in this_year]
    if others:
        row_labels.append(OTHERS_LABEL)
        g = sum(all_gross.get(k, 0.0) for k in others)
        t = sum(all_tax.get(k, 0.0) for k in others)
        values.append([None, None, None, None, None, g, g - t])

    row_labels.append("Yhteensä")
    values.append([
        sum(v[c] or 0.0 for v in values) for c in range(len(CURRENT_YEAR_COLS))
    ])

    return Grid(
        row_labels=row_labels,
        col_labels=list(CURRENT_YEAR_COLS),
        values=values,
        n_meta_rows=1,
        n_meta_cols=3,
        # Kaksi viimeistä saraketta koskevat kaikkia vuosia, eivät vain
        # kuluvaa — erotetaan visuaalisesti.
        group_starts=(CURRENT_YEAR_COLS.index("Kaikki vuodet brutto"),),
    )
