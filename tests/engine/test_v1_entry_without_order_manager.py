"""V1 entry through the real run_cycle with ``order_manager=None`` (paper / backtest).

``exchange_pos`` was bound only when an order manager existed, but the journal
call after ``lifecycle.open_position`` reads it on both paths. Without an order
manager the cycle raised UnboundLocalError after the position was open: the entry
was not journaled and STEP 7-9 were skipped.
"""
from __future__ import annotations

import math

import pandas as pd
import pytest

import engine.safe_orchestrator as so
from engine.journal import TradeJournal
from engine.signals import Signal

SYM = "BTC/USDT"
CONFIG = {
    "timeframes": {"htf": "4h", "mtf": "1h", "entry": "15m"},
    "structure": {"swing_lookback": 5, "ob_sequential": 5, "body_mode": True,
                  "eq_threshold_pct": 0.1, "range_lookback": 50},
    "fibonacci": {"ote_lower": 0.618, "ote_upper": 0.786, "ext_tp2": 1.618},
    "safety": {"starting_balance": 10000, "allow_volatile_entries": True},
    "risk": {"max_open_positions": 20, "min_confluence": 55, "min_rr": 1.5,
             "position_size_calculation": "fixed", "fixed_position_usdt": 100},
    "exchange": {"leverage": 1},
    "operation": {"watch_only": False, "dry_run": True},
}


def _frame(freq: str) -> pd.DataFrame:
    idx = pd.date_range("2026-01-01", periods=200, freq=freq)
    close = [100 + math.sin(k / 3.0) for k in range(200)]
    return pd.DataFrame({"open": close, "high": [c + 0.5 for c in close],
                         "low": [c - 0.5 for c in close], "close": close,
                         "volume": [1.0] * 200}, index=idx)


@pytest.fixture
def paper_orch(tmp_path, monkeypatch):
    """Real orchestrator without an order manager; only the V1 signal is scripted."""
    entry = float(_frame("15min")["close"].iloc[-1])
    signal = Signal(direction="LONG", entry=entry, sl=entry - 2, tp1=entry + 4,
                    tp2=entry + 6, rr1=2.0, rr2=3.0, confluence=80,
                    timestamp="2026-01-03T01:45:00")
    monkeypatch.setattr(so, "generate_signals", lambda *a, **k: [signal])
    orch = so.SafeOrchestrator(
        config=CONFIG, state_dir=str(tmp_path), order_manager=None,
        freshness_check=False, persist=False,
        trade_journal=TradeJournal(str(tmp_path / "trade_journal.jsonl")))
    # The detector fixes <repo>/state/regime_model_weights.json; keep training in tmp.
    orch.regime.weights_path = tmp_path / "regime_model_weights.json"
    orch.regime._load_ml_model()
    return orch


def test_v1_entry_without_order_manager_is_journaled_and_cycle_completes(paper_orch):
    result = paper_orch.run_cycle(SYM, _frame("4h"), _frame("1h"), _frame("15min"),
                                  balance=10000.0)

    (pos,) = paper_orch.lifecycle.open_positions(SYM)
    snap = paper_orch.trade_journal.get(pos.id)
    assert snap is not None
    # No exchange fill: the paper fill is the signal price at the logical open time.
    assert snap.actual_fill_price == snap.signal_entry_price == pos.avg_entry_price
    assert snap.ts_fill == pos.opened_at
    assert any(a.startswith("Opened LONG") for a in result.actions_taken)
    assert result.report_md  # STEP 9 reached
