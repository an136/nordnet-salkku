"""Tapahtumatason apufunktiot: realisoitujen myyntien voitto/tappio-erottelu
ja jaksorajattu tapahtumasumma (Yhteenveto-paneelin Alusta/YTD-välilehdet)."""

from __future__ import annotations

from datetime import date, timedelta

from fakes import tx

from salkku.models import Kind, realized_gains_losses, sum_since, tx_sort_key

DAY0 = date(2024, 1, 1)


def test_realized_gains_losses_erottelee_voitot_ja_tappiot():
    events = [
        (DAY0, 100.0),
        (DAY0 + timedelta(days=1), -40.0),
        (DAY0 + timedelta(days=2), 25.0),
    ]
    gains, losses = realized_gains_losses(events)
    assert gains == 125.0
    assert losses == -40.0
    assert gains + losses == 85.0


def test_realized_gains_losses_rajautuu_since_paivasta():
    """YTD-välilehti: aiemmat tapahtumat eivät saa vaikuttaa summaan."""
    events = [
        (DAY0, 100.0),                          # ennen since-rajaa
        (DAY0 + timedelta(days=10), -40.0),
        (DAY0 + timedelta(days=11), 25.0),
    ]
    since = DAY0 + timedelta(days=10)
    gains, losses = realized_gains_losses(events, since)
    assert gains == 25.0
    assert losses == -40.0


def test_realized_gains_losses_tyhja_lista():
    assert realized_gains_losses([]) == (0.0, 0.0)


def test_sum_since_rajaa_paivamaaralla():
    events = [(DAY0, 10.0), (DAY0 + timedelta(days=5), 20.0),
              (DAY0 + timedelta(days=10), 30.0)]
    assert sum_since(events) == 60.0
    assert sum_since(events, DAY0 + timedelta(days=5)) == 50.0
    assert sum_since(events, DAY0 + timedelta(days=11)) == 0.0


# ---------------------------------------------------- tapahtumien järjestys

def test_tapahtumatunnus_lajitellaan_numerona_ei_merkkijonona():
    """Nordnetin Id on numero: 9- ja 10-numeroiset tunnukset menisivät samana
    päivänä väärään järjestykseen merkkijonovertailulla ("999999999" >
    "1000000000"). Saman päivän järjestys ratkaisee FIFO-erien kulutuksen."""
    rivit = [
        tx(0, Kind.SELL, 1200.0, qty=10, isin="ISIN1", row_id="1000000000"),
        tx(0, Kind.BUY, -1000.0, qty=10, isin="ISIN1", row_id="999999999"),
    ]
    assert [t.row_id for t in sorted(rivit, key=tx_sort_key)] == [
        "999999999", "1000000000",
    ]


def test_omat_kirjaukset_tulevat_saman_paivan_vientirivien_jalkeen():
    """journal.py antaa omille kirjauksille M-etuliitteen tarkoituksella:
    vienti on ensisijainen lähde, käsin kirjattu täydentää sitä."""
    rivit = [
        tx(0, Kind.BUY, -500.0, qty=5, isin="ISIN1", row_id="Mabc123"),
        tx(0, Kind.BUY, -1000.0, qty=10, isin="ISIN1", row_id="1000000000"),
    ]
    assert [t.row_id for t in sorted(rivit, key=tx_sort_key)] == [
        "1000000000", "Mabc123",
    ]
