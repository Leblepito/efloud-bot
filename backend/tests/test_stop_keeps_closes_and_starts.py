"""Stop and restart must not lose a close or leave the bot down without a word.

Bugs: stop() cancelled the loop while reconcile() ran in its thread, so the
closes it returned were dropped: MAX_HOLD and REVERSE never reached the breaker
and no close reached the DB. A restart during the last awaits of a start left
the bot stopped. A start that gave up waiting told only its caller.
"""
import asyncio
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml

import backend.bot_runner as mod
from backend.tests.test_reconciled_close_survives_restart import (
    _close, _orch, _runner_with_open_short)
from backend.tests.test_restart_waits_for_old_scan import Scan, runner  # noqa: F401


@pytest.mark.parametrize("reason", ["RECONCILED", "MAX_HOLD", "REVERSE"])
async def test_stop_during_reconcile_keeps_the_close(tmp_path, monkeypatch, reason):
    db = MagicMock(log_audit=AsyncMock(), record_trade_close=AsyncMock())
    monkeypatch.setattr(mod, "db", db)
    r = _runner_with_open_short(tmp_path)
    r.cfg = {"operation": {"check_interval_sec": 60, "dry_run": False}}
    r.runtime_state = MagicMock()
    inside, release, pos = threading.Event(), threading.Event(), _close()
    pos.exit_reason = reason

    def reconcile():
        inside.set()
        assert release.wait(5)
        return [pos]

    r.order_mgr = MagicMock(reconcile=reconcile)
    r.running = True
    r.task = asyncio.create_task(r._run_loop())
    assert await asyncio.to_thread(inside.wait, 5)

    threading.Timer(0.3, release.set).start()
    await asyncio.wait_for(r.stop(), 5)          # main.py closes the DB right after

    restarted = _orch(tmp_path)
    restarted._restore_state()
    assert restarted.lifecycle.open_positions() == []
    assert restarted.breaker.current_balance == 995.0
    db.record_trade_close.assert_awaited_once()


async def test_stop_does_not_wait_forever_for_reconcile(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "db", MagicMock(log_audit=AsyncMock()))
    r = _runner_with_open_short(tmp_path)
    r.cfg = {"operation": {"check_interval_sec": 60, "dry_run": False}}
    r.reconcile_wait_sec = 0.2
    inside, release = threading.Event(), threading.Event()

    def reconcile():
        inside.set()
        release.wait(10)
        return []

    r.order_mgr = MagicMock(reconcile=reconcile)
    r.task = asyncio.create_task(r._run_loop())
    assert await asyncio.to_thread(inside.wait, 5)

    try:
        await asyncio.wait_for(r.stop(), 3)
    finally:
        release.set()


@pytest.fixture
def starting(tmp_path, monkeypatch):
    """A real start() in dry-run that can be held at one of its DB calls."""
    cfg = yaml.safe_load(open("configs/config.phase2_1k.yaml", encoding="utf-8"))
    cfg["operation"].update(dry_run=True, state_dir=str(tmp_path / "state"))
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    monkeypatch.setenv("EFLOUD_CONFIG_PATH", str(path))
    monkeypatch.setattr(mod.MainnetGuard, "check", lambda **_kw: True)
    monkeypatch.setattr(mod, "BinanceClient", MagicMock())
    monkeypatch.setattr(mod, "SymbolUniverse", MagicMock())
    db = MagicMock(pool=None, log_audit=AsyncMock(), upsert_breaker_state=AsyncMock(),
                   load_breaker_state=AsyncMock(return_value=None))
    monkeypatch.setattr(mod, "db", db)
    r = mod.BotRunner()
    r.notifier = MagicMock()
    r._run_loop = AsyncMock(side_effect=lambda: None)
    r._run_sentiment_loop = AsyncMock()
    r._ws_start = MagicMock()
    r.held, r.go_on = asyncio.Event(), asyncio.Event()

    async def hold_once(*args):
        if (args and args[0] != "bot_started") or r.held.is_set():
            return None
        r.held.set()
        await r.go_on.wait()

    r.hold = lambda name: setattr(db, name, hold_once)
    return r


@pytest.mark.parametrize("db_call", ["load_breaker_state", "log_audit"])
async def test_restart_late_in_a_start_still_ends_in_a_running_bot(starting, db_call):
    r = starting
    r.hold(db_call)
    first = asyncio.create_task(r.start())
    await asyncio.wait_for(r.held.wait(), 10)
    old = r.order_mgr

    second = asyncio.create_task(r.restart())
    await asyncio.sleep(0.2)
    r.go_on.set()
    await asyncio.wait_for(asyncio.gather(first, second), 10)

    assert r.running is True and r.stopped is False
    assert r.last_error is None
    assert r.order_mgr is not old               # the old one has its entry gate closed
    await r.stop()


@pytest.mark.parametrize("db_call", ["load_breaker_state", "log_audit"])
async def test_stop_late_in_a_start_leaves_nothing_running(starting, db_call):
    r = starting
    r.hold(db_call)
    start = asyncio.create_task(r.start())
    await asyncio.wait_for(r.held.wait(), 10)

    await r.stop()
    r.go_on.set()
    await asyncio.wait_for(start, 10)

    assert r.running is False and r.stopped is True
    assert "cancelled" in r.last_error
    assert all(t is None or t.done() for t in (r.task, r.sentiment_task, r.pubsub_task))


async def test_operator_is_told_when_start_gives_up(runner):  # noqa: F811
    runner.notifier = MagicMock()
    runner.old_work_wait_sec = 0.2
    scan = Scan(runner)
    await scan.started()

    await asyncio.wait_for(runner.restart(), 5)
    scan.release.set()
    await asyncio.sleep(0.2)

    runner.notifier.send.assert_called_once()
    assert "still running" in runner.notifier.send.call_args.args[0]


async def test_reconcile_created_just_before_a_stop_does_not_run_after_it(tmp_path, monkeypatch):
    """stop() can land after the loop created the task and before the task ran."""
    monkeypatch.setattr(mod, "db", MagicMock(log_audit=AsyncMock()))
    r = _runner_with_open_short(tmp_path)
    r.cfg = {"operation": {"check_interval_sec": 60, "dry_run": False}}
    r.order_mgr = MagicMock()
    create_task = asyncio.create_task

    def stop_lands_here(coro, **kw):
        task = create_task(coro, **kw)
        r.stopped, r._run_id = True, r._run_id + 1      # first lines of stop()
        return task

    loop_task = create_task(r._run_loop())
    monkeypatch.setattr(mod.asyncio, "create_task", stop_lands_here)
    await asyncio.sleep(0.3)
    loop_task.cancel()

    assert r._reconcile_task.done()
    r.order_mgr.reconcile.assert_not_called()
