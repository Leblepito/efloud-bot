"""Two locks taken from smc-engine's KillSwitch. Both are off unless configured, can only
stop new entries, and need a manual reset.
"""
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest
import yaml

from engine import SafeOrchestrator
from engine.safety.breaker import BreakerState, CircuitBreaker
from exchange import OrderManager

LIVE = "configs/config.phase2_1k.yaml"
T0 = datetime(2026, 1, 5, 12)


# ── lock after a long losing streak ─────────────────────────────────

def breaker(limit=5, **kw):
    return CircuitBreaker(starting_balance=10_000.0, consecutive_loss_limit=3,
                          consecutive_loss_pause_minutes=120,
                          consecutive_loss_halt_limit=limit, **kw)


def lose(b, n, start=T0, pnl=-1.0):
    """n closed trades, one every 3 hours, with a breaker check after each."""
    for i in range(n):
        at = start + timedelta(hours=3 * i)
        b.record_trade(pnl, timestamp=at, trade_id=f"{start}-{i}")
        b.check(now=at)
    return b.status.state


def test_streak_lock_is_off_by_default():
    b = CircuitBreaker(starting_balance=10_000.0, consecutive_loss_limit=3)
    lose(b, 12)
    assert b.status.state is not BreakerState.HALTED


def test_streak_counts_across_the_short_pauses():
    b = breaker(5)
    assert lose(b, 3) is BreakerState.TRIPPED       # the existing pause still works
    assert lose(b, 1, T0 + timedelta(hours=9)) is BreakerState.OPEN
    assert lose(b, 1, T0 + timedelta(hours=12)) is BreakerState.HALTED
    b.check(now=T0 + timedelta(days=3))
    assert b.status.state is BreakerState.HALTED    # time does not release it


def test_a_loss_during_a_pause_still_locks():
    b = breaker(4)
    lose(b, 3)
    at = T0 + timedelta(hours=6, minutes=10)
    b.record_trade(-1.0, timestamp=at)
    assert b.check(now=at).state is BreakerState.HALTED


def test_a_win_ends_the_streak():
    b = breaker(5)
    lose(b, 4)
    b.record_trade(2.0, timestamp=T0 + timedelta(hours=12))
    assert lose(b, 4, T0 + timedelta(hours=15)) is not BreakerState.HALTED


def test_closes_booked_between_two_checks_lock_at_once():
    b = breaker(3)
    for i, pnl in enumerate((-1.0, -1.0, -1.0, 5.0)):       # the win must not hide the streak
        b.record_trade(pnl, timestamp=T0 + timedelta(minutes=i))
    assert b.status.state is BreakerState.HALTED


def test_a_correction_between_two_checks_locks_at_once():
    b = breaker(3)
    for i, pnl in enumerate((-1.0, 0.5, -1.0)):
        b.record_trade(pnl, timestamp=T0 + timedelta(minutes=i), trade_id=str(i))
    b.record_trade_correction(0.5, -0.5, trade_id="1")
    assert b.status.state is BreakerState.HALTED


def test_a_later_loss_does_not_replace_the_reason_of_a_halt():
    b = breaker(3)
    b._halt("Manual kill switch (frontend)")
    for i in range(3):
        b.record_trade(-1.0, timestamp=T0 + timedelta(minutes=i))
    assert b.status.reason == "Manual kill switch (frontend)"


def test_an_unconfirmed_result_does_not_end_the_streak():
    b = breaker(5)
    lose(b, 4)
    b.record_trade(0.0, timestamp=T0 + timedelta(hours=12), confirmed=False)
    assert lose(b, 1, T0 + timedelta(hours=15)) is BreakerState.HALTED


def test_a_win_corrected_to_a_loss_restores_the_streak():
    b = breaker(5)
    lose(b, 4)
    at = T0 + timedelta(hours=12)
    b.record_trade(0.5, timestamp=at, trade_id="x")
    b.record_trade_correction(0.5, -0.5, trade_id="x")
    assert b.check(now=at).state is BreakerState.HALTED


def test_manual_reset_starts_a_new_streak():
    b = breaker(5)
    lose(b, 5)
    b.manual_reset()
    assert b.check(now=T0 + timedelta(hours=13)).state is BreakerState.OPEN
    assert lose(b, 1, T0 + timedelta(hours=15)) is BreakerState.OPEN


def test_streak_and_reset_survive_a_restart():
    b = breaker(5)
    lose(b, 4)
    again = breaker(5)
    again.restore_from_dict(b.to_dict())
    assert lose(again, 1, T0 + timedelta(hours=12)) is BreakerState.HALTED

    again.manual_reset()
    third = breaker(5)
    third.restore_from_dict(again.to_dict())
    assert third.check(now=T0 + timedelta(hours=13)).state is BreakerState.OPEN


@pytest.mark.parametrize("bad", [-1, 2.5, "8", True])
def test_invalid_streak_limit_stops_startup(bad):
    with pytest.raises(ValueError, match="consecutive_loss_halt_limit"):
        breaker(bad)


# ── lock on an exchange position the bot does not know ──────────────

def bot(tmp_path, positions, **safety):
    """Orchestrator with a real OrderManager over a fake exchange."""
    client = MagicMock()
    client.to_ccxt_symbol = lambda s: s
    client.get_open_positions.side_effect = lambda: [
        {"symbol": f"{s}:USDT", "contracts": 1.0, "side": "long", "entryPrice": 100.0}
        for s in positions]
    client.exchange.fetch_open_orders.return_value = []
    client.exchange.fapiPrivateGetOpenAlgoOrders.return_value = []
    om = OrderManager(client, dry_run=False, state_dir=str(tmp_path / "om"))
    om.orphan_protector = MagicMock()
    om.orphan_protector.protect_cycle.return_value = []
    cfg = yaml.safe_load(open(LIVE, encoding="utf-8"))
    cfg["safety"].update(starting_balance=1000.0, **safety)
    orch = SafeOrchestrator(cfg, state_dir=str(tmp_path), order_manager=om, freshness_check=False)
    return orch, om


def test_unknown_position_does_not_lock_by_default(tmp_path):
    orch, om = bot(tmp_path, ["ETH/USDT"])
    for _ in range(3):
        om.reconcile()
    assert orch.breaker.status.state is BreakerState.OPEN


def test_unknown_position_locks_on_the_second_sighting_and_is_saved(tmp_path):
    orch, om = bot(tmp_path, ["ETH/USDT"], halt_on_unknown_position=True)
    om.reconcile()
    assert orch.breaker.status.state is BreakerState.OPEN
    om.reconcile()
    assert orch.breaker.status.state is BreakerState.HALTED
    assert "ETH/USDT" in orch.breaker.status.reason
    assert om.entry_halted()
    assert om.orphan_protector.protect_cycle.call_count == 2    # its stop is still handled
    assert orch.store.load("breaker")["state"] == "HALTED"


def test_a_position_seen_once_does_not_lock(tmp_path):
    seen = ["ETH/USDT"]
    orch, om = bot(tmp_path, seen, halt_on_unknown_position=True)
    om.reconcile()
    seen.clear()
    om.reconcile()
    seen.append("ETH/USDT")
    om.reconcile()
    assert orch.breaker.status.state is BreakerState.OPEN


def test_an_entry_in_progress_is_not_an_unknown_position(tmp_path):
    orch, om = bot(tmp_path, ["ETH/USDT"], halt_on_unknown_position=True)
    om._opening.add(1)
    for _ in range(3):
        om.reconcile()
    assert orch.breaker.status.state is BreakerState.OPEN


def test_an_existing_halt_keeps_its_reason(tmp_path):
    orch, om = bot(tmp_path, ["ETH/USDT"], halt_on_unknown_position=True)
    orch.breaker._halt("Weekly drawdown")
    om.reconcile()
    om.reconcile()
    assert orch.breaker.status.reason == "Weekly drawdown"


def test_a_failed_save_keeps_the_lock_and_reconcile_running(tmp_path):
    orch, om = bot(tmp_path, ["ETH/USDT"], halt_on_unknown_position=True)
    orch.store.save = MagicMock(side_effect=OSError("disk full"))
    om.reconcile()
    assert om.reconcile() == []
    assert orch.breaker.status.state is BreakerState.HALTED


@pytest.mark.parametrize("bad", ["false", 1])
def test_invalid_unknown_position_switch_stops_startup(tmp_path, bad):
    with pytest.raises(ValueError, match="halt_on_unknown_position"):
        bot(tmp_path, [], halt_on_unknown_position=bad)


# ── config ──────────────────────────────────────────────────────────

def test_live_config_keeps_both_locks_off():
    safety = yaml.safe_load(open(LIVE, encoding="utf-8"))["safety"]
    assert not safety.get("consecutive_loss_halt_limit")
    assert not safety.get("halt_on_unknown_position")


def test_configured_streak_limit_reaches_the_breaker(tmp_path):
    orch, _ = bot(tmp_path, [], consecutive_loss_halt_limit=10)
    assert orch.breaker.consec_halt_limit == 10
