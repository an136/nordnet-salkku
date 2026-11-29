"""Rahastojen viimeisin arvo suoraan Nordnetista.

Yahoon Morningstar-pohjaiset rahastotunnukset (``0P…``) saavat päivän
arvon usein päivän tai parin viiveellä, kun Nordnet näyttää sen jo
seuraavana aamuna. Nordnetin julkinen hakurajapinta (sama jota
nordnet.fi:n rahastolista käyttää, ei vaadi kirjautumista) antaa vain
*viimeisimmän* arvon, ei historiaa — historia tulee edelleen Yahoosta, ja
tämä täydentää sarjan kärjen.

Havaittu empiirisesti 10/2026: eräs Nordnetin indeksirahasto 181,09 €
(tick_timestamp 19.10. 00:00 UTC, yield_1d −0,83 %) — edellinen arvo
181,09 / (1 − 0,0083) = 182,605 täsmää Yahoon 16.10. arvoon 182,606.
Hinta tulee kahdella desimaalilla, joten se voi poiketa Yahoon
kolmidesimaalisesta luvusta enintään 0,005 €.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

_BASE = "https://www.nordnet.fi"
_FUNDLIST = _BASE + "/api/2/instrument_search/query/fundlist"
_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json",
    # Nordnetin oma verkkosovellus lähettää tämän; ilman sitä rajapinta
    # ei vastaa.
    "client-id": "NEXT",
}


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def parse_fund_nav(payload: dict, isin: str, currency: str) -> tuple[date, float] | None:
    """Poimi (arvopäivä, arvo) fundlist-vastauksesta.

    Hyväksytään vain rivi, jonka ISIN ja valuutta täsmäävät — vapaa
    tekstihaku voisi muuten palauttaa väärän rahaston tai osuussarjan, jonka
    hinta päätyisi hiljaa toisen instrumentin kurssisarjaan.

    Muu kuin olio juuritasolla (virhesivu, rajapinnan muutos) nostaa
    ValueErrorin: se on epäonnistunut haku, ei lopullinen "ei arvoa" —
    kutsuja yrittää myöhemmin uudelleen eikä kaada koko latausta.
    """
    if not isinstance(payload, dict):
        raise ValueError("odottamaton vastaus Nordnetin rahastohaulta")
    results = payload.get("results")
    for row in results if isinstance(results, list) else []:
        info = _dict(_dict(row).get("instrument_info"))
        cur = info.get("currency")
        if info.get("isin") != isin or not isinstance(cur, str) \
                or cur.upper() != currency.upper():
            continue
        price_info = _dict(row.get("price_info"))
        last = _dict(price_info.get("last")).get("price")
        ts = price_info.get("tick_timestamp")
        if not isinstance(last, (int, float)) or last <= 0 or not isinstance(ts, (int, float)):
            return None
        # Aikaleima on arvopäivän keskiyö UTC:ssä.
        try:
            day = datetime.fromtimestamp(ts / 1000, tz=UTC).date()
        except (OverflowError, OSError, ValueError):
            return None                   # mahdoton aikaleima
        return day, float(last)
    return None


def open_session(timeout: float = 20.0):
    """Avaa Nordnet-istunto: etusivu asettaa evästeet, joita rajapinta
    odottaa. Palauttaa (istunto tai None, varoitukset).

    Erillään haulta, jotta lataus voi avata yhteyden jo ennen kuin tiedetään,
    mitkä rahastot haetaan (etusivu vie ~0,5 s). Istunnon voi luovuttaa
    toiselle säikeelle, kunhan sitä käyttää kerrallaan vain yksi."""
    try:
        import requests
    except ImportError:
        return None, ["requests puuttuu — Nordnetin rahastoarvoja ei haettu."]
    session = requests.Session()
    session.headers.update(_HEADERS)
    try:
        session.get(_BASE + "/", timeout=timeout)
    except requests.RequestException as exc:
        session.close()
        return None, [f"Nordnetin rahastoarvojen haku epäonnistui "
                      f"({exc.__class__.__name__})."]
    return session, []


def fetch_fund_navs(
    targets: dict[str, str], timeout: float = 20.0, session=None,
) -> tuple[dict[str, tuple[date, float] | None], list[str]]:
    """Hae ``targets`` (ISIN -> valuutta) -rahastojen viimeisin arvo.

    Palauttaa (ISIN -> (päivä, arvo) tai None, varoitukset). ``None`` =
    Nordnet vastasi, mutta rahastoarvoa ei ole (lopullinen vastaus); ISIN
    puuttuu kokonaan, jos haku epäonnistui (verkko tms.) — kutsuja voi silloin
    yrittää myöhemmin uudelleen. Verkkovirhe yhden rahaston kohdalla ei kaada
    muita.

    ``session``: valmiiksi avattu istunto (:func:`open_session`); haku sulkee
    sen lopuksi. Rahastot haetaan peräkkäin samalla istunnolla: avoin yhteys
    tekee pyynnöstä ~0,05 s, kun jokainen uusi yhteys (rinnakkain omilla
    istunnoilla) maksoi salauksen avauksineen ~0,35 s — mitattu 21.11.2026.
    """
    if not targets:
        if session is not None:
            session.close()
        return {}, []
    try:
        import requests
    except ImportError:
        return {}, ["requests puuttuu — Nordnetin rahastoarvoja ei haettu."]
    if session is None:
        session, warnings = open_session(timeout)
        if session is None:
            return {}, warnings

    out: dict[str, tuple[date, float] | None] = {}
    warnings = []
    with session:
        for isin, currency in sorted(targets.items()):
            try:
                resp = session.get(
                    _FUNDLIST, params={"free_text_search": isin, "limit": 5},
                    timeout=timeout,
                )
                resp.raise_for_status()
                nav = parse_fund_nav(resp.json(), isin, currency)
            except (requests.RequestException, ValueError) as exc:
                warnings.append(f"{isin}: Nordnetin rahastoarvon haku epäonnistui "
                                f"({exc.__class__.__name__}).")
                continue
            if nav is None:
                warnings.append(f"{isin}: Nordnetista ei löytynyt rahastoarvoa.")
            out[isin] = nav
    return out, warnings
