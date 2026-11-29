"""Instrumenttirekisterin valuutta.

Instrumentin ``currency`` on hintalähteen (noteerauksen) valuutta, ei kaupan
valuutta. Kun kartta osoittaa SSAB B:n ja Telian Helsingin EUR-noteerauksiin,
Tukholmassa (SEK) tehty kauppa ei saa muuttaa niiden valuuttaa —
muuten EUR-kurssi kerrottaisiin kruunun eurokurssilla (~1/11).
"""

from __future__ import annotations

import json

import pytest

from salkku.instruments import (
    AUTO_NOTE,
    Instrument,
    Registry,
    Source,
)

SSAB = "SE0000120669"
TELIA = "SE0000667925"


def _seeded(tmp_path) -> Registry:
    """Kartta, jossa SSAB B ja Telia ovat Helsingin EUR-noteerauksissa."""
    path = tmp_path / "instruments.json"
    path.write_text(json.dumps([
        {"key": SSAB, "name": "SSAB B", "ticker": "SSABBH.HE", "currency": "EUR"},
        {"key": TELIA, "name": "Telia Company", "ticker": "TELIA1.HE",
         "currency": "EUR"},
    ]), encoding="utf-8")
    return Registry.load(path)


def test_ensure_keeps_eur_listing_on_sek_trade(tmp_path):
    reg = _seeded(tmp_path)
    for key in (SSAB, TELIA):
        inst = reg.ensure(key, "SSAB B", "SEK")
        assert inst.ticker and inst.ticker.endswith(".HE")
        assert inst.currency == "EUR"


def test_ensure_keeps_user_ticker_currency(tmp_path):
    # Käyttäjän rivi, jolla on tunnus ja noteerausvaluutta: kaupan valuutta
    # ei saa muuttaa sitä.
    reg = Registry(items={"US0000000001": Instrument(
        "US0000000001", "Foo", "FOO.DE", "EUR")}, path=tmp_path / "i.json")
    assert reg.ensure("US0000000001", "Foo", "USD").currency == "EUR"


def test_ensure_keeps_nordnet_fund_currency(tmp_path):
    inst = Instrument("SE0000000002", "Rahasto", "NORDNET:SE0000000002", "SEK",
                      Source.NORDNET)
    reg = Registry(items={inst.key: inst}, path=tmp_path / "i.json")
    assert reg.ensure(inst.key, "Rahasto", "NOK").currency == "SEK"


def test_ensure_sets_currency_for_derived_row(tmp_path):
    # Ilman tunnusta hinta johdetaan kaupoista, jotka ovat kaupan valuutassa.
    reg = Registry(items={}, path=tmp_path / "i.json")
    inst = reg.ensure("US0000000003", "Bar", "")
    assert inst.currency == "EUR" and inst.source == Source.TRANSACTIONS
    assert reg.ensure("US0000000003", "Bar", "USD").currency == "USD"
    # Uusi rivi saa kaupan valuutan suoraan.
    assert reg.ensure("US0000000004", "Baz", "SEK").currency == "SEK"


def test_load_keeps_user_currency_when_ticker_changed(tmp_path):
    # Käyttäjä on vaihtanut tunnuksen Tukholman noteeraukseen: hänen
    # valuuttansa on oikea, eikä lataus saa ylikirjoittaa sitä.
    path = tmp_path / "instruments.json"
    path.write_text(json.dumps([
        {"key": SSAB, "name": "SSAB B", "ticker": "SSAB-B.ST", "currency": "SEK",
         "source": "yahoo", "approximate": False, "note": AUTO_NOTE},
    ]), encoding="utf-8")
    reg = Registry.load(path)
    assert reg.get(SSAB).ticker == "SSAB-B.ST"
    assert reg.get(SSAB).currency == "SEK"


# --- Koko polku: rekisteri -> prices.PriceLookup ----------------------------
#
# Rekisterin korjaus yksin ei riitä: PriceLookup ei saa täyttää
# markkinadatallisen instrumentin (euro-)valuuttaa kaupan valuutalla, eikä
# kruunuina tehdyn kaupan kurssia saa tulkita noteerauksen valuutassa.

def _sek_trade(day_offset: int, price: float):
    """Tukholman osto 10 kpl, hinta kruunuina, Vaihtokurssi 1/11 €/SEK."""
    from dataclasses import replace

    from fakes import tx

    from salkku.models import Kind

    t = tx(day_offset, Kind.BUY, -price * 10 / 11.0, qty=10, price=price,
           isin=SSAB, security="SSAB B")
    return replace(t, currency="SEK", fx_rate=1 / 11.0)


def test_sek_trade_on_eur_listing_is_valued_in_eur(tmp_path):
    from datetime import timedelta

    from fakes import DAY0

    from salkku.prices import PriceLookup
    from salkku.pricestore import PriceStore

    reg = _seeded(tmp_path)
    reg.ensure(SSAB, "SSAB B", "SEK")
    store = PriceStore(tmp_path / "p.db")
    store.upsert("SSABBH.HE", [(DAY0, 5.0)])
    store.upsert("EURSEK=X", [(DAY0, 11.0)])
    lookup = PriceLookup(reg, store, [_sek_trade(0, 55.0)])
    assert lookup.price(SSAB, DAY0 + timedelta(days=1)) == pytest.approx(5.0)


def test_sek_trade_fallback_before_market_data_is_converted(tmp_path):
    # Varasarja (oma kauppahinta kruunuina) ennen markkinadatan alkua on
    # muunnettava kaupan valuutasta — engine-korjaus ei saa tulkita sitä
    # EUR-noteerauksen valuutassa (~11-kertainen arvo).
    from datetime import timedelta

    from fakes import DAY0

    from salkku.prices import PriceLookup
    from salkku.pricestore import PriceStore

    reg = _seeded(tmp_path)
    reg.ensure(SSAB, "SSAB B", "SEK")
    store = PriceStore(tmp_path / "p.db")
    later = DAY0 + timedelta(days=5)
    store.upsert("SSABBH.HE", [(later, 5.0)])
    store.upsert("EURSEK=X", [(DAY0, 11.0), (later, 11.0)])
    lookup = PriceLookup(reg, store, [_sek_trade(0, 55.0)])
    assert lookup.price(SSAB, DAY0 + timedelta(days=1)) == pytest.approx(5.0)




def test_with_quote_vaihtaa_hintalahteen_ja_put_tallentaa(tmp_path):
    reg = Registry(path=tmp_path / "instruments.json")
    old = Instrument("X1", "Yhtiö", "OLD.HE", approximate=True, note="huom")
    yahoo = old.with_quote("NEW.ST", "SEK")
    assert (yahoo.ticker, yahoo.currency, yahoo.source, yahoo.approximate, yahoo.note) == (
        "NEW.ST", "SEK", Source.YAHOO, False, "huom")
    assert old.ticker == "OLD.HE"                      # alkuperäinen ennallaan
    own = old.with_quote("", "EUR")
    assert (own.ticker, own.source) == (None, Source.TRANSACTIONS)

    reg.put(yahoo)
    assert reg.items["X1"] is yahoo
    assert json.loads(reg.path.read_text(encoding="utf-8"))[0]["ticker"] == "NEW.ST"
