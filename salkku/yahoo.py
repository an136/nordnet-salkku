"""Yhteinen katto samanaikaisille Yahoo Finance -pyynnöille.

Lataus ajaa päätöskurssit, päivän kurssit, tulevat osingot ja tunnusluvut
yhtä aikaa, ja jokaisella on oma säievarantonsa. Ilman yhteistä kattoa
Yahoolle lähtisi jopa ~30 pyyntöä kerralla (ennen rinnakkaistusta enintään
8), mikä altistaa 429 Too Many Requests -estolle. Jokainen tunnuskohtainen
hakufunktio varaa paikan :func:`limited`-koristeella.
"""

from __future__ import annotations

import threading
from functools import wraps

#: Yhtä aikaa käynnissä olevat Yahoo-haut koko ohjelmassa. Mitattu
#: 21.11.2026 päivän ensimmäisellä latauksella: katto 8 hidasti latausta
#: ~1,8 s -> ~2,6 s, katto 12 -> ~2,0 s, katto 16 ei juuri lainkaan.
MAX_CONCURRENT = 12

_slots = threading.BoundedSemaphore(MAX_CONCURRENT)


def limited(fn):
    """Aja ``fn`` vasta, kun Yahoo-hauille on vapaa paikka.

    Koristeltu funktio ei saa kutsua toista koristeltua (sisäkkäiset
    varaukset voisivat lukita kaikki paikat)."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        with _slots:
            return fn(*args, **kwargs)
    return wrapper


def number(value) -> float | None:
    """Yahoon ``info``-kentän luku: kokonais- tai liukuluku, ei totuusarvo
    (Pythonissa ``True`` on luku 1) eikä NaN. Muuten None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return None
    return float(value)
