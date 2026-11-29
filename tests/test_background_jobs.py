"""Taustahaut: yhteinen säiemekanismi ja vaiheistettu lataus."""

from __future__ import annotations

import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from salkku import background


class _Cancellable:
    def __init__(self):
        self.cancelled = 0

    def cancel(self):
        self.cancelled += 1


def test_kaikki_alkiot_myos_none_kasitellaan():
    """Ennen: live._run_daemon lopetti työntekijän None-alkioon."""
    got = [o.result() for _item, o in background.completed([None, 0, "", None], repr, 2)]
    assert sorted(got) == sorted(["None", "0", "''", "None"])
    assert background.run_all([None, 1, None], lambda x: x, 3) == [None, 1, None]


def test_tulokset_kutsujan_saikeessa_ja_alkuperaisessa_jarjestyksessa():
    main = threading.get_ident()
    seen_in = set()
    for _item, outcome in background.completed(range(20), lambda i: i, 4):
        seen_in.add(threading.get_ident())
        outcome.result()
    assert seen_in == {main}
    # Samat arvot eri kohdissa (id()-avain sekoittaisi nämä).
    assert background.run_all(["a", "b", "a", "a"], str.upper, 4) == ["A", "B", "A", "A"]


def test_tyon_poikkeus_valittyy_alkiolle():
    def work(x):
        if x == 2:
            raise ValueError("verkko")
        return x

    outcomes = dict(background.completed([1, 2, 3], work, 3))
    assert outcomes[1].result() == 1 and outcomes[3].result() == 3
    with pytest.raises(ValueError, match="verkko"):
        outcomes[2].result()
    with pytest.raises(ValueError, match="verkko"):
        background.run_all([1, 2, 3], work, 3)


def test_saikeet_ovat_daemon_saikeita():
    flags = background.run_all(range(5), lambda _i: threading.current_thread().daemon, 5)
    assert all(flags)
    assert background.Task(lambda: threading.current_thread().daemon).result()


def test_task_wait_aikaraja():
    release = threading.Event()
    job = background.Task(release.wait, 5)
    started = time.monotonic()
    assert job.wait(0.05) is False
    assert time.monotonic() - started < 1
    release.set()
    assert job.wait(2) is True and job.result() is True


def test_jobs_perii_vain_kaatuessa():
    ok, bad = _Cancellable(), _Cancellable()
    with background.Jobs() as jobs:
        jobs.adopt(ok)
    assert ok.cancelled == 0
    with pytest.raises(RuntimeError), background.Jobs() as jobs:
        jobs.adopt(bad)
        raise RuntimeError("kaatui")
    assert bad.cancelled == 1


def test_jobs_perumisvirhe_ei_peita_alkuperaista():
    class Broken:
        def cancel(self):
            raise OSError("istunto")

    later = _Cancellable()
    with pytest.raises(RuntimeError, match="alkuperäinen"), background.Jobs() as jobs:
        jobs.adopt(Broken())
        jobs.adopt(later)
        raise RuntimeError("alkuperäinen")
    assert later.cancelled == 1


def test_lataus_on_vaiheistettu():
    """Lataus koostuu neljästä vaiheesta, eikä palvelussa ole enää omaa
    säieapuria tai luokkatason Nordnet-tilaa."""
    from salkku import service

    for name in ("_read_transactions", "_prepare_instruments", "_fetch", "_compute"):
        assert callable(getattr(service.PortfolioService, name))
    assert not hasattr(service, "_Background")
    assert not hasattr(service.PortfolioService, "_pending_nordnet")


def test_hakumoduuleissa_ei_omia_saiepooleja():
    import inspect

    from salkku import fundamentals, live, market
    from salkku.ui import quote_lookup

    for mod in (market, fundamentals, live, quote_lookup):
        src = inspect.getsource(mod)
        assert "ThreadPoolExecutor(" not in src, mod.__name__
        assert "threading.Thread(" not in src, mod.__name__


def test_rinnakkaisajo_kasittelee_jokaisen_alkion_kerran():
    from salkku import background

    assert background.run_all(range(50), lambda i: i * 2, 8) == [i * 2 for i in range(50)]


def test_rinnakkaisajo_tyhjalla_listalla():
    from salkku import background

    assert background.run_all([], lambda _item: pytest.fail("ei pitäisi kutsua"), 8) == []
