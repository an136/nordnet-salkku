"""Splitit ja toteutuneet kurssit.

Tietokantaan talletetaan *toteutuneet* päätöskurssit: se kurssi, jolla
osakkeella sinä päivänä käytiin kauppaa, ja joka täsmää sen päivän
kappalemäärään. Yahoo taannehtii Close-kurssin spliteillä (jakaa splittiä
edeltävät kurssit suhteella), joten Yahoon rivit muunnetaan ennen tallennusta
kertomalla ne päivän jälkeisten splittien tulolla. Myöhempi splitti ei
siksi enää muuta talletettuja rivejä, eikä historiaa tarvitse hakea
uudelleen.
"""

from __future__ import annotations

import bisect
import math
from datetime import date


def validate_splits(
    market: tuple[list[date], list[float]],
    splits: list[tuple[date, float]],
) -> list[tuple[date, float]]:
    """Säilytä vain splitit, jotka näkyvät oikeasti Yahoon Close-kurssissa.

    Yahoo taannehtii aidon splitin, jolloin käyrä pysyy jatkuvana splitin yli
    (edeltävät kurssit on jaettu suhteella). Osa metadatan "spliteistä" on
    kuitenkin väärin merkittyjä osakejakoja/spin-offeja, joita ei ole
    sovellettu hintoihin — niillä kertominen vääristäisi historian. Ero
    näkyy suoraan: aidossa splitissä kurssi ei hyppää splittipäivänä, väärin
    merkityssä hyppää. Verrataan siis päivää ennen ja jälkeen: vain jatkuvat
    (oikaistut) splitit kelpuutetaan.

    ``market`` on Yahoon (oikaistu) sarja: (päivät, kurssit) nousevassa
    järjestyksessä.
    """
    days, values = market
    kept: list[tuple[date, float]] = []
    for d, ratio in splits:
        i = bisect.bisect_left(days, d)
        if i == 0 or i >= len(days):
            continue  # ei vertailukohtaa kummallakin puolella → ei sovelleta
        if _continuous(values[i - 1], values[i], ratio):
            kept.append((d, ratio))
    return kept


def _continuous(before: float, after: float, ratio: float) -> bool:
    """Onko oikaistu sarja jatkuva splitin yli (aito, sovellettu splitti)?

    Jatkuva, jos hyppy on lähellä ykköstä. Raaka data hyppäisi suhteen
    verran; väärin merkitty johonkin siltä väliltä. Lisäksi hypyn on oltava
    lähempänä ykköstä kuin suhdetta (logaritmisesti): pelkkä ±15 %:n raja
    hyväksyisi ykköstä lähellä olevan suhteen (esim. lisäosakkeet 10:11,
    suhde 1,1) myös oikaisemattomana."""
    if after <= 0 or before <= 0 or ratio <= 0:
        return False
    jump = before / after
    return abs(jump - 1.0) < 0.15 and abs(math.log(jump)) < abs(math.log(jump / ratio))


def _jumps_by_ratio(before: float, after: float, ratio: float) -> bool:
    """Hyppääkö *toteutunut* sarja splitin verran (aito splitti)?

    Peilikuva :func:`_continuous`ista: toteutunut kurssi ennen splittiä on
    suhteen verran korkeampi kuin oikaisematon kurssi sen jälkeen."""
    if after <= 0 or before <= 0 or ratio <= 0:
        return False
    jump = before / after
    return abs(jump / ratio - 1.0) < 0.15 and abs(math.log(jump / ratio)) < abs(math.log(jump))


def split_factor(splits: list[tuple[date, float]], day: date) -> float:
    """Päivän jälkeisten splittien tulo: oikaistu kurssi × tämä = toteutunut."""
    factor = 1.0
    for d, ratio in splits:
        if d > day:
            factor *= ratio
    return factor


def realize_rows(
    rows: list[tuple[date, float]],
    splits: list[tuple[date, float]],
    prev: tuple[date, float] | None = None,
) -> tuple[list[tuple[date, float]], list[tuple[date, float]]]:
    """Muunna Yahoon (splittioikaistut) rivit toteutuneiksi kursseiksi.

    ``rows``: yhden haun päätöskurssit nousevassa järjestyksessä.
    ``splits``: saman haun splitit. ``prev``: viimeisin talletettu
    (toteutunut) rivi ennen hakua, vertailukohdaksi splitille, joka osuu
    haun ensimmäiselle riville.

    Palauttaa (muunnetut rivit, sovelletut splitit). Splitti sovelletaan vain,
    kun se näkyy datassa: haun sisällä Yahoon sarja on jatkuva splitin yli,
    tai haun ensimmäinen rivi on splitin verran talletettua edellistä
    alempi. Muuten (väärin merkitty jako tai ei vertailukohtaa) rivit jäävät
    sellaisinaan, kuten aiemmin laskennassakin.
    """
    if not rows or not splits:
        return list(rows), []
    days = [d for d, _ in rows]
    values = [v for _, v in rows]
    kept: list[tuple[date, float]] = []
    for d, ratio in sorted(splits):
        i = bisect.bisect_left(days, d)
        if i >= len(days):
            continue
        if i > 0:
            if _continuous(values[i - 1], values[i], ratio):
                kept.append((d, ratio))
        elif prev is not None and prev[0] < d and _jumps_by_ratio(prev[1], values[0], ratio):
            # Splitti haun ensimmäisellä rivillä: kaikki haun rivit ovat
            # splitin jälkeen, joten niitä ei kerrota — mutta splitti on aito.
            kept.append((d, ratio))
    return [(d, v * split_factor(kept, d)) for d, v in rows], kept
