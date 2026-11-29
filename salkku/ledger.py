"""Kirjanpito: tapahtumat kirjataan positioihin (FIFO-erät,
keskihinta), kassaan ja ulkoisiin virtoihin (:class:`Ledger`).

Menetelmävalinnat on kirjattu :mod:`salkku.engine`n alkuun. Kurssit tulevat
:mod:`salkku.prices`ista; aikasarja ja päivän muutos ovat
:mod:`salkku.engine`ssä."""

from __future__ import annotations

import bisect
import re
from datetime import date
from typing import NamedTuple

from .instruments import is_placeholder
from .models import (
    CENT,
    EPS,
    Kind,
    Lot,
    Position,
    Sale,
    Transaction,
)
from .prices import LISTING_LAG_DAYS, Valuation, price_or_next


class _PendingOut(NamedTuple):
    """Vaihdon ulosotto, joka odottaa vastaanottoa."""
    qty: float
    lots: list[Lot]          # ulos viedyt FIFO-erät
    name: str
    key: str
    value: float             # arvo vaihtopäivänä (ks. Ledger._exchange_value)


class _PendingIn(NamedTuple):
    """Vaihdon vastaanotto, joka odottaa ulosottoa."""
    position: Position
    qty: float
    placeholder: Lot         # väliaikainen nollakustannuserä


class _Match(NamedTuple):
    """Paritettu vaihto, säilytetään ryhmän ratkaisuun asti (ks.
    Ledger.settle_exchanges)."""
    out_key: str
    out_qty: float
    taken: list[Lot]         # ulos viedyt erät
    target: Position         # vastaanottava positio
    in_qty: float
    value: float             # lähtevän arvo vaihtopäivänä
    moved: list[Lot]         # vastaanottajalle lisätyt erät


#: Lisäosakkeiden jako, esim. "YHTIÖ BONUS SHARE DELIVERY 10:1" = 1 uusi
#: osake jokaista 10 omistettua kohden.
_BONUS_DELIVERY = re.compile(r"BONUS SHARE DELIVERY\s+(\d+)\s*:\s*(\d+)")


#: Nordnetin tapahtumatyypit, jotka ovat arvopaperien talletus tai otto
#: (siirto toiselta välittäjältä tai tililtä) — ks. Ledger._transfer_flow.
_TRANSFER_TYPES = ("AP PANO", "AP OTTO")
#: Kuinka vanha kurssi siirtopäivänä vielä kelpaa siirron arvostukseen.
#: Viikko kattaa viikonloput ja pyhät; vanhempi kurssi tarkoittaa yleensä,
#: ettei osakkeella enää käydä kauppaa (poisto listalta, konkurssi).
_TRANSFER_PRICE_DAYS = 7
#: Jakautumisessa vaihtopäivää edeltävä markkinakurssi kelpaa enintään näin
#: vanhana (viikonloppu ja pyhät); vanhempi kuvaisi vanhaa paperia.
_SPLIT_STALE_DAYS = 7


def _is_bonus_delivery(tx: Transaction) -> bool:
    """Onko rivi lisäosakkeiden jako (``BONUS SHARE DELIVERY a:b``)?"""
    return bool(_BONUS_DELIVERY.search(tx.text.upper()))


class Ledger:
    """Tapahtumien inkrementaalinen toisto positioiksi ja kassaksi."""

    def __init__(self, prices: Valuation | None = None) -> None:
        """``prices``: jos annettu, arvopapereiden siirrot tilille ja pois
        arvostetaan sillä ja kirjataan ulkoiseksi kassavirraksi (ks.
        :meth:`_transfer_flow`). Aikasarja (:func:`~salkku.engine.build_history`) antaa sen,
        koska siellä siirron arvo muuttaisi muuten tuottoa; positioiden ja
        kassan laskenta ei sitä tarvitse."""
        self.prices = prices
        self.positions: dict[str, Position] = {}
        self.cash: float = 0.0
        #: Listautumisannin merkintämaksu, joka on tilapäisesti pois tililtä.
        self.reserved: float = 0.0
        self.cum_external: float = 0.0
        #: Jokainen myynti ja sen FIFO-tulos (:attr:`Sale.realized`, tappiot
        #: negatiivisena). Position.realized on saman avaimen summa; tämä on
        #: sama data tapahtumatasolla, jotta voitot ja tappiot voidaan
        #: erotella ja rajata jaksoittain (esim. YTD) ilman erillistä,
        #: mahdollisesti eriytyvää uudelleenlaskentaa.
        self.sales: list[Sale] = []
        #: Sama periaate osingoille (päivä, brutto €) — samalla tx.key-
        #: vartijalla kuin Position.dividends, jotta "Osingot (brutto)"
        #: pysyy yhtenevänä Osingot-välilehden kanssa myös jaksorajattuna.
        self.dividend_events: list[tuple[date, float]] = []
        #: Vaihdon puolikkaat, jotka odottavat paria (sama päivä ja teksti).
        #: Ulos: :class:`_PendingOut`, sisään: :class:`_PendingIn`. Rivien
        #: järjestys samana päivänä tulee Nordnetin tunnuksesta, joten
        #: kumpikin järjestys on hoidettava. Sama päivä ja teksti voi toistua
        #: (yhdistely kirjattu useana rivinä), joten avaimen alla on jono:
        #: puolikkaat paritetaan saapumisjärjestyksessä, eikä myöhempi korvaa
        #: aiempaa. Parittomat jäävät tänne ja build_state varoittaa niistä
        #: (:meth:`unmatched_exchanges`).
        self._exchange_out: dict[tuple[date, str], list[_PendingOut]] = {}
        self._exchange_in: dict[tuple[date, str], list[_PendingIn]] = {}
        #: Paritetut vaihdot ryhmittäin, kunnes ryhmän päivä on käsitelty (ks.
        #: :meth:`settle_exchanges`).
        self._exchange_done: dict[tuple[date, str], list[_Match]] = {}
        #: Vaihtoryhmän linkit (päivä, teksti) -> [(ulos-avain, sisään-avain,
        #: osuus lähtevän arvosta)]. Aikasarja jakaa lähtevän arvon
        #: (:attr:`exchange_values`) näillä instrumenttien kesken.
        self.exchange_links: dict[tuple[date, str], list[tuple[str, str, float]]] = {}
        #: Vaihdossa lähteneen omistuksen arvo (:meth:`_exchange_value`)
        #: ryhmittäin: (päivä, teksti) -> {ulos-avain: €}. Ratkaistaan kerran
        #: tässä; omistusnäkymän jaksotuotto (:attr:`transfer_flows`) ja
        #: aikasarjan instrumenttikohtaiset ostot (päivän muutos) lukevat sen.
        self.exchange_values: dict[tuple[date, str], dict[str, float]] = {}
        #: Myynnit ja siirrot ulos, jotka veivät enemmän kuin kirjanpidossa
        #: oli (ks. :meth:`_remove_qty`) — build_state varoittaa näistä.
        self.shortfalls: list[str] = []
        #: Arvopaperisiirtojen tulkinnat (ks. :meth:`_transfer_flow`).
        self.transfer_notes: list[str] = []
        #: Siirroilla ulos viedyn omistuksen tulos (päivä, €): saatu arvo
        #: (nostona kirjattu tai rahana tullut) − hankintameno. Ei myyntiä,
        #: joten ei realisoituneissa; Yhteenveto näyttää sen Muissa erissä.
        self.transfer_events: list[tuple[date, float]] = []
        #: Arvopaperina (ei rahana) tullut tai lähtenyt arvo instrumenteittain
        #: (avain, päivä, €): sisään +, ulos −. Talletukseksi tai nostoksi
        #: tulkitut siirrot (:meth:`_transfer_flow`) samalla arvolla kuin
        #: ulkoinen virta, sekä vaihdon puolikkaat vanhan omistuksen
        #: vaihtopäivän arvolla (:meth:`_exchange_value`).
        self.transfer_flows: list[tuple[str, date, float]] = []
        #: Rahaa liikuttavien arvopaperisiirtojen kauppavirta (ostot +,
        #: myynnit −) kumulatiivisena — build_history käsittelee ne salkku-%:ssa
        #: kuten ostot ja myynnit.
        self.trade_flow: float = 0.0

    def position(self, tx: Transaction) -> Position:
        p = self.positions.get(tx.key)
        if p is None:
            p = Position(key=tx.key, name=tx.security, isin=tx.isin)
            self.positions[tx.key] = p
        return p

    def apply(self, tx: Transaction) -> float:
        """Kirjaa tapahtuma. Palauttaa ulkoisen kassavirran (0 jos ei ulkoinen)."""
        if self._exchange_done:
            # Aiempien päivien ryhmät, sekä saman päivän ryhmä, jonka paperiin
            # tämä rivi koskee (esim. fuusiossa saadun osakkeen myynti):
            # muuten rivi käyttäisi vielä jakamattomia eriä. Vain ryhmä, jossa
            # on paritettu vaihto, voi ratketa: pelkät parittomat puolikkaat
            # jäävät varoituksiksi eivätkä vaadi tarkistusta joka rivillä.
            own = (tx.date, tx.text) if tx.exchange else None
            self.settle_exchanges(before=tx.date, touching=tx.key, own_pair=own)
        self.cash += tx.amount
        external = 0.0

        k = tx.kind
        if k is Kind.BUY:
            self._buy(tx)
        elif k is Kind.SELL:
            self._sell(tx)
        elif k in (Kind.DIVIDEND, Kind.TAX):
            self._income(tx)
        elif k in (Kind.SEC_IN, Kind.SEC_OUT):
            # Paikkamerkkirivi (ei arvopaperia) ei kirjaa mitään.
            if not is_placeholder(tx.security):
                p = self.position(tx)
                if k is Kind.SEC_IN and tx.exchange:
                    self._exchange_in_half(p, tx)
                elif k is Kind.SEC_IN:
                    external = self._security_in(p, tx)
                elif tx.exchange:
                    self._exchange_out_half(p, tx)
                else:
                    external = self._security_out(p, tx)
                p.last_trade = tx.date
        elif k is Kind.INTERNAL:
            # Merkintämaksun varaus vie rahat tililtä, mutta ne ovat yhä omia:
            # kirjataan saamiseksi, joka purkautuu palautuksen yhteydessä.
            self.reserved -= tx.amount
        elif k.is_external_flow:
            external = tx.amount

        self.cum_external += external
        return external

    def _buy(self, tx: Transaction) -> None:
        p = self.position(tx)
        p.qty += tx.qty
        p.cost += abs(tx.amount)
        unit_cost = abs(tx.amount) / tx.qty if tx.qty else 0.0
        unit_fee = tx.fees / tx.qty if tx.qty else 0.0
        p.lots.append(Lot(tx.date, tx.qty, unit_cost, unit_fee=unit_fee))
        p.first_buy = p.first_buy or tx.date
        p.last_trade = tx.date

    def _sell(self, tx: Transaction) -> None:
        p = self.position(tx)
        # Realisoitunut tulos lasketaan FIFO:lla; keskihinta-kirjanpito
        # purkautuu rinnalla _remove_qty:ssä (vain avg_price-näyttöä
        # varten, ks. Position-luokan docstring).
        cogs = self._consume_fifo(p, tx.qty)
        sale = Sale(tx.key, tx.date, tx.qty, tx.amount, cogs, tx.fees)
        p.realized += sale.realized
        self.sales.append(sale)
        self._remove_qty(p, tx)
        p.last_trade = tx.date

    def _income(self, tx: Transaction) -> None:
        """Osinko tai lähdevero."""
        # Ilman ISINiä tai nimeä riviä ei voi kohdistaa yhtiölle. Raha on
        # silti kassassa ja siten tuotossa; vain erittely jää saamatta.
        # Ilman tätä vartijaa syntyisi nimetön positio, joka näkyisi
        # tyhjänä rivinä Suljetut positiot- ja Osingot-taulukoissa.
        # build_state varoittaa tällaisista riveistä erikseen.
        if not tx.key:
            return
        p = self.position(tx)
        if tx.kind is Kind.DIVIDEND:
            p.dividends += tx.amount
            self.dividend_events.append((tx.date, tx.amount))
            self._attach_dividend(p, tx)
        else:
            p.taxes += -tx.amount

    def _exchange_in_half(self, p: Position, tx: Transaction) -> None:
        """Vaihdon vastaanotto (uudet osakkeet sisään)."""
        pair = (tx.date, tx.text)
        p.qty += tx.qty
        out = self._pop_pending(self._exchange_out, pair)
        if out:
            moved = self._receive_exchange(p, tx.qty, out.qty, out.lots)
            self._note_exchange(out.key, p.key, tx.date, out.value)
            self._record_match(pair, _Match(out.key, out.qty, out.lots, p,
                                            tx.qty, out.value, moved))
        else:
            # Pari (ulos) tulee myöhemmin samana päivänä: erä on
            # nollakustannuksinen, kunnes ulosotto korvaa sen.
            placeholder = Lot(tx.date, tx.qty, 0.0)
            p.lots.append(placeholder)
            self._exchange_in.setdefault(pair, []).append(
                _PendingIn(p, tx.qty, placeholder))

    def _exchange_out_half(self, p: Position, tx: Transaction) -> None:
        """Vaihdon ulosotto (vanhat osakkeet ulos)."""
        pair = (tx.date, tx.text)
        # Keskihinta-kirjanpito purkautuu kuten myynnissä; erät
        # siirtyvät parille eivätkä realisoidu.
        taken = self._take_fifo(p, tx.qty)
        value = self._exchange_value(p, tx, taken)
        values = self.exchange_values.setdefault(pair, {})
        values[p.key] = values.get(p.key, 0.0) + value
        pending = self._pop_pending(self._exchange_in, pair)
        # Sama arvopaperi vaihdon molemmin puolin (sisääntulo
        # kirjattu ensin): p.qty sisältää jo vastaanotetut
        # kappaleet. Keskihinta-kirjanpito puretaan vain vanhoista
        # kappaleista — muuten siitä jäisi osa jäljelle ja
        # _receive_exchange lisäisi koko hankintamenon sen päälle.
        same_in = pending.qty if pending and pending.position is p else 0.0
        p.qty -= same_in
        self._remove_qty(p, tx)
        p.qty += same_in
        if pending:
            target, in_qty, placeholder = pending
            target.lots = [lot for lot in target.lots if lot is not placeholder]
            moved = self._receive_exchange(target, in_qty, tx.qty, taken)
            self._note_exchange(p.key, target.key, tx.date, value)
            self._record_match(pair, _Match(p.key, tx.qty, taken, target,
                                            in_qty, value, moved))
        else:
            self._exchange_out.setdefault(pair, []).append(
                _PendingOut(tx.qty, taken, p.name, p.key, value))

    def _security_in(self, p: Position, tx: Transaction) -> float:
        """Arvopapereiden siirto tai jako sisään (ei vaihto). Palauttaa
        ulkoisen kassavirran (ks. :meth:`_transfer_flow`)."""
        p.qty += tx.qty
        external = 0.0
        # Lisäosakkeet ovat omistuksen tuottoa (ne ansaittiin
        # pitämällä osakkeita), eivät tilille tuotua varallisuutta.
        # Tunnistus tekstistä eikä _spread_bonus_delivery:n
        # paluuarvosta: jako on lisäosakejako, vaikka ansaitsevia
        # eriä puuttuisi kirjanpidosta.
        if not _is_bonus_delivery(tx):
            external = self._transfer_flow(tx, tx.qty)
            if external:
                self.transfer_flows.append((p.key, tx.date, external))
        if tx.amount < -CENT:
            # Maksullinen toimitus on kauppa tilin sisällä: aikasarjan
            # salkku-% käsittelee sen ostona (ks. build_history).
            self.trade_flow += -tx.amount
        if not self._spread_bonus_delivery(p, tx):
            # Hankintamenoksi se arvo, jolla osakkeet tulivat
            # salkkuun: siirron arvo (talletuksena nettotalletuksissa)
            # tai maksettu summa. Muuten avoin tuotto laskisi koko
            # arvon voitoksi, vaikka tuotto (oma pääoma −
            # nettotalletukset) ei sitä sisällä, eikä Yhteenvedon
            # erittely summautuisi tuottoon. Ilman kumpaakaan
            # (kurssiton siirto) hankintameno on 0 kuten ennenkin.
            value = external if external else max(0.0, -tx.amount)
            unit = value / tx.qty if tx.qty > EPS else 0.0
            p.lots.append(Lot(tx.date, tx.qty, unit))
            p.cost += value
        return external

    def _security_out(self, p: Position, tx: Transaction) -> float:
        """Arvopapereiden siirto ulos (ei vaihto). Palauttaa ulkoisen
        kassavirran (≤ 0)."""
        # Erät ja keskihinta-kirjanpito purkautuvat
        # kuten myynnissä, mutta mitään ei realisoidu myyntinä.
        # Ulkoisena virtana vain kirjanpidossa ollut määrä — ylitys
        # ei ole ollut arvostuksessakaan (ks. _remove_qty).
        external = -self._transfer_flow(tx, min(tx.qty, p.qty))
        if external:
            self.transfer_flows.append((p.key, tx.date, external))
        cogs = self._consume_fifo(p, tx.qty)
        self._remove_qty(p, tx)
        # Mitä osakkeista saatiin (nostona kirjattu arvo tai rahana
        # tullut summa) miinus hankintameno. Tämä on tuotossa
        # (oma pääoma − nettotalletukset), mutta ei realisoituneessa
        # eikä enää realisoitumattomassa — ilman omaa tapahtumaansa
        # Yhteenvedon erittely ei summautuisi tuottoon.
        proceeds = -external + max(0.0, tx.amount)
        self.transfer_events.append((tx.date, proceeds - cogs))
        if tx.amount > CENT:
            self.trade_flow -= tx.amount
        return external

    @staticmethod
    def _pop_pending(queue: dict, pair: tuple[date, str]):
        """Vanhin paria odottava vaihdon puolikas avaimelle, tai None."""
        waiting = queue.get(pair)
        if not waiting:
            return None
        item = waiting.pop(0)
        if not waiting:
            del queue[pair]
        return item

    def _exchange_value(self, p: Position, tx: Transaction, taken: list[Lot]) -> float:
        """Vaihdossa ulos viedyn omistuksen arvo vaihtopäivänä: kappaleet ×
        päivän kurssi, ilman kurssia erien hankintameno. Tallentuu
        :attr:`transfer_flows`iin (omistusnäkymän jaksotuotto) ja
        :attr:`exchange_values`iin (aikasarjan instrumenttikohtaiset ostot,
        päivän muutos). Vaihto ei ole ulkoinen kassavirta eikä muuta
        hankintamenoa."""
        qty = sum(lot.qty for lot in taken)
        px = self.prices.price(p.key, tx.date) if self.prices is not None else None
        if px is not None:
            return qty * px
        return sum(lot.qty * lot.unit_cost for lot in taken)

    def _note_exchange(self, out_key: str, in_key: str, day: date, value: float) -> None:
        """Kirjaa paritettu vaihto :attr:`transfer_flows`iin: vanha omistus
        lähtee ja uusi tulee samalla arvolla."""
        if value > EPS:
            self.transfer_flows.append((out_key, day, -value))
            self.transfer_flows.append((in_key, day, value))

    def _transfer_flow(self, tx: Transaction, qty: float) -> float:
        """Arvopaperin talletuksen tai oton (``AP PANO`` / ``AP OTTO``) arvo
        ulkoisena kassavirtana: ``qty`` × siirtopäivän kurssi.

        Siirto toiselta välittäjältä tai tililtä tuo salkkuun varallisuutta
        tuottamatta mitään, ja siirto pois vie sitä häviämättä mitään —
        sama asia kuin talletus ja nosto, vain osakkeina. Ilman tätä TWR,
        salkku-% ja euromääräinen tuotto (oma pääoma − nettotalletukset)
        kirjaisivat siirretyn arvon voitoksi tai tappioksi.

        Rajaukset, joiden ulkopuolella rivi käsitellään kuten ennenkin
        (ei virtaa — arvon muutos on tuottoa tai tappiota):

        * Vain tyypit ``AP PANO`` ja ``AP OTTO``. Nordnet toimittaa
          yhtiötapahtumien osakkeet (listautumisanti, lisäosakkeet, muut
          jaot) tyypillä ``JÄTTÖ SIIRTO``; niiden arvo syntyy omistuksesta,
          ei tilille tuodusta rahasta. Jos jako tulkittaisiin talletukseksi,
          emoyhtiön kurssin lasku näkyisi tappiona ilman vastaavaa tuottoa.
        * Vain rahaton rivi (Summa 0, sama "rahaton siirto" kuin
          :func:`salkku.nordnet.timing_date`). Rahaa liikuttava rivi on kauppa
          tilin sisällä: raha on jo kassassa, ja arvon kirjaaminen virraksi
          laskisi sen kahteen kertaan.
        * Vain tuore kurssi (:data:`_TRANSFER_PRICE_DAYS`). Arvottomaksi
          käyneen osakkeen poisto (konkurssi, listalta poisto) arvostettuna
          viimeiseen, kuukausia vanhaan kurssiin kirjaisi menetetyn arvon
          nostoksi ja häivyttäisi tappion.

        Kurssi haetaan samalla haulla (:func:`price_or_next`) kuin aikasarjan
        arvostus, jotta virta kumoaa arvostuksen muutoksen täsmälleen.
        Jokaisesta virraksi tulkitusta siirrosta jää huomautus
        (:attr:`transfer_notes`), jotta tulkinnan näkee ja voi tarkistaa."""
        if self.prices is None or qty <= EPS or abs(tx.amount) > CENT:
            return 0.0
        if not tx.raw_type.upper().startswith(_TRANSFER_TYPES):
            return 0.0
        px = self.prices.price(tx.key, tx.date)
        seen = self.prices.price_date(tx.key, tx.date)
        if px is None:
            # Vasta listautuva paperi: sama ensimmäinen kurssi kuin
            # aikasarjan arvostuksessa (:func:`price_or_next`) — tuore.
            px = price_or_next(self.prices, tx.key, tx.date)
            seen = tx.date if px is not None else None
        if px is None or seen is None or (tx.date - seen).days > _TRANSFER_PRICE_DAYS:
            self.transfer_notes.append(
                f"{tx.security} {tx.date:%d.%m.%Y}: {tx.raw_type} {qty:g} kpl — "
                f"tuoretta kurssia ei ole, joten siirtoa ei voitu arvostaa "
                f"talletukseksi tai nostoksi; arvon muutos näkyy tuottona."
            )
            return 0.0
        value = qty * px
        what = "talletuksena" if tx.kind is Kind.SEC_IN else "nostona"
        self.transfer_notes.append(
            f"{tx.security} {tx.date:%d.%m.%Y}: {tx.raw_type} {qty:g} kpl "
            f"käsitelty arvopaperien {what} (arvo {value:.2f} €) — siirto ei "
            f"ole tuottoa eikä tappiota."
        )
        return value

    def _remove_qty(self, p: Position, tx: Transaction) -> None:
        """Vähennä myydyt tai ulos siirretyt kappaleet positiosta.

        Keskihinta-kirjanpito (``p.cost``) purkautuu samassa suhteessa, jotta
        ``avg_price`` ei vääristy siirron jälkeen. Jos tapahtuma vie enemmän
        kuin kirjanpidossa on (esim. vientiä puuttuu alusta), ylitys
        kirjataan :attr:`shortfalls`-varoitukseksi ja positio jää nollaan:
        negatiivinen kappalemäärä arvostettaisiin miinusmerkkisenä, vaikka
        osakkeet ovat todellisuudessa poissa tililtä."""
        if tx.qty > p.qty + EPS:
            self.shortfalls.append(
                f"{p.name} {tx.date:%d.%m.%Y}: {tx.raw_type} {tx.qty:g} kpl, "
                f"mutta kirjanpidossa vain {p.qty:g} kpl — ylimenevä osa ilman "
                f"hankintamenoa. Puuttuuko tapahtumavientiä?"
            )
        p.cost = max(0.0, p.cost - p.avg_price * min(tx.qty, p.qty))
        p.qty = max(0.0, p.qty - tx.qty)
        if p.qty < EPS:
            p.qty = 0.0
            p.cost = 0.0
            p.lots.clear()

    @staticmethod
    def _attach_dividend(p: Position, tx: Transaction) -> None:
        """Kohdista osinko niille erille, joille se maksettiin.

        Nordnetin osinkorivin kauppapäivä on irtoamispäivä (kirjauspäivä on
        maksupäivä) — tarkistettu Yahoon irtoamispäiviä vasten — ja ``Määrä``
        on osinkoon oikeutettujen osakkeiden määrä. Osinkoon ovat oikeutettuja
        vain ennen irtoamispäivää hankitut erät; ne saavat osinkonsa
        vanhimmasta alkaen ``Määrä``n verran.

        Saman päivän kaupat käsitellään ennen osinkoriviä (se syntyy vasta
        maksun yhteydessä, joten sen tapahtumatunnus on suurempi). Siksi
        irtoamispäivänä myytyjen osakkeiden osuus ei kohdistu mihinkään
        nykyiseen erään — ne ovat poissa — ja samana päivänä ostettu erä
        rajataan pois päivämäärän perusteella, ei järjestyksen varassa.
        Kohdistamaton osuus on silti salkun osingoissa (Position.dividends)."""
        # Sama raja kuin models.held_before: hankittu ennen irtoamispäivää.
        # Tässä tarvitaan erät itse (osinko kohdistetaan niille), ei vain määrää.
        eligible = [lot for lot in p.lots if lot.date < tx.date]
        held = sum(lot.qty for lot in eligible)
        entitled = tx.qty if tx.qty > EPS else held
        if entitled <= EPS:
            return
        per_share = tx.amount / entitled
        left = entitled
        for lot in eligible:
            take = min(lot.qty, left)
            lot.dividends += take * per_share
            left -= take
            if left <= EPS:
                break

    def _consume_fifo(self, p: Position, qty: float) -> float:
        """Kuluttaa ``p.lots``ia vanhimmasta erästä alkaen ``qty`` kappaletta
        ja palauttaa kulutettujen erien yhteenlasketun hankinta-arvon
        (kustannusmyyty, "cost of goods sold"). Jos erät loppuvat kesken
        (esim. puuttuva historia) loppuosalle ei lasketa kustannusta — sama
        reunatapaus kuin ``avg_price``illa, joka on tällöin 0."""
        return sum(lot.qty * lot.unit_cost for lot in self._take_fifo(p, qty))

    @staticmethod
    def _receive_exchange(p: Position, in_qty: float, out_qty: float,
                          lots: list[Lot]) -> list[Lot]:
        """Vaihdon vastaanotto: ulos viedyt erät hankintameno- ja päivineen
        uudelle arvopaperille, kappalemäärä vaihtosuhteella ``in/out``. Erät
        päivänsä mukaiselle paikalle, jotta FIFO-järjestys vastaa todellista
        hankinta-aikaa. ``p.qty`` sisältää jo vastaanotetut kappaleet.
        Palauttaa lisätyt erät (ks. :meth:`settle_exchanges`)."""
        if out_qty <= EPS or in_qty <= EPS:
            return []
        ratio = in_qty / out_qty
        added: list[Lot] = []
        for lot in lots:
            moved = Lot(lot.date, lot.qty * ratio, lot.unit_cost / ratio,
                        lot.dividends, lot.unit_fee / ratio)
            i = bisect.bisect_right([lt.date for lt in p.lots], moved.date)
            p.lots.insert(i, moved)
            p.cost += moved.qty * moved.unit_cost
            added.append(moved)
        if lots:
            earliest = lots[0].date
            p.first_buy = min(p.first_buy, earliest) if p.first_buy else earliest
        return added

    def _record_match(self, pair: tuple[date, str], match: _Match) -> None:
        self._exchange_done.setdefault(pair, []).append(match)
        self.exchange_links.setdefault(pair, []).append(
            (match.out_key, match.target.key, 1.0))

    @staticmethod
    def _undo_moved(target: Position, moved: list[Lot]) -> None:
        """Peru :meth:`_receive_exchange`in lisäämät erät uudelleenjakoa varten."""
        ids = {id(m) for m in moved}
        target.lots = [lot for lot in target.lots if id(lot) not in ids]
        target.cost = max(0.0, target.cost - sum(m.qty * m.unit_cost for m in moved))

    def settle_exchanges(self, before: date | None = None, touching: str | None = None,
                         own_pair: tuple[date, str] | None = None) -> None:
        """Ratkaise vaihtoryhmät, joissa rivejä jäi ilman paria, kun ryhmän
        kaikki rivit on kirjattu (ryhmän päivä < ``before``, tai kaikki jos
        None — kutsuja on kirjannut kaikki saman päivän rivit). Lisäksi
        ratkaistaan ryhmä, jonka paperiin ``touching`` kuuluu (paitsi
        ``own_pair``, ryhmän oma rivi): saman päivän myynti tai muu rivi
        saa silloin valmiiksi jaetut erät. Ryhmän rivi, joka tulee vasta
        tällaisen rivin jälkeen, jää parittomaksi ja siitä varoitetaan.

        Rivit paritetaan saapuessaan yksi yhteen (:meth:`apply`). Ryhmä
        (sama päivä ja teksti) voi kuitenkin olla N → 1 (yhtiöt yhdistyvät)
        tai 1 → N (yhtiö jakautuu), jolloin parittamatta jäänyt puolikas
        menettäisi hankintamenonsa. Ne jaetaan arvon suhteessa:

        * N → 1: kaikkien lähtevien erät uudelle arvopaperille; sen
          kappaleet jaetaan lähtevien kesken niiden vaihtopäivän arvon
          (:meth:`_exchange_value`) suhteessa.
        * 1 → N: lähtevän erät jaetaan tuleville niiden vaihtopäivän arvon
          (kappaleet × kurssi) suhteessa; jos paperilla ei ole vielä
          kurssia, ensimmäisen kurssin enintään :data:`LISTING_LAG_DAYS`
          päivän päästä (:meth:`_split_price`). Ilman kaikkien kurssia
          jakoa ei arvata: ryhmä jää parittomaksi ja
          :meth:`unmatched_exchanges` varoittaa.

        Muut muodot (N → M) jäävät parittomiksi kuten ennenkin."""
        groups = set(self._exchange_done) | set(self._exchange_out) | set(self._exchange_in)
        for pair in sorted(groups):
            due = before is None or pair[0] < before
            if not due and touching and pair != own_pair:
                due = touching in self._group_keys(pair)
            if not due:
                continue
            done = self._exchange_done.pop(pair, [])
            outs_left = self._exchange_out.get(pair, [])
            ins_left = self._exchange_in.get(pair, [])
            if not done:
                continue
            many_to_one = (outs_left and not ins_left
                           and all(m.target is done[0].target for m in done))
            one_to_many = ins_left and not outs_left and len(done) == 1
            if many_to_one and self._settle_many_to_one(pair, done, outs_left):
                del self._exchange_out[pair]
            elif one_to_many and self._settle_one_to_many(pair, done[0], ins_left):
                del self._exchange_in[pair]

    def _group_keys(self, pair: tuple[date, str]) -> set[str]:
        """Vaihtoryhmän kaikkien arvopapereiden avaimet."""
        done = self._exchange_done.get(pair, [])
        keys = {m.out_key for m in done} | {m.target.key for m in done}
        keys |= {o.key for o in self._exchange_out.get(pair, [])}
        keys |= {i.position.key for i in self._exchange_in.get(pair, [])}
        return keys

    def _settle_many_to_one(self, pair: tuple[date, str], done: list[_Match],
                            outs_left: list[_PendingOut]) -> bool:
        target = done[0].target
        total_in = sum(m.in_qty for m in done)
        # (kpl, erät, arvo) kaikista lähtevistä.
        outs = [(m.out_qty, m.taken, m.value) for m in done]
        outs += [(o.qty, o.lots, o.value) for o in outs_left]
        total_value = sum(value for _qty, _lots, value in outs)
        if total_value <= EPS:
            return False
        for m in done:
            self._undo_moved(target, m.moved)
        for qty, lots, value in outs:
            self._receive_exchange(target, total_in * value / total_value, qty, lots)
        for o in outs_left:
            self._note_exchange(o.key, target.key, pair[0], o.value)
            self.exchange_links.setdefault(pair, []).append((o.key, target.key, 1.0))
        return True

    def _settle_one_to_many(self, pair: tuple[date, str], match: _Match,
                            ins_left: list[_PendingIn]) -> bool:
        out_key, out_qty, taken, first, first_qty, value, moved = match
        if self.prices is None:
            return False
        ins = [(first, first_qty)] + [(i.position, i.qty) for i in ins_left]
        worth = []
        for pos, qty in ins:
            px = self._split_price(pos.key, pair[0])
            if px is None:
                return False
            worth.append(qty * px)
        total = sum(worth)
        if total <= EPS:
            return False
        self._undo_moved(first, moved)
        for i in ins_left:
            i.position.lots = [lot for lot in i.position.lots if lot is not i.placeholder]
        links = [lk for lk in self.exchange_links.get(pair, []) if lk[0] != out_key]
        for (pos, qty), w in zip(ins, worth, strict=True):
            share = w / total
            part = [Lot(lot.date, lot.qty * share, lot.unit_cost, lot.dividends * share,
                        lot.unit_fee) for lot in taken]
            self._receive_exchange(pos, qty, out_qty * share, part)
            links.append((out_key, pos.key, share))
        self.exchange_links[pair] = links
        # _note_exchange kirjasi koko arvon ensimmäiselle riville: korjataan
        # osuuksiksi. Ensimmäinen tunnistetaan järjestyksestä eikä paperista,
        # koska sama paperi voi tulla myös myöhempänä rivinä.
        if value > EPS:
            for n, ((pos, _qty), w) in enumerate(zip(ins, worth, strict=True)):
                delta = value * w / total - (value if n == 0 else 0.0)
                if abs(delta) > EPS:
                    self.transfer_flows.append((pos.key, pair[0], delta))
        return True

    def _split_price(self, key: str, day: date) -> float | None:
        """Jakautumisen tulevan paperin kurssi: vaihtopäivän tai sitä
        edeltävä, muuten ensimmäinen enintään :data:`LISTING_LAG_DAYS`
        päivän päästä (uusi paperi listautuu usein seuraavana päivänä).

        Aina tallennetuista kursseista (``closes``, myös päivän muutoksen
        live-kirjanpidossa, ks. :class:`~salkku.prices.NowPrices`), jotta jako on sama
        kaikissa näkymissä. Yli :data:`_SPLIT_STALE_DAYS` päivää ennen vaihtoa
        noteerattu markkinakurssi ei kelpaa: se kuvaisi vanhaa paperia eikä
        jakautumisen arvoa. Paperille, jolla ei ole lainkaan markkinadataa,
        omista kaupoista johdettu hinta kelpaa iästä riippumatta, koska paperi
        arvostetaan muutenkin sillä. Markkinadatalliselle paperille kelpaa
        tuore hinta kumpi tahansa (markkinakurssi tai, jos markkinadata on
        vanhentunut, uudempi oma kauppahinta), mutta ikäraja koskee molempia:
        vanhan oman hinnan sijaan odotetaan markkinakurssia (esim.
        listautumista seuraavana päivänä)."""
        closes = self.prices.closes
        own_prices_only = not closes.has_market(key)
        # Vain päivät, joina kurssi voi muuttua (:meth:`PriceLookup.next_date`),
        # ei jokaista ikkunan päivää erikseen.
        at: date | None = day
        while at is not None and (at - day).days <= LISTING_LAG_DAYS:
            px = closes.price(key, at)
            if px is not None:
                if own_prices_only:
                    return px
                seen = closes.price_date(key, at)
                if seen is not None and (day - seen).days <= _SPLIT_STALE_DAYS:
                    return px
            at = closes.next_date(key, at)
        return None

    def unmatched_exchanges(self) -> list[str]:
        """Vaihdon puolikkaat, joille ei löytynyt paria — esim. vienti päättyy
        päivälle, jonka toinen rivi on vasta seuraavassa viennissä."""
        self.settle_exchanges()
        out = [f"{name} {d:%d.%m.%Y} ({text}): ulosotto ilman vastaanottoa — "
               f"hankintameno puuttuu laskelmista"
               for (d, text), waiting in self._exchange_out.items()
               for name in (o.name for o in waiting)]
        out += [f"{p.name} {d:%d.%m.%Y} ({text}): vastaanotto ilman ulosottoa — "
                f"erä nollakustannuksinen"
                for (d, text), waiting in self._exchange_in.items()
                for p in (i.position for i in waiting)]
        return out

    def _spread_bonus_delivery(self, p: Position, tx: Transaction) -> bool:
        """Lisäosakkeet (``BONUS SHARE DELIVERY a:b``): ansaitsevien
        osakkeiden (vanhimmat ``qty × a/b`` kpl) hankintameno jaetaan niiden ja
        lisäosakkeiden kesken, ja lisäosakkeet saavat ansaitsevien
        hankintapäivän. Esim. 100 kpl à 8,00 € + 10 lisäosaketta = 110 kpl à
        7,2727 € (Nordnet pyöristää 7,27). ``p.qty`` sisältää jo lisäosakkeet.
        Palauttaa False, jos rivi ei ole lisäosakejako tai ansaitsevia eriä
        ei ole riittävästi — silloin kutsuja kirjaa nollakustannuserän."""
        m = _BONUS_DELIVERY.search(tx.text.upper())
        if not m or not int(m.group(2)) or tx.qty <= EPS:
            return False
        earning = tx.qty * int(m.group(1)) / int(m.group(2))
        if sum(lot.qty for lot in p.lots) < earning - EPS:
            return False
        factor = (earning + tx.qty) / earning
        spread = [Lot(lot.date, lot.qty * factor, lot.unit_cost / factor,
                      lot.dividends, lot.unit_fee / factor)
                  for lot in self._take_fifo(p, earning)]
        p.lots[:0] = spread
        return True

    def _take_fifo(self, p: Position, qty: float) -> list[Lot]:
        """Kuten :meth:`_consume_fifo`, mutta palauttaa kulutetut (osa)erät
        sellaisinaan — vaihto siirtää ne hankintapäivineen toiselle
        arvopaperille."""
        remaining = qty
        taken: list[Lot] = []
        while remaining > EPS and p.lots:
            lot = p.lots[0]
            take = min(lot.qty, remaining)
            # Osingot jakautuvat kappaleiden suhteessa: otettu osa vie
            # omansa mukanaan, jäljelle jäänyt osa pitää loput.
            div = lot.dividends * (take / lot.qty) if lot.qty > EPS else lot.dividends
            taken.append(Lot(lot.date, take, lot.unit_cost, div, lot.unit_fee))
            lot.dividends -= div
            lot.qty -= take
            remaining -= take
            if lot.qty <= EPS:
                p.lots.pop(0)
        return taken

    # ------------------------------------------------------------ näkymät

    def open_positions(self) -> list[Position]:
        return [p for p in self.positions.values() if p.is_open]

    def closed_positions(self) -> list[Position]:
        return [
            p
            for p in self.positions.values()
            if not p.is_open and (p.realized or p.dividends)
        ]


