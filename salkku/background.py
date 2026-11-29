"""Verkkohaut taustasäikeissä — yksi mekanismi koko ohjelmalle.

Kolme periaatetta, jotka ennen toteutettiin jokaisessa hakumoduulissa
erikseen:

* **Daemon-säikeet**, ei ``ThreadPoolExecutor``ia: sen säikeet liitetään
  ohjelman sulkeutuessa, joten jumiin jäänyt pyyntö pitäisi prosessin
  hengissä vielä ikkunan sulkemisen jälkeen.
* **Hakusäie ei kirjoita kantaan**: kantaa käyttää vain lataava säie
  (käyttöliittymän ``LoadWorker``), jottei kaksi säiettä kirjoita samaan
  SQLite-yhteyteen limittäin. :func:`completed` antaa tulokset kutsujan
  säikeeseen, joka kirjaa ne.
* **Kaatunut lataus ei jätä töitä kesken** (:class:`Jobs`): odottamaan
  jäänyt työ (esim. avattu Nordnet-istunto) perutaan heti.

Yahoo-pyyntöjen yhteinen katto on erikseen (:mod:`salkku.yahoo`).
"""

from __future__ import annotations

import queue
import threading
from collections.abc import Callable, Iterable, Iterator
from typing import Any


class Task:
    """Aja ``fn(*args, **kwargs)`` taustasäikeessä; :meth:`result` odottaa ja
    palauttaa tuloksen tai nostaa sen poikkeuksen kutsujan säikeessä."""

    def __init__(self, fn: Callable, *args, name: str = "salkku-haku", **kwargs) -> None:
        self._value: Any = None
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, args=(fn, args, kwargs),
                                        daemon=True, name=name)
        self._thread.start()

    def _run(self, fn, args, kwargs) -> None:
        try:
            self._value = fn(*args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 — välitetään result()iin
            self._error = exc

    def wait(self, timeout: float | None = None) -> bool:
        """Odota enintään ``timeout`` s. True = valmis."""
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def result(self):
        self._thread.join()
        if self._error is not None:
            raise self._error
        return self._value


class Outcome:
    """Yhden alkion tulos (:func:`completed`): :meth:`result` palauttaa
    arvon tai nostaa työn poikkeuksen, kuten ``Future.result``."""

    __slots__ = ("_error", "_value")

    def __init__(self, value: Any = None, error: BaseException | None = None) -> None:
        self._value, self._error = value, error

    def result(self):
        if self._error is not None:
            raise self._error
        return self._value


def completed(items: Iterable, work: Callable, workers: int,
              name: str = "salkku-haku") -> Iterator[tuple[Any, Outcome]]:
    """Aja ``work(alkio)`` jokaiselle alkiolle rinnakkain (enintään
    ``workers`` daemon-säiettä) ja anna ``(alkio, Outcome)`` sitä mukaa kuin
    ne valmistuvat — kutsujan säikeessä, joten kutsuja voi kirjata tulokset
    kantaan. Jos kutsuja lopettaa kesken (poikkeus), säikeet käsittelevät
    jo aloitetut alkiot taustalla eivätkä estä ohjelman sulkeutumista."""
    todo = list(items)
    if not todo:
        return
    done: queue.Queue = queue.Queue()
    pending = iter(todo)
    lock = threading.Lock()
    end = object()

    def worker() -> None:
        while True:
            with lock:
                item = next(pending, end)
            if item is end:
                return
            try:
                outcome = Outcome(work(item))
            except BaseException as exc:  # noqa: BLE001 — välitetään kutsujalle
                outcome = Outcome(error=exc)
            done.put((item, outcome))

    for _ in range(max(1, min(workers, len(todo)))):
        threading.Thread(target=worker, daemon=True, name=name).start()
    for _ in todo:
        yield done.get()


def run_all(items: Iterable, work: Callable, workers: int,
            name: str = "salkku-haku") -> list:
    """:func:`completed` alkuperäisessä järjestyksessä: ``[work(alkio)]``.
    Ensimmäinen poikkeus nostetaan (kuten ``ThreadPoolExecutor.map``)."""
    todo = list(enumerate(items))
    out: list = [None] * len(todo)
    for (i, _item), outcome in completed(todo, lambda pair: work(pair[1]), workers, name):
        out[i] = outcome.result()
    return out


class Jobs:
    """Latauksen taustatyöt: ``with Jobs() as jobs: jobs.start(...)``.

    Jos ``with``-lohko päättyy poikkeukseen, jokaisen :meth:`adopt`illa
    annetun työn ``cancel()`` kutsutaan heti — esim. Nordnet-istunto
    suljetaan, eikä sen säie jää odottamaan rahastolistaa. Tavalliset
    tehtävät (:meth:`start`) ovat daemon-säikeitä eivätkä vaadi perumista."""

    def __init__(self) -> None:
        self._cancellable: list = []

    def __enter__(self) -> Jobs:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None:
            return
        for job in self._cancellable:
            try:
                job.cancel()
            except Exception:  # noqa: BLE001 — alkuperäinen poikkeus on tärkeämpi
                pass

    def start(self, fn: Callable, *args, **kwargs) -> Task:
        return Task(fn, *args, **kwargs)

    def adopt(self, job):
        """Peru ``job`` (jolla on ``cancel()``), jos lataus kaatuu."""
        self._cancellable.append(job)
        return job
