"""A start that fails must tell the operator.

Bug: only the "previous run is still running" failure sent an alert. After any
other one (config, credentials, margin setup, an exchange error) healthz says
"suspended / trading_not_started", which looks like a deliberate stop: autoheal
and the alerter stay quiet while open positions are not managed.
"""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.bot_runner import BotRunner


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.setenv("EFLOUD_CONFIG_PATH", "configs/__nonexistent__.yaml")
    r = BotRunner()
    r.notifier = MagicMock()
    r.runtime_state = MagicMock()
    r.runtime_state.is_in_crash_loop.return_value = False
    return r


async def _start(runner):
    try:
        await runner.start()
    finally:
        await asyncio.sleep(0.05)       # the alert is sent from a pool thread


def _alerts(runner):
    return [c.args[0] for c in runner.notifier.send.call_args_list]


async def test_a_refused_start_alerts_once(runner):
    await _start(runner)
    assert len(_alerts(runner)) == 1 and "Config not found" in _alerts(runner)[0]


async def test_a_crashed_start_alerts_and_still_raises(runner):
    """autostart and /api/bot/start both rely on the exception."""
    runner._start_impl = AsyncMock(side_effect=RuntimeError("GET /x?signature=abc"))
    with pytest.raises(RuntimeError):
        await _start(runner)
    assert len(_alerts(runner)) == 1 and "RuntimeError" in _alerts(runner)[0]
    assert "signature" not in _alerts(runner)[0]        # request details stay in the log
    assert "RuntimeError" in runner.last_error


async def test_the_alert_survives_telegram_markdown(runner):
    """An unpaired "_" makes Telegram reject the whole message."""
    async def refuse():
        runner.last_error = "blocked (set EFLOUD_ALLOW_MAINNET=1) `x` *y* [z"
    runner._start_impl = refuse
    await _start(runner)
    assert len(_alerts(runner)) == 1 and not set("_*`[") & set(_alerts(runner)[0])


async def test_a_start_the_operator_stopped_does_not_alert(runner):
    async def stopped():
        runner._start_wanted = False
        runner.last_error = "Start cancelled"
    runner._start_impl = stopped
    await _start(runner)
    assert _alerts(runner) == []


async def test_a_stopped_start_that_crashes_does_not_alert(runner):
    async def stopped_and_crashed():
        runner._start_wanted = False
        raise RuntimeError("closed")
    runner._start_impl = stopped_and_crashed
    with pytest.raises(RuntimeError):
        await _start(runner)
    assert _alerts(runner) == []


async def test_a_successful_or_repeated_start_does_not_alert(runner):
    runner.last_error = "from an earlier attempt"
    runner.running = True
    await _start(runner)
    assert _alerts(runner) == []


async def test_a_crash_loop_is_reported_with_its_own_reason(runner):
    runner.last_error = "from an earlier attempt"
    runner.runtime_state.is_in_crash_loop.return_value = True
    runner.runtime_state.snapshot.return_value = {"crash_count": 3}
    await _start(runner)
    assert len(_alerts(runner)) == 1 and "rash loop" in _alerts(runner)[0]
