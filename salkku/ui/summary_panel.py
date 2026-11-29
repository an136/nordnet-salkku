"""Pääikkunan Yhteenveto-kortti: Alusta- ja YTD-välilehti samalla rivistöllä.

Luvut laskee :func:`salkku.summary.profit_breakdown`; täällä vain asettelu ja
muotoilu."""

from __future__ import annotations

from datetime import date

from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QTabWidget, QVBoxLayout, QWidget

from ..config import Settings
from ..format import eur, pct
from ..models import CENT
from ..performance import PeriodResult
from ..service import LoadResult
from ..summary import profit_breakdown
from .widgets import Card, StatRow, hline

#: Tiivistelmän rivien selitykset. Osa eristä on helppo tulkita väärin, joten
#: erityisesti kerrotaan kumpi luku on erittelyä ja kumpi aitoa kulua.
STAT_TOOLTIPS: dict[str, str] = {
    "real_gain": "Myyntien luovutusvoitot yhteensä — myynnit joissa myyntitulo ylitti hankinta-arvon.",
    "real_loss": "Myyntien luovutustappiot yhteensä — myynnit joissa myyntitulo jäi hankinta-arvoa pienemmäksi.",
    "real": (
        "Realisoituneet voitot + tappiot kaikista myynneistä — myös yhä "
        "avoimien omistusten osamyynneistä, jotka eivät näy Suljetut positiot "
        "-välilehdellä (omistuksen aiempi tulos on Omistukset-rivin "
        "työkaluvihjeessä)."
    ),
    "unreal_ytd": (
        "Realisoitumattoman tuoton muutos vuoden alusta: nykyinen "
        "realisoitumaton tuotto miinus sen arvo jaksoa edeltävän päivän "
        "päätöksessä. Näin välilehden erät summautuvat jakson tuottoon. "
        "Hankinta- ja markkina-arvo ovat tämänhetkinen tilanne."
    ),
    "commission": (
        "Kaupankäyntipalkkiot ostoista ja myynneistä.\n"
        "Nordnetin viennissä palkkio ei ole omana rivinään vaan sisältyy kaupan "
        "summaan, joten tämä on erittely — se on jo mukana hankinta-arvossa ja "
        "realisoituneessa tuloksessa eikä sitä vähennetä toista kertaa."
    ),
    "fees": (
        "Nordnetin veloittamat palvelumaksut, niiden arvonlisävero ja saadut "
        "hyvitykset yhteenlaskettuna.\n"
        "Ei sisällä kaupankäyntipalkkioita — ne ovat omalla rivillään."
    ),
    "interest": "Luoton korot. Vähentävät omaa pääomaa ja siten tuottoa.",
    "tax": "Osingoista peritty ennakonpidätys.",
    "div": "Saadut osingot ennen ennakonpidätystä.",
    "div_net": "Osingot (brutto) − ennakonpidätykset. Tämä on osinkojen aito vaikutus tuottoon.",
    "profit": (
        "Tuotto euroina = oma pääoma − nettotalletukset.\n"
        "Kaikki mitä salkku on tuottanut sen jälkeen kun rahan siirrot tilille "
        "ja tililtä on poistettu laskusta."
    ),
    "deposits": (
        "Omalta pankkitililtä siirretty raha miinus nostot.\n"
        "Ei ole tuottoa eikä kulua — pelkkä oman rahan siirto, joka on "
        "vähennettävä ennen kuin tuotosta voi puhua."
    ),
    "twr": (
        "Aikapainotettu tuotto (Time-Weighted Return).\n\n"
        "Oman pääoman tuotto päivä kerrallaan niin, että talletusten ja "
        "nostojen vaikutus poistetaan: kunkin päivän tuotto lasketaan päivän "
        "alun omalle pääomalle ja päivät kerrotaan ketjuksi.\n\n"
        "Pohjana on siis oma pääoma, ei salkun markkina-arvo. Luottovipu on "
        "luvussa mukana ja vahvistaa sekä nousut että laskut; myös luoton "
        "korot vähentävät sitä.\n\n"
        "Mittaa sijoitusvalintojen onnistumista, ei sitä paljonko rahaa "
        "sattui olemaan kiinni. Iso talletus juuri ennen nousua ei paranna "
        "tätä lukua.\n\n"
        "Talletukset on puhdistettu pois, joten tämä on tuottoluvuista se, "
        "jonka voi rinnastaa indeksiin. Vertailu ei silti ole täysin "
        "riskineutraali: indeksissä ei ole vipua."
    ),
    "xirr": (
        "Sisäinen korkokanta (rahapainotettu vuosituotto).\n\n"
        "Se vuotuinen korko, jolla talletuksesi olisivat kasvaneet nykyiseen "
        "omaan pääomaan, kun jokaisen siirron ajankohta otetaan huomioon.\n\n"
        "Toisin kuin TWR, tämä palkitsee hyvästä ajoituksesta: se paranee jos "
        "rahaa oli paljon kiinni juuri kun kurssit nousivat.\n\n"
        "Vuositasoinen luku, joten lyhyellä historialla se heittelee rajusti "
        "eikä ole vertailukelpoinen indeksin kanssa."
    ),
}


class SummaryPanel(Card):
    """Yhteenveto-kortti. ``stats`` = Alusta-välilehden rivit, ``stats_ytd`` =
    YTD-välilehden rivit avaimittain (ks. :attr:`SUMMARY_COLUMNS`)."""

    #: (avain, otsikko) jokaiselle Yhteenveto-riville, sarakkeittain. Sama
    #: rivistö rakennetaan sekä "Alusta"- että "YTD"-välilehdelle, jottei
    #: kahta erillistä asettelua voi vahingossa eriyttää toisistaan.
    SUMMARY_COLUMNS = [
        [("cost", "Hankinta-arvo"),
         ("value", "Markkina-arvo"),
         ("reserved", "Merkintävaraukset"),
         ("unreal", "Realisoitumaton"),
         ("real_gain", "Realisoituneet voitot"),
         ("real_loss", "Realisoituneet tappiot"),
         ("real", "Realisoitunut yhteensä"),
         ("div", "Osingot (brutto)"),
         ("div_net", "Osingot (netto)"),
         ("trades", "Kauppoja")],
        [("tax", "Ennakonpidätykset"),
         ("interest", "Luoton korot"),
         ("commission", "Välityspalkkiot"),
         ("fees", "Palvelumaksut, ALV"),
         ("other", "Muut erät"),
         ("deposits", "Nettotalletukset"),
         ("profit", "Tuotto yhteensä"),
         ("twr", "Tuotto % (TWR)"),
         ("xirr", "XIRR / vuosi")],
    ]

    def __init__(self, settings: Settings):
        super().__init__(name="Panel")
        self._settings = settings
        self.setSizePolicy(self.sizePolicy().horizontalPolicy(),
                           QSizePolicy.Policy.Fixed)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(1)

        t = QLabel("Yhteenveto")
        t.setObjectName("SectionTitle")
        lay.addWidget(t)
        lay.addWidget(hline())

        tabs = QTabWidget()
        self.stats, alusta_page = self._build_summary_grid()
        self.stats_ytd, ytd_page = self._build_summary_grid()
        tabs.addTab(alusta_page, "Alusta")
        tabs.addTab(ytd_page, "YTD")
        # Palauta viimeksi avoinna ollut välilehti ja muista jatkossa vaihdot
        # — sama periaate kuin alemman QTabWidgetin default_tabilla.
        names = [tabs.tabText(i) for i in range(tabs.count())]
        saved = self._settings.default_summary_tab
        if saved in names:
            tabs.setCurrentIndex(names.index(saved))
        tabs.currentChanged.connect(
            lambda i: self._on_summary_tab_changed(tabs.tabText(i))
        )
        lay.addWidget(tabs)
        # Tunnusluvut ovat tärkeämpiä kuin donitsin koko: lukitaan paneelin
        # korkeus, jolloin jakauma joustaa. Leveys jää splitterin päätettäväksi.
        self.setMinimumHeight(self.sizeHint().height())

    def _build_summary_grid(self) -> tuple[dict[str, StatRow], QWidget]:
        """Yksi Yhteenveto-sivu (yksi StatRow-joukko). Kutsutaan kahdesti —
        kerran Alusta-, kerran YTD-välilehdelle — samalla rivistöllä, jotta
        välilehdet eivät voi ajautua eri asetteluun."""
        page = QWidget()
        grid = QHBoxLayout(page)
        grid.setContentsMargins(0, 8, 0, 0)
        grid.setSpacing(24)
        stats: dict[str, StatRow] = {}
        for spec in self.SUMMARY_COLUMNS:
            col = QVBoxLayout()
            col.setSpacing(0)
            for key, label in spec:
                row = StatRow(label, "–", bold=key in ("profit", "twr"))
                if key in STAT_TOOLTIPS:
                    row.setToolTip(STAT_TOOLTIPS[key])
                stats[key] = row
                col.addWidget(row)
            col.addStretch(1)
            grid.addLayout(col, 1)
        return stats, page

    def _on_summary_tab_changed(self, name: str) -> None:
        self._settings.default_summary_tab = name
        self._settings.save()

    def render(self, r: LoadResult) -> None:
        """Täytä Yhteenveto-korttien molemmat välilehdet — sama laskenta
        kummallekin, ainoa ero on ``since``-rajaus (None = Alusta, YTD-jakson
        alku = YTD), jottei kahdesta välilehdestä voi tulla eri tapaa laskea
        sama asia."""
        ytd = r.performance.period("YTD", "Vuoden alusta")
        alku = r.performance.period("ALKU", "Alusta")
        self.fill(self.stats, r, None, alku)
        self.fill(self.stats_ytd, r, ytd.start if ytd else None, ytd)

    def fill(
        self, s: dict[str, StatRow], r: LoadResult,
        since: date | None, period: PeriodResult | None,
    ) -> None:
        """Näytä :func:`salkku.summary.profit_breakdown`in luvut. Laskenta on
        siellä (testattavissa ilman ikkunaa); täällä vain muotoilu."""
        b = profit_breakdown(r.state, r.performance, since, period)

        # Tilannekuva nyt: sama molemmilla välilehdillä.
        s["cost"].set_value(eur(b.cost))
        s["value"].set_value(eur(b.value))
        s["reserved"].set_value(eur(b.reserved))
        s["reserved"].setVisible(abs(b.reserved) > CENT)
        if since is not None:
            s["unreal"].name.setText("Realisoitumaton (muutos)")
            s["unreal"].setToolTip(STAT_TOOLTIPS["unreal_ytd"])
        s["unreal"].set_value(eur(b.unrealized, sign=True), b.unrealized)

        s["real_gain"].set_value(eur(b.real_gain, sign=True), b.real_gain)
        s["real_loss"].set_value(eur(b.real_loss, sign=True), b.real_loss)
        s["real"].set_value(eur(b.realized, sign=True), b.realized)

        s["div"].set_value(eur(b.dividends))
        s["div_net"].set_value(eur(b.dividends_net))
        s["tax"].set_value(eur(b.tax))
        s["interest"].set_value(eur(b.interest))
        # Välityspalkkio on erittely, ei erillinen kuluerä: se on jo
        # hankinta-arvossa ja realisoituneessa tuloksessa.
        s["commission"].set_value(eur(-b.commission))
        s["trades"].set_value(f"{b.trades} · {b.paid_trades} palkkiollista")
        avg = b.commission / b.paid_trades if b.paid_trades else 0.0
        s["trades"].setToolTip(
            f"{b.buys} ostoa ja {b.trades - b.buys} myyntiä.\n"
            f"Palkkiollisia {b.paid_trades} kpl, keskimäärin {eur(avg)} kauppaa kohti.\n"
            f"Palkkiottomia {b.trades - b.paid_trades} kpl — Nordnetin omat "
            f"indeksirahastot, listautumisantien merkinnät ja warrantit."
        )
        s["fees"].set_value(eur(b.fees))
        # Turvaverkko: tuotossa mutta ei yllä olevissa riveissä. Piilossa,
        # kun kaikki on luokiteltu (normaalitilanne).
        s["other"].set_value(eur(b.other, sign=True))
        s["other"].setVisible(abs(b.other) > CENT)
        s["other"].setToolTip(
            "Erät, jotka ovat mukana kassassa ja tuotossa mutta eivät yllä "
            "olevissa erittelyriveissä:\n"
            + "\n".join(f"• {label}: {eur(v, sign=True)}"
                        for v, label in b.other_parts if abs(v) > CENT)
        )
        # Samasta PeriodResultista kuin KPI-kortit.
        s["deposits"].set_value(eur(b.net_flow))
        s["profit"].set_value(eur(b.profit, sign=True), b.profit)
        s["twr"].set_value(pct(b.twr) if b.twr is not None else "–",
                           b.twr if b.twr is not None else 0.0)
        s["xirr"].set_value(pct(b.xirr) if b.xirr is not None else "–",
                            b.xirr if b.xirr is not None else 0.0)
