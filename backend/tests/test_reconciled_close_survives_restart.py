"""A close found by reconcile() must reach disk before a restart can lose it.

2026-12-24: the operator closed TRX SHORT on Binance, the bot restarted inside
the same 15m candle, and the position came back open. The close lived only in
memory: `_persist_state` runs in the scan, which runs once per entry candle.
"""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend import bot_runner
from backend.bot_runner import BotRunner
from engine.lifecycle import PositionLifecycle
from engine.safe_orchestrator import SafeOrchestrator
from engine.safety.breaker import CircuitBreaker
from engine.safety.state import StateStore


def _orch(state_dir):
    """Real store, lifecycle, breaker and persist/restore code; no exchange."""
    orch = SafeOrchestrator.__new__(SafeOrchestrator)
    orch.store, orch.persist = StateStore(str(state_dir)), True
    orch.lifecycle = PositionLifecycle()
    orch.breaker = CircuitBreaker(starting_balance=1000.0)
    orch.breaker_state_sink = None
    orch.order_manager, orch.notification_mgr, orch.config = None, None, {}
    orch._planners, orch._processed_signals = {}, {}
    orch._journal_record_exit = MagicMock()
    orch._review_executor = MagicMock()
    return orch


def _close():
    return SimpleNamespace(symbol="TRX/USDT", direction="SHORT", entry=100.0, exit_price=101.0,
                           exit_reason="RECONCILED", pnl_usdt=-5.0,
                           order_id="42", opened_at="2026-12-24T21:15:44")


def _runner_with_open_short(state_dir):
    runner = BotRunner()
    runner.orch = _orch(state_dir)
    runner.orch.lifecycle.open_position(
        "TRX/USDT", "SHORT", 100.0, 5.0, 105.0, 95.0, 90.0)
    runner.orch._persist_state()
    return runner


def test_close_survives_a_restart_before_the_next_scan(tmp_path):
    runner = _runner_with_open_short(tmp_path)

    runner._sync_reconciled_close_to_logical(_close())

    restarted = _orch(tmp_path)
    restarted._restore_state()
    assert restarted.lifecycle.open_positions() == []
    assert restarted.lifecycle.positions[0]._reported_to_breaker is True
    assert restarted.breaker.consecutive_losses == 1
    assert restarted.breaker.current_balance == 995.0


def test_stop_during_the_db_write_does_not_lose_any_close(tmp_path, monkeypatch):
    """stop() cancels the loop task; no close may still wait behind a DB call."""
    runner = _runner_with_open_short(tmp_path)
    runner.orch.lifecycle.open_position(
        "ADA/USDT", "SHORT", 100.0, 5.0, 105.0, 95.0, 90.0)
    runner.orch._persist_state()
    second = _close()
    second.symbol = "ADA/USDT"
    runner.cfg = {"operation": {"check_interval_sec": 30, "dry_run": False}}
    runner.order_mgr = MagicMock()
    runner.order_mgr.reconcile.return_value = [_close(), second]
    runner.stopped = False

    async def scenario():
        in_db = asyncio.Event()

        async def slow_db(**_):
            in_db.set()
            await asyncio.sleep(60)

        monkeypatch.setattr(bot_runner.db, "record_trade_close", slow_db)
        task = asyncio.create_task(runner._run_loop())
        await asyncio.wait_for(in_db.wait(), timeout=10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())

    restarted = _orch(tmp_path)
    restarted._restore_state()
    assert restarted.lifecycle.open_positions() == []
    assert restarted.breaker.consecutive_losses == 2


def test_one_close_books_one_logical_position(tmp_path, monkeypatch):
    """A second record of the same symbol and side must not be closed with it."""
    runner = _runner_with_open_short(tmp_path)
    runner.orch.lifecycle.open_position(
        "TRX/USDT", "SHORT", 101.0, 5.0, 106.0, 96.0, 91.0)
    monkeypatch.setattr(bot_runner.db, "record_trade_close", AsyncMock())

    asyncio.run(runner._persist_closes([_close()]))

    assert len(runner.orch.lifecycle.open_positions()) == 1
    assert runner.orch.breaker.consecutive_losses == 1
