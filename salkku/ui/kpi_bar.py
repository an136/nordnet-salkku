"""Pääikkunan KPI-rivi: kahdeksan tunnuslukukorttia ja niiden
vertailuindeksivalikot.

Kortit piirretään samasta latauksen tuloksesta (:class:`LoadResult`) kuin
muu ikkuna. Vertailuindeksivalinnan vaihto piirtää vain tämän rivin
uudelleen, ei lataa salkkua."""

from __future__ import annotations

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QHBoxLayout, QMenu, QWidget

from .. import benchmarks, series
from ..benchmarks import comparison_day
from ..config import BENCHMARK_SHORT, MAX_KPI_BENCHMARKS
from ..format import eur, pct
from ..performance import PeriodResult
from ..service import LoadResult, PortfolioService
from .theme import PALETTE, color_for
from .widgets import KpiCard

#: Kuinka monta päivää vertailuindeksin loppupiste saa olla price_asofia
#: vanhempi ilman *-vanhenemismerkintää "Tuotto alusta/kuukaudessa/vuodessa"
#: -korteilla. Osa indekseistä (esim. NN-rahastojen NAV) julkaisee kurssin
#: systemaattisesti 1-2 päivää jäljessä — se ei ole ongelma. Suurempi viive
#: (esim. Yahoon tilapäinen datakatko, havaittu käytännössä NN Suomella:
#: 45 pv aukko 5-6/2024) tekee luvusta hiljaa harhaanjohtavan.
STALE_BENCHMARK_DAYS = 5


#: Tuottokorttien TWR-rivin selitys (ks. ``KpiBar._twr_text``).
_TWR_HELP = (
    "TWR = aikapainotettu tuotto, talletukset eivät vaikuta:\n"
    "· salkku % = pelkät arvopaperit (osingot ja kaupankäyntikulut mukana), "
    "ilman kassaa, luottoa ja korkoja — vertailukelpoinen indeksien ja "
    "Nordnetin %-tuoton kanssa\n"
    "· opo % = oma pääoma, luoton vipu ja korot mukana\n"
)


class KpiBar(QWidget):
    """KPI-kortit vierekkäin. :meth:`render` täyttää ne latauksen tuloksesta."""

    def __init__(self, service: PortfolioService):
        super().__init__()
        self.service = service
        #: Viimeksi piirretty tulos (vertailuindeksivalikko ja uudelleenpiirto).
        self._result: LoadResult | None = None
        #: Päivän muutos -kortin kiinteä ohjeteksti (erittely lisätään perään).
        self._kpi_day_tip: str | None = None
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        self.kpi_value = KpiCard("Salkun arvo", tooltip="Omistusten markkina-arvo yhteensä")
        self.kpi_equity = KpiCard("Oma pääoma", tooltip="Markkina-arvo + kassa (luotto vähennettynä)")
        self.kpi_credit = KpiCard("Luotto", tooltip="Käytössä oleva luotto")
        self.kpi_profit = KpiCard(
            "Tuotto alusta",
            tooltip="Oma pääoma − nettotalletukset.\n" + _TWR_HELP
                    + "Vertailuindeksit samalta ajalta — valitse enintään "
                    "kolme ▾-painikkeesta.",
            selectable=True,
        )
        self.kpi_profit.menu_requested.connect(self._show_total_benchmark_menu)
        self.kpi_day = KpiCard(
            "Päivän muutos",
            tooltip="Oman pääoman muutos viimeisenä kaupankäyntipäivänä "
                    "edellisen päivän päätöksestä — kesken päivän päivän "
                    "kurssein, viikonloppuna perjantain muutos. Sama luku kuin "
                    "Tuottojaksot-taulukon '1 pv' -rivillä (korot, osingot ja "
                    "kulut mukana). Rahastot kuten Nordnetissa: edellisen "
                    "arkipäivän arvo miinus sitä edeltävä julkaistu arvo; "
                    "jos odotettua arvoa ei vielä ole, rahaston muutos on "
                    "nolla (Omistukset-rivi näyttää silti viimeisimmän "
                    "muutoksen).\n"
                    "· salkku % = arvopapereiden muutos (osingot ja kulut "
                    "mukana) suhteessa eiliseen markkina-arvoon, ilman vipua "
                    "— vertailukelpoinen indeksien kanssa\n"
                    "· opo % = koko muutos suhteessa eiliseen omaan "
                    "pääomaan, luoton vipu mukana\n"
                    "Vertailuindeksien päivän muutos: valitse enintään kolme "
                    "▾-painikkeesta.",
            selectable=True,
        )
        self.kpi_day.menu_requested.connect(self._show_day_benchmark_menu)
        self.kpi_month = KpiCard(
            "Tuotto kuukaudessa",
            tooltip="Oma pääoma − nettotalletukset viimeiseltä kuukaudelta "
                    "(sama jakso kuin Tuottojaksot-taulukon '1 kk' -rivillä).\n"
                    + _TWR_HELP + "Vertailuindeksit samalta ajalta — valitse enintään kolme "
                    "▾-painikkeesta.",
            selectable=True,
        )
        self.kpi_month.menu_requested.connect(self._show_month_benchmark_menu)
        self.kpi_ytd = KpiCard(
            "Tuotto YTD",
            tooltip="Oma pääoma − nettotalletukset kuluvan vuoden alusta "
                    "(sama jakso kuin Tuottojaksot-taulukon 'Vuoden alusta' "
                    "-rivillä; mitataan edellisen vuoden viimeisestä päivästä).\n"
                    + _TWR_HELP + "Vertailuindeksit samalta ajalta — valitse enintään kolme "
                    "▾-painikkeesta.",
            selectable=True,
        )
        self.kpi_ytd.menu_requested.connect(self._show_ytd_benchmark_menu)
        self.kpi_year = KpiCard(
            "Tuotto vuodessa",
            tooltip="Oma pääoma − nettotalletukset viimeiseltä vuodelta "
                    "(sama jakso kuin Tuottojaksot-taulukon '1 vuosi' -rivillä).\n"
                    + _TWR_HELP + "Vertailuindeksit samalta ajalta — valitse enintään kolme "
                    "▾-painikkeesta.",
            selectable=True,
        )
        self.kpi_year.menu_requested.connect(self._show_year_benchmark_menu)
        for k in (self.kpi_value, self.kpi_equity, self.kpi_credit,
                  self.kpi_profit, self.kpi_day, self.kpi_month, self.kpi_ytd,
                  self.kpi_year):
            row.addWidget(k)

    def _benchmark_menu(self, at, checked: set[str], on_toggle, limit: int | None,
                        clear_label: str, on_clear) -> None:
        """Rakenna vertailuindeksivalikko saatavilla olevista indekseistä."""
        available = self._result.state.benchmarks if self._result else {}
        menu = QMenu(self)
        full = self.service.settings.benchmarks
        for code, name in full.items():
            if code not in available:
                continue
            act = QAction(name, menu)
            act.setCheckable(True)
            act.setChecked(code in checked)
            if limit is not None and code not in checked and len(checked) >= limit:
                act.setEnabled(False)
            act.toggled.connect(lambda on, c=code: on_toggle(c, on))
            menu.addAction(act)
        if not menu.actions():
            return
        if limit is not None:
            head = QAction(f"Enintään {limit} valintaa", menu)
            head.setEnabled(False)
            menu.insertAction(menu.actions()[0], head)
            menu.insertSeparator(menu.actions()[1])
        menu.addSeparator()
        clear = QAction(clear_label, menu)
        clear.triggered.connect(on_clear)
        menu.addAction(clear)
        menu.exec(at)

    def _show_kpi_benchmark_menu(self, at, attr: str) -> None:
        """Monivalintavalikko KPI-kortin vertailuindekseille (enint. 3).

        ``attr`` on asetusten kentän nimi, joten sama toteutus palvelee
        kaikkia neljää jaksokorttia (Päivän muutos, Tuotto kuukaudessa,
        Tuotto vuodessa, Tuotto alusta).
        """
        settings = self.service.settings
        current = list(getattr(settings, attr))

        def toggle(code: str, on: bool) -> None:
            codes = [c for c in getattr(settings, attr) if c != code]
            if on:
                codes.append(code)
            order = list(settings.benchmarks)
            setattr(settings, attr, [c for c in order if c in codes][:MAX_KPI_BENCHMARKS])
            self._save_and_redraw()

        def clear() -> None:
            setattr(settings, attr, [])
            self._save_and_redraw()

        self._benchmark_menu(
            at, set(current), toggle, MAX_KPI_BENCHMARKS,
            "Tyhjennä valinta", clear,
        )

    def _show_day_benchmark_menu(self, at) -> None:
        self._show_kpi_benchmark_menu(at, "kpi_day_benchmarks")

    def _show_total_benchmark_menu(self, at) -> None:
        self._show_kpi_benchmark_menu(at, "kpi_total_benchmarks")

    def _show_month_benchmark_menu(self, at) -> None:
        self._show_kpi_benchmark_menu(at, "kpi_month_benchmarks")

    def _show_year_benchmark_menu(self, at) -> None:
        self._show_kpi_benchmark_menu(at, "kpi_year_benchmarks")

    def _show_ytd_benchmark_menu(self, at) -> None:
        self._show_kpi_benchmark_menu(at, "kpi_ytd_benchmarks")


    def _save_and_redraw(self) -> None:
        """Tallenna asetukset ja piirrä uudelleen ilman uutta latausta."""
        self.service.settings.save()
        if self._result:
            self.render(self._result)

    def _benchmark_rows(self, r: LoadResult, codes: list[str], day: bool,
                        p: PeriodResult | None = None) -> list[tuple[str, str, str, str]]:
        """Vertailurivit KPI-korttiin: (lyhyt nimi, "€ · %", väri, tooltip).

        ``p`` on kortin oma jakso (esim. Tuotto kuukaudessa/vuodessa -kortin
        "1KK"/"1V", Päivän muutoksen "1PV") — sen ``start``ista saadaan %-
        lukeman lähtöpiste ja ``code``ista ikkuna €-lukemalle. Jos ``p`` on
        None, käytetään koko salkun alkua (Tuotto alusta -kortti).

        %-lukema on indeksin oma, sellaisenaan mittaamaton tuotto (samat
        lähtöpisteperiaatteet kuin kaaviolla, ks. ``benchmarks.period_return``
        ja ``benchmarks.day_change``). €-lukema on sen sijaan "sama
        raha indeksiin tällä jaksolla": jakson alun oma pääoma
        (``p.start_equity``, 0 € salkun alusta) ja jakson talletukset
        indeksiin (:func:`series.benchmark_period_profit`) — sama kaava kuin
        kortin omassa €-luvussa, joten ne ovat suoraan rinnastettavissa.
        Ei salkun alusta simuloitua indeksisalkkua: sen koko on indeksin
        aiemman menestyksen paisuttama, ja päivän tai kuukauden muutos
        näkyisi sen mittakaavassa eikä oman pääoman.

        Jos indeksin data ei kata samaa aikaväliä kuin salkun oma luku, nimeen
        lisätään ``*`` ja tooltippiin selitys — muuten luku näyttäisi
        vertailukelpoiselta vaikka olisi mitattu eri ajalta. Näin käy kahdesta
        syystä: indeksin data alkaa myöhemmin kuin salkku (myöhemmin
        listautunut rahasto) tai sen tuorein tunnettu kurssi on salkun
        kursseja vanhempi — päivämuutos-kortilla tästä merkitään heti (mikä
        tahansa ero), period-korteilla ("Tuotto alusta/kuukaudessa/vuodessa")
        vasta kun viive ylittää :data:`STALE_BENCHMARK_DAYS`, koska osa
        indekseistä (esim. rahasto-NAV) laahaa rutiinisti 1-2 päivää eikä se
        vielä ole ongelma (ks. moduulin vakion kommentti).
        """
        st = r.state
        since = p.start if p is not None else None
        if not day and since is None:
            since = st.history[0].day if st.history else None
        # Historia nykytilaan asti (päivänsisäisin kurssein) ja täsmälleen
        # kortin oman jakson päivät — €-vertailu samasta pisteestä kuin luku.
        hist = st.history_now or st.history
        bench_window = (
            [s for s in hist if p.start <= s.day <= p.end] or None
            if p is not None else None
        )
        cmp_day = comparison_day(st)
        out: list[tuple[str, str, str, str]] = []
        for code in codes:
            name = BENCHMARK_SHORT.get(code, self.service.benchmark_name(code))
            tooltip = ""
            result = (benchmarks.day_change(st, code) if day
                      else benchmarks.period_return(st, code, since))
            if result is None:
                continue
            value, actual = result
            last_day = None if day else benchmarks.last_day(st, code)
            live_point = st.benchmark_now.get(code)
            is_live = live_point is not None and live_point[0] == actual
            if day and cmp_day is not None and actual < cmp_day:
                name += " *"
                tooltip = (
                    f"{self.service.benchmark_name(code)}: tuorein kurssi "
                    f"on {actual:%d.%m.%Y}, joten muutos ei ole samalta "
                    f"päivältä kuin salkun ({cmp_day:%d.%m.%Y})."
                )
            elif not day and since is not None and actual > since:
                name += " *"
                tooltip = (
                    f"{self.service.benchmark_name(code)}: data alkaa "
                    f"vasta {actual:%d.%m.%Y}, joten vertailu ei "
                    f"kata koko jaksoa (salkku alkaa {since:%d.%m.%Y})."
                )
            elif not day and cmp_day is not None and last_day is not None \
                    and (cmp_day - last_day).days > STALE_BENCHMARK_DAYS:
                name += " *"
                tooltip = (
                    f"{self.service.benchmark_name(code)}: tuorein tunnettu "
                    f"kurssi on {last_day:%d.%m.%Y} — yli "
                    f"{STALE_BENCHMARK_DAYS} päivää vanhempi kuin salkun "
                    f"kurssit ({cmp_day:%d.%m.%Y}), joten tuotto ei "
                    f"ulotu samaan aikaan (esim. Yahoon datakatko tai "
                    f"rahaston pidempi NAV-viive)."
                )
            elif day:
                # Ei poikkeamaa: kerrotaan silti mistä päivästä on kyse,
                # ettei tarvitse arvailla viikonloppuna onko luku tuore.
                kind = "päivän kurssi" if is_live else "päätöskurssi"
                tooltip = (
                    f"{self.service.benchmark_name(code)}: {kind} "
                    f"{actual:%d.%m.%Y}."
                )
            text = pct(value)
            data = benchmarks.points(st, code)
            if bench_window and data:
                euro = series.benchmark_period_profit(
                    data, bench_window, p.start_equity
                )
                if euro is not None:
                    text = f"{eur(euro, sign=True)} · {text}"
            out.append((name, text, color_for(value), tooltip))
        return out

    @staticmethod
    def _equity_split_rows(r: LoadResult) -> list[tuple[str, str, str, str]]:
        """Oma pääoma -kortin jako: Kryptot ja Muut (Nordnet), kummastakin
        nykyarvo ja voitto/tappio. Muut = oma pääoma − kryptot; sen
        voitto/tappio = Tuotto alusta − kryptojen voitto/tappio, joten rivit
        summautuvat kortin ja Tuotto alusta -kortin lukuihin."""
        if not r.crypto_keys:
            return []
        st = r.state
        c_value, c_profit = r.crypto_split()
        total = r.performance.period("ALKU", "Alusta")
        profit = total.profit_eur if total else st.profit
        o_value, o_profit = st.equity - c_value, profit - c_profit
        return [
            (name, f"{eur(value)}  ({eur(gain, sign=True)})", color_for(gain), tip)
            for name, value, gain, tip in (
                ("Kryptot", c_value, c_profit,
                 "Kryptojen nykyarvo ja voitto/tappio (arvo − hankinta-arvo "
                 "kuluineen + realisoituneet voitot)"),
                ("Muut (Nordnet)", o_value, o_profit,
                 "Oma pääoma − kryptot. Voitto/tappio = Tuotto alusta − "
                 "kryptojen voitto/tappio"),
            )
        ]

    def render(self, r: LoadResult) -> None:
        """Piirrä KPI-kortit. Erillään pääikkunan piirrosta, jotta pelkän
        vertailuindeksivalinnan vaihto ei vaadi koko salkun uudelleenlatausta."""
        self._result = r
        st = r.state
        s = self.service.settings

        self.kpi_value.set_value(eur(st.market_value))
        self.kpi_value.set_sub(f"hankinta-arvo {eur(st.cost_basis)}")

        self.kpi_equity.set_value(eur(st.equity))
        self.kpi_equity.set_sub(f"nettotalletukset {eur(st.net_deposits)}")
        self.kpi_equity.set_comparisons(self._equity_split_rows(r))

        self.kpi_credit.set_value(eur(st.credit), PALETTE["warn"] if st.credit else None)
        gearing = st.credit / st.equity if st.equity > 0 else 0.0
        self.kpi_credit.set_sub(f"velkaantumisaste {pct(gearing, 1, False)}")

        total = r.performance.period("ALKU", "Alusta")
        # Sama luku kuin Tuottojaksot-taulukon "Alusta"-rivillä: molemmat
        # samasta nykytilasta (service.performance_for), jottei esim. tälle
        # päivälle kirjattu osinko näy KPI-kortissa eri tavalla kuin
        # taulukossa ja XIRR:issä.
        profit = total.profit_eur if total else st.profit
        self.kpi_profit.set_value(eur(profit, sign=True), color_for(profit))
        if total and total.twr is not None:
            self.kpi_profit.set_sub(self._twr_text(total), color_for(total.twr))
        else:
            self.kpi_profit.set_sub("")
        self.kpi_profit.set_comparisons(
            self._benchmark_rows(r, s.kpi_total_benchmarks, day=False, p=total)
        )

        # Päälukema on oman pääoman muutos viimeisenä kaupankäyntipäivänä
        # (engine.day_change) — sama kuin Tuottojaksot-taulukon '1 pv' -rivi
        # ja Omistukset-taulukon rivien summa + suljetut + muut (korot,
        # kulut), joten luvut eivät voi erota toisistaan.
        day_period = r.performance.period("1PV", "1 pv")
        dc = st.day
        if day_period:
            day = day_period.profit_eur
            eq_prev = day_period.start_equity
        elif dc is not None:
            day, eq_prev = dc.total, dc.ref_equity
        else:
            day, eq_prev = 0.0, st.equity
        self.kpi_day.set_value(eur(day, sign=True), color_for(day))
        # salkku % = arvopapereiden muutos ilman vipua — sama määritelmä
        # (holdings_twr) kuin muilla tuottokorteilla, jottei sama nimi tarkoita
        # kahta eri lukua. opo % = koko oman pääoman muutos, luoton vipu
        # mukana.
        if day_period and day_period.holdings_twr is not None:
            day_pct = day_period.holdings_twr
        elif dc is not None and dc.ref_market_value:
            day_pct = dc.holdings / dc.ref_market_value
        else:
            day_pct = 0.0
        eq_pct = day / eq_prev if eq_prev else 0.0
        # Päivämäärä (ja kellonaika kesken päivän) näkyviin, ettei tarvitse
        # päätellä onko luku esim. viikonloppuna aidosti perjantailta.
        day_ref = dc.day if dc is not None else st.price_asof
        date_str = f"{day_ref:%d.%m.%Y}" if day_ref else ""
        if dc is not None and dc.live_count and dc.quote_time:
            date_str += f" klo {dc.quote_time.astimezone():%H.%M}"
        self.kpi_day.set_sub(
            f"{date_str} · {pct(day_pct)} salkku · {pct(eq_pct)} opo"
            if date_str else f"{pct(day_pct)} salkku · {pct(eq_pct)} opo",
            color_for(day),
        )
        if self._kpi_day_tip is None:
            self._kpi_day_tip = self.kpi_day.toolTip()
        tip = self._kpi_day_tip
        if dc is not None:
            # Kortin omistusosuus ilman suljettuja: sisältää myös odottavien
            # rahastojen lasketun osan (esim. päivän valuuttamuutos, ostot).
            rows = dc.holdings - dc.closed_today
            tip += (
                f"\n\nErittely ({dc.day:%d.%m.%Y}, vertailukohta "
                f"{dc.ref_day:%d.%m.%Y} päätös):\n"
                f"· omistukset {eur(rows, sign=True)}\n"
                f"· suljetut (myyty tai vaihdettu) {eur(dc.closed_today, sign=True)}\n"
                f"· korot, kulut ym. {eur(dc.other, sign=True)}\n"
                f"= {eur(dc.total, sign=True)}"
            )
            funds = [h for h in st.holdings
                     if h.change_from is not None and h.change_counted]
            if funds:
                tip += (f"\n\nRahastot ({len(funds)}) mitattu edellisestä julkaistusta "
                        f"arvostaan, ei {dc.ref_day:%d.%m.} päätöksestä: niiden "
                        f"muutos yhteensä {eur(sum(h.day_change for h in funds), sign=True)}.")
            waiting = [h for h in st.holdings if not h.change_counted]
            if waiting:
                names = ", ".join(h.position.name for h in waiting)
                tip += (f"\n\nOdottaa arvoa ({len(waiting)}, oma muutos tässä 0): {names}. "
                        f"Omistukset-rivi näyttää niiden viimeisimmän muutoksen, "
                        f"yhteensä {eur(sum(h.day_change for h in waiting), sign=True)}.")
            if dc.live_count:
                tip += (f"\n\nPäivän kurssi {dc.live_count} omistukselle Yahoo "
                        f"Financesta (voi olla viivästetty); muille viimeisin "
                        f"päätöskurssi.")
        self.kpi_day.setToolTip(tip)
        self.kpi_day.set_comparisons(
            self._benchmark_rows(r, s.kpi_day_benchmarks, day=True, p=day_period)
        )

        self._render_period_kpi(
            self.kpi_month, r, r.performance.period("1KK", "1 kk"), s.kpi_month_benchmarks
        )
        self._render_period_kpi(
            self.kpi_ytd, r, r.performance.period("YTD", "Vuoden alusta"), s.kpi_ytd_benchmarks
        )
        self._render_period_kpi(
            self.kpi_year, r, r.performance.period("1V", "1 vuosi"), s.kpi_year_benchmarks
        )

    def _render_period_kpi(self, card: KpiCard, r: LoadResult, p,
                            codes: list[str]) -> None:
        """Täytä 'Tuotto kuukaudessa'/'Tuotto vuodessa' -kortti.

        Sama luku ja jakso kuin Tuottojaksot-taulukon vastaavalla rivillä
        (:meth:`salkku.performance.Performance.period`) — päivämääräväli
        näkyy alaotsikossa, jotta jakson kalenteripäivät näkyvät heti eikä
        vasta taulukosta erikseen tarkistamalla."""
        if p is None:
            card.set_value("–")
            card.set_sub("")
            card.set_comparisons([])
            return
        card.set_value(eur(p.profit_eur, sign=True), color_for(p.profit_eur))
        sub = f"{p.start:%d.%m.%Y}–{p.end:%d.%m.%Y}"
        if p.partial:
            sub += " (osittainen)"
        sub_color = None
        if p.twr is not None:
            sub += "\n" + self._twr_text(p)
            sub_color = color_for(p.twr)
        card.set_sub(sub, sub_color)
        card.set_comparisons(self._benchmark_rows(r, codes, day=False, p=p))

    @staticmethod
    def _twr_text(p: PeriodResult) -> str:
        """Tuottokortin TWR-rivi samassa muodossa kuin Päivän muutos -kortilla:
        salkku % = pelkät arvopaperit ilman vipua (vertailukelpoinen indeksien
        ja Nordnetin %-tuoton kanssa), opo % = oma pääoma, luoton vipu mukana."""
        if p.holdings_twr is None:
            return f"TWR {pct(p.twr)} opo"
        return f"TWR {pct(p.holdings_twr)} salkku · {pct(p.twr)} opo"
