"""Portfolio risk rules for the new bot: same-direction cap and half size in a drawdown.

Both are off unless configured, and can only reject an entry or make it smaller.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest
import yaml

from engine import SafeOrchestrator
from engine.safety.breaker import CircuitBreaker
from engine.safety.position_guard import PositionGuard
from engine.signals import Signal
from engine.smc_v2.setup_state import SetupCandidate
from engine.smc_v2.zones import ZoneSpec
from utils.logging import set_trace_id

LIVE = "configs/config.phase2_1k.yaml"
PROFILE = "configs/risk_profile.new_bot.yaml"


def held(symbol, direction="LONG", is_open=True, scenario_id=None):
    return SimpleNamespace(id=symbol, symbol=symbol, direction=direction, is_open=is_open,
                           scenario_id=scenario_id, avg_entry_price=100.0, remaining_size=0.1)


def ask(guard, positions, direction="LONG", symbol="NEW/USDT"):
    return guard.can_open_position(balance=10_000.0, entry=100.0, size=1.0,
                                   sl=98.0 if direction == "LONG" else 102.0, atr=1.0,
                                   direction=direction, symbol=symbol, existing_positions=positions)


# ── same-direction cap ──────────────────────────────────────────────

def test_cap_is_off_by_default():
    assert ask(PositionGuard(), [held(s) for s in "ABCDEFG"]).allowed


def test_third_long_is_rejected_at_cap_two():
    guard = PositionGuard(max_same_direction=2)
    assert ask(guard, [held("A")]).allowed
    res = ask(guard, [held("A"), held("B")])
    assert not res.allowed and "max_same_direction" in res.reason


def test_other_direction_and_closed_positions_do_not_count():
    guard = PositionGuard(max_same_direction=2)
    book = [held("A"), held("B", "SHORT"), held("C", "SHORT"), held("D", is_open=False)]
    assert ask(guard, book).allowed


def test_scenario_positions_count():
    guard = PositionGuard(max_same_direction=2)
    assert not ask(guard, [held("A"), held("B", scenario_id="s1")]).allowed


def test_cap_is_reported_before_the_reversal_reason():
    """An OPPOSITE_DIRECTION_EXISTS answer makes the caller close the open position first;
    if the cap then rejects the entry, that position was closed for nothing."""
    guard = PositionGuard(max_same_direction=2)
    res = ask(guard, [held("A"), held("B"), held("NEW/USDT", "SHORT")])
    assert not res.allowed and "max_same_direction" in res.reason


@pytest.mark.parametrize("bad", [-1, 1.5, "2", True])
def test_invalid_cap_stops_startup(bad):
    with pytest.raises(ValueError, match="max_same_direction"):
        PositionGuard(max_same_direction=bad)


# ── half size in a drawdown ─────────────────────────────────────────

def breaker(pct=15):
    return CircuitBreaker(starting_balance=1000.0, weekly_drawdown_pct_limit=90,
                          drawdown_half_size_pct=pct)


def test_half_size_is_off_by_default():
    b = CircuitBreaker(starting_balance=1000.0)
    b.sync_balance(100.0)
    assert b.entry_size_factor() == 1.0


def test_size_halves_at_the_threshold_and_returns_after_recovery():
    b = breaker()
    b.sync_balance(2000.0)
    b.sync_balance(1700.01)
    assert b.entry_size_factor() == 1.0
    b.sync_balance(1700.0)
    assert b.entry_size_factor() == 0.5
    b.sync_balance(1900.0)
    assert b.entry_size_factor() == 1.0


def test_weekly_rebase_and_manual_reset_do_not_restore_full_size():
    b = breaker()
    b.sync_balance(2000.0)
    b.sync_balance(1500.0)
    b.peak_set_at -= pd.Timedelta(days=8)
    b.check()
    assert b.peak_balance == 1500.0
    b.manual_reset()
    assert b.entry_size_factor() == 0.5


def test_closed_trade_estimate_does_not_raise_the_equity_peak():
    b = breaker()
    b.sync_balance(1000.0)      # exchange equity already includes the open profit
    b.record_trade(500.0)
    b.sync_balance(1000.0)
    assert b.entry_size_factor() == 1.0


def test_drawdown_survives_a_restart():
    b = breaker()
    b.sync_balance(2000.0)
    b.sync_balance(1500.0)
    again = breaker()
    again.restore_from_dict(b.to_dict())
    assert again.entry_size_factor() == 0.5


def test_state_written_before_this_rule_uses_its_weekly_peak():
    old = breaker().to_dict() | {"peak_balance": 2000.0, "current_balance": 1500.0}
    old.pop("equity_peak")
    b = breaker()
    b.restore_from_dict(old)
    assert b.entry_size_factor() == 0.5


@pytest.mark.parametrize("bad", [float("nan"), 0.0, -5.0])
def test_unusable_balance_gives_no_size(bad):
    b = breaker()
    b.current_balance = bad
    assert b.entry_size_factor() == 0.0


@pytest.mark.parametrize("bad", [-1, 100, "15", True, float("nan")])
def test_invalid_threshold_stops_startup(bad):
    with pytest.raises(ValueError, match="drawdown_half_size_pct"):
        breaker(bad)


# ── wiring: both entry paths ────────────────────────────────────────

@pytest.fixture(autouse=True)
def reset_trace_id():
    yield
    set_trace_id(None)      # a V1 entry sets it


def orchestrator(tmp_path, **safety):
    cfg = yaml.safe_load(open(LIVE, encoding="utf-8"))
    cfg["operation"]["dry_run"] = True
    cfg["safety"].update(starting_balance=1000.0, weekly_drawdown_limit_pct=90, **safety)
    cfg["engine"].update(smc_v2_symbols=["BTC/USDT"], smc_v2_shadow=False, v2_use_real_atr=False)
    return SafeOrchestrator(cfg, state_dir=str(tmp_path), freshness_check=False, persist=False)


def v2_entry(orch):
    cand = SetupCandidate(
        symbol="BTC/USDT", direction="SHORT", trigger_bar_ts=1, trigger_price=100.0, htf_bias="BEAR",
        target_zone=ZoneSpec(low=99.5, high=100.5, source="HTF_FVG"), htf_swing_anchor=103.0,
        bars_waited=2, state="CONFIRMED", confluence_score=80, reasons=[])
    return orch._place_v2_entry_order(cand, current_price=100.0, entry_price=100.0)


def v1_entry(orch, monkeypatch):
    signal = Signal(direction="LONG", entry=100.0, sl=94.0, tp1=112.0, tp2=120.0, rr1=2.0, rr2=3.3,
                    confluence=90)
    monkeypatch.setattr("engine.safe_orchestrator.generate_signals", lambda *a, **k: [signal])
    monkeypatch.setattr(orch, "_v2_entry_active", lambda symbol: False)
    monkeypatch.setattr(orch, "agent_team", None)
    orch.order_manager = MagicMock()
    orch.order_manager.open_position.return_value = SimpleNamespace(entry=100.0, opened_at=None)
    idx = pd.date_range("2026-01-01", periods=300, freq="15min")
    df = pd.DataFrame({"open": 100, "high": 101, "low": 99, "close": 100, "volume": 1.0}, index=idx)
    orch.run_cycle("ETH/USDT", df, df, df, df, balance=orch.breaker.current_balance)
    pos = next(iter(orch.lifecycle.open_positions("ETH/USDT")), None)
    sent = orch.order_manager.open_position.call_args
    assert (sent.args[2] if sent else None) == (pos.remaining_size if pos else None)
    return pos


@pytest.mark.parametrize("path", ["v1", "v2"])
def test_entry_size_halves_in_a_drawdown(tmp_path, monkeypatch, path):
    sizes = []
    for pct in (0, 15):
        orch = orchestrator(tmp_path / str(pct), drawdown_half_size_pct=pct)
        orch.breaker.sync_balance(2000.0)
        orch.breaker.sync_balance(1500.0)
        pos = v1_entry(orch, monkeypatch) if path == "v1" else v2_entry(orch)
        sizes.append(pos.remaining_size)
    assert sizes[1] == pytest.approx(sizes[0] / 2)


@pytest.mark.parametrize("path", ["v1", "v2"])
def test_same_direction_cap_blocks_the_entry(tmp_path, monkeypatch, path):
    side, sl, tp = ("LONG", 90.0, 120.0) if path == "v1" else ("SHORT", 110.0, 80.0)
    for cap, opened in ((0, True), (2, False)):
        orch = orchestrator(tmp_path / str(cap), max_same_direction=cap)
        for s in ("SOL/USDT", "XRP/USDT"):
            orch.lifecycle.open_position(s, side, 100.0, 0.1, sl, tp, None)
        pos = v1_entry(orch, monkeypatch) if path == "v1" else v2_entry(orch)
        assert (pos is not None) is opened


# ── new bot profile ─────────────────────────────────────────────────

def test_profile_is_never_looser_than_the_live_bot_and_switches_the_rules_on():
    live = yaml.safe_load(open(LIVE, encoding="utf-8"))
    new = yaml.safe_load(open(PROFILE, encoding="utf-8"))
    assert new == {
        "risk": {"position_size_calculation": "legacy", "risk_per_trade_pct": 0.25, "max_open_positions": 3},
        "safety": {"daily_loss_limit_pct": 6.0, "max_same_direction": 2, "drawdown_half_size_pct": 15,
                   "consecutive_loss_halt_limit": 10, "halt_on_unknown_position": True},
    }
    assert new["risk"]["risk_per_trade_pct"] <= live["risk"]["risk_per_trade_pct"]
    assert new["risk"]["max_open_positions"] <= live["risk"]["max_open_positions"]
    assert new["safety"]["daily_loss_limit_pct"] <= live["safety"]["daily_loss_limit_pct"]


def test_live_config_keeps_the_rules_off():
    safety = yaml.safe_load(open(LIVE, encoding="utf-8"))["safety"]
    assert not safety.get("max_same_direction") and not safety.get("drawdown_half_size_pct")


def test_profile_reaches_the_guards_and_sizes_by_stop_distance(tmp_path, monkeypatch):
    new = yaml.safe_load(open(PROFILE, encoding="utf-8"))
    orch = orchestrator(tmp_path, **new["safety"])
    orch.config["risk"].update(new["risk"])
    assert orch.pos_guard.max_same_direction == 2
    assert orch.breaker.daily_limit == 6.0
    assert orch.breaker.consec_halt_limit == 10
    pos = v1_entry(orch, monkeypatch)
    assert pos.remaining_size * 6.0 == pytest.approx(1000 * 0.0025, rel=1e-3)
