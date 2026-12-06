"""Golden replay: the real run_cycle over recorded klines vs the live journal.

bt-10 / M9 (audit 2026-12-05 F7 (a)). The parity tests script run_cycle away and
``compare_live`` only pairs PnL, so nothing checked that the backtest takes the
entries live took. This harness replays an operator-recorded window through
``run_backtest`` (the real SafeOrchestrator.run_cycle) and matches it against
the live ``trade_journal.jsonl``:

* entry = same (symbol, direction, decision bar); live fills a few seconds after
  the entry-bar close, so its timestamp floors to the backtest ``sim_opened_at``;
* SL / TP1 / TP2 = live ``*_initial`` within one tick of the backtest levels
  (live rounds to the exchange tick, the backtest does not).

Fixture dir (operator-provided, never committed - raw data stays out of the repo)::

    fixture.yaml        config: <path, relative to the dir>   # live config snapshot
                        replay_start / replay_end: UTC         # decision window
                        tick_size: {SYMBOL: tick}              # per replayed symbol
                        balance: <USDT at replay_start>        # default safety.starting_balance
    klines/<BASE>_<QUOTE>_<tf>.csv    timestamp (open, epoch ms UTC), open, high, low, close, volume
                                      every config TF + 1d, kline_limit bars before replay_start
    trade_journal.jsonl               live journal rows (engine/journal.py TradeSnapshot)

Read-only: no engine change, no I/O besides reading the fixture.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from backtest.engine import run_backtest
from data.timeframes import resolve_timeframes, tf_to_minutes

ENV_VAR = "EFLOUD_GOLDEN_REPLAY_DIR"
_LEVELS = (("sl", "sl_initial"), ("tp1", "tp1_initial"), ("tp2", "tp2_initial"))


@dataclass(frozen=True)
class Fixture:
    config: dict
    data: dict[str, dict[str, pd.DataFrame]]
    decisions: list[dict]
    tick_size: dict[str, float]
    start: pd.Timestamp
    end: pd.Timestamp
    balance: float


def _naive_utc(value) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    return ts.tz_convert("UTC").tz_localize(None) if ts.tzinfo is not None else ts


def _read_klines(path: Path, tf: str, end: pd.Timestamp) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"golden replay: missing klines file {path}")
    df = pd.read_csv(path)
    df.index = pd.to_datetime(df.pop("timestamp"), unit="ms")
    df = df[["open", "high", "low", "close", "volume"]].astype(float).sort_index()
    # only bars closed by the window end, as live saw them
    return df[df.index + pd.Timedelta(minutes=tf_to_minutes(tf)) <= end]


def load_fixture(path) -> Fixture:
    root = Path(path)
    spec_path = root / "fixture.yaml"
    if not spec_path.exists():
        raise FileNotFoundError(f"golden replay: {spec_path} not found (layout: backtest/golden_replay.py)")
    spec = yaml.safe_load(spec_path.read_text(encoding="utf-8"))
    cfg = yaml.safe_load((root / spec["config"]).read_text(encoding="utf-8"))
    resolve_timeframes(cfg)
    start, end = _naive_utc(spec["replay_start"]), _naive_utc(spec["replay_end"])
    tick = {str(k): float(v) for k, v in spec["tick_size"].items()}
    tfs = [cfg["timeframes"][k] for k in ("htf", "mtf", "entry")] + ["1d"]
    data = {sym: {tf: _read_klines(root / "klines" / f"{sym.replace('/', '_')}_{tf}.csv", tf, end)
                  for tf in tfs}
            for sym in tick}
    lines = (root / "trade_journal.jsonl").read_text(encoding="utf-8").splitlines()
    decisions = [json.loads(line) for line in lines if line.strip()]
    balance = float(spec.get("balance", cfg["safety"]["starting_balance"]))
    return Fixture(cfg, data, decisions, tick, start, end, balance)


def replay(fx: Fixture) -> dict[str, Any]:
    """run_backtest over the fixture; the first cycle decides at ``replay_start``."""
    from backtest.cli import _check_history_depth, _live_window  # the CLI's own rules

    window = _live_window(fx.config)
    start_ms = int(fx.start.value // 1_000_000)
    for sym, tfs in fx.data.items():
        for tf, df in tfs.items():
            _check_history_depth(sym, tf, df, start_ms, window)
    entry_tf = fx.config["timeframes"]["entry"]
    clock = None
    for tfs in fx.data.values():
        clock = tfs[entry_tf].index if clock is None else clock.union(tfs[entry_tf].index)
    # cycles whose decision (entry-bar close) is before the window are warmup
    warmup = int((clock + pd.Timedelta(minutes=tf_to_minutes(entry_tf)) < fx.start).sum())
    return run_backtest(symbols=list(fx.data), data=fx.data, config=fx.config,
                        initial_balance=fx.balance, warmup_bars=warmup, smc_window_bars=window)


def _level_diffs(live: dict, bt: dict, tick: float) -> list[dict]:
    out = []
    for bt_key, live_key in _LEVELS:
        a, b = live.get(live_key), bt.get(bt_key)
        if a is None and b is None:
            continue
        ticks = None if a is None or b is None else (float(a) - float(b)) / tick
        if ticks is None or abs(ticks) > 1.0 + 1e-9:
            out.append({"symbol": bt["symbol"], "opened_at": bt["sim_opened_at"],
                        "field": bt_key, "live": a, "backtest": b, "ticks": ticks})
    return out


def compare(decisions: list[dict], trades: list[dict], *, tick_size: dict[str, float],
            entry_minutes: int, start: pd.Timestamp, end: pd.Timestamp) -> dict[str, Any]:
    """Match live journal rows to backtest trades decided in ``[start, end)``."""
    freq = f"{entry_minutes}min"
    live_rows = [((d["symbol"], d["direction"], _naive_utc(d["entry_timestamp"]).floor(freq)), d)
                 for d in decisions]
    bt_rows = [((t["symbol"], t["direction"], _naive_utc(t["sim_opened_at"])), t) for t in trades]
    live_rows = [(k, d) for k, d in live_rows if start <= k[2] < end]
    bt_rows = [(k, t) for k, t in bt_rows if start <= k[2] < end]
    matched, missing, mismatches = [], [], []
    pool = list(bt_rows)
    for k, live in live_rows:
        hit = next((i for i, (bk, _) in enumerate(pool) if bk == k), None)
        if hit is None:
            missing.append(live)
            continue
        _, bt = pool.pop(hit)
        if k[0] not in tick_size:
            raise KeyError(f"golden replay: no tick_size for {k[0]}")
        mismatches.extend(_level_diffs(live, bt, tick_size[k[0]]))
        matched.append({"symbol": k[0], "direction": k[1], "decision_at": str(k[2])})
    extra = [t for _, t in pool]
    return {"ok": not (missing or extra or mismatches), "matched": matched,
            "missing_in_backtest": missing, "extra_in_backtest": extra,
            "level_mismatches": mismatches}


def run(path) -> dict[str, Any]:
    """Load, replay, compare. ``ok`` also requires no cycle to have raised."""
    fx = load_fixture(path)
    result = replay(fx)
    report = compare(fx.decisions, result["trades"], tick_size=fx.tick_size,
                     entry_minutes=tf_to_minutes(fx.config["timeframes"]["entry"]),
                     start=fx.start, end=fx.end)
    report["cycles"] = int(result.get("cycles") or 0)
    report["skipped_cycles"] = int(result.get("skipped_cycles") or 0)
    report["ok"] = report["ok"] and report["skipped_cycles"] == 0
    return report


def summary(report: dict) -> dict:
    """Short failure view for an assertion message."""
    def brief(rows, ts_key):
        return [(r.get("symbol"), r.get("direction"), r.get(ts_key)) for r in rows]
    return {"matched": len(report["matched"]),
            "missing_in_backtest": brief(report["missing_in_backtest"], "entry_timestamp"),
            "extra_in_backtest": brief(report["extra_in_backtest"], "sim_opened_at"),
            "level_mismatches": report["level_mismatches"],
            "cycles": report.get("cycles"), "skipped_cycles": report.get("skipped_cycles")}
