"""Backtest CLI — argparse with single | portfolio | grid subcommands."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import logging
import time
import uuid
from pathlib import Path

import pandas as pd
import yaml

from backtest.engine import _LIVE_DAILY_BARS, run_backtest
from backtest.grid import GridRunner, expand_grid, config_hash
from backtest.reproducibility import capture_provenance, run_manifest
from data.cache import OHLCVCache
from data.timeframes import resolve_timeframes, tf_to_minutes

log = logging.getLogger("efloud.backtest.cli")


def _check_history_depth(symbol, tf, df, start_ms, history_bars):
    """bt-03 / L9 (audit 2026-12-05 LA-9): fail when the cache does not reach
    ``history_bars`` bars of ``tf`` before the period start.

    Live feeds every TF ``kline_limit`` bars (1d: ``_LIVE_DAILY_BARS``); a
    shallower cache silently gave a weaker HTF bias than live. Depth is judged
    by the first cached timestamp, so gaps inside the cache do not trip it
    (gap detection is a separate concern, audit L8).
    """
    need = min(history_bars, _LIVE_DAILY_BARS) if tf == "1d" else history_bars
    if need <= 0:
        return
    tf_ms = tf_to_minutes(tf) * 60_000
    required_ms = start_ms - need * tf_ms
    # The first bar of a full window opens before required_ms + one bar.
    if len(df) == 0 or df.index[0] >= pd.Timestamp(required_ms + tf_ms, unit="ms"):
        first = df.index[0] if len(df) else None
        raise ValueError(
            f"Shallow cache: {symbol} {tf} starts at {first}, but the period needs {need} bars "
            f"of history before it (from {pd.Timestamp(required_ms, unit='ms')}). Delete that "
            f"cache entry and re-run `python -m scripts.prefetch_data` with a larger --days "
            f"(see docs/runbooks/backtest-gate.md)."
        )


def _require_live_v2_path(cfg: dict, symbols) -> None:
    """bt-10 / L12 (audit 2026-12-05 F8): refuse a v2 config that live would
    run as v1.

    Live executes v2 (and mutes v1) for a symbol only when it is listed
    explicitly in ``engine.smc_v2_symbols`` AND ``engine.smc_v2_shadow`` is
    ``false`` (safe_orchestrator ``_v2_entry_active`` / ``_place_v2_entry_order``;
    a missing shadow key defaults to shadow, ``'*'`` never executes). Otherwise
    the backtest silently tested v1 market entries. ``smc_version: v1`` is a
    deliberate choice and is not checked. Read-only: the engine is unchanged.
    """
    engine_cfg = cfg.get("engine") or {}
    if engine_cfg.get("smc_version", "v1") != "v2":
        return
    if engine_cfg.get("smc_v2_shadow") is not False:
        raise SystemExit(
            "engine.smc_version is v2 but engine.smc_v2_shadow is "
            f"{engine_cfg.get('smc_v2_shadow', '<missing>')!r}, not false: v2 would only log "
            "to the shadow file and the backtest would test v1 entries (audit L12).")
    whitelist = engine_cfg.get("smc_v2_symbols")
    if not isinstance(whitelist, list):
        raise SystemExit(f"engine.smc_v2_symbols must be a list, got {whitelist!r} (audit L12).")
    outside = [s for s in symbols if s not in whitelist]
    if outside:
        raise SystemExit(
            f"{', '.join(outside)} not in engine.smc_v2_symbols: live runs v1 entries for "
            "them, so this backtest would not test v2 (audit L12). Add them to the whitelist "
            "or drop them from the run.")


def _end_ms(end: str | None) -> int:
    """bt-07 / M11: ``--end`` (UTC; naive = UTC) as epoch ms; None = the wall clock."""
    if end is None:
        return int(time.time() * 1000)
    try:
        ts = pd.Timestamp(end)
    except (ValueError, TypeError) as e:
        raise SystemExit(f"--end: not a date/time: {end!r} (e.g. 2026-11-20 or 2026-11-20T00:00)") from e
    if ts.tzinfo is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    return int(ts.value // 1_000_000)


def _window(args) -> tuple[int, int]:
    """(start_ms, end_ms) of the run: ``[end - period_days, end]``."""
    end_ms = _end_ms(getattr(args, "end", None))
    return end_ms - args.period_days * 86400 * 1000, end_ms


def _load_data_for_period(symbols, timeframes, period_days, cache_dir="cache/ohlcv", verify_sha=True,
                          history_bars=0, end_ms=None):
    """Load OHLCV data from cache for a period.

    verify_sha=True (default) -> sha256 check on every read (~50-200ms/file).
    verify_sha=False (grid worker mode) -> trust the cache, skip checksum.
    history_bars -> extra bars of EACH timeframe before the period start. Live
    fetches `timeframes.kline_limit` (500) bars per TF; without the same history
    the 12h LuxAlgo swing trend never forms and v2 opens nothing (2026-11-07).
    end_ms -> window end (bt-07 / M11; None = wall clock). Only bars CLOSED by
    it are kept, so a cache refreshed later cannot move a fixed-``--end`` run.
    """
    cache = OHLCVCache(cache_dir, verify_sha=verify_sha)
    end_ms = int(time.time() * 1000) if end_ms is None else int(end_ms)
    start_ms = end_ms - period_days * 86400 * 1000
    data = {}
    for s in symbols:
        data[s] = {}
        for tf in timeframes:
            df = cache.get(s, tf)
            if df is None:
                raise FileNotFoundError(
                    f"No cache for {s} {tf}. Run `python -m scripts.prefetch_data` first."
                )
            # BT-15 (2026-07-11 review): periyot [now-N gun, now] istenir ama
            # cache'in periyot SONUNU kapsadigi hic kontrol edilmiyordu — bayat
            # cache ile "son N gun" backtest'i sessizce daha eski bir pencerede
            # kosuyordu. Manifest max_ts periyot sonundan 2xTF'den fazla gerideyse
            # yuksek sesle uyar (fail etmez: offline kosu bilincli eski cache
            # ile calisabilir; esik validate_kline_freshness'in 2x toleransini
            # aynalar).
            entry = cache.manifest.get(s, tf)
            if entry and entry.get("max_ts") is not None:
                lag_ms = end_ms - int(entry["max_ts"])
                if lag_ms > 2 * tf_to_minutes(tf) * 60_000:
                    log.warning(
                        "STALE CACHE: %s %s cache'i periyot sonundan %.1f gun geride "
                        "(max_ts=%s). Sonuclar istenen pencereyi kapsamiyor — "
                        "`python -m scripts.prefetch_data` ile tazeleyin.",
                        s, tf, lag_ms / 86_400_000.0,
                        pd.Timestamp(int(entry["max_ts"]), unit="ms"),
                    )
            # Slice to period (+ the live kline window of this TF before it)
            cutoff = pd.Timestamp(start_ms - history_bars * tf_to_minutes(tf) * 60_000, unit="ms")
            _check_history_depth(s, tf, df, start_ms, history_bars)
            closed_by_end = df.index + pd.Timedelta(minutes=tf_to_minutes(tf)) <= pd.Timestamp(end_ms, unit="ms")
            data[s][tf] = df[(df.index >= cutoff) & closed_by_end]
    return data


def skipped_ratio_exceeded(result: dict, limit: float = 0.01) -> bool:
    """True when more than ``limit`` of the cycles raised inside run_cycle."""
    cycles = int(result.get("cycles") or 0)
    return cycles > 0 and int(result.get("skipped_cycles") or 0) / cycles > limit


def _fail_on_skipped(result: dict) -> None:
    if skipped_ratio_exceeded(result):
        print(f"FAIL: {result['skipped_cycles']}/{result['cycles']} cycles raised - see DEBUG log")
        raise SystemExit(3)


def _live_window(cfg: dict) -> int:
    """Bars per TF the live runner fetches (backend/bot_runner.py kline_limit)."""
    return int(cfg.get("timeframes", {}).get("kline_limit", 500))


def _balance(args, cfg: dict) -> float:
    """bt-06 / M8: ``--balance`` or, by default, the config's live account size.

    The guards (5 % risk cap, exposure cap, breaker) scale with the balance, so
    a default of 2000 let entries through that the ~$400 live account rejects.
    """
    if args.balance is not None:
        return float(args.balance)
    try:
        return float(cfg["safety"]["starting_balance"])
    except (KeyError, TypeError) as e:
        raise SystemExit("--balance not given and the config has no "
                         "safety.starting_balance") from e


def cmd_single(args):
    with open(args.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    _require_live_v2_path(cfg, [args.symbol])
    resolve_timeframes(cfg)
    tfs = [cfg["timeframes"]["htf"], cfg["timeframes"]["mtf"], cfg["timeframes"]["entry"], "1d"]
    window = _live_window(cfg)
    start_ms, end_ms = _window(args)
    data = _load_data_for_period([args.symbol], tfs, args.period_days, history_bars=window,
                                 end_ms=end_ms)

    run_id = uuid.uuid4().hex[:8]
    out_dir = Path(
        f"reports/backtests/{time.strftime('%Y-%m-%d')}_"
        f"{args.symbol.replace('/', '_')}_{args.period_days}d_{run_id}"
    )
    capture_provenance(out_dir)

    result = run_backtest(
        symbols=[args.symbol], data=data, config=cfg, initial_balance=_balance(args, cfg),
        warmup_bars=window, smc_window_bars=window,
    )
    result["provenance"] = run_manifest(args=args, config_path=args.config, data=data,
                                        start_ms=start_ms, end_ms=end_ms, result=result)
    (out_dir / "result.json").write_text(json.dumps(result, indent=2, default=str))
    print(f"OK Single backtest complete: {out_dir}")
    print(
        f"   Trades: {result.get('total_trades', 0)}  "
        f"PF: {result.get('profit_factor', 0)}  "
        f"Return: {result.get('total_return_pct', 0)}%"
    )
    _fail_on_skipped(result)


def cmd_portfolio(args):
    with open(args.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    resolve_timeframes(cfg)
    tfs = [cfg["timeframes"]["htf"], cfg["timeframes"]["mtf"], cfg["timeframes"]["entry"], "1d"]
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    _require_live_v2_path(cfg, symbols)
    window = _live_window(cfg)
    start_ms, end_ms = _window(args)
    data = _load_data_for_period(symbols, tfs, args.period_days, history_bars=window,
                                 end_ms=end_ms)

    run_id = uuid.uuid4().hex[:8]
    out_dir = Path(
        f"reports/backtests/{time.strftime('%Y-%m-%d')}_"
        f"portfolio_{len(symbols)}sym_{args.period_days}d_{run_id}"
    )
    capture_provenance(out_dir)

    result = run_backtest(
        symbols=symbols, data=data, config=cfg, initial_balance=_balance(args, cfg),
        warmup_bars=window, smc_window_bars=window,
    )
    result["provenance"] = run_manifest(args=args, config_path=args.config, data=data,
                                        start_ms=start_ms, end_ms=end_ms, result=result)
    (out_dir / "result.json").write_text(json.dumps(result, indent=2, default=str))
    print(f"OK Portfolio backtest: {out_dir}")
    print(
        f"   Symbols: {len(symbols)}  "
        f"Trades: {result.get('total_trades', 0)}  "
        f"Return: {result.get('total_return_pct', 0)}%  "
        f"DD: {result.get('max_drawdown_pct', 0)}%"
    )
    _fail_on_skipped(result)


def _grid_run_one(cfg_with_meta: dict) -> dict:
    """Top-level picklable function for grid worker.

    PERF NOTE: Each worker reloads the cache from parquet. For a 200-config grid
    x 10 symbols x 4 TFs = 8,000 parquet reads. With sha256 verify, each takes
    50-200ms -> 7-25 min total overhead on a ~17h grid (~2-3%). Acceptable for v1.

    Future optimization: pass `data` as a serialized blob in cfg_with_meta or use
    multiprocessing.Manager shared dict. Both add complexity; defer until measured
    overhead becomes a real bottleneck.

    Workers use verify_sha=False (the cache was already verified at fetch time).
    """
    cfg = cfg_with_meta["config"]
    symbols = cfg_with_meta["symbols"]
    period_days = cfg_with_meta["period_days"]
    balance = cfg_with_meta["balance"]
    resolve_timeframes(cfg)
    tfs = [cfg["timeframes"]["htf"], cfg["timeframes"]["mtf"], cfg["timeframes"]["entry"], "1d"]
    window = _live_window(cfg)
    data = _load_data_for_period(symbols, tfs, period_days, verify_sha=False, history_bars=window,
                                 end_ms=cfg_with_meta.get("end_ms"))
    result = run_backtest(symbols=symbols, data=data, config=cfg, initial_balance=balance,
                          warmup_bars=window, smc_window_bars=window)
    result["config_hash"] = config_hash(cfg)
    # Flatten the grid-varied fields into top-level for ranking
    for k in cfg_with_meta.get("grid_keys", []):
        parts = k.split(".")
        cur = cfg
        for p in parts:
            cur = cur[p]
        result[k] = cur
    return result


def _write_grid_manifest(out_dir, args, base_path, base_cfg, symbols, start_ms, end_ms):
    """bt-07 / M11: one deterministic ``manifest.json`` per grid run.

    Data is loaded as the workers load it for the BASE config's timeframes and
    live window (a grid that overrides ``timeframes.*`` is not covered). Costs
    are left out: they can vary per config and every result row carries its
    own ``commission_pct`` / ``slippage`` / ``funding_pct_per_8h``.
    """
    cfg = copy.deepcopy(base_cfg)  # resolve_timeframes mutates; expand_grid needs the raw base
    resolve_timeframes(cfg)
    tfs = [cfg["timeframes"]["htf"], cfg["timeframes"]["mtf"], cfg["timeframes"]["entry"], "1d"]
    data = _load_data_for_period(symbols, tfs, args.period_days, verify_sha=False,
                                 history_bars=_live_window(cfg), end_ms=end_ms)
    manifest = run_manifest(args=args, config_path=base_path, data=data,
                            start_ms=start_ms, end_ms=end_ms, result={})
    del manifest["costs"]
    manifest["grid"] = {"path": str(args.grid),
                        "sha256": hashlib.sha256(Path(args.grid).read_bytes()).hexdigest()}
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str))


def cmd_grid(args):
    with open(args.grid, encoding="utf-8") as f:
        grid_spec = yaml.safe_load(f)
    with open(grid_spec["base"], encoding="utf-8") as f:
        base_cfg = yaml.safe_load(f)
    overrides = grid_spec["overrides"]  # dict[dotted_key, list]

    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    for cfg in expand_grid(base_cfg, overrides):  # bt-10 / L12: every config, before any work
        _require_live_v2_path(cfg, symbols)
    start_ms, end_ms = _window(args)  # bt-07: every grid config shares one fixed window end
    grid_run_id = uuid.uuid4().hex[:8]
    out_dir = Path(
        f"reports/backtests/grid_{time.strftime('%Y-%m-%d')}_{grid_run_id}"
    )
    # Refuse dirty git tree for grid runs (spec ss6.8)
    capture_provenance(out_dir, allow_dirty=False)
    _write_grid_manifest(out_dir, args, grid_spec["base"], base_cfg, symbols, start_ms, end_ms)

    runner = GridRunner(out_dir)
    cfgs = [
        {
            "config": cfg,
            "symbols": symbols,
            "period_days": args.period_days,
            "end_ms": end_ms,
            "balance": _balance(args, base_cfg),
            "grid_keys": list(overrides.keys()),
        }
        for cfg in expand_grid(base_cfg, overrides)
    ]
    print(f"Grid: {len(cfgs)} configs x {len(symbols)} symbols")
    results = runner.run(cfgs, run_one_fn=_grid_run_one, workers=args.workers)

    # Rank by sharpe-like (descending); skip results with errors
    # Audit 2026-12-05 L13 / MS-07: per-trade sharpe_like with no minimum n and
    # no OOS ranks few-trade luck first. This ranking is exploration only, never
    # a gate (the gate is scripts/edge_gate.py, ADR-0011).
    ranked = sorted(
        (r for r in results if "error" not in r),
        key=lambda r: r.get("sharpe_like", 0),
        reverse=True,
    )
    (out_dir / "ranking.json").write_text(json.dumps(ranked[:20], indent=2, default=str))
    print(f"OK Grid complete: {out_dir} (top 20 in ranking.json)")
    error_count = sum(1 for r in results if "error" in r)
    if error_count:
        print(f"   WARNING: {error_count} configs failed (see configs/ for details)")


def cmd_compare(args):
    """Run v1 vs v2 SMC backtest comparison (spec §8.2)."""
    from backtest.comparison import run_v1_v2_comparison

    # Resolve hypothesis if provided
    doctrine_tags = None
    if args.hypothesis:
        try:
            from backend.social.archive import load_doctrine_snapshots
            from backend.social.hypotheses import generate_hypotheses
            rows = load_doctrine_snapshots("state/social_doctrine.jsonl")
            doctrines = [row.get("doctrine", {}) for row in rows if row.get("doctrine")]
            hypotheses = generate_hypotheses(doctrines)
            match = next((h for h in hypotheses if h["id"] == args.hypothesis), None)
            if match:
                doctrine_tags = match.get("doctrine_tags")
        except (ImportError, ModuleNotFoundError):
            # Fallback if backend is not available in current PYTHONPATH
            pass

    with open(args.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    resolve_timeframes(cfg)
    tfs = [cfg["timeframes"]["htf"], cfg["timeframes"]["mtf"], cfg["timeframes"]["entry"], "1d"]
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    window = _live_window(cfg)
    start_ms, end_ms = _window(args)
    data = _load_data_for_period(symbols, tfs, args.period_days, history_bars=window,
                                 end_ms=end_ms)

    run_id = uuid.uuid4().hex[:8]
    out_dir = Path(
        f"reports/backtests/{time.strftime('%Y-%m-%d')}_"
        f"compare_{len(symbols)}sym_{args.period_days}d_{run_id}"
    )
    capture_provenance(out_dir)

    report = run_v1_v2_comparison(
        symbols=symbols, data=data, config=cfg, initial_balance=_balance(args, cfg),
        warmup_bars=window, smc_window_bars=window,
        hypothesis=args.hypothesis, doctrine_tags=doctrine_tags
    )
    # bt-07 / M11: both legs share config costs, so v1's resolved costs stand for the run.
    report["provenance"] = run_manifest(args=args, config_path=args.config, data=data,
                                        start_ms=start_ms, end_ms=end_ms, result=report["v1"])
    (out_dir / "comparison.json").write_text(json.dumps(report, indent=2, default=str))
    print(f"OK Compare backtest: {out_dir}")
    if args.hypothesis:
        print(f"   Hypothesis: {args.hypothesis} (Tags: {doctrine_tags})")
    print(
        f"   v1 trades={report['v1']['total_trades']}  "
        f"v2 trades={report['v2']['total_trades']}"
    )
    for metric, verdict in report["gates"].items():
        marker = {"pass": "[PASS]", "warn": "[WARN]", "hard_reject": "[REJECT]"}.get(
            verdict, "[?]"
        )
        print(
            f"   {marker} {metric}: v1={report['v1'].get(metric)} "
            f"v2={report['v2'].get(metric)}"
        )


_BALANCE_HELP = "starting balance (default: config safety.starting_balance)"
_END_HELP = ("window end, UTC (e.g. 2026-11-20 or 2026-11-20T00:00); default: now. "
             "Fix it for any run that must be re-run or compared (bt-07)")


def build_parser():
    """Build the argparse parser. Extracted from main() so tests can introspect."""
    p = argparse.ArgumentParser(prog="backtest")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("single")
    s.add_argument("--symbol", required=True)
    s.add_argument("--period-days", type=int, default=365)
    s.add_argument("--config", default="configs/config.phase2_1k.yaml")
    s.add_argument("--balance", type=float, default=None, help=_BALANCE_HELP)
    s.add_argument("--end", default=None, help=_END_HELP)
    s.set_defaults(func=cmd_single)

    p_port = sub.add_parser("portfolio")
    p_port.add_argument("--symbols", required=True, help="comma-separated, e.g. BTC/USDT,ETH/USDT")
    p_port.add_argument("--period-days", type=int, default=365)
    p_port.add_argument("--config", default="configs/config.phase2_1k.yaml")
    p_port.add_argument("--balance", type=float, default=None, help=_BALANCE_HELP)
    p_port.add_argument("--end", default=None, help=_END_HELP)
    p_port.set_defaults(func=cmd_portfolio)

    p_grid = sub.add_parser("grid")
    p_grid.add_argument("--grid", required=True, help="path to grid YAML spec")
    p_grid.add_argument("--symbols", required=True)
    p_grid.add_argument("--period-days", type=int, default=365)
    p_grid.add_argument("--balance", type=float, default=None, help=_BALANCE_HELP)
    p_grid.add_argument("--end", default=None, help=_END_HELP)
    # Serial by default: ProcessPoolExecutor hangs on Windows/py3.14 (opt in with --workers N).
    p_grid.add_argument("--workers", type=int, default=1)
    p_grid.set_defaults(func=cmd_grid)

    p_cmp = sub.add_parser("compare", help="Run v1 vs v2 SMC backtest comparison")
    p_cmp.add_argument("--symbols", required=True, help="comma-separated, e.g. BTC/USDT,ETH/USDT")
    p_cmp.add_argument("--period-days", type=int, default=30)
    p_cmp.add_argument("--config", default="configs/config.phase2_1k.yaml")
    p_cmp.add_argument("--balance", type=float, default=None, help=_BALANCE_HELP)
    p_cmp.add_argument("--end", default=None, help=_END_HELP)
    p_cmp.add_argument("--hypothesis", help="Link backtest to a social research hypothesis ID")
    p_cmp.set_defaults(func=cmd_compare)

    return p


def main():
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
