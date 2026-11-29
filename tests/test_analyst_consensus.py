"""Analyytikkokonsensus: Yahoon suositukset ja tavoitehinnat Yhtiö-
välilehdellä ja Omistukset-listan nimen alla."""

from __future__ import annotations

import json
import os
from datetime import date

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from salkku import fundamentals
from salkku.fundamentals import Fundamentals
from salkku.ui.company_panel import company_rows
from salkku.ui.tables import SUBTEXT_ROLE, HoldingsModel


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _fund(ticker="ABC.HE", **info):
    return Fundamentals(
        ticker, date(2026, 11, 14),
        info={"currency": "EUR", "currentPrice": 27.62, "targetMeanPrice": 34.32895,
              "targetMedianPrice": 35.75, "targetLowPrice": 18.4, "targetHighPrice": 41.5,
              "numberOfAnalystOpinions": 19, "recommendationKey": "buy",
              "recommendationMean": 2.15789, **info},
        ratings={"strongBuy": 3, "buy": 8, "hold": 6, "sell": 1, "strongSell": 1})


def test_vahvat_lasketaan_ostoksi_ja_myynniksi():
    f = _fund()
    assert f.consensus() == (11, 6, 2)
    # Tavoitehinta on mediaani (35,75), ei keskiarvo (34,33).
    # Ero Yahoon hakuhetken kurssiin: 35,75 / 27,62 − 1 = +29,4 %.
    assert f.consensus_text() == "11/6/2 | 35,75 € (+29,4 %)"
    # Annettu kurssi (rivin nykyinen) ohittaa hakuhetken kurssin.
    assert f.consensus_text(40.0) == "11/6/2 | 35,75 € (−10,6 %)"
    assert f.target_gap(40.0) == pytest.approx(35.75 / 40.0 - 1)
    assert Fundamentals("X", date(2026, 1, 1)).consensus() is None
    assert Fundamentals("X", date(2026, 1, 1)).consensus_text() == ""


def test_pelkka_tavoitehinta_tai_pelkat_suositukset():
    f = _fund()
    f.ratings = {}
    assert f.consensus_text() == "35,75 € (+29,4 %)"
    g = _fund(targetMedianPrice=None, currency="USD")
    assert g.consensus_text() == "11/6/2"
    h = _fund(currency="USD", currentPrice=None)
    assert h.consensus_text().endswith("35,75 USD")       # ei kurssia: ei eroa


def test_ilman_mediaania_ei_tavoitehintaa():
    """Pelkkä keskiarvo ei kelpaa mediaanin tilalle: luku ei saa vaihtaa
    merkitystään huomaamatta."""
    f = _fund(targetMedianPrice=None)
    assert f.target() is None and f.target_gap() is None
    assert f.consensus_text() == "11/6/2"


def test_vanha_tallennusmuoto_haetaan_uudelleen():
    """Ennen suosituksia talletetuissa tiedoissa ei ole versiota: ne
    haetaan uudelleen, vaikka haku olisi tehty tänään."""
    today = date(2026, 11, 14)
    old = json.loads(_fund().to_json())
    del old["version"], old["ratings"]

    class Store:
        meta = {"fundamentals:ABC.HE": json.dumps(old),
                "fundamentals:NDA-FI.HE": _fund("NDA-FI.HE").to_json()}

        def get_meta(self, key):
            return self.meta.get(key)

    assert fundamentals.due(Store(), ["ABC.HE", "NDA-FI.HE"], today) == ["ABC.HE"]
    # Versio 2 (ennen mediaania) haetaan myös uudelleen.
    v2 = json.loads(_fund("NDA-FI.HE").to_json())
    v2["version"] = 2
    Store.meta["fundamentals:NDA-FI.HE"] = json.dumps(v2)
    assert fundamentals.due(Store(), ["ABC.HE", "NDA-FI.HE"], today) == ["ABC.HE", "NDA-FI.HE"]
    assert Fundamentals.from_json("ABC.HE", json.dumps(old)).ratings == {}
    assert Fundamentals.from_json("X", _fund().to_json()).ratings == _fund().ratings


def test_yhtio_valilehden_analyytikot():
    groups = {t: {n: v for n, v, _ in rows}
              for t, rows in company_rows(_fund(), date(2026, 11, 14))}
    a = groups["Analyytikot"]
    assert a["Suositukset"] == "11 osto · 6 pito · 2 myynti"
    assert a["Yhteenveto"] == "osto (2,16 / 5)"
    # Ero nykykurssiin: 35,75 / 27,62 − 1 = +29,4 %.
    assert a["Tavoitehinta (mediaani)"] == "35,75 €  (+29,4 %)"
    assert a["Tavoitehinnat"] == "18,40 – 41,50 €"
    assert a["Analyytikoita"] == "19"
    # Nykykurssi annettuna käytetään sitä, ei Yahoon hakuhetken kurssia.
    a = dict((n, v) for n, v, _ in dict(company_rows(_fund(), date(2026, 11, 14),
                                                     price=35.75))["Analyytikot"])
    assert a["Tavoitehinta (mediaani)"] == "35,75 €  (0,0 %)"
    empty = Fundamentals("X", date(2026, 11, 14), info={"currency": "EUR"})
    assert "Analyytikot" not in dict(company_rows(empty, date(2026, 11, 14)))


def test_omistukset_nimen_alla(app, portfolio):
    _svc, r = portfolio
    h = r.state.holdings[0]
    model = HoldingsModel()
    model.set_holdings(r.state.holdings, r.crypto_tickers, {h.ticker: _fund(h.ticker or "")}
                       if h.ticker else {})
    idx = model.index(0, 0)
    if h.ticker:
        gap = 35.75 / h.price - 1.0                        # rivin nykyinen kurssi
        sub = model.data(idx, SUBTEXT_ROLE)
        assert sub.startswith("11/6/2 | 35,75 € (")
        assert f"{abs(gap) * 100:.1f}".replace(".", ",") in sub
        tip = model.data(idx, 0x03)                          # ToolTipRole
        assert "osto 11, pito 6, myynti 2" in tip and "nykykurssista" in tip
        assert "tavoitehintojen mediaani 35,75" in tip
    assert model.data(model.index(0, 1), SUBTEXT_ROLE) is None
    # Nimi itse ei muutu (kopiointi ja lajittelu käyttävät sitä).
    assert model.data(idx).startswith(h.position.name)
    # Ilman yhtiötietoja ei alariviä.
    model.set_holdings(r.state.holdings, r.crypto_tickers)
    assert not model.data(idx, SUBTEXT_ROLE)
