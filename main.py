"""Salkku — käynnistystiedosto.

    python main.py              avaa käyttöliittymän
    python main.py --report     tulostaa tilanteen tekstinä
    python main.py --offline    ei verkkohakua, vain välimuisti

Sama toimii myös muodossa ``python -m salkku``.
"""

from salkku.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
