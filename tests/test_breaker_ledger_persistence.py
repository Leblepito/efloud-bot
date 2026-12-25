"""The breaker's trade ledger must survive a restart.

Bug: to_dict() did not write trades_today / trades_this_week, so both lists came
back empty after a restart. check() sums trades_today since UTC midnight, so
losses booked before a same-day restart stopped counting towards
daily_loss_pct_limit and the bot could lose the full daily limit again.

The weekly drawdown check reads only peak_balance / current_balance (already
persisted). trades_this_week feeds record_trade_correction, which recomputes the
consecutive-loss counter from it, so that path is covered here too.
"""
import json
from datetime import datetime, timedelta

import pytest

from engine.safety.breaker import BreakerState, CircuitBreaker

NOW = datetime(2026, 6, 5, 12, 0, 0)


def _breaker() -> CircuitBreaker:
    # 3% of 1000 = 30 USDT a day; the other limits are out of the way.
    return CircuitBreaker(daily_loss_pct_limit=3.0, weekly_drawdown_pct_limit=50.0,
                          consecutive_loss_limit=99, starting_balance=1000.0)


def _restart(src: CircuitBreaker) -> CircuitBreaker:
    """Round-trip through real JSON, as StateStore does."""
    restored = _breaker()
    restored.restore_from_dict(json.loads(json.dumps(src.to_dict())))
    return restored


def test_losses_before_a_restart_count_towards_the_daily_limit():
    b = _breaker()
    b.record_trade(-15.0, timestamp=NOW - timedelta(hours=2))
    b.record_trade(-14.0, timestamp=NOW - timedelta(hours=1))
    assert b.check(now=NOW).state == BreakerState.OPEN  # -2.9%

    restored = _restart(b)
    assert restored.check(now=NOW).state == BreakerState.OPEN
    restored.record_trade(-2.0, timestamp=NOW)

    status = restored.check(now=NOW)
    assert status.state == BreakerState.TRIPPED  # -3.1%
    assert "Daily loss" in status.reason


def test_yesterdays_loss_is_not_counted_today_after_a_restart():
    b = _breaker()
    b.record_trade(-29.0, timestamp=NOW - timedelta(hours=14))  # 22:00 yesterday
    restored = _restart(b)
    restored.record_trade(-2.0, timestamp=NOW)
    assert restored.check(now=NOW).state == BreakerState.OPEN


def test_repeated_restarts_do_not_multiply_trades():
    b = _breaker()
    b.record_trade(-10.0, timestamp=NOW, trade_id="A")
    for _ in range(3):
        b = _restart(b)
    # Restoring twice into the same instance must replace, not append.
    b.restore_from_dict(b.to_dict())
    assert len(b.trades_today) == len(b.trades_this_week) == 1
    assert b.check(now=NOW).metrics["daily_pnl"] == -10.0
    assert b.current_balance == 990.0


def test_correction_after_a_restart_restores_the_loss_streak():
    """loss, loss, estimated win; the audit turns the win into a loss → 3."""
    b = _breaker()
    b.record_trade(-1.0, timestamp=NOW, trade_id="A")
    b.record_trade(-1.0, timestamp=NOW, trade_id="B")
    b.record_trade(+0.5, timestamp=NOW, trade_id="C")
    restored = _restart(b)
    restored.record_trade_correction(old_pnl=0.5, new_pnl=-1.0, trade_id="C")
    assert restored.consecutive_losses == 3


def test_correction_after_a_restart_reaches_the_daily_sum():
    """Both lists share the same dicts; the restore must keep it that way."""
    b = _breaker()
    b.record_trade(+0.5, timestamp=NOW, trade_id="C")
    restored = _restart(b)
    restored.record_trade_correction(old_pnl=0.5, new_pnl=-31.0, trade_id="C")
    assert restored.check(now=NOW).state == BreakerState.TRIPPED


def test_old_state_file_without_the_ledger_still_loads():
    payload = _breaker().to_dict()
    payload.pop("trades_this_week", None)
    payload["consecutive_losses"] = 2
    restored = _breaker()
    restored.restore_from_dict(payload)
    assert restored.trades_today == restored.trades_this_week == []
    assert restored.consecutive_losses == 2
    assert restored.check(now=NOW).state == BreakerState.OPEN


@pytest.mark.parametrize("ledger", [
    None, "garbage", 7,
    [None, "x", {}, {"pnl": -1.0}, {"pnl": -1.0, "ts": "not-a-date"},
     {"pnl": None, "ts": NOW.isoformat()}, {"pnl": "x", "ts": NOW.isoformat()}],
    # OverflowError: outside the datetime / float range
    [{"pnl": -1.0, "ts": "0001-01-01T00:00:00+05:00"}],
    [{"pnl": 10 ** 400, "ts": NOW.isoformat()}],
])
def test_a_damaged_ledger_never_blocks_the_halt_restore(ledger):
    """_restore_state swallows exceptions, so raising here would un-halt the bot."""
    src = _breaker()
    src._halt("manual kill switch")
    payload = src.to_dict()
    payload["trades_this_week"] = ledger
    restored = _breaker()
    restored.restore_from_dict(payload)
    assert restored.trades_this_week == []
    assert restored.check(now=NOW).state == BreakerState.HALTED


def test_a_damaged_entry_does_not_drop_the_valid_ones():
    b = _breaker()
    b.record_trade(-29.0, timestamp=NOW)
    payload = b.to_dict()
    payload["trades_this_week"].insert(0, {"pnl": -1.0})
    restored = _breaker()
    restored.restore_from_dict(payload)
    assert restored.check(now=NOW).metrics["daily_pnl"] == -29.0


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_a_non_finite_pnl_does_not_disable_the_daily_limit_after_a_restart(bad):
    """A stored NaN would make every daily-loss comparison False until midnight."""
    b = _breaker()
    b.record_trade(-29.0, timestamp=NOW)
    payload = b.to_dict()
    payload["trades_this_week"].append({"pnl": bad, "ts": NOW.isoformat()})
    restored = _breaker()
    restored.restore_from_dict(json.loads(json.dumps(payload)))
    assert restored.check(now=NOW).metrics["daily_pnl"] == -29.0
    restored.record_trade(-2.0, timestamp=NOW)
    assert restored.check(now=NOW).state == BreakerState.TRIPPED


def test_a_win_before_a_restart_offsets_later_losses_as_without_one():
    """The daily limit is on the net PnL of the day, with or without a restart."""
    b = _breaker()
    b.record_trade(+20.0, timestamp=NOW)
    restored = _restart(b)
    for breaker in (b, restored):
        breaker.record_trade(-49.0, timestamp=NOW)
        assert breaker.check(now=NOW).state == BreakerState.OPEN  # -2.9%
        breaker.record_trade(-1.0, timestamp=NOW)
        assert breaker.check(now=NOW).state == BreakerState.TRIPPED  # -3.0%


def test_a_trade_without_pnl_does_not_break_the_state_write():
    """record_trade(None) leaves such an entry behind (bug-hunt #13)."""
    b = _breaker()
    with pytest.raises(TypeError):
        b.record_trade(None, timestamp=NOW)
    b.record_trade(-5.0, timestamp=NOW)
    assert [t["pnl"] for t in _restart(b).trades_this_week] == [-5.0]


def test_orchestrator_restart_counts_a_closed_trade_once(tmp_path):
    """breaker.json carries the loss and positions.json carries
    _reported_to_breaker, so STEP 5 must not book the same close again."""
    from backend.tests.test_breaker_state_roundtrip import _MINIMAL_CFG
    from engine.safe_orchestrator import SafeOrchestrator

    def boot():
        return SafeOrchestrator(_MINIMAL_CFG, state_dir=str(tmp_path), persist=True)

    orch = boot()  # starting_balance 10000, daily limit 3% = 300 USDT
    pos = orch.lifecycle.open_position("FIL/USDT", "LONG", 10.0, 29.0,
                                       sl=0.5, tp1=20.0, tp2=None)
    orch.lifecycle.close_position(pos, 0.0001, "SL")
    orch._report_closed_to_breaker([], now=NOW)
    loss = pos.realized_pnl
    assert -300.0 < loss < -280.0
    orch._persist_state()

    orch = boot()
    actions = []
    orch._report_closed_to_breaker(actions, now=NOW)
    assert actions == []
    status = orch.breaker.check(now=NOW)
    assert status.state == BreakerState.OPEN
    assert status.metrics["daily_pnl"] == round(loss, 2)

    orch.breaker.record_trade(-20.0, timestamp=NOW)
    assert orch.breaker.check(now=NOW).state == BreakerState.TRIPPED
