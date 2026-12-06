"""Pure backtest engine — walk-forward simulation with no I/O."""
from __future__ import annotations

import copy
import logging
import tempfile
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

import pandas as pd

from backtest.intrabar import resolve_exits, Bar
from backtest.memo import memoized_analysis
from backtest.metrics import (
    aggregate_metrics, apply_commission_costs, apply_funding_costs, funding_notional,
    serialize_trade,
)
from backtest.slippage import adverse_fill, slippage_from_config
from data.timeframes import tf_to_minutes
from engine import SafeOrchestrator
from engine.notifications import NullNotificationManager

log = logging.getLogger("efloud.backtest.engine")


def _closed_higher_tf_bars(df: pd.DataFrame, tf_minutes: int,
                           decision_ts: pd.Timestamp) -> pd.DataFrame:
    """F11 (2026-07-11 spec): open-time index'te `loc[:ts]` HÂLÂ OLUŞAN yüksek-TF
    barını FINAL OHLC'siyle içerir — klasik MTF look-ahead (HTF bias/MTF yapı/
    daily filter her cycle 4-24 saatlik geleceği görüyordu). Yalnız kapanış
    zamanı (open + tf) karar anına kadar TAMAMLANMIŞ barlar döner; tam karar
    anında kapanan bar dahildir.
    """
    out = df.loc[:decision_ts]
    tf_delta = pd.Timedelta(minutes=tf_minutes)
    while len(out) > 0 and out.index[-1] + tf_delta > decision_ts:
        out = out.iloc[:-1]
    return out



@dataclass
class _PosView:
    """Adapter so resolve_exits works with Position objects."""
    direction: str
    entry: float
    sl: float
    tp1: float
    tp2: float | None = None
    tp1_hit: bool = False


def compute_mtm_drawdown(positions, balance, current_prices, peak):
    """Return (drawdown_pct_now, new_peak) given current prices.

    Args:
        positions: iterable of Position objects (open ones contribute unrealized pnl).
        balance: realized cash balance.
        current_prices: {symbol: latest_price} for symbols with open positions.
        peak: previous peak equity (MTM, not just realized).
    """
    unrealized = 0.0
    for p in positions:
        if not p.is_open or p.symbol not in current_prices:
            continue
        sign = 1 if p.direction == "LONG" else -1
        unrealized += (current_prices[p.symbol] - p.avg_entry_price) * p.remaining_size * sign
    mtm = balance + unrealized
    new_peak = max(peak, mtm)
    dd_pct = ((new_peak - mtm) / new_peak * 100) if new_peak > 0 else 0.0
    return dd_pct, new_peak


def stamp_sim_times(trade_dicts: list[dict], sim_open_ts: dict, sim_close_ts: dict) -> None:
    """Surface SIM-time entry/exit onto trade records, in place (keyed by id).

    The live engine sets ``opened_at``/``closed_at`` to wall-clock
    ``datetime.utcnow()`` (``lifecycle.open_position``) — in a backtest every
    trade is stamped within microseconds of the run, so those fields are useless
    for any time-based analysis. The run loop separately tracks ``sim_open_ts`` /
    ``sim_close_ts`` (the simulated bar timestamps) for S2b funding; surfacing
    them as ``sim_opened_at`` / ``sim_closed_at`` enables walk-forward IS/OOS
    partitioning and regime separation by simulated entry time.

    Additive: no trade-logic change. Runs before the commission/funding passes,
    whose ``dict(t)`` copies preserve the new keys. ``None`` when an id is absent.
    """
    for t in trade_dicts:
        so = sim_open_ts.get(t["id"])
        sc = sim_close_ts.get(t["id"])
        t["sim_opened_at"] = str(so) if so is not None else None
        t["sim_closed_at"] = str(sc) if sc is not None else None


def _resolve_cost_rates(config: dict, commission_pct: float | None,
                        funding_pct_per_8h: float | None) -> tuple[float, float]:
    """bt-06 / M5 (audit 2026-12-05 C5): cost rates, fail-closed.

    Each rate comes from the explicit argument, else the config ``backtest:``
    block. A config without the block (or without either key) used to fall back
    to 0.0 and silently run GROSS; it now raises. A deliberate gross run passes
    ``commission_pct=0.0, funding_pct_per_8h=0.0`` explicitly.
    """
    bt = config.get("backtest")
    bt = bt if isinstance(bt, dict) else {}
    rates = []
    for key, explicit in (("commission_pct", commission_pct),
                          ("funding_pct_per_8h", funding_pct_per_8h)):
        if explicit is None and bt.get(key) is None:
            raise ValueError(
                f"backtest cost rate missing: config has no backtest.{key} and none was "
                f"passed. Add a backtest: block (commission_pct, funding_pct_per_8h) or "
                f"pass {key}= explicitly; a missing block no longer runs gross.")
        rates.append(float(explicit if explicit is not None else bt[key]))
    return rates[0], rates[1]


def _stamp_new_exits(pos, ts, sim_exit_ts: dict) -> None:
    """bt-06 / L3: give each exit of ``pos`` not yet stamped the sim time ``ts``."""
    stamped = sim_exit_ts.setdefault(pos.id, [])
    stamped.extend([ts] * (len(pos.exits) - len(stamped)))


def _no_bar_close_exits(price_map, intent_checker=None) -> None:
    """Backtest stand-in for ``PositionLifecycle.on_tick`` (run_cycle STEP 5).

    bt-02 (audit 2026-12-05 M1 / M3 / L1): in the backtest the intrabar
    resolver (``backtest.intrabar.resolve_exits``) is the only price-exit
    authority, because live price exits are exchange orders, not on_tick:

    * SL / TP1 / TP2 rest on Binance and fill intrabar at their level; the
      resolver simulates exactly that, with slippage. on_tick instead closed
      at the unslipped bar close (L1: TP2 remainder at a close beyond TP2).
    * WEAKNESS 25 % partials have no exchange order path in live (only
      lifecycle / journal / postmortem mention them), and their cooldown is
      wall-clock, so the backtest result depended on machine speed (M3).
    * The hedge break-even branch is unreachable: ``open_hedge`` has no
      caller. Revisit this stand-in if hedges are ever opened.

    Set on the backtest's own lifecycle instance only; engine/lifecycle.py and
    the live orchestrator are unchanged.
    """
    return None


def _fill_v2_entries_at_decision_close(orch, max_entry_drift_pct: float) -> list[str]:
    """Open v2 paper entries the way live opens them; returns the reject log.

    bt-05 / M2 (audit 2026-12-05 LA-2, FE-4, F3): live sends a MARKET order
    right after the decision bar closes (OrderManager.open_position) and first
    rejects it with ``OrderManager._entry_drift_rejection`` (drift past
    ``safety.max_entry_drift_pct`` from the signal entry, or price already past
    TP1). The paper branch of ``_place_v2_entry_order`` opened at the signal
    entry, which with ``confirm_last_bar_only: false`` can be the close of an
    engulfing bar many bars old. Here, for the duration of each
    ``_place_v2_entry_order`` call only, the backtest's own lifecycle opens at
    ``current_price`` (the decision-bar close, the market-fill proxy) after the
    same live reject rule. SL/TP/size stay computed from the signal entry, as
    in live; entry slippage is applied later by the run loop (BT-4). The engine
    files are unchanged.
    """
    from exchange import OrderManager  # lazy: the ccxt import is only paid on v2 runs

    rejects: list[str] = []
    place = orch._place_v2_entry_order
    lifecycle = orch.lifecycle

    def place_at_market(cand, current_price, entry_price, df_entry=None):
        signal_open = lifecycle.open_position

        def open_at_market(symbol, direction, entry_price, size, sl, tp1, tp2, *args, **kwargs):
            reason = OrderManager._entry_drift_rejection(
                direction, current_price, entry_price, tp1, max_entry_drift_pct)
            if reason:
                log.info("[%s] backtest entry rejected (live drift guard): %s", symbol, reason)
                rejects.append(reason)
                return None
            return signal_open(symbol, direction, current_price, size, sl, tp1, tp2,
                               *args, **kwargs)

        lifecycle.open_position = open_at_market
        try:
            return place(cand, current_price=current_price, entry_price=entry_price,
                         df_entry=df_entry)
        finally:
            lifecycle.open_position = signal_open

    orch._place_v2_entry_order = place_at_market
    return rejects


_DEFAULT_SMC_WINDOW = 500


_LIVE_DAILY_BARS = 100  # daily bars the live runner fetches per cycle


class _NullLLM:
    """Offline stand-in: every advisory LLM call degrades to its designed fallback."""

    def complete_json(self, *args, **kwargs) -> dict:
        return {}

    def complete(self, *args, **kwargs) -> str:
        return ""


@contextmanager
def _offline_llm():
    """A backtest must never reach a network: patch the shared LLM factory."""
    import engine.agents.llm as llm
    original = llm.make_llm_client
    llm.make_llm_client = lambda *a, **k: _NullLLM()
    try:
        yield
    finally:
        llm.make_llm_client = original


def _offline_run_config(config: dict) -> dict:
    """Copy of the live config with the network-bound advisory layers off."""
    cfg = copy.deepcopy(config)
    for key in ("agent_team", "kronos"):
        block = cfg.get(key) if isinstance(cfg.get(key), dict) else {}
        cfg[key] = {**block, "enabled": False}
    # T-20261114-01: the FVG entry shadow only logs; in a replay it costs a
    # second LuxAlgo pass per bar and adds nothing to the backtest result.
    if isinstance(cfg.get("smc_v2"), dict):
        cfg["smc_v2"] = {**cfg["smc_v2"], "fvg_entry": "off"}
    return cfg


def run_backtest(
    *,
    symbols: list[str],
    data: dict[str, dict[str, pd.DataFrame]],
    config: dict,
    initial_balance: float = 2000.0,
    warmup_bars: int = 200,
    step_every_n_bars: int = 1,
    smc_window_bars: int = _DEFAULT_SMC_WINDOW,
    smc_version: Literal["v1", "v2"] | None = None,
    commission_pct: float | None = None,
    funding_pct_per_8h: float | None = None,
    max_holding_hours: float | None = None,
) -> dict[str, Any]:
    """Run a walk-forward backtest. No I/O.

    Args:
        symbols: list of symbols to simulate. Single-symbol mode = 1 entry; portfolio = N.
        data: {symbol: {tf: df}} pre-loaded OHLCV.
        config: bot config dict (same schema as live).
        initial_balance: starting USDT.
        warmup_bars: bars consumed before first cycle (analysis warmup).
        step_every_n_bars: cycle frequency (1 = every bar, 4 = every 4 bars).
        smc_window_bars: rolling-window cap on slices passed to run_cycle. SMC analysis
            (sfps, fvgs, swings, order_blocks) iterates the entire df each call. Without
            a cap, slices grow unbounded → O(N²) per cycle, O(N³) per backtest.
            500 bars (≈85 days @ 4h, 5 days @ 15min) preserves long-range signals while
            keeping cycle cost roughly constant. Mirrors live bot behaviour where CCXT
            fetch returns a fixed window. Set to 0 to disable (full history, slow).

    Returns: dict with initial_balance, final_balance, trades, symbols, etc.
    """
    # Live trade logic by default: the engine version comes from the config
    # (spec 2026-11-07); an explicit argument still overrides.
    smc_version = smc_version or config.get("engine", {}).get("smc_version", "v1")
    cp, fp = _resolve_cost_rates(config, commission_pct, funding_pct_per_8h)
    config = _offline_run_config(config)
    # Process symbols in alphabetical order for deterministic results
    symbols = sorted(symbols)

    # Use a temp state_dir — persist=False means no disk writes but orch __init__ needs a dir
    with _offline_llm(), tempfile.TemporaryDirectory(prefix="bt_") as state_dir, ExitStack() as stack:
        setup_state_store = None
        if smc_version == "v2":
            # Lazy import: v1 path must not import engine.smc_v2 (preserves the
            # inert invariant — v1 runtime carries no v2 module-level side effects).
            from engine.smc_v2.setup_state import SetupStateStore
            setup_state_store = SetupStateStore(
                path=Path(state_dir) / "setup_candidates.json",
                max_pending_per_symbol=int(
                    config.get("smc_v2", {}).get("max_pending_per_symbol", 3)
                ),
            )

        orch = SafeOrchestrator(
            config,
            state_dir=state_dir,
            notification_mgr=NullNotificationManager(),
            freshness_check=False,
            persist=False,
            setup_state_store=setup_state_store,
        )
        # bt-02: price exits come only from the intrabar resolver below.
        orch.lifecycle.on_tick = _no_bar_close_exits
        # bt-07 / L4 (audit 2026-12-05 LA-4, F10): the regime auto-trainer
        # (run_cycle -> check_and_train_regime_model, BTC/ETH) wrote the repo's
        # state/regime_model_weights.json (RegimeDetector fixes that absolute
        # path). Point this run's detector at its temp state_dir and reload, so
        # a backtest neither writes the repo file nor depends on whatever a
        # previous run left in it. Training itself still runs, as in live.
        orch.regime.weights_path = Path(state_dir) / "regime_model_weights.json"
        orch.regime._load_ml_model()
        # bt-05 / M2: v2 entries fill at the decision-bar close behind the live
        # drift / past-TP1 reject; the guard limit is the key the live
        # OrderManager reads (backend/bot_runner.py, default 0 = off).
        entry_drift_rejects: list[str] = []
        if smc_version == "v2":
            entry_drift_rejects = _fill_v2_entries_at_decision_close(
                orch, float(config.get("safety", {}).get("max_entry_drift_pct", 0.0) or 0.0))
        # Item 12: identical HTF/daily frames are analyzed once (exact-match memo).
        stack.enter_context(memoized_analysis(orch))
        balance = float(initial_balance)
        peak_balance = balance
        skipped_cycles = 0  # cycles where run_cycle raised — see "skipped_cycles" in return dict
        cycles = 0  # run_cycle calls attempted (denominator for the CLI skipped-ratio gate)
        slippage_cfg = slippage_from_config(config)  # bt-06 / H5: backtest: block
        # BT-4 (2026-07-11 review): entry fill'lerine slippage. run_cycle icinde
        # lifecycle'a eklenen her YENI Entry tranche'i (ilk giris + piramit) tam
        # 1 kez adverse yonde slip edilir. SL/TP seviyeleri sinyalin planladigi
        # (slip'siz) fiyattan hesaplanmis kalir — canlidaki gercekligin aynisi.
        entry_tranches_slipped: dict = {}  # pos.id -> slip edilmis Entry sayisi
        max_drawdown_pct = 0.0
        current_prices: dict[str, float] = {}
        # S2b: sim-time open/close per position id → funding holding duration.
        sim_open_ts: dict = {}
        sim_close_ts: dict = {}
        # bt-06 / L3: sim time of every exit (pos.id -> [ts per pos.exits]) so
        # funding is charged on the notional still open at each funding stamp.
        sim_exit_ts: dict = {}
        # BT-16 (2026-07-25): canli safe_orchestrator her cycle'da
        # pos_guard.check_holding_time() calistirip safety.max_holding_hours'i
        # asan pozisyonu market'ten zorla kapatiyor (_force_close_max_hold,
        # logical reason "MANUAL"). Backtest bu kurali hic modellemiyordu ->
        # max_holding_hours: 4 olan scalp configinde 95 SAATLIK trade'ler
        # simule ediliyor, sonuc canliyla alakasiz cikiyordu (W2 A/B kosusunda
        # 19 trade'in 14'u 8h+ surdu; canlida hicbiri o sekilde kapanamazdi).
        # Resolution order: param -> config["safety"]["max_holding_hours"] -> 0
        # (0/yok = kapali, eski baseline'lar birebir korunur).
        mh = (
            max_holding_hours if max_holding_hours is not None
            else float(config.get("safety", {}).get("max_holding_hours", 0) or 0)
        )
        max_hold_exits = 0

        # bt-03 / H2 (audit 2026-12-05 LA-1, F6): the master clock is the
        # union of every symbol's entry-TF timestamps (was: the first symbol's
        # index, so its gaps cost every other symbol those cycles). Each symbol
        # is then sliced BY TIMESTAMP and sits out a cycle it has no bar for.
        entry_tf_name = config["timeframes"]["entry"]
        primary_idx = data[symbols[0]][entry_tf_name].index
        for other in symbols[1:]:
            primary_idx = primary_idx.union(data[other][entry_tf_name].index)
        n_bars = len(primary_idx)
        if n_bars < warmup_bars + 50:
            raise ValueError(f"Not enough bars: {n_bars} < {warmup_bars + 50}")

        # F11: karar anı = entry barının kapanışı (open + entry_tf)
        _entry_delta = pd.Timedelta(minutes=tf_to_minutes(entry_tf_name))
        _htf_minutes = tf_to_minutes(config["timeframes"]["htf"])
        _mtf_minutes = tf_to_minutes(config["timeframes"]["mtf"])

        for i in range(warmup_bars, n_bars, step_every_n_bars):
            current_ts = primary_idx[i]
            # bt-07 / L5 (audit 2026-12-05 LA-5, C13): the decision is made at the
            # entry bar's CLOSE (live calls run_cycle ~2 s after the candle closes,
            # now=None = wall clock); it was this bar's OPEN, 15 min early for the
            # breaker's day boundary and record_trade.
            decision_ts = current_ts + _entry_delta
            # Convert pandas Timestamp → naive datetime for breaker (pure Python).
            # tz-aware → naive UTC; tz-naive → as-is. Breaker semantics are tz-agnostic
            # (uses datetime.utcnow elsewhere) so we strip tz for consistency.
            sim_now = decision_ts.to_pydatetime()
            if sim_now.tzinfo is not None:
                sim_now = sim_now.replace(tzinfo=None)
            for symbol in symbols:
                tfs = data[symbol]
                # Slicing semantics (all by timestamp):
                #   - entry TF: loc[:current_ts], inclusive of the bar opened at current_ts (its close
                #     is observed at decision_ts). bt-03 / H2: was iloc[:i+1] on the master clock, so a
                #     later-listed or gappy symbol got bars from the future (repro: 25 h ahead).
                #   - HTF/MTF/daily: bars CLOSED by decision_ts (_closed_higher_tf_bars).
                e_slice = tfs[entry_tf_name].loc[:current_ts]
                if len(e_slice) == 0 or e_slice.index[-1] != current_ts:
                    continue  # no bar for this symbol at this timestamp
                h_slice = _closed_higher_tf_bars(
                    tfs[config["timeframes"]["htf"]], _htf_minutes, decision_ts)
                m_slice = _closed_higher_tf_bars(
                    tfs[config["timeframes"]["mtf"]], _mtf_minutes, decision_ts)
                if smc_window_bars > 0:
                    e_slice = e_slice.iloc[-smc_window_bars:]
                    h_slice = h_slice.iloc[-smc_window_bars:]
                    m_slice = m_slice.iloc[-smc_window_bars:]
                d_slice = tfs.get("1d")
                if d_slice is not None:
                    # live: fetch_ohlcv(sym, "1d", 100) (backend/bot_runner.py)
                    d_slice = _closed_higher_tf_bars(d_slice, 1440, decision_ts).iloc[-_LIVE_DAILY_BARS:]
                if len(h_slice) < 50 or len(m_slice) < 50:
                    continue
                cycles += 1
                # bt-01 / H1 (audit 2026-12-05 FE-1, MS-01, F4): run_cycle can
                # close or partially close positions itself (reverse,
                # force-close; STEP 5 on_tick price exits are off since bt-02).
                # Those exits are in the trade list, so their
                # realized PnL must reach the balance too. Booked in `finally`
                # so an exit made before a late exception is not lost.
                realized_before = orch.lifecycle.total_realized_pnl
                try:
                    orch.run_cycle(symbol, h_slice, m_slice, e_slice, d_slice,
                                   balance=balance, now=sim_now)
                except Exception as e:
                    skipped_cycles += 1
                    log.debug("Cycle %s @ %s raised %s: %s", symbol, current_ts, type(e).__name__, e)
                    continue
                finally:
                    balance += orch.lifecycle.total_realized_pnl - realized_before
                    peak_balance = max(peak_balance, balance)
                current_prices[symbol] = float(e_slice["close"].iloc[-1])
            for pos in orch.lifecycle.positions:  # bt-06: run_cycle exits, at decision time
                _stamp_new_exits(pos, decision_ts, sim_exit_ts)

            # BT-4: bu cycle'da eklenen yeni entry tranche'larini slip et.
            for pos in orch.lifecycle.positions:
                if not pos.is_open:
                    continue
                seen = entry_tranches_slipped.get(pos.id, 0)
                if len(pos.entries) > seen:
                    for e in pos.entries[seen:]:
                        if e.price is not None:
                            e.price = adverse_fill(
                                float(e.price), pos.direction, "entry", slippage_cfg)
                    entry_tranches_slipped[pos.id] = len(pos.entries)

            # MAE/MFE excursion update on bar i for all open positions — mirrors
            # main.py _scan_one update_excursion call so trade records carry
            # non-zero mae_pct/mfe_pct (needed by T2 bug retrospective pipeline).
            for pos in orch.lifecycle.positions:
                if not pos.is_open:
                    continue
                sym_data = data.get(pos.symbol)
                if sym_data is None:
                    continue
                # bt-03 / H2: this symbol's bar AT current_ts (symbols can list
                # later or miss bars, so position i is not the same moment).
                symbol_df = sym_data[entry_tf_name]
                if current_ts not in symbol_df.index:
                    continue
                bar_data = symbol_df.loc[current_ts]
                pos.update_excursion(
                    float(bar_data["high"]),
                    float(bar_data["low"]),
                )

            # Intrabar fill check — BT-9 (2026-07-11 review): step_every_n_bars>1
            # iken sonraki cycle i+step'te baslar ve yalniz i+step+1'i tarardi;
            # i+1..i+step araligindaki SL/TP dokunuslari SONSUZA DEK kayboluyordu.
            # Simdi atlanan barlar dahil taranir (step=1'de davranis birebir ayni:
            # yalniz i+1). Engine-wiring testleri: backend/tests/test_backtest_hygiene_batch1.py
            for j in range(i + 1, min(i + step_every_n_bars, n_bars - 1) + 1):
                bar_ts = primary_idx[j]
                for pos in list(orch.lifecycle.positions):
                    if not pos.is_open:
                        continue
                    sym_data = data.get(pos.symbol)
                    if sym_data is None:
                        continue
                    # bt-03 / H2: the symbol's bar at clock timestamp j, if any
                    # (the clock is the union, so every bar is scanned once).
                    symbol_df = sym_data[entry_tf_name]
                    if bar_ts not in symbol_df.index:
                        continue
                    next_bar_data = symbol_df.loc[bar_ts]
                    bar = Bar(
                        open=float(next_bar_data["open"]),
                        high=float(next_bar_data["high"]),
                        low=float(next_bar_data["low"]),
                        close=float(next_bar_data["close"]),
                    )
                    view = _PosView(
                        direction=pos.direction,
                        entry=pos.avg_entry_price,
                        sl=pos.sl,
                        tp1=pos.tp1,
                        tp2=pos.tp2,
                        tp1_hit=bool(pos.tp1_hit),
                    )
                    # Exchange parity (spec 2026-11-07): TP1 50 % → SL to BE → TP2.
                    # bt-02 / M1: a bar crossing TP1 and TP2 fills both.
                    fills = resolve_exits(view, bar)
                    if not fills:
                        # BT-16: SL/TP dolmadi -> max holding suresi doldu mu?
                        # SL/TP ONCELIKLI: gercekte de borsadaki SL/TP emri
                        # orchestrator'un force-close'undan once dolar, o yuzden
                        # bu kontrol yalnizca level is None dalinda.
                        if mh <= 0:
                            continue
                        opened_ts = sim_open_ts.get(pos.id)
                        if opened_ts is None:
                            # Bu cycle'da acildi; sim_open_ts damgasi cycle
                            # sonunda vuruluyor (asagidaki stamp blogu).
                            opened_ts = decision_ts
                        # bt-07: open = decision close, check = this bar's close.
                        age_h = (bar_ts + _entry_delta - opened_ts).total_seconds() / 3600.0
                        if age_h < mh:
                            continue
                        # Market close: SL bacagiyla ayni taker slippage'i
                        # (yon de dogru — LONG kapanis = sell = adverse-down).
                        slipped_mh = adverse_fill(
                            float(bar.close), pos.direction, "SL", slippage_cfg)
                        pnl_before_mh = pos.realized_pnl
                        # Canli logical close "MANUAL" reason kullaniyor
                        # (safe_orchestrator.py:959) — birebir ayni tutuluyor ki
                        # backtest trade'leri canli ledger'la karsilastirilabilsin.
                        orch.lifecycle.close_position(pos, slipped_mh, "MANUAL")
                        _stamp_new_exits(pos, bar_ts + _entry_delta, sim_exit_ts)  # at bar close
                        balance += (pos.realized_pnl - pnl_before_mh)
                        peak_balance = max(peak_balance, balance)
                        sim_close_ts[pos.id] = bar_ts + _entry_delta  # bt-07 / C13
                        max_hold_exits += 1
                        continue
                    for level, raw_price in fills:
                        # slippage expects leg in {"entry","SL","TP"}.
                        slip_leg = "SL" if level == "SL" else "TP"
                        slipped = adverse_fill(raw_price, pos.direction, slip_leg, slippage_cfg)
                        pnl_before = pos.realized_pnl
                        if level == "TP1":
                            # Live: 50 % + SL→BE (single-target: 100 %) — lifecycle.partial_close.
                            orch.lifecycle.partial_close(pos, slipped, 0.5, "TP1")
                        else:
                            orch.lifecycle.close_position(pos, slipped, level)
                        balance += (pos.realized_pnl - pnl_before)
                        peak_balance = max(peak_balance, balance)
                    _stamp_new_exits(pos, bar_ts, sim_exit_ts)  # intrabar, inside bar_ts
                    # BT-12: sim_close_ts fill BARININ timestamp'i olmali — onceden
                    # karar bari i'nin damgasi vuruluyordu (holding suresi step
                    # kadar kisaliyor, funding hesabi carpitiliyordu).
                    if not pos.is_open:
                        sim_close_ts[pos.id] = bar_ts

            # MTM uses bar-i's close (current cycle); balance was just updated by bar-(i+1) slipped fills.
            # Intentional 1-bar lag — MTM equity drifts forward on the next iteration.
            dd, peak_balance = compute_mtm_drawdown(
                orch.lifecycle.positions, balance, current_prices, peak_balance
            )
            max_drawdown_pct = max(max_drawdown_pct, dd)

            # S2b: stamp sim-time open (first sighting) and close (first time the
            # position is no longer open) so funding can use real holding hours.
            # BT-12: intrabar fill'ler yukarida fill bariyla damgalandi; buradaki
            # close damgasi yalniz run_cycle icinde kapanan pozisyonlari yakalar.
            # bt-07 / L5, C13: a position opened (or closed) inside run_cycle
            # fills at the decision-bar close (was stamped at its open).
            for pos in orch.lifecycle.positions:
                if pos.id not in sim_open_ts:
                    sim_open_ts[pos.id] = decision_ts
                if not pos.is_open and pos.id not in sim_close_ts:
                    sim_close_ts[pos.id] = decision_ts

        # bt-01 / L2 (audit 2026-12-05 FE-7, C10): a position still open when
        # the data ends was dropped from the trade list while its TP1 partial
        # stayed in the balance (and paid no fee). Close it at the last bar's
        # close as a market exit (SL-leg slippage, like the max-hold close)
        # tagged END_OF_DATA, so trades, costs and balance reconcile:
        # final_balance == initial_balance + sum(trade pnl). The reason string
        # is backtest-only; filter it out to study organic exits.
        end_of_data_exits = 0
        for pos in orch.lifecycle.positions:
            if not pos.is_open:
                continue
            # bt-03 / H2: the symbol's own last bar up to the clock's end.
            symbol_df = data[pos.symbol][entry_tf_name].loc[:primary_idx[-1]]
            last = len(symbol_df) - 1
            eod_fill = adverse_fill(
                float(symbol_df["close"].iloc[last]), pos.direction, "SL", slippage_cfg)
            pnl_before_eod = pos.realized_pnl
            orch.lifecycle.close_position(pos, eod_fill, "END_OF_DATA")
            _stamp_new_exits(pos, symbol_df.index[last] + _entry_delta, sim_exit_ts)
            balance += pos.realized_pnl - pnl_before_eod
            peak_balance = max(peak_balance, balance)
            sim_close_ts[pos.id] = symbol_df.index[last] + _entry_delta  # bt-07 / C13
            end_of_data_exits += 1

        if skipped_cycles > 0:
            log.warning("Backtest had %d skipped cycles (see DEBUG log for details)", skipped_cycles)
        closed_positions = [p for p in orch.lifecycle.positions if not p.is_open and p.exits]
        trade_dicts = [serialize_trade(p) for p in closed_positions]
        # Surface sim-time entry/exit (opened_at is wall-clock, see stamp_sim_times).
        # Before commission/funding so their dict(t) copies carry the new keys.
        stamp_sim_times(trade_dicts, sim_open_ts, sim_close_ts)
        # S2: net out round-trip taker commission (rate cp, resolved fail-closed
        # at the top by _resolve_cost_rates).
        trade_dicts, balance, total_commission = apply_commission_costs(trade_dicts, balance, cp)
        # S2b: apply funding (after commission, on the already-netted
        # balance/trades). bt-06 / L3: per real 00/08/16 UTC stamp the position
        # was open across, on the notional still open at that stamp. The fill
        # happens at the decision-bar close (sim_open_ts, bt-07 / L5).
        # Funding is an average symmetric drag (see apply_funding_costs); a
        # per-symbol funding-rate series is a further follow-up (S2c).
        funding_notional_by_id: dict = {}
        for p in closed_positions:
            o, exit_ts = sim_open_ts.get(p.id), sim_exit_ts.get(p.id, [])
            if o is None or not exit_ts:
                continue
            funding_notional_by_id[p.id] = funding_notional(
                o, max(exit_ts), float(p.avg_entry_price),
                float(p.total_size_entered),
                [(ts, float(x.size or 0.0)) for ts, x in zip(exit_ts, p.exits)])
        trade_dicts, balance, total_funding = apply_funding_costs(
            trade_dicts, balance, fp, funding_notional_by_id
        )
        # bt-07 / M11 (audit 2026-12-05 MS-06): the lifecycle stamps a uuid id and
        # wall-clock opened_at/closed_at, so no two runs gave the same result.
        # The backtest record uses a sequential id and the sim times instead.
        trade_dicts = [{**t, "id": f"bt-{k:05d}", "opened_at": t["sim_opened_at"],
                        "closed_at": t["sim_closed_at"]}
                       for k, t in enumerate(trade_dicts, 1)]
        agg = aggregate_metrics(trade_dicts, initial_balance, peak_balance, balance)

        return {
            "initial_balance": initial_balance,
            "final_balance": balance,
            "peak_balance": peak_balance,
            "trades": trade_dicts,
            "equity_curve": [],
            "symbols": symbols,
            "skipped_cycles": skipped_cycles,
            "cycles": cycles,
            "max_drawdown_pct": round(max_drawdown_pct, 2),
            "smc_version": smc_version,
            "commission_pct": cp,
            "slippage": asdict(slippage_cfg),
            "total_commission": round(total_commission, 4),
            "funding_pct_per_8h": fp,
            "total_funding": round(total_funding, 4),
            "max_holding_hours": mh,
            "max_hold_exits": max_hold_exits,
            "end_of_data_exits": end_of_data_exits,
            "entry_drift_rejects": len(entry_drift_rejects),
            **agg,
        }


