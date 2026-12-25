"""stop() cancels the asyncio tasks, but a scan already running in its thread goes on.

Bug: after a restart that thread still had the old breaker and order manager, so
a kill switch on the new ones could not stop its entry. For its remaining symbols
it read the new ones and ran next to the new scan.
"""
import asyncio
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest

import backend.bot_runner as mod
from backend.bot_runner import BotRunner
from tests.test_single_target_partial_fill import FakeExchange, make


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.setenv("EFLOUD_CONFIG_PATH", "configs/__nonexistent__.yaml")
    monkeypatch.setattr(mod, "db", MagicMock(
        log_audit=AsyncMock(), reap_dead_instances=AsyncMock(return_value=0)))
    r = BotRunner()
    r.cfg = {"operation": {"check_interval_sec": 60, "dry_run": True},
             "timeframes": {"htf": "4h", "mtf": "1h", "entry": "15m"}}
    r.instance_mgr = MagicMock(heartbeat=AsyncMock())
    r.universe = MagicMock(resolve=MagicMock(return_value=["A/USDT", "B/USDT"]))
    r.client, r.orch = MagicMock(), MagicMock()
    r.order_mgr, _, _ = make(FakeExchange(0.0, side="long", live=()))
    r.order_mgr.positions = []
    r.runtime_state = MagicMock()
    r.runtime_state.is_in_crash_loop.return_value = False
    return r


class Scan:
    """A cycle that hangs in the scan thread until released."""

    def __init__(self, runner):
        self.inside, self.release, self.symbols = threading.Event(), threading.Event(), []
        runner.orch.run_cycle = self.run_cycle
        runner.running = True
        runner.task = asyncio.create_task(runner._run_loop())

    def run_cycle(self, symbol, **_kw):
        self.symbols.append(symbol)
        self.inside.set()
        assert self.release.wait(10)

    async def started(self):
        assert await asyncio.to_thread(self.inside.wait, 5)


def _entry(om):
    return om.open_position("BTC/USDT", "LONG", 1.0, 100.0, 95.0, 105.0, 110.0)


async def test_no_entry_is_sent_once_the_bot_is_stopping(runner):
    create_order = runner.order_mgr.client.exchange.create_order = MagicMock()

    await runner.stop()

    assert _entry(runner.order_mgr) is None
    create_order.assert_not_called()


async def test_start_waits_for_the_old_scan(runner):
    scan = Scan(runner)
    await scan.started()

    restart = asyncio.create_task(runner.restart())
    await asyncio.sleep(0.3)
    waited, stopped = not restart.done(), runner.stopped
    scan.release.set()
    await asyncio.wait_for(restart, 5)

    assert waited and stopped
    assert "Config not found" in runner.last_error      # it went on to start


async def test_old_scan_leaves_its_remaining_symbols_to_the_new_run(runner):
    scan = Scan(runner)
    await scan.started()

    restart = asyncio.create_task(runner.restart())
    await asyncio.sleep(0.1)
    scan.release.set()
    await asyncio.wait_for(restart, 5)
    await asyncio.sleep(0.2)

    assert scan.symbols == ["A/USDT"]
    assert runner.last_scan_candle_ts == 0       # the new run scans this candle


async def test_start_refuses_if_the_old_scan_does_not_end(runner):
    runner.old_work_wait_sec = 0.2
    scan = Scan(runner)
    await scan.started()

    await asyncio.wait_for(runner.restart(), 5)
    scan.release.set()

    assert "still running" in runner.last_error
    assert runner.stopped is True and runner.running is False


async def test_start_waits_for_an_entry_outside_the_scan(runner):
    """Pub/Sub entries run in their own thread."""
    runner.order_mgr._opening.add(1)
    runner.old_work_wait_sec = 0.2

    await runner.restart()

    assert "still running" in runner.last_error


async def test_stop_pressed_while_start_waits_wins(runner):
    scan = Scan(runner)
    await scan.started()
    restart = asyncio.create_task(runner.restart())
    await asyncio.sleep(0.2)

    await runner.stop()
    scan.release.set()
    await asyncio.wait_for(restart, 5)

    assert runner.stopped is True
    assert "cancelled" in runner.last_error


async def test_work_queued_before_a_stop_does_not_run_later(runner):
    """A pool thread can pick the job up only after stop() and start()."""
    job, run_id = MagicMock(), runner._run_id

    await runner.stop()
    await runner.start()
    runner._run_tracked(run_id, job, ())

    job.assert_not_called()


async def test_second_restart_during_the_wait_still_ends_in_a_start(runner):
    scan = Scan(runner)
    await scan.started()
    first = asyncio.create_task(runner.restart())
    await asyncio.sleep(0.2)
    second = asyncio.create_task(runner.restart())
    await asyncio.sleep(0.2)

    scan.release.set()
    await asyncio.wait_for(asyncio.gather(first, second), 5)

    assert runner.stopped is False
    assert "Config not found" in runner.last_error


async def test_start_waits_for_a_stop_that_is_still_finishing(runner):
    """Otherwise that stop cancels the task of the new run."""
    audit = asyncio.Event()

    async def slow_audit(*_a):
        await audit.wait()

    mod.db.log_audit = slow_audit
    stop = asyncio.create_task(runner.stop())
    await asyncio.sleep(0.05)
    start = asyncio.create_task(runner.start())
    await asyncio.sleep(0.2)
    waited = not start.done()

    audit.set()
    await asyncio.wait_for(asyncio.gather(stop, start), 5)

    assert waited
    assert runner.stopped is False
