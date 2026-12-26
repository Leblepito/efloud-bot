"""
Safe Orchestrator v2.1 — Güvenlik Katmanları Entegre
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Önceki orchestrator'un üstüne:
  - Circuit breaker check (her cycle başında)
  - Regime detection (trading kararı rejime göre)
  - Data freshness validation
  - Position guards (size, exposure, SL distance)
  - State persistence
  - Exchange reconciliation
"""

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional, TYPE_CHECKING
from dataclasses import dataclass

import pandas as pd

if TYPE_CHECKING:
    from engine.smc_v2.setup_state import SetupStateStore
    from engine.smc_v2.zones import ZoneSpec

from .smc import SMCEngine
from .levels import LevelEngine
from .intent import IntentEngine
from .signals import generate_signals
from .scenarios import ScenarioPlanner
from .lifecycle import PositionLifecycle, Position
from .journal import TradeJournal, TradeSnapshot
from .report import ReportEngine
from .regimes import RegimeDetector
from .safety import (
    BreakerState, CircuitBreaker, StateStore, PositionGuard, load_pause_config,
    OrphanProtector, load_orphan_protection_config,
    validate_kline_freshness, validate_kline_integrity,
    StaleDataError, cleanup_orphan_hedges
)
from utils.logging import new_trace_id, set_trace_id, log_event

def _is_lux_cand(cand) -> bool:
    """LuxAlgo yolundan gelen aday mı? (reasons[0] 'LUX ' ile başlar)"""
    reasons = getattr(cand, "reasons", None) or []
    return bool(reasons) and str(reasons[0]).startswith("LUX ")


def _tf_ms(tf: str) -> int:
    """'15m' / '4h' / '1d' → ms (bilinmeyen birim: 15m)."""
    units = {"m": 60_000, "h": 3_600_000, "d": 86_400_000, "w": 604_800_000}
    try:
        return int(str(tf)[:-1]) * units[str(tf)[-1]]
    except (KeyError, ValueError, IndexError):
        return 900_000


log = logging.getLogger("efloud.safe_orch")


def _emit_regime_change(last_regimes: dict, symbol: str, regime: str) -> None:
    """R-13 (2026-07-18): per-symbol rejim DEĞİŞİMİNİ yapısal event olarak yay.

    Overseer'ın rule_regime_flipflop'u `event == "regime_change"` satırı
    bekliyordu ama bot bu event'i HİÇ üretmiyordu (kural ölüydü). Salt log
    emisyonu — trade kararlarına dokunmaz. İlk gözlem değişim sayılmaz
    (cold-boot'ta flipflop false-positive olmasın); helper son rejimi
    `last_regimes`'e yazar (çağıran orchestrator'ın self._last_regimes'i)."""
    prev = last_regimes.get(symbol)
    last_regimes[symbol] = regime
    if prev is not None and prev != regime:
        log_event(log, "regime_change", symbol=symbol, old=prev, new=regime)


def _emit_reverse_block(symbol: str, reason: str) -> None:
    """R-13 (2026-07-18): profit-gate reverse reddini yapısal event olarak yay.

    Marker yalnız düz-metin reason içinde geçiyordu (PositionCheckResult →
    log.info); overseer `line.get("event")` ile eşleştiğinden
    rule_reverse_block_streak ölüydü. Yalnız NOT_PROFITABLE sebebi event
    üretir — başka reverse redleri (cooldown vb.) bu kuralın sinyalini
    kirletmez. Salt log emisyonu."""
    if "REVERSE_BLOCKED_NOT_PROFITABLE" in reason:
        log_event(log, "REVERSE_BLOCKED_NOT_PROFITABLE", symbol=symbol)


def _rsi_14(df: pd.DataFrame) -> Optional[float]:
    """Wilder RSI(14) — son bar değeri. Efloud notları: "RSI oversold veya
    overbolda yakınsa OTE çalışabilir". Yetersiz veride None döner (confluence
    katkısı yok, gate değil)."""
    if df is None or len(df) < 15:
        return None
    try:
        delta = df["close"].diff()
        gain = delta.clip(lower=0.0)
        loss = -delta.clip(upper=0.0)
        avg_gain = gain.ewm(alpha=1 / 14, min_periods=14).mean()
        avg_loss = loss.ewm(alpha=1 / 14, min_periods=14).mean()
        rs = avg_gain / avg_loss.replace(0.0, 1e-10)
        rsi = 100 - (100 / (1 + rs))
        return float(rsi.iloc[-1])
    except Exception:
        return None


@dataclass
class GuardCheck:
    allowed: bool
    reason: str = ""


def _sizing_balance(client, source, live_balance: float) -> float:
    """Choose which balance metric to feed into position sizing.

    Args:
        client: BinanceClient instance, or None in dry_run.
        source: 'total' | 'available' | None. None and unknown values fall
            back to 'total' (with a warning) for backward compatibility.
        live_balance: the balance already fetched by the caller; used when
            client is None (dry_run) and as the 'total' return value.

    Returns:
        Float USDT amount to use as the 'balance' parameter for
        calc_position_size().

    Contract:
        - 'total' → live_balance (totalMarginBalance, already fetched)
        - 'available' → client.get_available_margin() (availableBalance)
        - None / typo → live_balance + log warning
        - client is None → live_balance (no exchange call, dry_run safe)

    Worked example ('available' mode, $2000 wallet, 10% notional cap, 5x lev):

        Step  | Event                  | wallet | locked | avail | next sizing
        ------|------------------------|--------|--------|-------|--------------
        0     | start                  | 2000   | 0      | 2000  | —
        1     | trade 1 opens (m=200)  | 2000   | 200    | 1800  | —
        2     | trade 2 signal         | 2000   | 200    | 1800  | 1800×10% = 180
        3     | trade 2 opens          | 2000   | 380    | 1620  | —
        4     | trade 3 signal         | 2000   | 380    | 1620  | 1620×10% = 162
        5     | trade 3 opens          | 2000   | 542    | 1458  | —
        6     | trade 1 TP +$20        | 2020   | 342    | 1678  | —
        7     | trade 4 signal         | 2020   | 342    | 1678  | 1678×10% ≈ 168

    Each new-position decision uses the LIVE availableBalance — Binance's own
    margin accounting, fetched fresh per signal. Manual deposits, withdrawals,
    TP/SL fills, unrealized PnL on still-open positions all flow through
    automatically because we re-query each time.

    The helper returns 0.0 cleanly when fully margined (size→0, guard rejects).
    """
    if client is None:
        return live_balance
    normalized = (source or "total").lower() if isinstance(source, str) else "total"
    if normalized == "total":
        return live_balance
    if normalized == "available":
        return float(client.get_available_margin())
    # Unknown value — defensive fallback
    log.warning(
        f"Unknown sizing_balance_source={source!r}, falling back to 'total'. "
        f"Valid values: 'total', 'available'."
    )
    return live_balance


@dataclass
class SafeCycleResult:
    """Güvenlik bilgilerini de içeren cycle sonucu."""
    symbol: str
    timeframe: str
    current_price: float
    htf_bias: str

    # Safety
    can_trade: bool
    breaker_state: str
    regime: str
    stale_data: bool
    warnings: list

    # Core analysis
    levels: list
    stacked_zones: list
    intent: object
    signals: list
    scenarios: list
    report_md: str
    actions_taken: list


class SafeOrchestrator:
    """
    Safety-first Efloud orchestrator.
    
    Kural: Herhangi bir güvenlik check'i fail ederse trading durur,
    analiz devam eder (watch-only mode).
    """

    def __init__(self, config: dict, state_dir: str = "./state",
                  permission_mgr=None, notification_mgr=None,
                  order_manager=None,
                  *,
                  freshness_check: bool = True,
                  persist: bool = True,
                  trade_journal: Optional[TradeJournal] = None,
                  setup_state_store: Optional["SetupStateStore"] = None,
                  breaker_state_sink: Optional[Callable[[dict], None]] = None):
        """
        permission_mgr: PermissionManager instance (opsiyonel)
        notification_mgr: NotificationManager instance (opsiyonel)
        order_manager: OrderManager instance — borsaya gerçek emir gönderir.
                       None ise sadece lifecycle (paper-trade / test mode).
        freshness_check: False ise validate_kline_freshness çağrılmaz (backtest mode).
        persist: False ise _persist_state disk'e yazmaz (backtest mode).
        trade_journal: TradeJournal instance — pozisyon entry/exit'lerini
                       trade_journal.jsonl'a yazar. None ise no-op
                       (backwards-compat, backtest/unit-test).
        setup_state_store: SMC v2 SetupStateStore instance for pullback-setup
                           state tracking. **Default None → fully inert** (v1
                           behavior unchanged). When passed, the orchestrator
                           advances pending candidates each tick. Used by the
                           PR #S6 feature flag dispatch to opt into v2.
        """
        self.config = config
        self.permission_mgr = permission_mgr
        self.notification_mgr = notification_mgr
        self.order_manager = order_manager
        self.trade_journal = trade_journal
        # SMC v2 SetupStateStore — None when v1 flag is active (inert default).
        # See PR #S2b + spec §4.3 for the advance/trigger/save data flow.
        self.setup_state_store = setup_state_store
        # Edge Measurement Core (Task 8): lazy SignalLedger, flag-gated OFF
        self.signal_ledger = None
        # Convenience reference to BinanceClient for sizing helpers (PR #24).
        # PR #24 introduced `self.client` references in _calc_size paths but
        # forgot to set the attribute in __init__, causing AttributeError on
        # every cycle that reached calc_position_size with a missing position.
        # Falls back to None when order_manager is None (paper-trade / unit tests).
        self.client = order_manager.client if order_manager is not None else None
        self.freshness_check = freshness_check
        self.persist = persist
        # Optional best-effort hook to mirror breaker state to an external store
        # (e.g. the Supabase breaker_state table). None → file StateStore only.
        # Invoked from _persist_state; must never raise into the trading cycle.
        self.breaker_state_sink = breaker_state_sink

        # Core engines
        sc = config["structure"]
        fib = config["fibonacci"]
        self.smc = SMCEngine(
            swing_lb=sc["swing_lookback"],
            ob_seq=sc["ob_sequential"],
            body_mode=sc["body_mode"],
            eq_thr=sc["eq_threshold_pct"] / 100,
            range_lb=sc["range_lookback"],
            ote_lo=fib["ote_lower"],
            ote_hi=fib["ote_upper"],
        )
        self.levels = LevelEngine(stacking_threshold_pct=0.5)
        self.intent = IntentEngine()
        # Per-symbol scenario planners — her sembolün kendi senaryo havuzu
        # Bu sözlük sembol başına ScenarioPlanner instance'ı tutar
        self._planners: dict = {}
        self.lifecycle = PositionLifecycle()
        self.reporter = ReportEngine()

        # Safety layers
        safety = config.get("safety", {})
        self.regime = RegimeDetector(
            adx_trending_threshold=safety.get("adx_trend_threshold", 25),
            adx_ranging_threshold=safety.get("adx_range_threshold", 20),
            volatile_atr_multiplier=safety.get("volatile_atr_mult", 2.5),
            allow_volatile_entries=safety.get("allow_volatile_entries", False),
            ml_can_override_gate=safety.get("regime_ml_can_override_gate", False),
        )
        self.breaker = CircuitBreaker(
            daily_loss_pct_limit=safety.get("daily_loss_limit_pct", 3.0),
            weekly_drawdown_pct_limit=safety.get("weekly_drawdown_limit_pct", 8.0),
            consecutive_loss_limit=safety.get("consecutive_loss_limit", 3),
            consecutive_loss_pause_minutes=safety.get("consecutive_pause_min", 120),
            starting_balance=safety.get("starting_balance", None),
            emergency_balance_threshold=safety.get("emergency_balance_threshold", None),
            reserve_balance=safety.get("reserve_balance", 0.0),
            drawdown_half_size_pct=safety.get("drawdown_half_size_pct"),
            consecutive_loss_halt_limit=safety.get("consecutive_loss_halt_limit"),
        )
        pause_config = load_pause_config(safety)
        self.pos_guard = PositionGuard(
            max_notional_pct_of_balance=safety.get("max_position_notional_pct", 20),
            max_total_exposure_multiplier=safety.get("max_total_exposure", 5.0),
            max_holding_hours=safety.get("max_holding_hours", 48),
            max_pyramid_adds=safety.get("max_pyramid_adds", 2),
            min_sl_distance_atr=safety.get("min_sl_atr", 0.5),
            max_sl_distance_atr=safety.get("max_sl_atr", 5.0),
            reserve_balance=safety.get("reserve_balance", 0.0),
            max_open_positions=self.config.get("risk", {}).get("max_open_positions", 999),
            reverse_min_profit_pct=safety.get("reverse_min_profit_pct", 0.2),
            pause_config=pause_config,
            hedge_mode=self.config.get("exchange", {}).get("hedge_mode", False),
            reject_wide_sl=safety.get("reject_wide_sl", False),
            max_same_direction=safety.get("max_same_direction"),
        )
        orphan_cfg = load_orphan_protection_config(safety)
        self.orphan_protector = OrphanProtector(orphan_cfg, self.client) if self.client is not None else None
        if self.order_manager is not None and getattr(self.order_manager, "orphan_protector", None) is None:
            self.order_manager.orphan_protector = self.orphan_protector
        if self.order_manager is not None:
            self.order_manager.entry_halted = (
                lambda: self.breaker.status.state is BreakerState.HALTED)
        halt_unknown = safety.get("halt_on_unknown_position", False)
        if not isinstance(halt_unknown, bool):
            raise ValueError(f"halt_on_unknown_position must be true or false, got {halt_unknown!r}")
        self._unknown_positions: set = set()
        if halt_unknown and self.order_manager is not None:
            self.order_manager.on_unknown_positions = self._halt_on_unknown_positions
        self.store = StateStore(state_dir)

        # Signal deduplication cache — {(symbol, direction, entry): timestamp}
        # Time-windowed: 1 saat sonra aynı signal yeniden açılabilir
        self._processed_signals: dict = {}

        # Recovery
        self._restore_state()

        # AI Sentiment State Registry Entegrasyonu (SMR Entegrasyon)
        self.sentiment_state = {}
        self.load_ai_sentiment()

        # Machine Learning Regime Auto-Training Pipeline Integration
        self.last_regime_training_time = None

        # R-13 (2026-07-18): per-symbol son rejim — regime_change yapısal
        # event emisyonu için (overseer rule_regime_flipflop yüzeyi).
        self._last_regimes: dict = {}

        # Runtime Agent Team (canonical Part A.4 — additive advisory layer).
        # ``enabled: false`` (the default) is a no-op; ``gating: false`` keeps
        # the verdict advisory only. We construct eagerly so the team
        # surface is available to the API endpoints (``/api/ai/agents``,
        # ``/api/ai/post-mortem``) and the post-step 3.5 review call below.
        from engine.agents.team import AgentTeam
        self.agent_team = AgentTeam(
            config.get("agent_team", {}),
            state_dir=state_dir,
        )

        # Bounded executor for async review tasks
        import concurrent.futures
        import threading
        self._review_executor = concurrent.futures.ThreadPoolExecutor(max_workers=2)
        self._in_flight_reviews = set()
        self._in_flight_lock = threading.Lock()

        # Multi-instance coordination (PR #236 A5) — fail-closed lease system
        # InstanceManager handles symbol lease acquisition/release to prevent
        # multiple instances from trading the same symbol simultaneously
        self.instance_mgr = None
        if order_manager is not None and order_manager.client is not None:
            # Only enable coordination in live trading with exchange connection
            try:
                from engine.instance_manager import InstanceManager
                self.instance_mgr = InstanceManager(
                    db=order_manager.client.db,  # Use the exchange's database connection
                    config=config
                )
                # Set up event loop for async DB operations
                try:
                    import asyncio
                    self.instance_mgr.set_event_loop(asyncio.get_event_loop())
                except RuntimeError:
                    # No event loop running - will be set later or coordination will fail-closed
                    pass
            except Exception as e:
                log.warning(f"Failed to initialize InstanceManager: {e}")

    def _get_planner(self, symbol: str) -> ScenarioPlanner:
        """Sembol başına ScenarioPlanner — senaryolar karışmasın."""
        if symbol not in self._planners:
            self._planners[symbol] = ScenarioPlanner()
        return self._planners[symbol]

    def shutdown(self):
        """Shutdown the executor for background reviews."""
        try:
            self._review_executor.shutdown(wait=False)
        except Exception:
            pass

    def __del__(self):
        self.shutdown()

    def _restore_state(self):
        """Startup'ta önceki state'i yükle."""
        breaker_state = self.store.load("breaker")
        if breaker_state:
            try:
                # Full-fidelity restore: balance/peak/consec AND the OPEN/
                # TRIPPED/HALTED state + reason + timestamps. Restoring only the
                # counters (the old behavior) silently un-halted a HALTED breaker
                # on restart — incident 2026-05-14 (bot resumed trading and left
                # bare positions on Binance).
                self.breaker.restore_from_dict(breaker_state)
                log.info(f"♻️  Restored breaker state: {self.breaker.status.state.value}, "
                         f"balance=${self.breaker.current_balance:.2f}, "
                         f"consec_losses={self.breaker.consecutive_losses}")
            except Exception as e:
                log.warning(f"Could not restore breaker state: {e}")

        # Restore lifecycle positions so duplicate-direction guard is effective
        # after a restart. Skipping this caused the 2026-05-08 stacking bug:
        # bot opened FIL+RENDER, container restarted, lifecycle came up empty,
        # PositionGuard saw no existing positions, signal re-fired, OrderManager
        # placed a fresh SL+TP1+TP2 trio on top of the still-live Binance ones.
        from .lifecycle import Position as LifecyclePosition
        saved_positions = self.store.load("positions")
        if saved_positions:
            restored = []
            for d in saved_positions:
                if not isinstance(d, dict):
                    continue
                # Tolerate compact (legacy) dicts that lack entries/exits — they
                # cannot drive strategy logic but at minimum a synthetic single-Entry
                # restoration is enough for the guard's open-status check.
                if "entries" in d and isinstance(d["entries"], list):
                    try:
                        restored.append(LifecyclePosition.from_full_dict(d))
                        continue
                    except Exception as e:
                        log.warning(f"Failed to restore position from full dict: {e}")
                # Legacy compact dict fallback — synthesize a minimal viable Position
                # so duplicate-direction guard works (size + symbol + direction).
                try:
                    from .lifecycle import Entry as LifecycleEntry
                    size = float(d.get("remaining_size") or 0.0)
                    if size <= 0:
                        continue
                    avg = float(d.get("avg_entry") or 0.0)
                    pos = LifecyclePosition(
                        id=str(d.get("id", "")), symbol=str(d.get("symbol", "")),
                        direction=str(d.get("direction", "LONG")),
                        entries=[LifecycleEntry(
                            id="restored", price=avg, size=size,
                            timestamp=str(d.get("opened_at", "")), reason="initial",
                        )],
                        sl=float(d.get("sl") or 0.0),
                        tp1=float(d.get("tp1") or 0.0),
                        # tp2=None signals single-target mode (SMC v2). The
                        # `... or 0.0` pattern coerces None → 0.0, silently
                        # downgrading single-target Positions on restart. Use
                        # explicit None check so None survives the roundtrip.
                        tp2=float(d["tp2"]) if d.get("tp2") is not None else None,
                        tp1_hit=bool(d.get("tp1_hit", False)),
                        scenario_id=d.get("scenario_id"),
                        opened_at=str(d.get("opened_at", "")),
                    )
                    restored.append(pos)
                except Exception as e:
                    log.warning(f"Failed to restore legacy compact position: {e}")
            self.lifecycle.positions = restored
            log.info(
                f"♻️  Restored {len(restored)} lifecycle position(s): "
                f"{[(p.symbol, p.direction, p.is_open) for p in restored]}"
            )

        # Restore _processed_signals so a mid-cycle restart cannot re-open the
        # same signal twice. Disk format: list of [key_tuple_as_list, timestamp].
        # See SOL double-open incident, 2026-05-08 10:14 → 10:18 UTC.
        saved_sigs = self.store.load("processed_signals")
        if saved_sigs:
            try:
                self._processed_signals = {
                    tuple(entry[0]): float(entry[1])
                    for entry in saved_sigs
                    if isinstance(entry, (list, tuple)) and len(entry) == 2
                }
                log.info(
                    f"♻️  Restored {len(self._processed_signals)} processed signal(s) from disk"
                )
            except Exception as e:
                log.warning(f"Could not restore processed_signals: {e}")
                self._processed_signals = {}

    # A3: the sentiment loop refreshes every ~4h; treat a registry older than
    # that (+15m grace) as stale and revert to NEUTRAL, so an old RISK_ON/OFF
    # cannot keep injecting a ±5 confluence bias after a restart or a stalled loop.
    _SENTIMENT_MAX_AGE_SEC = 4 * 3600 + 900

    def load_ai_sentiment(self):
        """Yapay zeka makro duygu durumunu local registry'den yukler."""
        try:
            registry_path = Path(self.store.dir) / "ai_sentiment_registry.json"
            if registry_path.exists():
                with open(registry_path, encoding="utf-8") as f:
                    state = json.load(f)
                if self._sentiment_is_stale(state):
                    log.warning("AI sentiment registry stale — reverting to NEUTRAL")
                else:
                    self.sentiment_state = state
                    log.info(f"♻️  Loaded AI sentiment state: {state.get('macro_sentiment', 'NEUTRAL')}")
                    return
        except Exception as e:
            log.warning(f"Could not load AI sentiment state: {e}")

        # Fallback default neutral (load failure OR stale registry)
        self.sentiment_state = {
            "macro_sentiment": "NEUTRAL",
            "confidence_score": 1.0,
            "fear_and_greed": 50.0,
            "bitcoin_trend": "NEUTRAL",
            "reasoning": "Fallback default (load failure or stale registry)."
        }

    def _sentiment_is_stale(self, state: dict) -> bool:
        """A3 freshness guard. True when ``last_updated`` is older than the
        refresh window. Lenient on a missing/unparseable timestamp — legacy
        registries load as-is (real ones always stamp ``last_updated``)."""
        ts = state.get("last_updated")
        if not ts:
            return False
        try:
            dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return False
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - dt).total_seconds()
        return age > self._SENTIMENT_MAX_AGE_SEC

    @staticmethod
    def _htf_slope_pct(df_htf, lookback: int = 20) -> float:
        """A4: signed % change of HTF close over the last ``lookback`` bars — the
        RegimeAgent's directional-strength input. The orchestrator previously
        never supplied it, so the agent saw the field as absent (phantom)."""
        try:
            closes = df_htf["close"]
            if len(closes) <= lookback:
                return 0.0
            prior = float(closes.iloc[-1 - lookback])
            if prior == 0:
                return 0.0
            return (float(closes.iloc[-1]) - prior) / prior * 100.0
        except Exception:
            return 0.0

    def _estimate_size_notional_pct(self, balance, entry: float, sl: float) -> float:
        """F1: estimate the position notional as % of balance using the SAME
        sizer the open step uses, so the RiskReviewer agent sees a real notional
        (not a hardcoded 0.0 → its notional-cap rule could never fire). Returns
        0.0 when balance/entry are unavailable."""
        if not balance or float(balance) <= 0 or entry <= 0:
            return 0.0
        try:
            risk_cfg = self.config.get("risk", {})
            lev = self.config.get("exchange", {}).get("leverage", 1)
            if risk_cfg.get("position_size_calculation") == "fixed":
                from risk import calc_fixed_position_size
                fixed_usdt = risk_cfg.get("fixed_position_usdt", 100)
                size = calc_fixed_position_size(
                    fixed_usdt=fixed_usdt,
                    entry=entry,
                    leverage=lev,
                )
            else:
                from risk import calc_position_size
                max_notional = self.config.get("safety", {}).get("max_position_notional_pct", 3.0)
                size = calc_position_size(
                    float(balance), risk_cfg.get("risk_per_trade_pct", 1.0),
                    entry, sl, lev, max_notional_pct=max_notional,
                )
            return (size * entry) / float(balance) * 100.0
        except Exception:
            return 0.0

    def _halt_on_unknown_positions(self, symbols: set) -> None:
        """safety.halt_on_unknown_position: stop new entries when two reconciles in a row
        see an exchange position the bot does not track. Open positions are not touched."""
        confirmed = self._unknown_positions & symbols
        self._unknown_positions = set(symbols)
        if not confirmed:
            return
        with self.breaker.lock:
            if self.breaker.status.state is BreakerState.HALTED:
                return
            self.breaker._halt(f"Unknown exchange position: {', '.join(sorted(confirmed))}")
            self._persist_state()

    def _persist_state(self):
        """State'i diske yaz."""
        if not self.persist:
            return
        # Snapshot and write as one step: a scan's older snapshot must not land
        # on disk after the kill switch's HALT.
        with self.breaker.lock:
            self._write_state()

    def _write_state(self):
        breaker_dict = self.breaker.to_dict()
        self.store.save("breaker", breaker_dict)
        # Best-effort mirror to the external store (DB). Disk is authoritative;
        # a sink failure must never break persistence or the cycle.
        if self.breaker_state_sink is not None:
            try:
                self.breaker_state_sink(breaker_dict)
            except Exception as e:
                log.warning(f"breaker_state_sink failed (ignored): {e}")
        # Use lossless to_full_dict so a restart can rebuild lifecycle.positions
        # with full entries/exits — the compact to_dict() is for UI snapshots
        # and loses the data that PositionGuard needs to enforce duplicate-direction.
        self.store.save("positions",
                         [p.to_full_dict() for p in self.lifecycle.positions])
        # Tüm sembollerin aktif senaryolarını (symbol bilgisiyle birlikte) kaydet
        all_active = []
        for sym, planner in self._planners.items():
            for s in planner.active_scenarios():
                d = s.to_dict()
                d["symbol"] = sym
                all_active.append(d)
        self.store.save("scenarios", all_active)

        # _processed_signals — JSON-friendly form: list of [key_list, ts].
        # Tuples are not JSON-native; we serialize as lists and reconstruct on load.
        try:
            self.store.save(
                "processed_signals",
                [[list(k), ts] for k, ts in self._processed_signals.items()],
            )
        except Exception as e:
            log.warning(f"Could not persist processed_signals: {e}")

    # ── Trade journal hooks ───────────────────────────────────────────────

    def _journal_record_entry(
        self,
        pos: Position,
        agent_review: Optional[dict] = None,
        signal_entry_price: float = 0.0,
        actual_fill_price: float = 0.0,
        zone_mid: float = 0.0,
        ts_signal: Optional[str] = None,
        ts_fill: Optional[str] = None,
    ) -> None:
        """Record a freshly-opened position to the trade journal with telemetry.

        No-op when self.trade_journal is None (backwards-compat for backtest
        and unit-test paths that don't wire a journal).
        """
        if self.trade_journal is None:
            return

        entries = getattr(pos, "entries", None)
        if entries:
            entry = entries[0]
            entry_timestamp = entry.timestamp
            entry_price = entry.price
            position_size = entry.size
        else:
            entry_timestamp = getattr(pos, "opened_at", None) or datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
            entry_price = getattr(pos, "entry", 0.0)
            position_size = getattr(pos, "size", 0.0)

        if actual_fill_price == 0.0:
            actual_fill_price = entry_price
        if signal_entry_price == 0.0:
            signal_entry_price = entry_price

        # Calculate signed slippage_pct (LONG: (fill-signal)/signal*100, SHORT: (signal-fill)/signal*100; +=adverse)
        slippage_val = 0.0
        if signal_entry_price > 0.0:
            if pos.direction == "LONG":
                slippage_val = ((actual_fill_price - signal_entry_price) / signal_entry_price) * 100.0
            else:
                slippage_val = ((signal_entry_price - actual_fill_price) / signal_entry_price) * 100.0

        # Calculate latency_ms (measures bar-open to order-fill latency, including the candle period)
        latency_val = 0.0
        if ts_signal and ts_fill:
            t_sig = None
            t_fil = None
            try:
                sig_str = ts_signal
                if sig_str.endswith('Z'):
                    sig_str = sig_str[:-1] + '+00:00'
                t_sig = datetime.fromisoformat(sig_str)
            except Exception:
                pass
            try:
                fil_str = ts_fill
                if fil_str.endswith('Z'):
                    fil_str = fil_str[:-1] + '+00:00'
                t_fil = datetime.fromisoformat(fil_str)
            except Exception:
                pass
            if t_sig and t_fil:
                if t_sig.tzinfo is not None and t_fil.tzinfo is None:
                    t_sig = t_sig.replace(tzinfo=None)
                elif t_fil.tzinfo is not None and t_sig.tzinfo is None:
                    t_fil = t_fil.replace(tzinfo=None)
                latency_val = (t_fil - t_sig).total_seconds() * 1000.0

        trade_id = getattr(pos, "id", None) or getattr(pos, "order_id", "unknown_id")
        initial_sl = getattr(pos, "initial_sl", None)
        if initial_sl is None:
            initial_sl = getattr(pos, "sl", 0.0)
        scenario_id = getattr(pos, "scenario_id", None)

        snap = TradeSnapshot(
            trade_id=trade_id,
            symbol=pos.symbol,
            direction=pos.direction,
            timeframe="",
            entry_timestamp=entry_timestamp,
            entry_price=entry_price,
            sl_initial=initial_sl,
            tp1_initial=pos.tp1,
            tp2_initial=pos.tp2,
            position_size=position_size,
            htf_bias="",
            intent_score_entry=0,
            intent_label_entry="",
            confluence_score=0,
            scenario_name=scenario_id,
            agent_review=agent_review,
            # Telemetry fields
            signal_entry_price=signal_entry_price,
            actual_fill_price=actual_fill_price,
            slippage_pct=slippage_val,
            zone_mid=zone_mid,
            ts_signal=ts_signal,
            ts_fill=ts_fill,
            latency_ms=latency_val,
        )
        try:
            self.trade_journal.record_entry(snap)
        except Exception as e:
            log.warning(f"trade_journal.record_entry failed for {trade_id}: {e}")

    def _run_agent_review_async(
        self,
        pos: Position,
        confluence: int,
        htf_bias: str,
        df_htf: Optional[pd.DataFrame],
        adx: float,
        rr: float,
        size_notional_pct: float,
    ) -> None:
        """Run the AgentTeam review in a background thread and update the journal."""
        if self.agent_team is None or not self.agent_team.cfg.get("enabled", False):
            return

        # V2 async review: df_htf=None, adx=0.0 -> degraded RegimeAgent context.
        # Note: V2 async reviews use partial context as they are advisory-only.

        trade_id = None
        in_flight_claimed = False
        try:
            # Defensive attribute access: V1/v2-paper use lifecycle Position, live-v2 uses exchange Position.
            entry_price = getattr(pos, "avg_entry_price", None)
            if entry_price is None:
                entry_price = getattr(pos, "entry", 0.0)

            trade_id = getattr(pos, "id", None) or getattr(pos, "order_id", "unknown_id")

            # Thread-safe in-flight review deduplication
            with self._in_flight_lock:
                if trade_id in self._in_flight_reviews:
                    log.info(f"🤖 [AgentTeam] Review for {pos.symbol} (trade_id={trade_id}) already in flight — skip submit.")
                    return
                self._in_flight_reviews.add(trade_id)
                in_flight_claimed = True

            htf_slope = self._htf_slope_pct(df_htf) if df_htf is not None else 0.0

            ctx = {
                "symbol": pos.symbol,
                "direction": pos.direction,
                "entry": float(entry_price),
                "sl": float(pos.sl),
                "tp1": float(pos.tp1),
                "confluence": int(confluence),
                "htf_bias": htf_bias,
                "htf_slope_pct": htf_slope,
                "adx": float(adx),
                "rr": float(rr),
                "size_notional_pct": size_notional_pct,
            }

            def task():
                try:
                    log.info(f"🤖 [AgentTeam] Starting async review for {pos.symbol} {pos.direction} (trade_id={trade_id})...")
                    verdict = self.agent_team.review_trade(ctx)
                    log.info(
                        f"🤖 [AgentTeam] Async review finished for {pos.symbol}: "
                        f"team_verdict={verdict.get('team_verdict')} score={verdict.get('score', 0.0):.2f}"
                    )
                    if self.trade_journal:
                        self.trade_journal.update_agent_review(trade_id, verdict)
                except Exception as e:
                    log.warning(f"Error in async AgentTeam review execution: {e!r}")
                finally:
                    with self._in_flight_lock:
                        self._in_flight_reviews.discard(trade_id)

            self._review_executor.submit(task)
        except Exception as e:
            log.warning(f"Error submitting async AgentTeam review: {e!r}")
            # ctx-build or submit() raised before task() could run its finally-discard;
            # release the in-flight slot so this trade can still be reviewed next cycle
            # (otherwise trade_id stays marked forever and never gets an advisory review).
            if in_flight_claimed and trade_id is not None:
                with self._in_flight_lock:
                    self._in_flight_reviews.discard(trade_id)


    def _journal_record_exit(self, pos: Position, exit_price: float,
                              reason: str) -> None:
        """Record a closed position to the trade journal.

        Must be called AFTER lifecycle.close_position has appended the
        Exit — realized_pnl is read from pos.realized_pnl (sum of exits).
        No-op when self.trade_journal is None. bars_held is 0 in this PR;
        per-bar bar-count tracking is a follow-up. MAE/MFE pass through
        from pos.mae_pct / pos.mfe_pct populated by update_excursion()
        each cycle.
        """
        if self.trade_journal is None:
            return
        try:
            self.trade_journal.record_exit(
                trade_id=pos.id,
                exit_price=exit_price,
                exit_reason=reason,
                realized_pnl=pos.realized_pnl,
                bars_held=0,
                mfe_pct=pos.mfe_pct,
                mae_pct=pos.mae_pct,
            )
        except Exception as e:
            log.warning(f"trade_journal.record_exit failed for {pos.id}: {e}")

    def _live_opposite_position_exists(self, symbol: str, direction: str) -> bool:
        """True if a position for (symbol, direction) is live on the exchange NOW.

        Guards the reverse path against a lifecycle-vs-order_manager desync — a
        position the order_manager no longer tracks but is still open on Binance.
        Fails SAFE: on any fetch error, assume it MAY be live (return True) so the
        caller aborts the reverse rather than risk an uncontrolled auto-flip.
        """
        client = getattr(self.order_manager, "client", None)
        if client is None:
            return False  # dry-run / no exchange client → original behavior
        try:
            from exchange import _strip_contract_suffix
            for p in (client.get_open_positions() or []):
                if (_strip_contract_suffix(p.get("symbol", "")) == symbol
                        and str(p.get("side", "")).upper() == direction
                        and float(p.get("contracts", 0) or 0) > 0):
                    return True
            return False
        except Exception as e:
            log.warning(
                f"[{symbol}] reverse desync check failed: {e} — assuming position "
                f"may be live (aborting reverse to be safe)"
            )
            return True

    def _handle_reverse(self, opposite_pos, symbol: str, current_price: float) -> bool:
        """Close the opposite-direction position so a reverse-direction signal
        can open cleanly afterwards.

        Caller invariant: reconcile and run_cycle must not interleave —
        the bot runs a single event loop, so this _handle_reverse executes
        atomically against reconcile()'s self.positions mutation.

        Returns True if the close path completed (caller may proceed to open
        the new direction). False means exchange close failed — caller must
        abort the reverse; _fallback_close already cancels the opposite's
        TP/SL orders so no orphan SL/TP remains on Binance even when the
        close itself raises mid-flight (the cancel block runs before the
        market close call).
        """
        log.info(
            f"🔄 [{symbol}] REVERSE: closing {opposite_pos.direction} "
            f"{opposite_pos.id} @ {current_price:.4f}"
        )
        exchange_close_ran = False
        if self.order_manager is not None:
            # E-3 fix (2026-07-17): _positions_snapshot() — canlı liste üzerinde
            # generator, API loop-thread'inin eşzamanlı list.remove'uyla
            # (kill-switch, /orders/close) eleman atlayabilir. B1 tasarım
            # notundaki "aynı thread read-only" varsayımı cross-thread mutasyonu
            # kaçırıyordu.
            exchange_pos = next(
                (p for p in self.order_manager._positions_snapshot()
                 if p.symbol == symbol and p.direction == opposite_pos.direction),
                None,
            )
            if exchange_pos is not None:
                try:
                    _ok = self.order_manager._fallback_close(
                        exchange_pos, current_price, "REVERSE"
                    )
                    if _ok is False:
                        # F5 (2026-07-11): fallback_close artık exception yerine False
                        # dönüyor — mevcut fail-closed except dalını yeniden kullan.
                        raise RuntimeError(
                            "fallback close order failed "
                            "(order_manager.fallback_close_failed)"
                        )
                    exchange_close_ran = True
                except Exception as e:
                    log.error(
                        f"⛔ [{symbol}] REVERSE exchange close failed: {e}",
                        exc_info=True,
                    )
                    if self.notification_mgr is not None:
                        try:
                            self.notification_mgr.alert(
                                "CRITICAL",
                                f"REVERSE close failed for {symbol}: {e}. "
                                f"Manual intervention required.",
                            )
                        except Exception:
                            pass
                    return False
            elif self._live_opposite_position_exists(symbol, opposite_pos.direction):
                # order_manager does not track this position, but it IS still live
                # on the exchange (lifecycle-vs-order_manager desync: restart with
                # empty order_manager state, manual injection, partial reconcile).
                # Proceeding would open the reverse side and — under hedge-off /
                # ISOLATED — trigger an uncontrolled Binance auto-flip of the live
                # position with no bot SL/TP, leaving orphan algo orders. Abort the
                # reverse instead of dropping logical state on a live position.
                log.error(
                    f"⛔ [{symbol}] REVERSE aborted: {opposite_pos.direction} position "
                    f"is live on the exchange but untracked by order_manager (desync) "
                    f"— refusing to auto-flip."
                )
                if self.notification_mgr is not None:
                    try:
                        self.notification_mgr.alert(
                            "CRITICAL",
                            f"REVERSE aborted for {symbol}: live {opposite_pos.direction} "
                            f"position untracked by order_manager (desync). Manual "
                            f"intervention required.",
                        )
                    except Exception:
                        pass
                return False

        # One step: the kill switch may book this close from its own thread.
        with self.breaker.lock:
            self.lifecycle.close_position(opposite_pos, current_price, "REVERSE")
            if exchange_close_ran and isinstance(exchange_pos.closed_at, str):
                self._book_exchange_close(exchange_pos, opposite_pos)
        # Journal-write avoidance: when exchange_close_ran is True, the
        # OrderManager path already wrote a TradeSnapshot via its own
        # _journal_record_close (keyed on exchange_pos.order_id). The
        # orchestrator-side _journal_record_exit would key on opposite_pos.id
        # — a DIFFERENT trade_id, so the rows would NOT collide, but they
        # would describe the same REVERSE event twice from two perspectives.
        # Skip the orchestrator write here to keep one row per close event;
        # only fall back when no exchange path ran (dry-run or unmatched
        # exchange-side position).
        if not exchange_close_ran:
            self._journal_record_exit(
                opposite_pos, exit_price=current_price, reason="REVERSE"
            )
        return True

    def _force_close_max_hold(self, pos, current_price: float) -> bool:
        """Force-close a position past max holding time, EXCHANGE leg first.

        A logical-only close (the old STEP-5 behavior) left the real Binance
        position open and invisible to the duplicate-direction guard → same-symbol
        same-direction STACKING, plus phantom breaker PnL recorded at a price the
        position never exited at. Mirrors _handle_reverse: market-close + cancel
        siblings on the exchange first; on exchange-close failure KEEP the logical
        position (return False) so we never drop tracking while it is still live.

        Returns True if the logical close ran, False if the exchange close failed
        and the logical close was skipped.
        """
        exchange_close_ran = False
        if self.order_manager is not None:
            # E-3 fix (2026-07-17): _positions_snapshot() — canlı listede
            # cross-thread list.remove eleman atlatıp canlı pozisyonu
            # "borsada yok" sanarak logical-only MANUAL close'a düşürebilirdi
            # (pozisyon Binance'te canlı kalır → duplicate-guard körleşir).
            exchange_pos = next(
                (p for p in self.order_manager._positions_snapshot()
                 if p.symbol == pos.symbol and p.direction == pos.direction),
                None,
            )
            if exchange_pos is not None:
                try:
                    _ok = self.order_manager._fallback_close(
                        exchange_pos, current_price, "MAX_HOLD"
                    )
                    if _ok is False:
                        # F5 (2026-07-11): fallback_close artık exception yerine False
                        # dönüyor — mevcut fail-closed except dalını yeniden kullan.
                        raise RuntimeError(
                            "fallback close order failed "
                            "(order_manager.fallback_close_failed)"
                        )
                    exchange_close_ran = True
                except Exception as e:
                    log.error(
                        f"⛔ [{pos.symbol}] MAX_HOLD exchange close failed: {e} — "
                        f"keeping logical position (still live on exchange)",
                        exc_info=True,
                    )
                    if self.notification_mgr is not None:
                        try:
                            self.notification_mgr.alert(
                                "CRITICAL",
                                f"MAX_HOLD close failed for {pos.symbol}: {e}. "
                                f"Manual intervention required.",
                            )
                        except Exception:
                            pass
                    return False

        # One step: the kill switch may book this close from its own thread.
        with self.breaker.lock:
            self.lifecycle.close_position(pos, current_price, "MANUAL")
            if exchange_close_ran and isinstance(exchange_pos.closed_at, str):
                self._book_exchange_close(exchange_pos, pos)
        # When the exchange path ran, OrderManager._fallback_close already wrote a
        # close TradeSnapshot; avoid a duplicate orchestrator-side row (mirror
        # _handle_reverse).
        if not exchange_close_ran:
            self._journal_record_exit(pos, exit_price=current_price, reason="MANUAL")
        return True

    def check_and_train_regime_model(self, symbol: str, df: pd.DataFrame):
        """Her 24 saatte bir, BTC/USDT veya ETH/USDT üzerinden ML modelini otomatik eğitir."""
        import datetime
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        if self.last_regime_training_time is None or (now_utc - self.last_regime_training_time).total_seconds() > 86400:
            if symbol in ["BTC/USDT", "ETH/USDT"] and len(df) >= 100:
                try:
                    log.info(f"Starting Daily Automated Regime ML model retraining on {symbol}...")
                    from engine.regimes.train import run_auto_train
                    res = run_auto_train(df, weights_filename=str(self.regime.weights_path))
                    if res["success"]:
                        log.info(f"Regime ML model retrained successfully! Samples: {res['samples']}, Loss: {res['final_loss']:.4f}")
                        self.last_regime_training_time = now_utc
                        # Reload weights in detector
                        self.regime._load_ml_model()
                    else:
                        log.warning(f"Regime ML auto-train skipped: {res.get('reason')}")
                except Exception as e:
                    log.error(f"Error during automated regime ML training: {e}")

    def _entry_size(self, symbol: str, size: float) -> float:
        """Apply the drawdown rule (safety.drawdown_half_size_pct) to a new entry's size."""
        factor = self.breaker.entry_size_factor()
        if factor != 1.0:
            log.warning(f"[{symbol}] Drawdown rule: entry size x{factor}")
        return size * factor

    def _check_leblep_limits(self, balance, symbol, direction, entry, size, existing_positions):
        """Leblep risk-ops enforcement (PR #234).

        F1 (2026-07-11 spec): eski implementasyon hiçbir config dosyasında var
        olmayan root-level UPPERCASE key'leri okuyordu → `RISK_OPS_APPROVED`
        default False → gate her deployda allowed=False dönüyor ve v1
        sinyal→emir yolunu sessizce öldürüyordu. Gate artık yalnız leblep /
        bot_v2 özelliği AÇIKKEN uygulanır; değerler nested `leblep.*`
        bloğundan okunur (öncelik: env > nested > legacy uppercase root >
        default). Özellik kapalıyken inert (allowed) — PositionGuard/breaker
        korumaları değişmeden yürürlükte.
        """
        lb = self.config.get("leblep") or {}
        feature_on = bool(
            (self.config.get("bot_v2") or {}).get("enabled", False)
            or self.config.get("leblep_enabled", False)
        )
        if not feature_on:
            return GuardCheck(allowed=True)

        def _resolve(env_key: str, nested_key: str, default):
            env_val = os.environ.get(env_key)
            if env_val is not None:
                return env_val
            if nested_key in lb:
                return lb[nested_key]
            return self.config.get(env_key, default)  # legacy uppercase root

        def _as_bool(v) -> bool:
            return str(v).strip().lower() in ("1", "true", "yes", "on")

        max_combined_lev = float(_resolve("LEBLEP_MAX_COMBINED_LEVERAGE", "max_combined_leverage", 5.0))
        max_dd_pct = float(_resolve("LEBLEP_MAX_DRAWDOWN", "max_drawdown_pct", 12.0))
        max_instances = int(float(_resolve("LEBLEP_MULTI_INSTANCE_LIMIT", "multi_instance_limit", 3)))
        risk_ops_approved = _as_bool(_resolve("RISK_OPS_APPROVED", "risk_ops_approved", False))

        if not risk_ops_approved:
            return GuardCheck(allowed=False, reason="Leblep: RISK_OPS_APPROVED=false (requires explicit approval)")

        instance_count = len(set(p.symbol for p in existing_positions if p.is_open))
        if instance_count >= max_instances:
            return GuardCheck(allowed=False, reason=f"Leblep: Multi-instance limit ({instance_count}/{max_instances})")

        current_notional = sum(p.avg_entry_price * p.remaining_size for p in existing_positions if p.is_open)
        new_notional = entry * size
        total_exposure = (current_notional + new_notional) / balance if balance > 0 else 0

        if total_exposure > max_combined_lev:
            return GuardCheck(allowed=False, reason=f"Leblep: Combined leverage {total_exposure:.2f}x exceeds {max_combined_lev}x")

        peak = self.breaker.peak_balance
        curr = self.breaker.current_balance
        current_dd_pct = ((peak - curr) / peak * 100) if peak > 0 else 0.0
        if current_dd_pct > max_dd_pct:
            return GuardCheck(allowed=False, reason=f"Leblep: Drawdown {current_dd_pct:.1f}% exceeds {max_dd_pct}%")

        return GuardCheck(allowed=True)

    def run_cycle(
        self,
        symbol: str,
        df_htf: pd.DataFrame,
        df_mtf: pd.DataFrame,
        df_entry: pd.DataFrame,
        df_daily: Optional[pd.DataFrame] = None,
        balance: Optional[float] = None,
        now: Optional[datetime] = None,
    ) -> SafeCycleResult:
        """Safety check'li tam analiz cycle'ı."""
        # Sim-time for the v2 entry gate's breaker check (None in live = wall clock).
        self._cycle_now = now
        # Multi-instance lease acquisition (fail-closed, must succeed before any work)
        lease_acquired = False
        if self.instance_mgr:
            lease_acquired = self.instance_mgr.sync_acquire_symbol(symbol)
            if not lease_acquired:
                log.error(f"Symbol {symbol} lease acquisition failed/contended -- cycle blocked")
                return SafeCycleResult(
                    symbol=symbol,
                    timeframe=self.config["timeframes"]["entry"],
                    current_price=float(df_entry["close"].iloc[-1]),
                    htf_bias="UNKNOWN",
                    can_trade=False,
                    breaker_state="unknown",
                    regime="UNKNOWN",
                    stale_data=False,
                    warnings=["Lease acquisition failed"],
                    levels=[],
                    stacked_zones=[],
                    intent=None,
                    signals=[],
                    scenarios=[],
                    report_md="",
                    actions_taken=["[LEASE] BLOCKED - acquisition failed"],
                )

        try:
            # ═══ CYCLE BODY (all operations) ═══
            # Wrapped in try/finally to ensure lease release even on early return/exception
            #
            try:
                # Yapay zeka makro duygu durumunu en güncel haliyle yükle
                self.load_ai_sentiment()
            except Exception as e:
                log.warning(f"Failed to load AI sentiment: {e}")
            
            # Arka planda ML model eğitim kontrolünü yap
            try:
                self.check_and_train_regime_model(symbol, df_entry)
            except Exception as e:
                log.warning(f"Regime model training check failed: {e}")
            
            warnings = []
            actions = []
            tf = self.config["timeframes"]
            risk_cfg = self.config["risk"]
            
            # ═══ STEP 0: Data Validation ═══
            stale = False
            for name, df, tfname in [
                ("HTF", df_htf, tf["htf"]),
                ("MTF", df_mtf, tf["mtf"]),
                ("Entry", df_entry, tf["entry"]),
            ]:
                try:
                    validate_kline_integrity(df)
                    if self.freshness_check:
                        validate_kline_freshness(df, tfname, tolerance_factor=2.5)
                except (StaleDataError, ValueError) as e:
                    warnings.append(f"{name} data issue: {e}")
                    log.warning(f"⚠️  {name} ({tfname}): {e}")
                    stale = True
            
            if stale:
                log.warning("📛 Stale/invalid data detected — analysis only, NO TRADING")
            
            # C4: a failed balance fetch on a LIVE cycle must NOT fabricate a $10k
            # balance and size new entries against it (see actual_balance fallback
            # below). Treat unavailable balance like stale data → existing positions
            # are still managed in STEP 5, but open NO new entries this cycle.
            # Dry-run/backtest pass an explicit balance, so None there is exempt.
            # Computed here (not at STEP 6) so the v2 advance tick below sees it.
            balance_unavailable = (
                balance is None and not self.config["operation"].get("dry_run", False)
            )

            current_price = float(df_entry["close"].iloc[-1])
            bar_high = float(df_entry["high"].iloc[-1])
            bar_low = float(df_entry["low"].iloc[-1])
            
            # SMC v2 setup state advance — opt-in, inert when store is None.
            # Must run BEFORE breaker check so EXPIRE transitions get recorded
            # even on no-trade ticks (operator observability).
            if self.setup_state_store is not None:
                current_bar_ts = int(df_entry.index[-1].timestamp() * 1000)
                # Fail-closed: the tick places live v2 orders, so it must honour
                # the same no-new-entry gates as v1's can_trade (STEP 6). The
                # state machine still advances; only order placement is held.
                # Regime gate deliberately NOT applied here (operator decision).
                v2_entry_block = tuple(reason for reason, blocked in (
                    ("stale_data", stale),
                    ("watch_only", self.config["operation"].get("watch_only", False)),
                    ("balance_unavailable", balance_unavailable),
                ) if blocked)
                with self._v2_state_lock():
                    self._advance_setup_state_tick(
                        symbol=symbol,
                        current_price=current_price,
                        current_bar_ts=current_bar_ts,
                        df_15m=df_entry,
                        entry_block_reasons=v2_entry_block,
                    )
            
                # SMC v2 trigger phase: detect new CHoCH → emit SetupCandidates.
                # Per spec §4.3 step 3. Runs AFTER advance (existing candidates
                # progress first) and BEFORE save (new candidates persisted).
                #
                # Inputs derived from SMC engine analyze() result and ltf.structure().
                # For PR #S3c-1 we compute them inline here. Future PR may
                # refactor to share with the v1 signals path.
                htf_analysis = self.smc.analyze(df_htf)
                ltf_swings_h, ltf_swings_l = self.smc.swings(df_entry)
                ltf_brks = self.smc.structure(df_entry, ltf_swings_h, ltf_swings_l)
                # OB/BB entry path: CHoCH kırılımını yapan OrderBlock/BreakerBlock
                # hedef zone olur (bkz. triggers._find_causing_ob). Trend argümanı
                # yalnızca OB tespitinde kullanılır; yoksa UNDEF geç.
                ltf_obs = self.smc.order_blocks(
                    df_entry, ltf_swings_h, ltf_swings_l,
                    ltf_brks[-1].direction if ltf_brks else "UNDEF",
                )
                ltf_sfps = self.smc.sfps(df_entry, ltf_swings_h, ltf_swings_l)
                # Range EQ (deviasyon sonrası EQ retest zone'u için) + LTF RSI
                # (OTE yakınsama confluence'ı için) — Efloud notları.
                ltf_range = self.smc.range_info(df_entry)
                ltf_eq = ltf_range.eq if ltf_range is not None else None
                ltf_rsi = _rsi_14(df_entry)
            
                # Build htf_bars from df_htf rows (ordinal axis for swing_anchor).
                # HtfBar dataclass hoisted to engine.smc_v2.triggers to keep
                # run_cycle hot-path clean (avoid re-defining the class each tick).
                from engine.smc_v2.triggers import HtfBar, _bar_ts_to_ms
            
                # W2/C1: ts_ms eklendi — anchor_time_axis toggle'ı LTF kırılım
                # zamanını HTF eksenine haritalayabilsin (toggle OFF iken
                # ts_ms taşımak zararsızdır; legacy yol kullanmaz).
                # Column arrays, not iterrows(): iterrows boxed every row into a
                # Series (~17 % of backtest time); the values are the same.
                htf_bars = [
                    HtfBar(ordinal=i, high=float(hi), low=float(lo),
                           ts_ms=_bar_ts_to_ms(idx_ts))
                    for i, (idx_ts, hi, lo) in enumerate(zip(
                        df_htf.index, df_htf["high"].to_numpy(), df_htf["low"].to_numpy()))
                ]
            
                # Recency cutoff: only consider LTF breaks in last N bars
                recency = self.config.get("risk", {}).get("recency_bars", 40)
                ltf_trigger_idx_min = max(0, len(df_entry) - 1 - recency)
            
                # OTE band: from htf_analysis if available, else degenerate
                ote_obj = htf_analysis.get("ote")
                if ote_obj is not None:
                    ote_low, ote_high = min(ote_obj.bot, ote_obj.top), max(ote_obj.bot, ote_obj.top)
                else:
                    ote_low, ote_high = 0.0, 0.0
            
                # LuxAlgo SMC senkronu (smc_v2.luxalgo.enabled, default KAPALI):
                # BOS/CHoCH + OB + premium/discount LuxAlgo tanımlarıyla hesaplanır,
                # HTF bias LuxAlgo swing trend'idir; adaylar aynı v2 state
                # machine'den (pullback → IN_ZONE → confirm) geçer.
                _lux_cfg = self.config.get("smc_v2", {}).get("luxalgo", {}) or {}
                _lux_cands = None
                _htf_bias = htf_analysis.get("trend", "UNDEF")
                if _lux_cfg.get("enabled", False):
                    from engine.smc_v2 import luxalgo as _lx
                    _lux_ltf = _lx.analyze(df_entry, _lx.LuxConfig.from_dict(_lux_cfg))
                    _lux_htf = _lx.analyze(df_htf, _lx.LuxConfig.from_dict(
                        {**_lux_cfg, **(_lux_cfg.get("htf") or {})}))
                    _htf_bias = _lux_htf.swing_trend
                    _lux_cands = _lx.generate_candidates(
                        symbol=symbol,
                        lux=_lux_ltf,
                        htf_bias=_htf_bias,
                        trigger_idx_min=ltf_trigger_idx_min,
                        use_internal=bool(_lux_cfg.get("use_internal", True)),
                        use_swing=bool(_lux_cfg.get("use_swing", True)),
                        require_premium_discount=bool(
                            _lux_cfg.get("require_premium_discount", True)),
                        allowed_kinds=tuple(_lux_cfg.get("kinds", ["CHoCH", "BOS"])),
                        min_confluence=int(_lux_cfg.get("min_confluence", 0)),
                    )
                    self._lux_log_scan(symbol, _htf_bias, _lux_ltf, _lux_cands)
                    # T-20261114-01: FVG giriş GÖLGESİ (4h bias) — emir yok, default off.
                    self._fvg_shadow_step(symbol, df_entry, df_mtf, _lux_ltf, _lux_cfg)

                self._emit_setup_candidates(
                    symbol=symbol,
                    htf_bias=_htf_bias,
                    precomputed_candidates=_lux_cands,
                    ltf_structure_breaks=ltf_brks,
                    htf_swings={
                        "swing_highs": htf_analysis.get("swing_highs", []),
                        "swing_lows": htf_analysis.get("swing_lows", []),
                    },
                    htf_bars=htf_bars,
                    htf_fvgs=htf_analysis.get("active_fvgs", []),
                    ote_band=(ote_low, ote_high),
                    ltf_trigger_idx_min=ltf_trigger_idx_min,
                    current_price=current_price,
                    df_entry=df_entry,
                    ltf_order_blocks=(
                        ltf_obs if self.config.get("smc_v2", {}).get("ob_bb_entry", True)
                        else None
                    ),
                    ltf_sfps=ltf_sfps,
                    eq_price=ltf_eq,
                    rsi_value=ltf_rsi,
                )
            
            # ═══ STEP 0: Per-bar MAE/MFE tracking ═══
            # Update excursion for every open position in this symbol before any
            # downstream decision (breaker, regime, close, open). MAE/MFE flow
            # into TradeJournal at close-time, enabling Phase 0 to separate H2
            # (SL too tight: MAE ≤ sl_distance) from H3 (price ran far: MAE >>).
            for _pos in self.lifecycle.open_positions(symbol):
                _pos.update_excursion(bar_high, bar_low)
            
            # ═══ STEP 1: Circuit Breaker ═══
            # Sync breaker's current_balance with live exchange equity BEFORE check.
            # Without this, breaker drifts (record_trade is realized-only, ignores
            # unrealized PnL and external wallet changes like manual transfers).
            if balance is not None:
                self.breaker.sync_balance(balance, now=now)
            # `now` is sim-time in backtest, None in live (uses wall-clock).
            breaker_status = self.breaker.check(now=now)
            if not breaker_status.can_trade:
                log.warning(f"🚨 Breaker {breaker_status.state.value}: {breaker_status.reason}")
                warnings.append(f"Breaker {breaker_status.state.value}: {breaker_status.reason}")
            
            # ═══ STEP 2: Regime Detection ═══
            regime_analysis = self.regime.analyze(df_entry, df_htf)
            # R-13: rejim değişimini yapısal event olarak yay (salt log).
            _emit_regime_change(self._last_regimes, symbol, regime_analysis.regime)
            log.info(f"📊 Regime: {regime_analysis.regime} ({regime_analysis.confidence}%) | "
                     f"ADX={regime_analysis.adx:.1f} BBW={regime_analysis.bb_width:.2f} "
                     f"ATR={regime_analysis.atr_ratio:.1f}x")
            
            # Volatilite per-symbol regime ile filtreleniyor (regime=VOLATILE → can_open_new_position=False).
            # Global breaker volatilite-trip'lemiyor: tek sembolün ATR spike'ı tüm portföyü kilitlememeli.
            
            # Aşırı volatilite — mevcut pozisyonlarda stop sıkılaştır
            if regime_analysis.should_tighten_stops:
                for pos in self.lifecycle.open_positions(symbol):
                    if not pos.sl_moved_to_be and pos.tp1_hit:
                        # SL'yi daha agresif yere çek
                        old_sl = pos.sl
                        pos.sl = pos.avg_entry_price * (1.005 if pos.direction == "LONG" else 0.995)
                        log.info(f"🔒 Tightened SL for {pos.id}: {old_sl:.2f} → {pos.sl:.2f} "
                                 f"(regime={regime_analysis.regime})")
                        actions.append(f"Tightened SL on {pos.id}")
            
            # ═══ STEP 3: Level & SMC analysis (her zaman yap, watch-only için de) ═══
            all_levels = self.levels.extract_all(
                df_daily=df_daily if df_daily is not None else df_htf,
                df_current=df_entry,
                range_lookback=self.config["structure"]["range_lookback"],
            )
            stacked = self.levels.detect_stacked_zones(all_levels)
            
            htf_analysis = self.smc.analyze(df_htf)
            htf_bias = htf_analysis["trend"]
            rng = htf_analysis["range"]
            
            intent_score = self.intent.analyze(df_entry)
            
            signals = generate_signals(
                self.smc, df_htf, df_mtf, df_entry,
                min_confluence=risk_cfg["min_confluence"],
                min_rr=risk_cfg["min_rr"],
                fib_ext=self.config["fibonacci"]["ext_tp2"],
                recency_bars=risk_cfg.get("recency_bars", 40),
                df_daily=df_daily,
                daily_filter_strict=risk_cfg.get("daily_filter_strict", False),
                symbol=symbol,
                symbol_confluence_overrides=risk_cfg.get("symbol_confluence_overrides"),
                levels=all_levels,
                ai_sentiment=self.sentiment_state,
                # ── Scalp v3: Fibonacci-aware range TP / min gap ──
                range_tp1_fib=self.config.get("fibonacci", {}).get("range_tp1_fib", 0.5),
                range_tp2_fib=self.config.get("fibonacci", {}).get("range_tp2_fib", 1.0),
                min_tp_gap_r=self.config.get("fibonacci", {}).get("min_tp_gap_r", 0.0),
                # ── Scalp v3.1: SMC block targeting + blended R:R ──
                smc_tp_targeting=risk_cfg.get("smc_tp_targeting", False),
                min_rr_tp1=risk_cfg.get("min_rr_tp1", 0.5),
                blended_rr_target=risk_cfg.get("blended_rr_target", risk_cfg["min_rr"]),
                # ── BT-18: TP2 reachability (both default 0.0 = OFF) ──
                max_tp_gap_r=risk_cfg.get("max_tp_gap_r", 0.0),
                min_rr_tp1_hard=risk_cfg.get("min_rr_tp1_hard", 0.0),
                structure_validation=bool(
                    (self.config.get("engine", {}).get("structure_validation") or {}).get("enabled", False)),
            )
            
            # ═══ STEP 4: Scenario Planning (per-symbol) ═══
            planner = self._get_planner(symbol)
            if not planner.active_scenarios() and htf_bias != "UNDEF":
                above, below = self.levels.get_nearest_levels(current_price, all_levels)
                planner.plan_three_scenarios(
                    current_price=current_price,
                    htf_bias=htf_bias,
                    nearest_support=below[0].price if below else current_price * 0.98,
                    nearest_resistance=above[0].price if above else current_price * 1.02,
                    stacked_zones=stacked,
                    range_low=rng.lo, range_high=rng.hi,
                )
                actions.append(f"[{symbol}] Planned {len(planner.scenarios)} scenarios")
            
            triggered = planner.check_triggers(current_price)
            planner.invalidate_scenarios(current_price)
            
            # ═══ STEP 5: Position Lifecycle Updates ═══
            price_map = {symbol: current_price}
            
            def weakness_check(pos):
                bias = "BULL" if pos.direction == "LONG" else "BEAR"
                return self.intent.check_weakness(df_entry, bias)
            
            # Trade öncesi mevcut pozisyonları güncelle (SL/TP/weakness)
            prev_open_count = len(self.lifecycle.open_positions())
            self.lifecycle.on_tick(price_map, intent_checker=weakness_check,
                                   closed_elsewhere=self._live_on_exchange)
            new_open_count = len(self.lifecycle.open_positions())
            
            # Kapanan trade'ler varsa breaker'a bildir
            self._report_closed_to_breaker(actions, now=now)
            
            # M4: exchange-truth PnL corrections. The FastAPI daemon applies them
            # right after its reconcile(); the CLI loop gets them only here.
            self.apply_pnl_corrections(actions)

            # Orphan hedge cleanup
            orphans = cleanup_orphan_hedges(self.lifecycle.positions, log)
            for o in orphans:
                warnings.append(f"Orphan hedge {o.id} — consider closing")
            
            # Max holding time check
            for pos in self.lifecycle.open_positions(symbol):
                self._maybe_alert_hold_age(pos)
                hold_check = self.pos_guard.check_holding_time(pos)
                if not hold_check.allowed:
                    log.warning(f"⏰ Force-closing {pos.id}: {hold_check.reason}")
                    # Close the EXCHANGE leg before the logical one — a logical-only
                    # close leaves the live Binance position untracked → stacking +
                    # phantom PnL. Keep logical state if the exchange close fails.
                    if self._force_close_max_hold(pos, current_price):
                        actions.append(f"Force-closed {pos.id} (max holding time)")
                    else:
                        warnings.append(
                            f"⚠️ MAX_HOLD exchange close failed for {pos.symbol} — "
                            f"position still live, manual intervention required"
                        )
                warnings.extend(hold_check.warnings)
            
            # ═══ STEP 6: Yeni Trade Decision ═══
            # C4: balance_unavailable is computed after STEP 0 (see there).
            if balance_unavailable:
                warnings.append(
                    "Balance unavailable (fetch failed) — skipping new entries this cycle"
                )
            can_trade = (
                breaker_status.can_trade
                and not stale
                and not balance_unavailable
                and regime_analysis.can_open_new_position
                and not self.config["operation"].get("watch_only", False)
            )
            
            if not can_trade:
                reasons = []
                if not breaker_status.can_trade:
                    reasons.append(f"breaker={breaker_status.state.value}")
                if stale:
                    reasons.append("stale_data")
                if not regime_analysis.can_open_new_position:
                    reasons.append(f"regime={regime_analysis.regime}")
                log.info(f"🚫 Trading disabled: {', '.join(reasons)}")
            
            elif signals and self._v2_entry_active(symbol):
                # OPERATOR FIX (2026-10-01): v2 (OB/BB pullback) path owns this
                # symbol. The v1 signals path fires a MARKET entry the instant a
                # CHoCH appears — the "anında giriş" behaviour the operator wants
                # gone. v1 is MUTED here; entry comes only via the v2 state
                # machine (AWAITING_PULLBACK → zone retest → CONFIRMED → limit).
                log.info(
                    f"🔕 [{symbol}] v1 signal suppressed — v2 pullback path owns "
                    f"this symbol (waiting for OB/BB retest, SL at liquidity line)"
                )

            elif signals:
                latest = signals[-1]
                # === Runtime Agent Team pre-review (canonical A4) ===
                _agent_veto = False
                if self.agent_team and self.agent_team.cfg.get("gating", False):
                    # Run review trade SYNCHRONOUSLY pre-trade and veto on "REJECT"
                    rr = float(latest.rr1) if latest.rr1 else 0.0
                    actual_balance = balance if balance is not None else 10000.0
                    size_notional_pct = self._estimate_size_notional_pct(actual_balance, latest.entry, latest.sl)
                    htf_slope = self._htf_slope_pct(df_htf) if df_htf is not None else 0.0
                    ctx = {
                        "symbol": symbol,
                        "direction": latest.direction,
                        "entry": float(latest.entry),
                        "sl": float(latest.sl),
                        "tp1": float(latest.tp1),
                        "confluence": int(latest.confluence),
                        "htf_bias": htf_bias,
                        "htf_slope_pct": htf_slope,
                        "adx": float(regime_analysis.adx) if regime_analysis else 0.0,
                        "rr": float(rr),
                        "size_notional_pct": size_notional_pct,
                    }
                    try:
                        review = self.agent_team.review_trade(ctx)
                        latest.meta["agent_review"] = review
                        latest.meta["risk_review_was_notional_blind"] = review.get("risk_review_was_notional_blind", False)
                        verdict = review.get("team_verdict")
                        if verdict in ("REJECT", "ERROR"):
                            _agent_veto = True
                            log.warning(f"🚫 [AgentTeam] Signal vetoed by agent team verdict {verdict}")
                    except Exception as e:
                        log.warning(f"Error in synchronous AgentTeam gating review: {e!r}")
                        _agent_veto = True
                        log.warning("🚫 [AgentTeam] Signal vetoed due to exception in gating review")
            
                if _agent_veto:
                    actions.append(f"[{symbol}] Vetoed by agent team")
                else:
            
                    # Time-windowed dedup: aynı signal 1 saat içinde iki kez açılmasın
                    # Ama 1 saat sonra aynı sinyal yine üretilirse (ikinci CHoCH) açabilir
                    import time as _time
                    now_ts = _time.time()
                    sig_key = (symbol, latest.direction, round(latest.entry, 2))
            
                    # Eski kayıtları temizle (>1 saat)
                    self._processed_signals = {
                        k: ts for k, ts in self._processed_signals.items()
                        if now_ts - ts < 3600
                    } if isinstance(self._processed_signals, dict) else {}
            
                    if sig_key in self._processed_signals:
                        age_min = (now_ts - self._processed_signals[sig_key]) / 60
                        log.info(f"🔁 [{symbol}] Signal already processed {age_min:.0f}min ago — skipping")
                    else:
                        self._processed_signals[sig_key] = now_ts
                        # Persist dedup cache immediately so a mid-cycle restart can't
                        # re-open the same signal (SOL double-open, 2026-05-08).
                        self._persist_state()
            
                        # Sembol tradeable mi? (read-only ise notification gönder, trade etme)
                        is_tradeable = True
                        if self.permission_mgr is not None:
                            is_tradeable = self.permission_mgr.is_tradeable(symbol)
            
                        # Task 8 (Edge Measurement Core): first-sight ledger record —
                        # BOTH tradeable and read-only signals, recorded right after
                        # the dedup insert and before the is_tradeable split diverges.
                        # Best-effort + flag-gated: never blocks the trade path.
                        _ledger_sid = self._ledger_record_signal(
                            symbol, latest, was_tradeable=is_tradeable,
                            htf_bias=htf_bias,
                            regime=getattr(regime_analysis, "regime", ""),
                        )
            
                        if not is_tradeable:
                            # Read-only sembol → manuel trader'a bildir
                            if self.notification_mgr:
                                self.notification_mgr.signal_readonly(
                                    symbol=symbol, direction=latest.direction,
                                    entry=latest.entry, sl=latest.sl,
                                    tp1=latest.tp1, tp2=latest.tp2,
                                    confluence=latest.confluence,
                                    reasons=latest.reasons,
                                )
                            actions.append(f"[READONLY] Signal {latest.direction} @ {latest.entry:.2f} (notify only)")
            
                        else:
                            # Tradeable → normal akış: pozisyon aç
                            actual_balance = balance if balance is not None else 10000.0
            
                            # Position sizing mode selection
                            if risk_cfg.get("position_size_calculation") == "fixed":
                                from risk import calc_fixed_position_size
                                fixed_usdt = risk_cfg.get("fixed_position_usdt", 100)
                                size = calc_fixed_position_size(
                                    fixed_usdt=fixed_usdt,
                                    entry=latest.entry,
                                    leverage=self.config["exchange"].get("leverage", 1),
                                )
                            elif risk_cfg.get("position_size_calculation") == "reverse_from_risk":
                                from engine.risk.custom_calculator import CustomRiskCalculator
                                calc = CustomRiskCalculator(
                                    max_loss_usdt=risk_cfg["max_loss_per_trade_usdt"],
                                    leverage=self.config["exchange"].get("leverage", 1),
                                    target_stop_pct=risk_cfg["target_stop_distance_pct"] / 100.0,
                                )
                                # calculate_position_size returns MARGIN; convert to
                                # notional (× leverage) before /entry, else the position
                                # is leverage-x too small (5x under-risked at lev=5).
                                size = calc.calculate_contract_size(actual_balance, latest.entry)
                            else:
                                from risk import calc_position_size
                                max_notional = self.config["safety"].get("max_position_notional_pct", 3.0)
                                # Choose sizing balance: 'total' (default) or 'available'
                                sizing_source = risk_cfg.get("sizing_balance_source", "total")
                                sizing_bal = _sizing_balance(
                                    self.client, sizing_source, actual_balance
                                )
                                size = calc_position_size(
                                    sizing_bal, risk_cfg["risk_per_trade_pct"],
                                    latest.entry, latest.sl,
                                    self.config["exchange"].get("leverage", 1),
                                    max_notional_pct=max_notional,
                                )
                                if sizing_source == "available" and sizing_bal < actual_balance:
                                    log.info(
                                        f"sizing: source=available balance=${sizing_bal:.2f} "
                                        f"(vs total=${actual_balance:.2f}, "
                                        f"delta=${actual_balance-sizing_bal:.2f} locked)"
                                    )
            
                            size = self._entry_size(symbol, size)
                            atr = self.intent._atr(df_entry, 14)
            
                            # ═══ Leblep Risk-Ops Enforcement (PR #234) ═══
                            leblep_check = self._check_leblep_limits(
                                balance=actual_balance,
                                symbol=symbol,
                                direction=latest.direction,
                                entry=latest.entry,
                                size=size,
                                existing_positions=self.lifecycle.positions,
                            )
                            if not leblep_check.allowed:
                                log.warning(f"🚫 Leblep risk-ops reject: {leblep_check.reason}")
                                warnings.append(f"Signal rejected: {leblep_check.reason}")
                                # E-4 fix (2026-07-17): MAINTENANCE NOTE (aşağıda,
                                # setup_state_store.save() üstünde) erken-return
                                # dallarının persist'i atlamamasını şart koşar —
                                # bu tick'te ilerletilmiş SMC-v2 candidate state'i
                                # (bars_waited, IN_ZONE/EXPIRED geçişleri) kaybolup
                                # restart'ta bayat zone'dan CONFIRM üretebilirdi.
                                if self.setup_state_store is not None:
                                    try:
                                        if self.persist:
                                            self.setup_state_store.save()
                                        else:
                                            self.setup_state_store.prune()
                                    except Exception as _e:
                                        log.error(f"setup_state save/prune failed (leblep reject): {_e}")
                                return SafeCycleResult(
                                    symbol=symbol,
                                    timeframe=tf["entry"],
                                    current_price=current_price,
                                    htf_bias=htf_bias,
                                    can_trade=False,
                                    breaker_state=breaker_status.state.value,
                                    regime=regime_analysis.regime,
                                    stale_data=stale,
                                    warnings=warnings,
                                    levels=all_levels,
                                    stacked_zones=stacked,
                                    intent=intent_score,
                                    signals=signals,
                                    scenarios=planner.active_scenarios(),
                                    report_md="",
                                    actions_taken=actions,
                                )
            
                            guard_check = self.pos_guard.can_open_position(
                                balance=actual_balance,
                                entry=latest.entry, size=size, sl=latest.sl, atr=atr,
                                direction=latest.direction, symbol=symbol,
                                existing_positions=self.lifecycle.positions,
                                leverage=self.config["exchange"].get("leverage", 1),
                            )
            
                            # Reverse-on-profit branch: an opposite-direction position
                            # blocks can_open_position. Re-evaluate with the live price
                            # — if currently profitable beyond the buffer threshold,
                            # close the existing side and let the open flow continue.
                            # F8 (2026-07-11 spec): pause guard'ı reverse-close'dan ÖNCE
                            # değerlendir — pause "yalnız YENİ girişleri durdur" sözü verir;
                            # eski sıra önce mevcut pozisyonu kapatıp sonra girişi bloklayarak
                            # pozisyonu istemeden flatten ediyordu.
                            pause_signal = type("PauseSignal", (), {
                                "symbol": symbol,
                                "side": latest.direction.lower(),
                            })()
                            pause_decision = self.pos_guard.is_new_entry_allowed(pause_signal)
            
                            reversed_from: Optional[str] = None
                            if (not guard_check.allowed
                                and pause_decision.allowed
                                and guard_check.reason.startswith("OPPOSITE_DIRECTION_EXISTS")):
                                opposite = next(
                                    (p for p in self.lifecycle.positions
                                     if p.is_open and p.symbol == symbol
                                     and p.direction != latest.direction
                                     and p.scenario_id is None),
                                    None,
                                )
                                if opposite is None:
                                    log.warning(
                                        f"[{symbol}] OPPOSITE_DIRECTION_EXISTS but no "
                                        f"matching open position — race; rejecting."
                                    )
                                else:
                                    reverse_check = self.pos_guard.can_reverse_position(
                                        opposite, current_price
                                    )
                                    if not reverse_check.allowed:
                                        log.info(
                                            f"🚫 [{symbol}] Reverse rejected: "
                                            f"{reverse_check.reason}"
                                        )
                                        # R-13: overseer streak kuralı için
                                        # yapısal event (salt log).
                                        _emit_reverse_block(
                                            symbol, reverse_check.reason)
                                        warnings.append(
                                            f"Reverse blocked: {reverse_check.reason}"
                                        )
                                    else:
                                        log.info(
                                            f"🔄 [{symbol}] Reverse approved: "
                                            f"{reverse_check.reason}"
                                        )
                                        if self._handle_reverse(opposite, symbol, current_price):
                                            reversed_from = opposite.direction
                                            actions.append(
                                                f"Reversed {opposite.direction} → "
                                                f"{latest.direction} ({reverse_check.reason})"
                                            )
                                            # Re-evaluate the guard now that opposite is gone.
                                            guard_check = self.pos_guard.can_open_position(
                                                balance=actual_balance,
                                                entry=latest.entry, size=size, sl=latest.sl,
                                                atr=atr,
                                                direction=latest.direction, symbol=symbol,
                                                existing_positions=self.lifecycle.positions,
                                                leverage=self.config["exchange"].get("leverage", 1),
                                            )
                                        else:
                                            warnings.append(
                                                f"Reverse close failed for {symbol} — "
                                                f"open aborted"
                                            )
                                            # Drop the dedup entry so the next cycle can retry.
                                            # Persist immediately: a SIGKILL between here and
                                            # the cycle's natural _persist_state would leave
                                            # the cache still claiming this signal was processed,
                                            # blocking the retry on restart.
                                            self._processed_signals.pop(sig_key, None)
                                            self._persist_state()
            
                            if not guard_check.allowed:
                                log.warning(f"🚫 Position blocked: {guard_check.reason}")
                                warnings.append(f"Signal rejected: {guard_check.reason}")
                            else:
                                # F8: pause_decision yukarıda (reverse'ten önce) hesaplandı.
                                if not pause_decision.allowed:
                                    log.warning(
                                        f"🚫 Position blocked: {pause_decision.reason} "
                                        f"source={pause_decision.source}"
                                    )
                                    warnings.append(f"Signal rejected: {pause_decision.reason}")
                                    # Pause is operator-driven; surface it in actions/telemetry.
                                    # Routine risk-math rejections stay warnings-only.
                                    actions.append(f"Signal rejected: {pause_decision.reason}")
                                else:
                                    # ── 0) Trace ID for log correlation across orchestrator → DB ──
                                    trace_id = new_trace_id()
                                    set_trace_id(trace_id)
                                    log.info(
                                        "signal_promoted_to_trade",
                                        extra={"symbol": symbol, "direction": latest.direction,
                                               "confluence": latest.confluence},
                                    )
            
                                    # ── 1) Borsaya gerçek emir gönder (varsa) ──
                                    exchange_ok = True
                                    exchange_pos = None  # paper/backtest: no exchange fill
                                    if self.order_manager is not None:
                                        try:
                                            # Phase 3.2: build confluence_details for DB warehouse
                                            _conf_details = {
                                                "score": latest.confluence,
                                                "reasons": getattr(latest, "reasons", []),
                                                "htf_bias": htf_bias,
                                                "regime": regime_analysis.regime,
                                                "adx": float(regime_analysis.adx),
                                                "atr_ratio": float(regime_analysis.atr_ratio),
                                            } if latest is not None else None
                                            exchange_pos = self.order_manager.open_position(
                                                symbol, latest.direction, size,
                                                latest.entry, latest.sl, latest.tp1, latest.tp2,
                                                trace_id=trace_id,
                                                atr_value=float(atr) if atr is not None else None,
                                                confluence_details=_conf_details,
                                            )
                                        except Exception as e:
                                            log.error(f"⛔ [{symbol}] Exchange order failed: {e}", exc_info=True)
                                            exchange_pos = None
            
                                        if exchange_pos is None:
                                            log.warning(
                                                f"🚫 [{symbol}] Exchange order failed — "
                                                f"local position NOT opened (no logical state mismatch)"
                                            )
                                            if reversed_from is not None:
                                                # Reverse close succeeded but open failed —
                                                # the symbol is intentionally flat. Trader
                                                # must know they're sitting on no exposure
                                                # so they can decide whether to retry manually.
                                                flat_msg = (
                                                    f"Reverse close succeeded but open failed "
                                                    f"for {symbol} — symbol flat, awaiting next signal"
                                                )
                                                warnings.append(flat_msg)
                                                if self.notification_mgr is not None:
                                                    try:
                                                        self.notification_mgr.alert("WARNING", flat_msg)
                                                    except Exception:
                                                        pass
                                            else:
                                                warnings.append(
                                                    f"Order failed for {symbol}: exchange rejected"
                                                )
                                            exchange_ok = False
                                            # F9 (2026-07-11): transient exchange hatası sinyali
                                            # 1h yutmasın — reverse-fail yolu ile simetrik:
                                            # dedup kaydını düş ve hemen persist et.
                                            self._processed_signals.pop(sig_key, None)
                                            self._persist_state()
            
                                    # ── 2) Logical state'e ekle (sadece exchange başarılıysa) ──
                                    if exchange_ok:
                                        pos = self.lifecycle.open_position(
                                            symbol, latest.direction, latest.entry, size,
                                            latest.sl, latest.tp1, latest.tp2
                                        )
                                        # Task 8 (Edge Core): link ledger record to live trade
                                        if _ledger_sid is not None and self.signal_ledger is not None:
                                            try:
                                                self.signal_ledger.set_trade_id(_ledger_sid, trace_id)
                                            except Exception:
                                                pass
                                        # Canonical A7: pass the AgentTeam verdict
                                        # (attached to the signal in STEP 3.5) so
                                        # the journal row carries the team's call.
                                        self._journal_record_entry(
                                            pos,
                                            agent_review=(latest.meta.get("agent_review")
                                                          if isinstance(latest.meta, dict)
                                                          else None),
                                            signal_entry_price=latest.entry,
                                            actual_fill_price=getattr(exchange_pos, "entry", latest.entry) if exchange_pos else latest.entry,
                                            zone_mid=latest.entry,
                                            ts_signal=getattr(latest, "timestamp", None) or getattr(latest, "ts", None),
                                            ts_fill=getattr(exchange_pos, "opened_at", None) or pos.opened_at,
                                        )
                                        self._book_close_during_entry(exchange_pos, pos)
                                        self._run_agent_review_async(
                                            pos=pos,
                                            confluence=latest.confluence,
                                            htf_bias=htf_bias,
                                            df_htf=df_htf,
                                            adx=float(regime_analysis.adx) if regime_analysis else 0.0,
                                            rr=float(latest.rr1) if latest.rr1 else 0.0,
                                            size_notional_pct=self._estimate_size_notional_pct(actual_balance, latest.entry, latest.sl),
                                        )
                                        log.info(f"✅ [{symbol}] Opened {latest.direction} @ {latest.entry:.4f} "
                                                 f"size={size:.6f} SL={latest.sl:.4f} TP1={latest.tp1:.4f} "
                                                 f"TP2={latest.tp2:.4f} Conf={latest.confluence}")
                                        if self.notification_mgr:
                                            self.notification_mgr.position_opened(
                                                symbol, latest.direction, latest.entry,
                                                size, latest.sl, latest.tp1, latest.confluence
                                            )
                                        actions.append(f"Opened {latest.direction} @ {latest.entry:.2f} "
                                                       f"(size={size:.4f})")
                                        warnings.extend(guard_check.warnings)
            
            # ═══ STEP 7: Scenario-based Piramit ═══
            if can_trade:
                for scen in triggered:
                    if scen.kind != "invalidation":
                        continue
                    existing = self.lifecycle.same_direction_open(symbol, scen.direction)
                    if not existing:
                        continue
            
                    bias_check = "BULL" if scen.direction == "LONG" else "BEAR"
                    if not self.intent.check_confirmation(df_entry, bias_check, min_score=50):
                        continue
            
                    from risk import calc_position_size, calc_fixed_position_size
                    balance_now = balance if balance else 10000.0
                    mid = (scen.entry_zone_top + scen.entry_zone_bottom) / 2
                    lev = self.config["exchange"].get("leverage", 1)
                    if risk_cfg.get("position_size_calculation") == "fixed":
                        fixed_usdt = risk_cfg.get("fixed_position_usdt", 100)
                        add_size = calc_fixed_position_size(
                            fixed_usdt=fixed_usdt * 0.5,
                            entry=mid, leverage=lev,
                        )
                    else:
                        max_notional = self.config["safety"].get("max_position_notional_pct", 3.0)
                        # Choose sizing balance: 'total' (default) or 'available'
                        sizing_source = risk_cfg.get("sizing_balance_source", "total")
                        sizing_bal = _sizing_balance(
                            self.client, sizing_source, balance_now
                        )
                        add_size = calc_position_size(
                            sizing_bal, risk_cfg["risk_per_trade_pct"] * 0.5,
                            mid, scen.sl, lev,
                            max_notional_pct=max_notional,
                        )
            
                    add_size = self._entry_size(symbol, add_size)

                    # Add guard first so pause_new_entries does not mask real rejection reasons.
                    add_check = self.pos_guard.can_add_to_position(existing, add_size, current_price)
                    if not add_check.allowed:
                        warnings.append(f"Add rejected: {add_check.reason}")
                        continue
            
                    pause_pyramid_decision = self.pos_guard.is_new_entry_allowed(
                        type("PauseSignal", (), {
                            "symbol": symbol,
                            "side": existing.direction.lower(),
                            "is_pyramid": True,
                        })()
                    )
                    if not pause_pyramid_decision.allowed:
                        warnings.append(f"Add rejected: {pause_pyramid_decision.reason}")
                        continue
            
                    # F16 (2026-07-11 spec): canlı modda pyramid add'in exchange emri yok —
                    # lifecycle'a eklemek hayalet boyut yaratır (exposure/PnL/SL-TP sapması).
                    # Gerçek emirli pyramid ayrı iş; şimdilik canlıda atla (paper aynı).
                    if self.order_manager is not None:
                        log.info(f"[{symbol}] Scenario pyramid SKIPPED in live mode "
                                 f"(no exchange order path for adds yet)")
                        warnings.append(f"Scenario add skipped (live mode): {scen.id}")
                        continue
                    self.lifecycle.add_to_position(existing, mid, add_size, "scenario_add")
                    actions.append(f"Added to {existing.id} via scenario {scen.id}")
                    warnings.extend(add_check.warnings)
            
            # ═══ STEP 8: State Persistence ═══
            try:
                self._persist_state()
            except Exception as e:
                log.error(f"State persistence failed: {e}")
            
            # ═══ STEP 9: Report Generation ═══
            report_md = self.reporter.generate(
                symbol=symbol, timeframe=tf["entry"],
                current_price=current_price, htf_bias=htf_bias,
                levels=all_levels, stacked_zones=stacked,
                intent=intent_score, signals=signals,
                scenarios=planner.active_scenarios(),
                positions=self.lifecycle.positions,
                range_info=rng,
            )
            
            # Safety summary'yi rapora ekle
            safety_section = self._build_safety_section(breaker_status, regime_analysis,
                                                           stale, warnings)
            report_md = report_md.replace("## Öneri", safety_section + "\n## Öneri")
            
            # SMC v2 — persist setup state if wired (gated, inert when None).
            # Save errors logged but do NOT abort the cycle — persistence failure
            # must not break trading.
            #
            # MAINTENANCE NOTE: this save() MUST remain ABOVE the return below.
            # Future early-return branches added above this point would silently
            # skip persistence and lose a tick's state changes. If you add a new
            # early-exit branch above, also call self.setup_state_store.save()
            # within the same gated try/except in that branch.
            if self.setup_state_store is not None:
                try:
                    # Live/shadow (persist=True): prune + atomic disk write, as before.
                    # Backtest (persist=False): in-memory prune only — skips the
                    # per-cycle disk write (~172k writes over a 180d×10-symbol run)
                    # while still bounding the candidate list. Live path unchanged.
                    if self.persist:
                        self.setup_state_store.save()
                    else:
                        self.setup_state_store.prune()
                except Exception as e:
                    log.error(f"setup_state save/prune failed (continuing cycle): {e}")
            
            # Multi-instance coordination: release symbol lease at cycle end
        finally:
            # Multi-instance coordination: release symbol lease at cycle end
            # This finally block ensures lease is released even on early return/exception
            if lease_acquired and self.instance_mgr:
                try:
                    released = self.instance_mgr.sync_release_symbol(symbol)
                    if not released:
                        log.warning(f"[{symbol}] Failed to release lease - may remain locked until expiry")
                except Exception as e:
                    log.warning(f"[{symbol}] Exception during lease release: {e}")

        return SafeCycleResult(
            symbol=symbol, timeframe=tf["entry"],
            current_price=current_price, htf_bias=htf_bias,
            can_trade=can_trade,
            breaker_state=breaker_status.state.value,
            regime=regime_analysis.regime,
            stale_data=stale,
            warnings=warnings,
            levels=all_levels, stacked_zones=stacked,
            intent=intent_score, signals=signals,
            scenarios=planner.active_scenarios(),
            report_md=report_md, actions_taken=actions,
        )

    # ─────────────────────────────────────────────────────────────
    # SMC v2 scaffolding (inert default, opt-in via setup_state_store)
    # ─────────────────────────────────────────────────────────────

    def confirm_entry(
        self,
        df_15m,
        zone: "ZoneSpec",
        direction: str,
        since_ts: int,
    ) -> tuple:
        """LTF entry confirmation for SMC v2 setups.

        Thin proxy to `engine.smc_v2.confirmation.confirm_entry` (spec §4.1).
        Detects bearish engulfing (SHORT) or bullish engulfing (LONG) inside
        the pullback zone, with close inside the zone, after `since_ts`.

        Returns: (True, entry_price) on first confirmation; (False, None) else.

        Wired in PR #S3b. Previously a placeholder returning (False, None)
        from PR #S2b — the real implementation now lives in
        engine/smc_v2/confirmation.py (PR #S3a / #68).
        """
        # Local import to keep the orchestrator module import-light when
        # v2 is not active. Matches the existing pattern in
        # _advance_setup_state_tick.
        from engine.smc_v2.confirmation import confirm_entry as _confirm
        # W2/C2 (2026-07-18): default False — operatör NET-cost gate sonrası
        # config'te açar (`smc_v2.confirm_last_bar_only: true`).
        last_bar_only = self.config.get("smc_v2", {}).get(
            "confirm_last_bar_only", False)
        return _confirm(
            df_15m=df_15m, zone=zone, direction=direction, since_ts=since_ts,
            last_bar_only=last_bar_only,
        )

    def _advance_setup_state_tick(
        self,
        symbol: str,
        current_price: float,
        current_bar_ts: int,
        pullback_timeout_bars: int = 8,
        df_15m=None,
        entry_block_reasons: tuple = (),
    ) -> None:
        """Advance pending SMC v2 setup candidates for `symbol` by one tick.

        Per spec §4.3 step 2 (advance phase only — trigger phase is PR #S3c):
          For each pending candidate matching symbol:
            1. bars_waited += 1, but ONLY when current_bar_ts differs from the
               last one seen for this symbol (BT-24 — one increment per closed
               LTF bar, not per orchestrator tick)
            2. If bars_waited > pullback_timeout_bars → state = EXPIRED
            3. Elif state == AWAITING_PULLBACK and price ∈ zone → state = IN_ZONE
            4. If state == IN_ZONE → call confirm_entry; if True → state = CONFIRMED

        Inert when `self.setup_state_store is None` — short-circuits with no
        side effects. This is the load-bearing invariant for v1 safety.

        Args:
            symbol: trading pair
            current_price: latest LTF (15m) close
            current_bar_ts: latest LTF bar's ms-epoch timestamp
            pullback_timeout_bars: max bars to wait for pullback (default 8 per spec §4.3)
            df_15m: optional LTF DataFrame for confirmation lookup. Required
                for IN_ZONE → CONFIRMED transition; if None, the
                confirm_entry call is SKIPPED (state stays IN_ZONE).
                run_cycle always passes df_entry; test paths exercising
                the IN_ZONE → CONFIRMED transition. Only direct unit tests
                may omit it.
            entry_block_reasons: run_cycle's no-new-entry gates that are
                closed this tick (stale_data / watch_only /
                balance_unavailable). Non-empty → a candidate that would
                CONFIRM is HELD in its current state instead (like the Po3
                gate) and NO order is placed; all other transitions still
                run. run_cycle always passes it; the empty default exists
                only for direct unit tests of the state machine.

        Other-symbol candidates are untouched (operation is scoped to `symbol`).
        Terminal states (CONFIRMED, EXPIRED) are skipped — they wait for the
        next save() call to be pruned.
        """
        # Inert default — no v1 behavior change
        if self.setup_state_store is None:
            return
        if df_15m is not None:
            self.__dict__.setdefault("_v2_last_df", {})[symbol] = df_15m

        smc_v2_cfg = self.config.get("smc_v2", {})
        require_confirmation = smc_v2_cfg.get("require_confirmation", True)
        effective_pullback_timeout_bars = smc_v2_cfg.get("pullback_timeout_bars", pullback_timeout_bars)
        # LuxAlgo modu: swing OB retest'leri efloud zone'larından daha geç gelir;
        # luxalgo.pullback_timeout_bars verilirse o geçerlidir.
        _lux_cfg = smc_v2_cfg.get("luxalgo") or {}
        if _lux_cfg.get("enabled", False) and _lux_cfg.get("pullback_timeout_bars"):
            effective_pullback_timeout_bars = int(_lux_cfg["pullback_timeout_bars"])

        # Po3 HARD GATE (G1): manipulation fazında giriş bloklanır ama setup
        # ÖLMEZ — displacement gelip faz DISTRIBUTION'a dönünce kapı açılır.
        # smc_v2.po3_gate: false (default) → inert; UNDEFINED bloklamaz.
        po3_blocked = self._v2_po3_blocked(df_15m)

        # T-20261104-08: "[lux] near" erken uyarı satırı — YALNIZ LOG (kapı/durum
        # değişmez). luxalgo.near_alert_atr yoksa/0 ise kapalı; ATR bu tick'te
        # en çok bir kez, yalnız ihtiyaç olunca hesaplanır.
        _near_thr = 0.0
        if _lux_cfg.get("enabled", False):
            try:
                _near_thr = float(_lux_cfg.get("near_alert_atr") or 0.0)
            except (TypeError, ValueError, OverflowError):
                _near_thr = 0.0   # bozuk değer = kapalı; gözlem bayrağı ticaret döngüsünü durduramaz
        _near_atr = None

        # Local import to avoid module-level circular dependency on smc_v2
        from engine.smc_v2.zones import is_price_in_zone
        from engine.smc_v2.setup_state import PERSISTED_STATES

        # ── BT-24 (2026-07-26): bars_waited counts CLOSED LTF BARS, not ticks ──
        # It used to increment on every orchestrator tick. With
        # check_interval_sec=30 the default pullback_timeout_bars=8 expired a
        # candidate after 8 * 30s = 4 MINUTES — before the 15m bar its CHoCH
        # fired on had even closed. Intended lifetime is 8 * 15m = 2 hours, and
        # every measurement (BT-23 replay, spec §4.3) assumes bars.
        #
        # current_bar_ts is computed at the call site (run_cycle) for exactly
        # this purpose and was never read. Now it gates the increment.
        #
        # State is per-symbol and in-memory only: SetupCandidate's dataclass and
        # the on-disk schema are unchanged, so old state files load as before.
        # After a restart the map is empty, so the first tick of each symbol
        # counts as a new bar — at worst one extra increment per symbol per
        # restart. It can never shorten the timeout below the bar count.
        if not hasattr(self, "_v2_last_bar_ts"):
            self._v2_last_bar_ts = {}
        is_new_bar = self._v2_last_bar_ts.get(symbol) != current_bar_ts
        self._v2_last_bar_ts[symbol] = current_bar_ts

        for cand in self.setup_state_store.candidates:
            if cand.symbol != symbol:
                continue
            if cand.state not in PERSISTED_STATES:
                # CONFIRMED or EXPIRED — terminal, skip
                continue

            if is_new_bar:
                cand.bars_waited += 1

            # Checked on every tick, not just new bars: bars_waited only grows
            # on a new bar, so this fires on the same tick it crosses the limit.
            if cand.bars_waited > effective_pullback_timeout_bars:
                cand.state = "EXPIRED"
                if _is_lux_cand(cand):
                    log.info(f"[lux] expired {cand.symbol} {cand.direction} "
                             f"after {cand.bars_waited} bars (state was waiting for pullback)")
                continue

            price_in_zone = is_price_in_zone(current_price, cand.target_zone)
            # AWAITING_REENTRY hariç: fiyat az önce çıktığı kenarın dibinde, "yaklaşıyor" yanıltır.
            if _near_thr > 0.0 and not price_in_zone and cand.state == "AWAITING_PULLBACK":
                try:
                    if _near_atr is None:
                        from engine.smc_v2.atr import wilder_atr
                        _near_atr = wilder_atr(df_15m, period=14) or 0.0
                    self._lux_trace_near(cand, current_price, _near_atr, _near_thr)
                except Exception as e:  # yalnız log — durum ilerlemesini asla kesmez
                    log.debug(f"[lux] near trace skipped for {cand.symbol}: {e!r}")

            # === AWAITING_PULLBACK state ===
            if cand.state == "AWAITING_PULLBACK":
                if price_in_zone:
                    # Price entered zone for the first time
                    if not cand.has_left_zone:
                        # First entry into zone — move to IN_ZONE to wait for leave
                        cand.state = "IN_ZONE"
                        self._lux_trace(cand, "touch", current_price)
                        continue
                    else:
                        # Already left zone before, this is a re-entry (pullback)
                        # Proceed with confirmation logic
                        if not require_confirmation:
                            if po3_blocked:
                                self._lux_trace_po3(cand, current_price, current_bar_ts)
                                continue
                            if entry_block_reasons:
                                self._v2_log_entry_hold(cand, entry_block_reasons)
                                continue
                            cand.state = "CONFIRMED"
                            clamped_entry_price = min(max(current_price, cand.target_zone.low), cand.target_zone.high)
                            self._lux_trace(cand, "confirmed", current_price,
                                            f"entry={clamped_entry_price:.8g}")
                            self._place_v2_entry_order(
                                cand,
                                current_price=current_price,
                                entry_price=clamped_entry_price,
                                df_entry=df_15m,
                            )
                            continue
                        else:
                            cand.state = "IN_ZONE"
                            self._lux_trace(cand, "reentry", current_price)

            # === IN_ZONE state ===
            if cand.state == "IN_ZONE":
                if not price_in_zone:
                    # Price left the zone — this is what we want for pullback detection
                    cand.has_left_zone = True
                    cand.state = "AWAITING_REENTRY"
                    self._lux_trace(cand, "left", current_price)
                    continue

                # Price still in zone — check for confirmation
                if not require_confirmation:
                    # No confirmation required, but need has_left_zone check
                    if cand.has_left_zone:
                        # This is a re-entry (pullback) — confirm entry
                        if po3_blocked:
                            self._lux_trace_po3(cand, current_price, current_bar_ts)
                            continue
                        if entry_block_reasons:
                            self._v2_log_entry_hold(cand, entry_block_reasons)
                            continue
                        cand.state = "CONFIRMED"
                        clamped_entry_price = min(max(current_price, cand.target_zone.low), cand.target_zone.high)
                        self._lux_trace(cand, "confirmed", current_price,
                                        f"entry={clamped_entry_price:.8g}")
                        self._place_v2_entry_order(
                            cand,
                            current_price=current_price,
                            entry_price=clamped_entry_price,
                            df_entry=df_15m,
                        )
                        continue
                    # else: Still first entry, wait for leave
                    continue

                # Confirmation required — wait for engulfing
                if df_15m is None:
                    continue
                confirmed, entry_px = self.confirm_entry(
                    df_15m=df_15m,
                    zone=cand.target_zone,
                    direction=cand.direction,
                    since_ts=cand.trigger_bar_ts,
                )
                if confirmed:
                    if po3_blocked:
                        self._lux_trace_po3(cand, current_price, current_bar_ts)
                        continue
                    if entry_block_reasons:
                        self._v2_log_entry_hold(cand, entry_block_reasons)
                        continue
                    cand.state = "CONFIRMED"
                    self._lux_trace(cand, "confirmed", current_price, f"entry={entry_px:.8g}")
                    self._place_v2_entry_order(
                        cand,
                        current_price=current_price,
                        entry_price=entry_px,
                        df_entry=df_15m,
                    )

            # === AWAITING_REENTRY state (new for pullback detection) ===
            if cand.state == "AWAITING_REENTRY":
                if price_in_zone:
                    # Price re-entered the zone (pullback complete)
                    if not require_confirmation:
                        if po3_blocked:
                            self._lux_trace_po3(cand, current_price, current_bar_ts)
                            continue
                        if entry_block_reasons:
                            self._v2_log_entry_hold(cand, entry_block_reasons)
                            continue
                        cand.state = "CONFIRMED"
                        clamped_entry_price = min(max(current_price, cand.target_zone.low), cand.target_zone.high)
                        self._lux_trace(cand, "confirmed", current_price,
                                        f"entry={clamped_entry_price:.8g}")
                        self._place_v2_entry_order(
                            cand,
                            current_price=current_price,
                            entry_price=clamped_entry_price,
                            df_entry=df_15m,
                        )
                        continue
                    else:
                        # Wait for engulfing confirmation inside zone
                        cand.state = "IN_ZONE"
                        self._lux_trace(cand, "reentry", current_price)
                        # Note: has_left_zone is already True, so next IN_ZONE cycle
                        # will allow entry on confirmation without requiring another leave
                # Price still outside zone — keep waiting

    def _v2_state_lock(self):
        """Kapanış taraması ile intrabar dokunuş yolunu serileştiren kilit."""
        lock = self.__dict__.get("_v2_lock")
        if lock is None:
            import threading
            lock = self.__dict__.setdefault("_v2_lock", threading.RLock())
        return lock

    def touch_entry_mode(self) -> str:
        """smc_v2.touch_entry: off (varsayılan) | shadow (yalnız log).

        `live` bilinçli olarak YOK: NET-cost kapısı (n>=30, IS+OOS NET>0, bazdan iyi)
        geçilmeden ve emir yolu eşzamanlılık çözümü olmadan (emirler ana döngüye
        kuyruklanmadan) intrabar emir açılmaz. Bilinmeyen değer = off.
        """
        raw = (self.config.get("smc_v2") or {}).get("touch_entry", "off")
        return "shadow" if str(raw or "off").strip().lower() == "shadow" else "off"

    def fvg_entry_mode(self) -> str:
        """smc_v2.fvg_entry: off (varsayılan) | shadow (yalnız log, T-20261114-01).

        `live` bilinçli olarak YOK: gölge n>=30 kapanmış işlem, NET ort R > 0 ve
        canlı v2'den iyi olana kadar emir yolu yazılmaz. Bilinmeyen değer = off.
        """
        raw = (self.config.get("smc_v2") or {}).get("fvg_entry", "off")
        return "shadow" if str(raw or "off").strip().lower() == "shadow" else "off"

    def _fvg_shadow_step(self, symbol, df_entry, df_mtf, lux_ltf, lux_cfg) -> None:
        """FVG geri çekilme girişi GÖLGESİ: 4h bias, FVG limit, OB SL, OB/BB TP1, likidite TP2.

        Emir yok, canlı durum değişmez; hata canlı akışa asla sızmaz (yalnız WARNING).
        Gövde `fvg_entry.shadow_step`'te (tools/fvg_offline_replay.py ile ortak yol).
        """
        if self.fvg_entry_mode() != "shadow":
            return
        try:
            from engine.smc_v2 import fvg_entry as _fe

            book = self.__dict__.get("_fvg_shadow_book")
            if book is None:
                book = self.__dict__.setdefault("_fvg_shadow_book",
                                                _fe.book_from_config(self.config, lux_cfg))
            _fe.shadow_step(book, self.config, lux_cfg, symbol, df_entry, df_mtf, lux_ltf)
        except Exception as e:  # noqa: BLE001 — shadow must never break the live cycle
            log.warning(f"[fvg shadow] error {symbol}: {e!r}")

    def touch_watch_symbols(self) -> list:
        """Dokunuş beklenen (bekleyen v2 adayı olan) semboller."""
        if self.setup_state_store is None or self.touch_entry_mode() == "off":
            return []
        from engine.smc_v2.setup_state import PERSISTED_STATES
        with self._v2_state_lock():
            return sorted({c.symbol for c in self.setup_state_store.candidates
                           if c.state in PERSISTED_STATES})

    def on_intrabar_touch(
        self,
        symbol: str,
        price: float,
        bar_high: float,
        bar_low: float,
        bar_open_ts: int,
        now_ms: Optional[int] = None,
    ) -> int:
        """Fitil/temas GÖLGE gözlemi (T-20261104-12). YALNIZ LOG — emir yok, durum değişmez.

        Oluşan entry barının fitili (WS high/low) ya da anlık fiyat bekleyen bir
        adayın hedef bölgesine değerse aday başına bir kez `[touch shadow] would-enter`
        satırı basılır. Fiyat bölgeyi ters yönde delip geçmişse (LONG: < low,
        SHORT: > high) ya da son kapanış taraması bayatsa (> 2 entry barı) basılmaz.
        Dönüş: basılan satır sayısı.
        """
        if self.touch_entry_mode() != "shadow" or self.setup_state_store is None:
            return 0
        df = self.__dict__.get("_v2_last_df", {}).get(symbol)
        if df is None or len(df) == 0:
            return 0
        tf_ms = _tf_ms(self.config.get("timeframes", {}).get("entry", "15m"))
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000) if now_ms is None else int(now_ms)
        last_open = int(df.index[-1].timestamp() * 1000)
        if now_ms - (last_open + tf_ms) > 2 * tf_ms:
            return 0
        lo, hi = min(bar_low, price), max(bar_high, price)

        from engine.smc_v2.setup_state import PERSISTED_STATES
        logged = 0
        with self._v2_state_lock():
            for cand in list(self.setup_state_store.candidates):
                if cand.symbol != symbol or cand.state not in PERSISTED_STATES:
                    continue
                if int(bar_open_ts) <= int(cand.trigger_bar_ts or 0):
                    continue
                z = cand.target_zone
                if lo > z.high or hi < z.low:
                    continue
                if (cand.direction == "LONG" and price < z.low) or \
                        (cand.direction == "SHORT" and price > z.high):
                    continue
                seen = self.__dict__.setdefault("_touch_shadow_logged", set())
                key = (cand.symbol, cand.direction, cand.trigger_bar_ts, z.low, z.high)
                if key in seen:
                    continue
                if len(seen) > 512:
                    seen.clear()
                seen.add(key)
                entry = min(max(price, z.low), z.high)
                log.info(f"[touch shadow] {cand.symbol} {cand.direction} would-enter "
                         f"entry={entry:.8g} price={price:.8g} wick=[{lo:.8g}-{hi:.8g}] "
                         f"zone=[{z.low:.8g}-{z.high:.8g}] state={cand.state} "
                         f"trigger_bar_ts={cand.trigger_bar_ts} bars_waited={cand.bars_waited} "
                         f"bar_open_ts={int(bar_open_ts)}")
                logged += 1
        return logged

    def _v2_entry_active(self, symbol: str) -> bool:
        """True when the v2 (OB/BB pullback) entry path OWNS this symbol.

        OPERATOR FIX (2026-10-01): the v1 signals path and the v2 setup path ran
        in PARALLEL. v1 fires a MARKET entry the instant a CHoCH signal appears,
        which is exactly the "girdiği an işleme giriyor" behaviour the operator
        wants gone — the v2 path is the one that waits for the pullback into the
        OB/BB block and stops below the liquidity (swing) line. When v2 is live
        for a symbol, v1 must NOT place entries for it.

        "Live for this symbol" reuses the SAME conditions as _place_v2_entry_order
        (explicit whitelist membership + smc_v2_shadow:false), so the two paths
        can never disagree: a symbol v1 is muted on is guaranteed to be a symbol
        v2 will actually execute on. Wildcard '*' is shadow-only (never LIVE per
        H2 fail-closed), so it does NOT mute v1.
        """
        if self.setup_state_store is None:
            return False
        engine_cfg = self.config.get("engine", {})
        whitelist_raw = engine_cfg.get("smc_v2_symbols", [])
        if not isinstance(whitelist_raw, list):
            return False
        if bool(engine_cfg.get("smc_v2_shadow", True)):
            return False
        return symbol in whitelist_raw

    def _v2_po3_blocked(self, df_15m) -> bool:
        """Po3 HARD GATE (G1): manipulation fazında giriş bloklanır.

        smc_v2.po3_gate: false (default) → inert (modül hiç çağrılmaz).
        UNDEFINED faz bloklamaz (yetersiz veri "manipülasyon var" demek
        değildir — po3.py docstring'ine bakın).
        """
        smc_v2_cfg = self.config.get("smc_v2", {})
        if not smc_v2_cfg.get("po3_gate", False):
            return False
        if df_15m is None or len(df_15m) == 0:
            return False
        from engine.smc_v2.po3 import classify_po3_phase, po3_blocks_entry
        state = classify_po3_phase(df_15m)
        return po3_blocks_entry(state)

    def _ledger_record_signal(self, symbol, latest, *, was_tradeable,
                              htf_bias="", regime=""):
        """Task 8 (Edge Measurement Core): best-effort first-sight signal record.

        Flag-gated (config signal_ledger.enabled / EFLOUD_SIGNAL_LEDGER_ENABLED).
        Never raises — a ledger failure must not affect the trade path.
        ts_emitted == brk_ts by construction (activation item J: resolver
        windows key off ts_emitted while fetches start at brk_ts — equality
        makes the seam exact). Returns the ledger signal_id or None.
        """
        try:
            from engine.signal_ledger import SignalLedger, ledger_enabled
            sl_cfg = self.config.get("signal_ledger") or {}
            if not ledger_enabled(sl_cfg):
                return None
            if self.signal_ledger is None:
                from pathlib import Path as _P
                state_dir = self.config.get("operation", {}).get("state_dir", "./state")
                self.signal_ledger = SignalLedger(_P(state_dir) / "signal_ledger.jsonl")
            import time as _time
            import pandas as _pd
            ts_raw = getattr(latest, "timestamp", "") or ""
            try:
                brk_ms = int(_pd.Timestamp(ts_raw).value // 1_000_000)
            except Exception:
                brk_ms = int(_time.time() * 1000)
            tp2 = getattr(latest, "tp2", None)
            rr2 = getattr(latest, "rr2", None)
            return self.signal_ledger.record_signal(
                ts_emitted=brk_ms,
                brk_ts=brk_ms,
                symbol=symbol,
                direction=latest.direction,
                emitted_entry=float(latest.entry),
                sl=float(latest.sl),
                tp1=float(latest.tp1),
                tp2=float(tp2) if tp2 is not None else None,
                confluence=float(getattr(latest, "confluence", 0) or 0),
                rr1=float(getattr(latest, "rr1", 0.0) or 0.0),
                rr2=float(rr2) if rr2 is not None else None,
                timeframe=str(self.config.get("timeframes", {}).get("entry", "15m")),
                htf_bias=str(htf_bias or ""),
                regime=str(regime or ""),
                reasons=list(getattr(latest, "reasons", []) or []),
                was_tradeable=bool(was_tradeable),
                entry_is_retrace=bool(getattr(latest, "in_ote", False)
                                      or getattr(latest, "in_ob", False)),
                exit_model="single_target" if tp2 is None else "tp1_tp2",
            )
        except Exception as e:
            log.warning(f"signal_ledger record skipped (best-effort): {e!r}")
            return None

    def _lux_trace(self, cand, event: str, price: float, extra: str = "") -> None:
        """[lux] durum geçişi satırı (touch / left / reentry / po3-block / confirmed).

        Yalnız gözlem: hiçbir durumu, kapıyı ya da emri değiştirmez. Yalnız
        LuxAlgo adayları için basılır ([lux] expired ile aynı kapsam), böylece
        `lux_monitor report` setup+ → giriş hunisinin hangi adımda kırıldığını
        gösterebilir (2026-11-04: mid bot 132 cycle girişsiz, kör noktaydı).
        """
        if not _is_lux_cand(cand):
            return
        z = cand.target_zone
        log.info(f"[lux] {event} {cand.symbol} {cand.direction} bars={cand.bars_waited} "
                 f"price={price:.8g} zone=[{z.low:.8g}-{z.high:.8g}]"
                 + (f" | {extra}" if extra else ""))

    def _lux_trace_near(self, cand, price: float, atr: float, threshold_atr: float) -> None:
        """[lux] near — fiyat bölgenin yakın kenarına threshold_atr×ATR'den yakın.

        Yalnız gözlem (alerter erken uyarısı, T-20261104-08). Aday başına bir kez
        basılır; ATR yoksa ya da fiyat bölgeyi geçmişse sessiz kalır.
        """
        if not _is_lux_cand(cand) or not atr or atr <= 0.0:
            return
        z = cand.target_zone
        lo, hi = min(z.low, z.high), max(z.low, z.high)
        dist = (price - hi) if cand.direction == "LONG" else (lo - price)
        if dist <= 0.0 or dist / atr > threshold_atr:
            return
        seen = self.__dict__.setdefault("_lux_near_logged", set())
        key = (cand.symbol, cand.direction, cand.trigger_bar_ts, z.low, z.high)
        if key in seen:
            return
        if len(seen) > 512:   # yalnız log tekilleştirme belleği; sınırsız büyümesin
            seen.clear()
        seen.add(key)
        self._lux_trace(cand, "near", price, f"dist={dist / atr:.2f} ATR")

    def _lux_trace_po3(self, cand, price: float, bar_ts: int) -> None:
        """Po3 bloğu her 30 sn'lik tick'te tekrar eder; aday başına bar başına bir satır."""
        if not _is_lux_cand(cand):
            return
        seen = self.__dict__.setdefault("_lux_po3_logged", {})
        key = (cand.symbol, cand.direction, cand.trigger_bar_ts,
               cand.target_zone.low, cand.target_zone.high)
        if seen.get(key) == bar_ts:
            return
        if len(seen) > 512:   # yalnız log tekilleştirme belleği; sınırsız büyümesin
            seen.clear()
        seen[key] = bar_ts
        self._lux_trace(cand, "po3-block", price, "Po3 MANIPULATION fazı — setup bekliyor")

    @staticmethod
    def _v2_log_entry_hold(cand, reasons: tuple) -> None:
        """v2 entry held by a run_cycle no-new-entry gate (stale/watch_only/balance)."""
        log.info(f"[v2 hold] {cand.symbol} {cand.direction}: entry held "
                 f"({', '.join(reasons)}) — no order, setup kept in {cand.state}")

    def _lux_log_scan(self, symbol, htf_bias, lux, cands) -> None:
        """[lux] scan satırı — yalnız özet DEĞİŞTİĞİNDE basılır (30 sn'lik
        tick'lerde log seli olmasın). Deploy sonrası her sembol için ilk taramada
        bir satır görünür: LuxAlgo yolunun çalıştığının kanıtı."""
        z = lux.zones
        last = lux.breaks[-1] if lux.breaks else None
        sig = (htf_bias, lux.swing_trend, lux.internal_trend,
               last.idx if last else -1, len(cands))
        seen = getattr(self, "_lux_scan_sig", None)
        if seen is None:
            seen = self._lux_scan_sig = {}
        if seen.get(symbol) == sig:
            return
        seen[symbol] = sig
        last_txt = (f"{'int' if last.internal else 'swing'}-{last.kind}-{last.direction}"
                    if last else "none")
        log.info(
            f"[lux] scan {symbol} htf_bias={htf_bias} ltf_swing={lux.swing_trend} "
            f"ltf_internal={lux.internal_trend} last_break={last_txt} "
            f"active_obs={len(lux.active_obs())} cands={len(cands)} "
            f"eq={(f'{z.equilibrium:.8g}' if z else 'NA')}"
        )

    def _emit_setup_candidates(
        self,
        symbol: str,
        htf_bias: str,
        ltf_structure_breaks: list,
        htf_swings: dict,
        htf_bars: list,
        htf_fvgs: list,
        ote_band: tuple,
        ltf_trigger_idx_min: int,
        current_price: float = None,
        df_entry=None,
        ltf_order_blocks=None,
        ltf_sfps=None,
        eq_price=None,
        rsi_value=None,
        precomputed_candidates=None,
    ) -> None:
        """Trigger phase: detect new CHoCH events and emit SetupCandidates.

        precomputed_candidates: verilirse (LuxAlgo yolu) generate_setup_candidates
        ATLANIR, bu liste aynı emit kapılarından (BT-23/BT-25 + cap) geçer.

        Per spec §4.3 step 3. Calls engine.smc_v2.triggers.generate_setup_candidates
        and appends each candidate to self.setup_state_store via store.add()
        (which enforces per-symbol cap; over-cap candidates silently dropped).

        Inert when self.setup_state_store is None — short-circuits.
        """
        if self.setup_state_store is None:
            return

        # Local import to avoid circular dep with smc_v2 package
        from engine.smc_v2.triggers import generate_setup_candidates

        new_candidates = precomputed_candidates if precomputed_candidates is not None \
            else generate_setup_candidates(
            symbol=symbol,
            htf_bias=htf_bias,
            ltf_structure_breaks=ltf_structure_breaks,
            htf_swings=htf_swings,
            htf_bars=htf_bars,
            htf_fvgs=htf_fvgs,
            ote_band=ote_band,
            ltf_trigger_idx_min=ltf_trigger_idx_min,
            # W2/C1 (2026-07-18): default False — operatör NET-cost gate
            # sonrası config'te açar (`smc_v2.anchor_time_axis: true`).
            anchor_time_axis=self.config.get("smc_v2", {}).get(
                "anchor_time_axis", False),
            ltf_order_blocks=ltf_order_blocks,
            df_entry=df_entry,
            ltf_sfps=ltf_sfps,
            eq_price=eq_price,
            rsi_value=rsi_value,
            ob_bb_zone_atr_pad=self.config.get("smc_v2", {}).get(
                "ob_bb_zone_atr_pad", 0.0),
            origin_swing_lookback=int(self.config.get("smc_v2", {}).get(
                "origin_swing_lookback", 0) or 0),
            ote_zone_entry=bool(self.config.get("smc_v2", {}).get(
                "ote_zone_entry", False)),
        )
        # ── BT-23 ENTRY-DISTANCE GATE (2026-07-26) ──
        # Measured on a 30d / 10-symbol full-pipeline replay (2401 emitted
        # setups): NOT ONE setup whose target zone was further than 4.0x the
        # 15m Wilder ATR(14) from the live price at emit time ever reached
        # CONFIRMED. 1400 of 2401 setups (58.3%) were born dead, and because
        # SetupStateStore caps pending candidates per symbol they evicted
        # reachable setups (cap_dropped 3256 -> 1010 with the gate at 6.0).
        # Replay result, gate 6.0: added 2401 -> 1188, EXPIRED 1804 -> 588,
        # CONFIRMED 594 -> 597. Strictly non-negative on every symbol.
        #
        # Fail-open by design: default 0.0 disables the gate, and a None /
        # non-positive ATR skips it, so an un-tuned config or a short frame
        # never silently starves the book.
        _max_dist_atr = float(
            self.config.get("smc_v2", {}).get("max_entry_dist_atr", 0.0) or 0.0
        )

        # BT-25 OVERSHOOT GATE (2026-07-27)
        # The BT-23 gate above is ONE-SIDED: it only rejects a zone that is too
        # far AHEAD of price. A zone price has already blown straight through
        # yields a negative near-edge distance and sails through untouched.
        # tools/v2_doctor.py caught exactly that on live data: BNB/USDT with a
        # BEAR bias emitted a SHORT whose zone sat 4.2 ATR BELOW price -- the
        # wrong side of the pullback entirely. Such a candidate cannot
        # transition (price would have to travel back across the whole move),
        # so it occupies a per-symbol pending slot for its full lifetime and
        # then expires. After BT-24 raised that lifetime from 4 minutes to
        # 8 bars, the slot cost is real. This gate measures the FAR edge, not
        # the near one, so the threshold is independent of how wide the zone
        # happens to be:
        #
        #   overshoot = how far price has travelled PAST the far edge, in ATR
        #     LONG  (zone below price, price falls in): far edge = zone LOW
        #     SHORT (zone above price, price rises in): far edge = zone HIGH
        #
        #   overshoot <= 0  -> price has not passed the zone (normal case)
        #   overshoot  > 0  -> price is beyond the zone; the pullback is behind us
        #
        # Absent key = OFF, and absence must read as None rather than 0.0
        # because 0.0 is itself a meaningful setting here ("reject the instant
        # price is past the far edge"). Same fail-open contract as BT-23: no
        # ATR, no price, or no frame -> gate skipped, never starves the book.
        _overshoot_raw = self.config.get("smc_v2", {}).get(
            "max_zone_overshoot_atr", None
        )
        _max_overshoot = None if _overshoot_raw is None else float(_overshoot_raw)

        _atr_now = None
        if (
            (_max_dist_atr > 0.0 or _max_overshoot is not None)
            and current_price is not None
            and df_entry is not None
        ):
            from engine.smc_v2.atr import wilder_atr
            _atr_now = wilder_atr(df_entry, period=14)

        for cand in new_candidates:
            if (
                _atr_now is not None
                and _atr_now > 0.0
                and current_price is not None
            ):
                _z = cand.target_zone
                _zl, _zh = min(_z.low, _z.high), max(_z.low, _z.high)
                # near edge = the edge price reaches first coming from here
                _near = (
                    (current_price - _zh) if cand.direction == "LONG"
                    else (_zl - current_price)
                )
                _dist_atr = _near / _atr_now
                if _max_dist_atr > 0.0 and _dist_atr > _max_dist_atr:
                    self._v2_gate_rejects = getattr(self, "_v2_gate_rejects", 0) + 1
                    log.info(
                        f"[v2 gate] {symbol} {cand.direction} setup dropped at emit: "
                        f"zone {_dist_atr:.1f} ATR away > max_entry_dist_atr "
                        f"{_max_dist_atr:.1f} (src={_z.source})"
                    )
                    continue
                if _max_overshoot is not None:
                    # far edge = the edge price would exit through
                    _far = (
                        (current_price - _zl) if cand.direction == "LONG"
                        else (_zh - current_price)
                    )
                    _overshoot_atr = -(_far / _atr_now)
                    if _overshoot_atr > _max_overshoot:
                        self._v2_gate_rejects = getattr(self, "_v2_gate_rejects", 0) + 1
                        log.info(
                            f"[v2 gate] {symbol} {cand.direction} setup dropped at "
                            f"emit: price is {_overshoot_atr:.1f} ATR PAST the zone "
                            f"far edge > max_zone_overshoot_atr {_max_overshoot:.1f} "
                            f"(near_edge={_dist_atr:.1f} ATR, src={_z.source})"
                        )
                        continue
            # add() returns False if per-symbol cap reached — silently dropped
            # (matches spec §6 setup_cap rejection counter; orchestrator
            # could log this in a future patch if operator visibility wanted)
            _added = self.setup_state_store.add(cand)
            if _added is True and _is_lux_cand(cand):
                _z = cand.target_zone
                log.info(
                    f"[lux] setup+ {symbol} {cand.direction} "
                    f"zone=[{_z.low:.8g}-{_z.high:.8g}] "
                    f"sl_anchor={cand.htf_swing_anchor:.8g} | {cand.reasons[0]}"
                )

    def _live_on_exchange(self, pos) -> bool:
        """True while OrderManager tracks this side live: reconcile() closes it."""
        om = self.order_manager
        return om is not None and om.dry_run is False and any(
            p.symbol == pos.symbol and p.direction == pos.direction
            for p in om._positions_snapshot())

    def _report_closed_to_breaker(self, actions: list, now: Optional[datetime] = None) -> None:
        """Record newly closed positions to the breaker once, at cycle time.

        ``now`` is sim-time in backtest; None in live keeps the wall clock.
        A wall-clock timestamp in backtest made every simulated trade count as
        "today", so the daily-loss limit tripped on the whole run's losses.
        """
        # Live, only a leftover the exchange no longer has gets here (every other
        # close is booked with its exchange PnL), so its result is a guess: a loss
        # counts, a win does not and leaves the loss streak alone.
        guess = getattr(getattr(self, "order_manager", None), "dry_run", None) is False
        # Not while an operator close is between closing and recording a position.
        with self.breaker.lock:
            for p in self.lifecycle.positions:
                if not p.is_open and p.closed_at and \
                   not getattr(p, "_reported_to_breaker", False):
                    pnl = min(0.0, p.realized_pnl) if guess else p.realized_pnl
                    self.breaker.record_trade(pnl, timestamp=now, confirmed=not guess)
                    p._reported_to_breaker = True
                    actions.append(f"Recorded PnL ${pnl:.2f} to breaker")

    def apply_pnl_corrections(self, actions: Optional[list] = None) -> None:
        """Pass the PnL audit's corrections to the breaker, each exactly once.

        Every one, not only a changed sign: a larger loss also counts towards the
        daily limit. Off: `safety.breaker_backcorrect_consecutive`.
        """
        corrections = getattr(self.order_manager, "_last_pnl_corrections", None)
        if not isinstance(corrections, list) or not corrections:
            return
        apply = self.config.get("safety", {}).get("breaker_backcorrect_consecutive", False)
        with self.breaker.lock:
            while corrections:
                # Removed first: a correction that raises must not be applied twice.
                trade_id, old_pnl, new_pnl = corrections.pop(0)
                if apply:
                    self.breaker.record_trade_correction(old_pnl, new_pnl, trade_id=trade_id)
                    if actions is not None:
                        actions.append(f"Breaker corrected PnL ${old_pnl:.2f}→${new_pnl:.2f}")
            if apply:
                self._persist_state()

    def _book_exchange_close(self, exchange_pos, logical) -> None:
        """Book a closed logical position with the PnL of its exchange close, once."""
        with self.breaker.lock:
            if getattr(exchange_pos, "_reported_to_breaker", False) is not True:
                self.breaker.record_trade(
                    exchange_pos.pnl_usdt,
                    trade_id=exchange_pos.order_id
                    or f"{exchange_pos.symbol}-{exchange_pos.opened_at}",
                    confirmed=getattr(exchange_pos, "pnl_unconfirmed", False) is not True)
            logical._reported_to_breaker = exchange_pos._reported_to_breaker = True
            self._persist_state()

    def _book_close_during_entry(self, exchange_pos, logical) -> None:
        """Book an operator close that came before the logical position existed.

        The close event found nothing to close then, and no later reconcile() sees
        the position. Same lock and flags as the event, so only one of them books.
        """
        closed_at = getattr(exchange_pos, "closed_at", None)
        if logical is None or not (isinstance(closed_at, str) and closed_at):
            return
        with self.breaker.lock:
            if getattr(exchange_pos, "_reported_to_breaker", False) is True or not logical.is_open:
                return
            self.lifecycle.close_position(
                logical, exchange_pos.exit_price, exchange_pos.exit_reason)
            self._journal_record_exit(
                logical, exchange_pos.exit_price, exchange_pos.exit_reason)
            self._book_exchange_close(exchange_pos, logical)

    def _maybe_alert_hold_age(self, pos) -> None:
        """Log one HOLD_AGE warning per `safety.hold_alert_hours` a position stays
        open (operator 2026-11-08, after the 36 h force close was removed).
        Information only — the alerter forwards it to Telegram; nothing closes.
        """
        try:
            every = float((self.config.get("safety") or {}).get("hold_alert_hours") or 0)
            if every <= 0:
                return
            age = self.pos_guard.position_age_hours(pos)
            if age is None or age < every:
                return
            bucket = int(age // every)
            if bucket <= getattr(pos, "_hold_alert_bucket", 0):
                return
            pos._hold_alert_bucket = bucket
            entry = float(getattr(pos, "avg_entry_price", 0.0) or 0.0)
            log.warning(
                f"⏳ HOLD_AGE {pos.symbol} {pos.direction} open {age:.1f}h bucket={bucket} | "
                f"entry={entry:.4f} sl={float(pos.sl):.4f} | id={pos.id} "
                f"(bilgi; otomatik kapatma yok)"
            )
        except Exception as e:  # visibility must never break a cycle
            log.debug(f"hold-age alert skipped: {e}")

    def _place_v2_entry_order(
        self,
        cand,
        current_price: float,
        entry_price: float,
        df_entry=None,
    ):
        """Place entry order for a CONFIRMED SetupCandidate.

        Per spec §5: computes SL via calc_sl, TP via calc_tp_targets,
        size via risk.calc_position_size with v1-parity args (leverage +
        max_notional_pct), explicit pos_guard.can_open_position and
        breaker gates, then OrderManager.open_position.

        Safety gates (full parity with v1 signals.py path):
        - order_manager is None → skip (test/paper mode)
        - stale_data / watch_only / balance_unavailable → enforced UPSTREAM:
          run_cycle passes them as entry_block_reasons and
          _advance_setup_state_tick never calls this method while any is set.
          (v1's regime gate is NOT applied to v2 — pending operator decision.)
        - breaker.check.can_trade is False → skip (HALTED/TRIPPED)
        - pos_guard.can_open_position is False → skip (notional / exposure /
          holding-hours / pyramid / SL ATR distance / max-open / opposite-direction)
        - pos_guard.is_new_entry_allowed is False → skip (pause guard)
        - dry_run enforced inside OrderManager.open_position
        - mainnet_guard enforced inside BinanceClient
        - SLTooFarError / InsufficientTPDistanceError from calculators → setup rejected
        - size <= 0 → skip

        Returns the new Position (or None on rejection).

        DELIBERATE SIMPLIFICATIONS for PR #S3c-2 (follow-up PRs):
        - ATR proxy: max(entry*0.01, zone_width). Real ATR threading is
          follow-up. Effect: larger ATR → wider SL (not safer for trader,
          but harder for setup to be accepted via max_sl_atr clamp).
        - Empty htf_swings/htf_fvgs/eq_levels → RR_PROJECTION TP fallback.
          Real HTF data threading is follow-up.
        - Reverse-on-profit branch (v1 has it) NOT replicated here;
          opposite-direction setups will be rejected by pos_guard like v1.
        """

        # Symbol whitelist gate (PR #S6): only fire for symbols explicitly
        # opted-in via engine.smc_v2_symbols. ["*"] = all; [] (default) = none.
        # First gate so non-whitelisted symbols don't incur cost of breaker /
        # tp_calc / sizing. v2 candidate state machine still runs upstream
        # (consumes the setup); only execution is gated.
        engine_cfg = self.config.get("engine", {})
        whitelist_raw = engine_cfg.get("smc_v2_symbols", [])
        # Defensive: tolerate operator YAML typo (string instead of list) by
        # rejecting non-list values. Per risk-ops review feedback — substring
        # `in` semantics on a string would otherwise produce surprise matches.
        if not isinstance(whitelist_raw, list):
            log.warning(
                f"[v2 reject] {cand.symbol}: engine.smc_v2_symbols must be a list, "
                f"got {type(whitelist_raw).__name__}={whitelist_raw!r}"
            )
            return None
        # H2: a literal "*" wildcard may enable SHADOW logging across all symbols
        # (rollout observation), but it must NOT place a LIVE order — live v2
        # requires an EXPLICIT per-symbol whitelist AND shadow:false as two
        # independent conditions. (smc_v2_shadow default True = fail-closed.)
        shadow_on = bool(engine_cfg.get("smc_v2_shadow", True))
        if "*" in whitelist_raw and not shadow_on:
            log.warning(
                f"[v2 reject] {cand.symbol}: wildcard '*' whitelist not allowed for "
                f"LIVE execution; require explicit per-symbol smc_v2_symbols + smc_v2_shadow:false"
            )
            return None
        if "*" not in whitelist_raw and cand.symbol not in whitelist_raw:
            log.info(f"[v2 reject] {cand.symbol}: not in smc_v2_symbols whitelist")
            return None

        # Breaker gate (MUST match v1 — breaker.HALTED must block v2 too)
        try:
            # sim-time in backtest (set by run_cycle); None = wall clock in live
            breaker_status = self.breaker.check(now=getattr(self, "_cycle_now", None))
            if not breaker_status.can_trade:
                log.info(f"[v2 reject] {cand.symbol}: breaker {breaker_status.state.value}")
                return None
        except Exception as e:
            log.warning(f"[v2 reject] {cand.symbol}: breaker check failed ({e})")
            return None

        from engine.smc_v2.sl_calc import calc_sl
        from engine.smc_v2.tp_calc import calc_tp_targets
        from engine.smc_v2.exceptions import SLTooFarError, InsufficientTPDistanceError
        from engine.smc_v2.atr import wilder_atr
        from types import SimpleNamespace

        safety_cfg = self.config.get("safety", {})
        risk_cfg = self.config.get("risk", {})
        exchange_cfg = self.config.get("exchange", {})

        # ATR proxy — see DELIBERATE SIMPLIFICATIONS in docstring.
        # BT-21 (2026-07-26): the 1% floor is a MID-timeframe number. On the
        # scalp bot (5m entry, safety.max_holding_hours=4) real ATR(5m) on the
        # majors is ~0.05-0.15% of price, so this floor inflates the ATR proxy
        # by roughly an order of magnitude, and every downstream distance with
        # it: SL buffer = sl_atr_buffer*ATR, min/max SL clamp = min/max_sl_atr
        # *ATR, then TP1 = min_rr*risk and TP2 = fib_ext*risk. Measured chain on
        # report 90143864: median SL 2.332% -> TP1 2.232% -> TP2 5.925%, while
        # the median trade's best excursion in the whole 4h window was 0.478%.
        # Now configurable; default 1.0 keeps V1/V2/V3 byte-identical until an
        # operator sets engine.v2_atr_proxy_floor_pct.
        _atr_floor_pct = float(engine_cfg.get("v2_atr_proxy_floor_pct", 1.0))
        atr_15m = max(entry_price * _atr_floor_pct / 100.0,
                      abs(cand.target_zone.high - cand.target_zone.low))

        # BT-22 (2026-07-26): use the real Wilder ATR(14) on the entry
        # timeframe -- the number sl_calc's own docstring asks for -- instead
        # of the percentage-of-price proxy computed just above.
        #
        # EVIDENCE. 694 live orders (state_1k/trade_journal.jsonl,
        # 2026-05-15 13:23 .. 2026-06-01 13:55). 336 of them closed with
        # usable geometry AND a resolvable ATR. For each one the symbol's real
        # Wilder ATR(14) was read off the last CLOSED 15m bar before entry
        # (cache/ohlcv/<sym>/15m.parquet) and the stop the bot actually placed
        # was expressed in those real ATR units -- per trade, per bar, not a
        # portfolio average:
        #
        #   sl_atr    n    win%    sum_pnl    avg_pnl
        #    0-2     54   100.0    +218.20     +4.041
        #    2-4    113    87.6    +326.65     +2.891
        #    4-5     56    66.1     +50.81     +0.907
        #    5-6     36    33.3     -37.65     -1.046
        #    6-8     37    35.1     -47.64     -1.288
        #    8-12    32    28.1     -67.51     -2.110
        #     >12     8     0.0     -39.12     -4.890
        #
        # Monotone in win% and avg_pnl, with the sign flip landing between the
        # 4-5 and 5-6 buckets. Distribution: median 4.02 ATR, p75 5.72, p90
        # 8.29, max 16.69 -- i.e. the bot routinely placed stops 8-17 real ATRs
        # away, which is the operator's complaint stated numerically.
        #
        # The operator's EXISTING safety.max_sl_atr: 5.0 is therefore already
        # the right ceiling; it simply never binds, because it is multiplied by
        # the proxy above. Over this same window the real 15m ATR(14) median is
        # 0.305% of price trade-weighted (0.346% unweighted across the 11
        # symbols), so 5 real ATRs is ~1.5-1.7% of price -- while 5 x the 1%
        # proxy is 5% of price. This introduces no new tuning constant; it
        # makes max_sl_atr mean what it already says.
        #
        # CONSEQUENCE THE OPERATOR MUST EXPECT: calc_sl raises SLTooFarError
        # whenever stop_dist > max_sl_atr * atr, so a correct (smaller) ATR
        # REJECTS setups that previously traded. Replaying the cap over the
        # same 336 trades -- max_sl_atr 5.0 is the argmax, not a fitted value:
        #
        #   cap   kept  dropped  kept_pnl  kept_win%  dropped_pnl
        #   3.0    113      223   +399.41       96.5        +4.33
        #   4.0    167      169   +544.85       91.6      -141.11
        #   5.0    223      113   +595.66       85.2      -191.92
        #   6.0    259       77   +558.01       78.0      -154.27
        #   8.0    296       40   +510.37       72.6      -106.63
        #   none   336        0   +403.74       66.7         0.00
        #
        # +403.74 -> +595.66 USDT (+47.5%) and win 66.7% -> 85.2%, on 33.6%
        # FEWER entries. A third fewer trades is the intended outcome, not a
        # regression.
        #
        # SCOPE CAVEAT, stated because it bounds the claim: both the v1 and the
        # v2 entry paths run live on config.phase2_1k.yaml, and
        # _journal_record_entry is shared by both and hardcodes timeframe,
        # htf_bias, confluence_score and intent_label_entry to empty. The
        # journal cannot attribute a trade to a path. Read the table as "this
        # bot", not "this code path". The v1 side has its own lever for the
        # same defect -- safety.reject_wide_sl, which turns position_guard's
        # existing wide-SL warning into a reject and needs no code change.
        #
        # NOT floored by zone_width on purpose. Doing so would re-inflate the
        # ATR exactly on the wide-zone setups this is meant to reject, and it
        # is unnecessary for stop placement: calc_sl anchors the stop at
        # min(zone.low, htf_swing_anchor) - buffer, so the stop is already
        # outside the zone by construction whatever the ATR.
        #
        # OPT-IN. Default False. Enabled 2026-07-26 (operator approval) in
        # configs/config.phase2_1k.yaml only -- the 15m mid bot. It stays
        # absent, and therefore OFF, in the long and scalp configs, so those
        # deployments remain byte-identical. Turning it off again is a
        # one-line config revert; no code change is involved.
        if bool(engine_cfg.get("v2_use_real_atr", False)):
            _real_atr = wilder_atr(df_entry, period=14)
            if _real_atr is not None:
                atr_15m = _real_atr
            else:
                # wilder_atr returns None only when it cannot answer honestly
                # (no frame, <15 bars, non-finite OHLC). Keep the proxy rather
                # than blocking the trade: falling back is the pre-BT-22
                # behaviour, which is a known quantity.
                log.warning(
                    f"[v2 atr] {cand.symbol}: v2_use_real_atr is ON but real "
                    f"ATR(14) is unavailable (df_entry="
                    f"{'None' if df_entry is None else str(len(df_entry)) + ' bars'}"
                    f"); falling back to proxy {atr_15m:.8f}"
                )

        try:
            sl = calc_sl(
                direction=cand.direction,
                entry_price=entry_price,
                zone=cand.target_zone,
                htf_swing_anchor=cand.htf_swing_anchor,
                atr_15m=atr_15m,
                config=SimpleNamespace(
                    # BT-20 (2026-07-26): all three live configs declare
                    # sl_atr_buffer under `risk:`, never under `safety:`, so
                    # this read always missed and fell back to 0.5. V1/V2 set
                    # 0.5 anyway (no visible effect); V3 set 0.3 ("makas
                    # daraltildi", 2026-07-06) and that change NEVER took
                    # effect on the live v2 path. safety: still wins if present
                    # so no existing deployment can shift under an operator.
                    sl_atr_buffer=safety_cfg.get(
                        "sl_atr_buffer", risk_cfg.get("sl_atr_buffer", 0.5)),
                    min_sl_atr=safety_cfg.get("min_sl_atr", 0.5),
                    max_sl_atr=safety_cfg.get("max_sl_atr", 5.0),
                ),
            )
        except SLTooFarError as e:
            log.info(f"[v2 reject] {cand.symbol}: sl_too_far ({e})")
            return None

        _lux_cfg = self.config.get("smc_v2", {}).get("luxalgo", {}) or {}
        _lux_now = None
        _lux_tp = None
        if _lux_cfg.get("enabled", False) and _lux_cfg.get("tp_mode", "luxalgo") == "luxalgo" \
                and df_entry is not None:
            from engine.smc_v2 import luxalgo as _lx
            _lux_now = _lx.analyze(df_entry, _lx.LuxConfig.from_dict(_lux_cfg))
            _lux_tp = lambda: _lx.tp_targets(  # noqa: E731
                cand.direction, entry_price, sl, _lux_now,
                float(risk_cfg.get("min_rr", 1.8)),
                wick_buffer_r=float(_lux_cfg.get("tp_wick_buffer_r", 0.0)))
        # Opt-in (default OFF): stop past the nearest liquidity pool beyond the
        # ATR-based stop. Fail-closed: no pool, or one past max_sl_atr, rejects.
        if _lux_cfg.get("enabled", False) and _lux_cfg.get("sl_beyond_liquidity") is True:
            _liq_sl = (_lx.liquidity_sl(cand.direction, sl, _lux_now)
                       if _lux_now is not None else None)
            if _liq_sl is None:
                log.info(f"[v2 reject] {cand.symbol}: no liquidity level beyond the stop")
                return None
            if abs(entry_price - _liq_sl) > safety_cfg.get("max_sl_atr", 5.0) * atr_15m:
                log.info(f"[v2 reject] {cand.symbol}: sl_too_far (liquidity sl={_liq_sl:.8g})")
                return None
            sl = _liq_sl
        try:
            tp1, tp2, tp_tags = _lux_tp() if _lux_tp is not None else calc_tp_targets(
                direction=cand.direction,
                entry_price=entry_price,
                sl_price=sl,
                htf_swings={"swing_highs": [], "swing_lows": []},
                htf_fvgs=[],
                eq_levels=[],
                config=SimpleNamespace(
                    min_rr=risk_cfg.get("min_rr", 1.8),
                    fib_ext=self.config.get("fibonacci", {}).get("ext_tp2", 1.618),
                    # Efloud notları: 2.618/1.272/4.23/1.618 — TP2 fallback'inde
                    # TP1'in ötesine düşen en yakın extension seçilir.
                    fib_ext_options=self.config.get("fibonacci", {}).get("ext_tp2_options", []),
                    # BT-19: 0.0 (default) = OFF, identical to previous behaviour.
                    max_tp_gap_r=risk_cfg.get("max_tp_gap_r", 0.0),
                ),
            )
        except InsufficientTPDistanceError as e:
            log.info(f"[v2 reject] {cand.symbol}: tp1_too_close ({e})")
            return None

        # Opt-in (default OFF): one full-size TP at the farther target.
        if _lux_cfg.get("enabled", False) and _lux_cfg.get("single_tp") is True and tp2 is not None:
            tp1, tp2 = tp2, None
            tp_tags = {"tp1_source": tp_tags.get("tp2_source"), "tp2_source": "NONE"}

        # tp2=None signals single-target mode (spec §4.2). Lifecycle + exchange
        # support shipped in PR #S5 / #S5.5 / #S5.6: OrderManager skips TP2
        # placement and gives TP1 full size; partial_close TP1 branch full-closes;
        # _move_sl_to_breakeven cancels orphan SL via _cancel_position_siblings.
        # PR #S6.5 removed the early rejection here. tp2=None flows through.

        # Position size — v1 parity: pass leverage + max_notional_pct
        # (calc_position_size respects both caps; ignoring them would
        # produce strictly-larger positions than v1 would on the same setup)
        try:
            leverage = exchange_cfg.get("leverage", 1)
            if self.order_manager is not None and self.order_manager.client is not None:
                balance = self.order_manager.client.get_balance()
            else:
                balance = self.breaker.current_balance
            
            if risk_cfg.get("position_size_calculation") == "fixed":
                from risk import calc_fixed_position_size
                fixed_usdt = risk_cfg.get("fixed_position_usdt", 100)
                size = calc_fixed_position_size(
                    fixed_usdt=fixed_usdt,
                    entry=entry_price,
                    leverage=leverage,
                )
            else:
                from risk import calc_position_size
                max_notional = safety_cfg.get("max_position_notional_pct")
                size = calc_position_size(
                    balance=balance,
                    risk_pct=risk_cfg.get("risk_per_trade_pct", 0.75),
                    entry=entry_price,
                    sl=sl,
                    leverage=leverage,
                    max_notional_pct=max_notional,
                )
            size = self._entry_size(cand.symbol, size)
        except (TypeError, ValueError, ZeroDivisionError, AttributeError) as e:
            log.warning(f"[v2 reject] {cand.symbol}: sizing failed ({e})")
            return None

        if size <= 0:
            log.info(f"[v2 reject] {cand.symbol}: size <= 0 ({size})")
            return None

        # Position guard (MUST match v1 — notional/exposure/holding/pyramid/
        # SL-ATR/max-open/opposite-direction enforcement)
        try:
            guard_check = self.pos_guard.can_open_position(
                balance=balance,
                entry=entry_price,
                size=size,
                sl=sl,
                atr=atr_15m,
                direction=cand.direction,
                symbol=cand.symbol,
                existing_positions=self.lifecycle.positions,
                leverage=exchange_cfg.get("leverage", 1),
            )
            if not guard_check.allowed:
                log.info(f"[v2 reject] {cand.symbol}: pos_guard ({guard_check.reason})")
                return None
        except Exception as e:
            log.warning(f"[v2 reject] {cand.symbol}: pos_guard check failed ({e})")
            return None

        # Pause guard (MUST match v1 — operator-toggled new-entry pause).
        # PositionGuard.is_new_entry_allowed needs a signal-like object with
        # `symbol`, `side`, `is_pyramid` attributes (SimpleNamespace works).
        try:
            pause_signal = SimpleNamespace(
                symbol=cand.symbol,
                side="buy" if cand.direction == "LONG" else "sell",
                is_pyramid=False,
            )
            pause_decision = self.pos_guard.is_new_entry_allowed(pause_signal)
            if not pause_decision.allowed:
                log.info(f"[v2 reject] {cand.symbol}: pause_guard (new entries paused)")
                return None
        except Exception as e:
            log.warning(f"[v2 reject] {cand.symbol}: pause check failed ({e})")
            return None

        tp2_log = f"{tp2:.4f}" if tp2 is not None else "NONE"
        log.info(
            f"[v2] {cand.direction} {cand.symbol} entry={entry_price:.4f} "
            f"sl={sl:.4f} tp1={tp1:.4f} tp2={tp2_log} size={size:.6f} "
            f"(zone={cand.target_zone.source}, tp1={tp_tags.get('tp1_source')}, "
            f"tp2={tp_tags.get('tp2_source')})"
        )

        # SMC v2 telemetry (PR #S5) — derive from candidate + tp_calc output.
        # ZoneSpec.source is "HTF_FVG" or "OTE"; map to entry_setup_source values
        # defined in spec §6 (FVG_PULLBACK / OTE_RETRACE).
        zone_source = cand.target_zone.source
        if zone_source == "HTF_FVG":
            entry_setup_source = "FVG_PULLBACK"
        elif zone_source == "OTE":
            entry_setup_source = "OTE_RETRACE"
        elif zone_source == "OB":
            entry_setup_source = "OB_RETEST"
        elif zone_source == "BB":
            entry_setup_source = "BB_RETEST"
        elif zone_source == "EQ_RETEST":
            entry_setup_source = "EQ_RETEST"
        else:
            entry_setup_source = None  # forward-compat for unknown ZoneSpec sources

        # Shadow mode gate (PR #S6): smc_v2_shadow=true → log the would-be
        # signal to logs/smc_v2_shadow.log and return None instead of placing.
        # All safety gates above still execute — operator sees rejections in
        # main log; shadow log only captures ACCEPTED-but-not-executed signals.
        if engine_cfg.get("smc_v2_shadow", True):  # H2: fail-CLOSED default — a dropped key keeps v2 in shadow
            self._log_shadow_signal(
                cand=cand, entry_price=entry_price, sl=sl, tp1=tp1, tp2=tp2,
                size=size, tp_tags=tp_tags,
                entry_setup_source=entry_setup_source,
                reason="SHADOW_MODE",
            )
            return None

        if self.order_manager is None:
            # Paper-trade / backtest mode: open position in local lifecycle state directly
            pos = self.lifecycle.open_position(
                symbol=cand.symbol,
                direction=cand.direction,
                entry_price=entry_price,
                size=size,
                sl=sl,
                tp1=tp1,
                tp2=tp2,
            )
            log.info(f"✅ [v2 paper] [{cand.symbol}] Opened {cand.direction} @ {entry_price:.4f} "
                     f"size={size:.6f} SL={sl:.4f} TP1={tp1:.4f} TP2={tp2_log}")
        else:
            # C7: the live-price re-validation for the v2 CONFIRMED→order path is the
            # OrderManager entry-drift guard inside open_position — it re-reads the
            # live price and rejects if it has drifted past max_entry_drift_pct from
            # this confirmed `entry` (or is already past TP1). Combined with C1
            # (closed-bar confirmation), the v2 entry cannot repaint into a
            # stale-price order. See test_entry_order_placement TestV2EntryDriftGuard.
            pos = self.order_manager.open_position(
                symbol=cand.symbol,
                direction=cand.direction,
                size=size,
                entry=entry_price,
                sl=sl,
                tp1=tp1,
                tp2=tp2,
                entry_setup_source=entry_setup_source,
                tp1_target_type=tp_tags.get("tp1_source"),
                tp2_target_type=tp_tags.get("tp2_source"),
                bars_to_pullback=cand.bars_waited,
                atr_value=float(atr_15m),
            )

        if pos is not None:
            # F2 (2026-07-11 spec): canlı v2 open'ını lifecycle'a v1 pattern'iyle
            # (bkz. v1 yolu ~satır 1595) mirror et. pos_guard duplicate/exposure/
            # max-open kontrolleri ve STEP 5 breaker PnL raporlaması
            # lifecycle.positions'ı okur — mirror olmadan canlı v2 pozisyonları
            # tüm portföy guard'larına ve breaker'a görünmez kalıyordu.
            # (order_manager None = paper dalı zaten lifecycle'a açtı → çift kayıt yok.)
            logical = None
            if self.order_manager is not None:
                logical = self.lifecycle.open_position(
                    cand.symbol, cand.direction, entry_price, size,
                    sl, tp1, tp2,
                    entry_setup_source=entry_setup_source,
                    tp1_target_type=tp_tags.get("tp1_source"),
                    tp2_target_type=tp_tags.get("tp2_source"),
                    bars_to_pullback=cand.bars_waited,
                )
            # Plumb telemetry for V2 entry
            z_mid = 0.0
            if getattr(cand, "target_zone", None):
                z_mid = (cand.target_zone.low + cand.target_zone.high) / 2.0

            ts_sig = None
            if getattr(cand, "trigger_bar_ts", None):
                try:
                    ts_sig = datetime.fromtimestamp(cand.trigger_bar_ts / 1000, tz=timezone.utc).isoformat()
                except Exception:
                    pass

            act_fill = getattr(pos, "avg_entry_price", None)
            if act_fill is None:
                act_fill = getattr(pos, "entry", entry_price)


            self._journal_record_entry(
                pos,
                agent_review=None,
                signal_entry_price=entry_price,
                actual_fill_price=act_fill,
                zone_mid=z_mid,
                ts_signal=ts_sig,
                ts_fill=pos.opened_at,
            )
            self._book_close_during_entry(pos, logical)

            rr = abs(tp1 - entry_price) / abs(entry_price - sl) if entry_price != sl else 0.0
            size_notional_pct = (size * entry_price) / balance * 100.0 if balance > 0 else 0.0
            self._run_agent_review_async(
                pos=pos,
                confluence=cand.confluence_score,
                htf_bias=cand.htf_bias,
                df_htf=None,
                adx=0.0,
                rr=rr,
                size_notional_pct=size_notional_pct,
            )

        return pos

    def _log_shadow_signal(self, *, cand, entry_price, sl, tp1, tp2, size,
                            tp_tags, entry_setup_source, reason: str) -> None:
        """Append one JSON line to logs/smc_v2_shadow.log (PR #S6).

        Best-effort: I/O failures logged at WARNING but never raised — must
        not affect tick loop or order flow.
        """
        log_dir = Path("logs")
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            log.warning(f"[shadow] could not create logs/ dir: {e}")
            return
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "symbol": cand.symbol,
            "direction": cand.direction,
            "entry": float(entry_price),
            "sl": float(sl),
            "tp1": float(tp1),
            "tp2": float(tp2) if tp2 is not None else None,
            "size": float(size),
            "entry_setup_source": entry_setup_source,
            "tp1_target_type": tp_tags.get("tp1_source"),
            "tp2_target_type": tp_tags.get("tp2_source"),
            "bars_to_pullback": int(cand.bars_waited),
            "confluence_score": int(cand.confluence_score),
            "would_execute": False,
            "reason": reason,
        }
        try:
            with (log_dir / "smc_v2_shadow.log").open("a", encoding="utf-8") as f:
                f.write(json.dumps(payload) + "\n")
        except OSError as e:
            log.warning(f"[shadow] write failed: {e}")

    @staticmethod
    def _build_safety_section(breaker, regime, stale, warnings) -> str:
        lines = ["## Güvenlik Durumu", ""]

        state_icon = {"OPEN": "🟢", "TRIPPED": "🟡", "HALTED": "🔴"}.get(
            breaker.state.value, "⚪"
        )
        lines.append(f"- Circuit Breaker: {state_icon} **{breaker.state.value}**")
        if breaker.reason:
            lines.append(f"  - Reason: {breaker.reason}")
        if breaker.metrics:
            for k, v in breaker.metrics.items():
                lines.append(f"  - {k}: {v}")

        regime_icon = {
            "TRENDING": "📈", "RANGING": "↔️", "VOLATILE": "⚡",
            "REVERSAL": "🔄", "LOW_LIQUIDITY": "💧", "UNKNOWN": "❓"
        }.get(regime.regime, "•")
        lines.append(f"- Market Regime: {regime_icon} **{regime.regime}** "
                     f"({regime.confidence}% confidence)")
        lines.append(f"  - ADX: {regime.adx:.1f} | BBW: {regime.bb_width:.2f} | "
                     f"ATR: {regime.atr_ratio:.1f}x")

        if stale:
            lines.append("- ⚠️ **Stale data detected — analysis only**")

        if warnings:
            lines.append("- Warnings:")
            for w in warnings[:5]:
                lines.append(f"  - {w}")

        lines.append("")
        return "\n".join(lines)
