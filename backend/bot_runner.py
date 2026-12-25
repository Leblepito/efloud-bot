"""Async bot worker — wraps the synchronous SafeOrchestrator cycle in asyncio.

Runs in the SAME process as FastAPI app (single-process Railway deployment).
On startup: loads config + creates SafeOrchestrator + BinanceClient + OrderManager.
Loop: every check_interval_sec, run reconcile() + run_cycle() in a thread executor
(ccxt is sync). Publishes events to events.bus for WebSocket clients.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Optional

import yaml

from backend.audit.journal import AuditEngine
from backend.db import db
from backend.events import bus
from backend.notifications import TelegramNotifier
from engine import SafeOrchestrator
from engine.instance_manager import InstanceManager
from utils.logging import log_event
from engine.journal import TradeJournal
from engine.notifications import NotificationManager
from engine.notifications.telegram_notifier import CustomerChannelNotifier
from engine.content_jobs import ContentJobEmitter
from engine.permissions import PermissionManager
from engine.safety import MainnetGuard, OrphanProtector, load_orphan_protection_config
from engine.universe import SymbolUniverse
from exchange import BinanceClient, OrderManager, Position, _timeframe_ms
from main import resolve_credentials, validate_config
from engine.ai.kronos import run_kronos_prediction, synthesize_signal_with_kronos
from engine.agents.llm import make_llm_client

log = logging.getLogger("efloud.runner")

# SafeOrchestrator closes and reports the logical position itself for these.
_ORCHESTRATOR_BOOKED_REASONS = ("MAX_HOLD", "REVERSE")

# F3.6: must resolve to a real file. The previous default pointed at a micro
# config under the configs/ root that does not exist there (the file lives under
# configs/archive/), so an unset EFLOUD_CONFIG_PATH made start() silently refuse
# with "config not found". Default to the documented production config that
# deploy/.env.production actually sets. Prod always sets EFLOUD_CONFIG_PATH
# explicitly + AUTOSTART=0, so this is a fallback, not an auto-trade trigger.
CONFIG_PATH_DEFAULT = "configs/config.phase2_1k.yaml"


def _enforce_margin_setup(client, tradeable, margin_mode, leverage, hedge_mode):
    """Apply margin mode + leverage per symbol, then position mode globally.

    Returns (ok, error_message). PR A: margin-mode failure is FATAL (returns
    False) — ISOLATED must be a real guarantee, not best-effort. set_margin_mode
    already treats the benign -4046 'no need to change' as success internally, so
    a raised exception here is a genuine failure that must abort startup rather
    than silently run half-crossed. Leverage failure is non-fatal (set_leverage
    swallows internally). Position-mode failure aborts (pre-existing behavior).
    """
    for sym in tradeable:
        try:
            # set_margin_mode returns False on a genuine failure (it only RAISES
            # on the unexpected). It treats benign -4046 'no need to change' as
            # True internally, so a False here is a real ISOLATED-apply failure
            # that must abort — not just a swallowed exception.
            if not client.set_margin_mode(sym, margin_mode):
                return False, f"Margin mode setup failed for {sym} (set_margin_mode returned False)"
        except Exception as e:
            return False, f"Margin mode setup failed for {sym}: {e}"
        try:
            client.set_leverage(sym, leverage)
        except Exception as e:
            log.warning(f"Leverage setup warning for {sym}: {e}")
    try:
        if not client.set_position_mode(dual_side=hedge_mode):
            return False, (
                "Position mode setup failed! Binance rejected the change. "
                "Ensure NO open positions and NO open orders on the entire "
                "Futures account, then restart."
            )
    except Exception as e:
        return False, f"Position mode setup failed with exception: {e}"
    return True, ""


class BotRunner:
    def __init__(self) -> None:
        self.task: Optional[asyncio.Task] = None
        self.sentiment_task: Optional[asyncio.Task] = None
        self.loop: Optional[asyncio.AbstractEventLoop] = None  # captured at startup for cross-thread DB writes
        self.cfg: dict = {}
        self.client: Optional[BinanceClient] = None
        self.orch: Optional[SafeOrchestrator] = None
        self.order_mgr: Optional[OrderManager] = None
        self.universe: Optional[SymbolUniverse] = None
        # Telegram notifier — env-gated, no-op when EFLOUD_TELEGRAM_TOKEN/
        # CHAT_ID are not set. Constructed once at runner init so that
        # subsequent env edits don't change behavior mid-run (predictable).
        self.notifier: TelegramNotifier = TelegramNotifier()
        # Community (customer) channel — per-trade posts, default OFF
        # (EFLOUD_CUSTOMER_TG_TRADES). Customer-safe payload, never raises.
        self.community: CustomerChannelNotifier = CustomerChannelNotifier()
        # Audit engine — scores closed trades; uses backend.db pool when ready.
        # Lazy-bound to db.pool in start() because pool is created in main.py
        # before BotRunner.start(). Always-present sentinel so downstream code
        # never has None-check on the attr; the engine itself no-ops on None pool.
        self.audit_engine: AuditEngine = AuditEngine(pool=None)
        self.cycle_count = 0
        self.last_cycle_at: Optional[str] = None
        self.last_cycle_duration_ms: int = 0
        self.running = False
        self.stopped = False
        # stop() cannot end a scan that is running in a pool thread; start() waits
        # for it, so that two runs never share the exchange and the state files.
        self._run_id = 0                    # stop() moves it on
        self._working: set = set()          # threads running _run_tracked()
        self.old_work_wait_sec = 60.0
        self._stopping = 0                  # stop() calls that have not returned
        self._start_wanted = False          # the latest of start() and stop() wins
        self._reconcile_task: Optional[asyncio.Task] = None
        self.reconcile_wait_sec = 5.0       # how long stop() waits for it
        self.last_error: Optional[str] = None
        self.pubsub_task: Optional[asyncio.Task] = None  # Phase 3.1 Pub/Sub consumer

        # ── Kronos advisory layer (default-OFF, additive, advisory-only) ──────
        # All state initialised inert so the bot behaves EXACTLY as if the
        # feature were absent until an operator sets `kronos.enabled: true`.
        # The confidence/commentary produced here NEVER feeds trade, sizing,
        # SL/TP or the confluence gate — it is render/Telegram only.
        self._kronos_cfg: dict = {}
        self._kronos_enabled: bool = False
        self._kronos_run_on: set = set()          # subset of {"trade_open","readonly"}
        self._kronos_available: bool = True        # flipped False by the prewarm gate on failure
        self._kronos_executor: Optional[concurrent.futures.ThreadPoolExecutor] = None
        self._kronos_sem: Optional[asyncio.Semaphore] = None
        self._kronos_last_run: dict = {}           # (symbol,direction,bar_bucket) -> ts
        self._kronos_inflight: set = set()         # (symbol,direction,bar_bucket) in-flight
        self._kronos_cache = None                  # SentimentCache, lazily built when enabled

        # Healthz / crash-loop runtime state (Aşama 2 Step 2)
        from engine.safety.runtime_state import RuntimeState
        state_dir = (
            self.cfg.get("operation", {}).get("state_dir") if self.cfg else None
        ) or os.environ.get("EFLOUD_STATE_DIR", "./state")
        self.runtime_state = RuntimeState(state_dir=state_dir)
        self.last_scan_candle_ts = 0  # Track last scanned candle timestamp
        self.ws_stream = None  # T-20261104-11: opsiyonel kline WS (yalnız gölge/parite)
        self.touch_task = None  # T-20261104-12: intrabar fitil/temas döngüsü
        self._ws_wake = None
        self._ws_loop = None

    # ─────────────────────────────────────────────────────────────
    # Lifecycle
    # ─────────────────────────────────────────────────────────────

    async def start(self) -> None:
        # B-6 fix (2026-07-17): TOCTOU guard — `running` yalnız startup SONUNDA
        # set edilir ve gövdede await'ler vardır; eşzamanlı iki /api/bot/start
        # (çift tıklama) ikisi de idempotency kontrolünü geçip ÇİFT
        # _run_loop/_run_sentiment_loop task seti başlatabiliyordu → aynı
        # exchange close'u iki reconcile thread'i görür → çift _record_close →
        # breaker'a tek SL kaybı İKİ kez sayılır. Bayrak ilk await'ten ÖNCE
        # (atomik, asyncio kooperatif) set edilir; ikinci çağrı sessiz döner.
        self._start_wanted = True
        if getattr(self, "_starting", False):
            log.info("start() ignored — start already in progress")
            return
        self._starting = True
        try:
            # A restart that lands in the last awaits of a start only stops it:
            # its own start() is ignored above, so this one has to run again.
            while await self._start_impl():
                if not self._start_wanted:
                    self.last_error = "Start cancelled — Stop was pressed during startup"
                    log.warning(self.last_error)
                    break
        except Exception as e:
            # Type only: exchange errors can carry the signed request.
            self.last_error = f"Start failed: {type(e).__name__} (details in the log)"
            if self._start_wanted:
                self._alert_not_started()
            raise
        else:
            if self.last_error and self._start_wanted and not (self.running and not self.stopped):
                self._alert_not_started()
        finally:
            self._starting = False

    def _alert_not_started(self) -> None:
        """healthz counts a failed start as a deliberate stop, so nothing else alerts."""
        # Markdown characters: an unpaired one makes Telegram reject the message.
        reason = re.sub(r"[_*`\[]", " ", str(self.last_error))
        # Not awaited: Telegram can take seconds.
        asyncio.get_running_loop().run_in_executor(
            None, self.notifier.send, f"⛔ Bot not started: {reason}")

    async def _start_impl(self) -> bool:
        """Returns True only if a stop() interrupted it after its first await."""
        # Aşama 2 Step 3: crash-loop suspension guard.
        # If recent crashes have crossed the threshold, do NOT spin up the
        # trading task. The FastAPI app stays alive so /healthz can return
        # status:"suspended", which Step 4's alerter and Step 5's daily-report
        # turn into a CRITICAL escalation. Operator intervenes manually
        # (see docs/runbooks/crash-loop-recovery.md).
        if self.runtime_state.is_in_crash_loop():
            log.critical(
                "⛔ CRASH LOOP DETECTED: %s crashes in last %s min — trading loop SUSPENDED. "
                "See docs/runbooks/crash-loop-recovery.md to recover.",
                self.runtime_state.snapshot()["crash_count"],
                30,
            )
            self.last_error = None  # the alerter reports it from healthz
            return False  # Bot stays alive (FastAPI + healthz); no trading task created.

        # Idempotent: zaten running iken tekrar çağrılırsa hiçbir şey yapma
        if self.running and not self.stopped:
            log.info("start() ignored — runner already running")
            return False

        self.last_error = None
        if not await self._old_work_done():
            self.last_error = ("Previous run is still running (scan or entry) — "
                               "bot not started, press Start again")
            log.error(self.last_error)
            return False
        if not self._start_wanted:
            self.last_error = "Start cancelled — Stop was pressed while it was waiting"
            log.warning(self.last_error)
            return False

        # Yeni başlatma denemesi → stop flag temizle
        self.stopped = False

        cfg_path = os.environ.get("EFLOUD_CONFIG_PATH", CONFIG_PATH_DEFAULT)
        log.info(f"Loading config: {cfg_path}")

        if not Path(cfg_path).exists():
            msg = f"Config not found: {cfg_path}"
            log.error(f"{msg} — bot will not start")
            self.last_error = msg
            return False

        self.cfg = yaml.safe_load(Path(cfg_path).read_text(encoding="utf-8"))
        # Resolve trade-horizon profile in place (parity with main.load_config) —
        # daemon path must not silently read a stale/unresolved timeframe chain.
        from data.timeframes import resolve_timeframes
        try:
            resolve_timeframes(self.cfg)
        except ValueError as e:
            log.error(f"⛔ Timeframe profile resolution failed: {e}")
            self.last_error = f"Timeframe profile resolution failed: {e}"
            return False

        try:
            validate_config(self.cfg)
        except ValueError as e:
            log.error(f"⛔ Config validation failed: {e}")
            self.last_error = f"Config validation failed: {e}"
            return False

        # ── Kronos advisory layer init (default-OFF) ─────────────────────────
        # Read the `kronos:` block and build the bounded concurrency primitives.
        # Absent block OR enabled:false → fully inert (no executor, no wiring,
        # no subprocess, no LLM call, no Telegram). This is the master kill switch.
        self._init_kronos()

        # Mainnet Guard (non-interactive in worker mode)
        if not MainnetGuard.check(
            testnet=self.cfg["exchange"]["testnet"],
            dry_run=self.cfg["operation"]["dry_run"],
            interactive=False,
        ):
            log.error("Mainnet guard blocked startup")
            self.last_error = "Mainnet guard blocked startup (set EFLOUD_ALLOW_MAINNET=1)"
            return False

        api_key, api_secret = resolve_credentials(self.cfg)
        if not self.cfg["operation"]["dry_run"] and (not api_key or not api_secret):
            log.error("Live mode requires BINANCE_API_KEY and BINANCE_API_SECRET")
            self.last_error = "Live mode requires BINANCE_API_KEY and BINANCE_API_SECRET"
            return False

        ex_cfg = self.cfg["exchange"]
        self.client = BinanceClient(
            api_key=api_key, api_secret=api_secret,
            testnet=ex_cfg["testnet"], market_type=ex_cfg["market_type"],
        )

        self.universe = SymbolUniverse(self.cfg, client=self.client)
        symbols = self.universe.resolve(force_refresh=True)
        log.info(f"📡 Watchlist ({len(symbols)}): {', '.join(symbols)}")

        # Permission detection (live mode only)
        permission_mgr = None
        if api_key and not self.cfg["operation"].get("dry_run", True):
            try:
                permission_mgr = PermissionManager(self.client)
                ex = ex_cfg
                est_pos = self.cfg["safety"].get("starting_balance", 1000) * \
                          (self.cfg["safety"].get("max_position_notional_pct", 3.0) / 100) * \
                          ex.get("leverage", 3)
                permission_mgr.detect_all(symbols, estimated_notional=est_pos)
            except Exception as e:
                log.warning(f"Permission detection failed: {e}")

        # Leverage + margin mode setup (PR A: margin failure now aborts startup)
        if ex_cfg["market_type"] == "futures" and api_key and not self.cfg["operation"].get("dry_run", True):
            margin_mode = ex_cfg.get("margin_mode", "ISOLATED").upper()
            tradeable = (permission_mgr.get_tradeable_symbols() if permission_mgr else symbols)
            hedge_mode = ex_cfg.get("hedge_mode", False)
            ok, err = _enforce_margin_setup(
                self.client, tradeable, margin_mode,
                ex_cfg.get("leverage", 3), hedge_mode,
            )
            if not ok:
                log.error(f"⛔ {err}")
                self.last_error = err
                return False

        # Read-only signals fan out across the WHOLE universe every tick — only
        # wire the Kronos callback when the operator has explicitly opted that
        # path in (kronos.enabled AND "readonly" in kronos.run_on). Default keeps
        # it None so the heavy fan-out vector stays disabled.
        readonly_cb = (
            self._on_signal_readonly
            if (self._kronos_enabled and "readonly" in self._kronos_run_on)
            else None
        )
        notif_mgr = NotificationManager(
            channels=["log"],  # WS push üzerinden ayrıca yapılır
            content_emitter=ContentJobEmitter(
                env="mainnet" if not self.cfg["operation"].get("dry_run", True) else "testnet"
            ),
            on_signal_readonly=readonly_cb,
        )
        state_dir = self.cfg["operation"].get("state_dir", "./state")

        orphan_cfg = load_orphan_protection_config(self.cfg.get("safety", {}))
        orphan_protector = OrphanProtector(orphan_cfg, self.client)

        # Shared TradeJournal so OrderManager (TP1/TP2/SL/RECONCILED closes)
        # and SafeOrchestrator (manual force-close + entry hooks) write to
        # the same JSONL file. State volume already mounts state_dir on the
        # VPS.
        trade_journal = TradeJournal(str(Path(state_dir) / "trade_journal.jsonl"))

        # OrderManager FIRST — orchestrator'a inject edilecek.
        # state_dir same as orchestrator's so restart restores order_mgr.positions
        # (prevents duplicate SL+TP1+TP2 stacking on Binance — 2026-05-08 bug).
        self.order_mgr = OrderManager(
            self.client, dry_run=self.cfg["operation"]["dry_run"],
            on_position_change=self._on_position_change,
            state_dir=state_dir,
            orphan_protector=orphan_protector,
            trade_journal=trade_journal,
            hedge_mode=self.cfg.get("exchange", {}).get("hedge_mode", False),
            max_entry_drift_pct=self.cfg.get("safety", {}).get("max_entry_drift_pct", 0.0),
        )

        # PR C — periodic PnL audit sweep config.
        _safety = self.cfg.get("safety", {})
        self.order_mgr.enable_pnl_audit = bool(_safety.get("enable_pnl_audit", True))
        self.order_mgr.pnl_audit_every_cycles = int(_safety.get("pnl_audit_every_cycles", 20))

        # PR B — post-placement SL/TP verification config.
        self.order_mgr.enable_post_placement_verify = bool(_safety.get("enable_post_placement_verify", True))
        self.order_mgr.verify_delay_sec = float(_safety.get("verify_delay_sec", 2.5))
        self.order_mgr.verify_max_attempts = int(_safety.get("verify_max_attempts", 3))
        self.order_mgr.rollback_on_sl_failure = bool(_safety.get("rollback_on_sl_failure", True))

        # PR #S6 wiring (hotfix): instantiate SetupStateStore when smc_version=v2.
        # Inert default (smc_version=v1 or engine block absent): setup_state_store=None
        # → all v2 hooks short-circuit per PR #67 contract.
        # Without this, FastAPI mode (production) never activated v2 regardless of
        # config.yaml flags — CLI-only main.py had the wiring but bot_runner did not.
        from main import _build_setup_state_store
        setup_state_store = _build_setup_state_store(self.cfg, state_dir)
        if setup_state_store is not None:
            log.info(
                "🟢 SMC v2 active: SetupStateStore initialized (max_pending_per_symbol=%d)",
                setup_state_store.max_pending_per_symbol,
            )
        else:
            log.info("SMC v2 inert (smc_version=v1 or engine block absent)")

        self.orch = SafeOrchestrator(
            self.cfg, state_dir=state_dir,
            permission_mgr=permission_mgr, notification_mgr=notif_mgr,
            order_manager=self.order_mgr,  # ← borsaya gerçek emir göndermek için
            trade_journal=trade_journal,
            setup_state_store=setup_state_store,
            breaker_state_sink=self._mirror_breaker_to_db,  # best-effort DB mirror
        )

        # Multi-instance coordination (PR #236) - lazy registration, never blocks startup
        self.instance_mgr = InstanceManager(db, self.cfg)
        self.instance_mgr.set_event_loop(asyncio.get_running_loop())

        # Inject instance_mgr into orchestrator after creation
        self.orch.instance_mgr = self.instance_mgr

        # Start lazy registration retry in background if coordination enabled
        if self.cfg.get("INSTANCE_COORDINATION_ENABLED", False):
            self._start_instance_registration()

        # Capture the running loop so executor-thread callbacks can schedule DB writes
        self.loop = asyncio.get_running_loop()

        # DB-mirror HALT fallback: the file StateStore (restored in the
        # orchestrator ctor above) is primary. But on a box where the state
        # volume was lost (VPS rebuild, 2026-05-15), the file is gone — so if the
        # breaker came up OPEN yet the Supabase breaker_state mirror says HALTED,
        # honor the operator-acknowledged HALT instead of silently resuming.
        try:
            if self.orch.breaker.status.state.value == "OPEN":
                db_row = await db.load_breaker_state()
                if db_row and db_row.get("halted"):
                    self.orch.breaker.restore_from_db_row(db_row)
                    log.warning(
                        "⛔ Breaker restored to HALTED from DB mirror (file state "
                        "absent): %s", self.orch.breaker.status.reason,
                    )
        except Exception as e:
            log.warning(f"DB-mirror breaker fallback skipped: {e}")
        if self.stopped:
            return True                     # nothing was spawned yet

        # Bind audit engine to the live DB pool now that backend.db is connected.
        # Pool may still be None in degraded mode (no DATABASE_URL); engine no-ops.
        self.audit_engine = AuditEngine(pool=db.pool)

        self._ws_start()
        if self.ws_stream is not None and self.orch is not None \
                and self.orch.touch_entry_mode() != "off":
            self.touch_task = asyncio.create_task(self._touch_loop(), name="ws_touch_entry")
            log.info(f"👆 WS touch-entry loop started (mode={self.orch.touch_entry_mode()})")

        # Spawn the worker task
        self.task = asyncio.create_task(self._run_loop(), name="bot_runner")
        self.sentiment_task = asyncio.create_task(self._run_sentiment_loop(), name="sentiment_worker")
        self.running = True
        log.info("🚀 Bot runner started")
        bus.publish("bot_started", config_path=cfg_path)
        await db.log_audit("bot_started", {"config_path": cfg_path})
        if self.stopped:
            return True                     # stop() has cancelled the tasks above

        # Kronos prewarm — build/warm the sub-venv + model OFF the trade path so
        # the first live signal never pays the 3-7 min first-run install. Runs as
        # a detached background task; self-disables the feature on any failure.
        if self._kronos_enabled and bool(self._kronos_cfg.get("prewarm_on_start", True)):
            asyncio.create_task(self._kronos_prewarm(), name="kronos_prewarm")

        # Phase 3.1: Start Pub/Sub consumer task (graceful no-op if not configured)
        try:
            from backend.pubsub_consumer import PubSubConsumer
            self._pubsub_consumer = PubSubConsumer(
                cfg=self.cfg,
                orchestrator=self.orch,
                order_manager=self.order_mgr,
            )
            self.pubsub_task = asyncio.create_task(
                self._pubsub_consumer.run(), name="pubsub_consumer"
            )
            log.info("📡 Pub/Sub consumer task launched")
        except Exception as e:
            log.warning(f"Pub/Sub consumer failed to start (non-critical): {e}")
        return False

    async def _old_work_done(self) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.old_work_wait_sec
        while self._stopping or self._working or (
                self.order_mgr is not None and self.order_mgr.entry_running is True):
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(0.05)
        return True

    async def _in_thread(self, fn, *args, run_id: Optional[int] = None):
        """run_in_executor for trading work, visible to _old_work_done()."""
        return await asyncio.get_running_loop().run_in_executor(
            None, self._run_tracked, self._run_id if run_id is None else run_id, fn, args)

    def _run_tracked(self, run_id: int, fn, args: tuple):
        me = threading.get_ident()
        self._working.add(me)
        try:
            # After add(): start() either sees this thread or it stops here.
            if run_id != self._run_id:
                return None
            return fn(*args)
        finally:
            self._working.discard(me)

    async def stop(self) -> None:
        self._start_wanted = False
        self._stopping += 1
        try:
            await self._stop_impl()
        finally:
            self._stopping -= 1

    async def _stop_impl(self) -> None:
        self.stopped = True
        self._run_id += 1
        if self.order_mgr is not None:
            # The old thread keeps this manager; start() builds a new one.
            self.order_mgr.entry_halted = lambda: True
        # Phase 3.1: stop Pub/Sub consumer
        if self.pubsub_task and not self.pubsub_task.done():
            try:
                self._pubsub_consumer.stop()
                await asyncio.wait_for(self.pubsub_task, timeout=5.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                self.pubsub_task.cancel()
            except Exception as e:
                log.warning(f"Pub/Sub consumer stop error: {e}")
        if self.sentiment_task and not self.sentiment_task.done():
            self.sentiment_task.cancel()
            try:
                await self.sentiment_task
            except asyncio.CancelledError:
                pass
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
        if self._reconcile_task is not None and not self._reconcile_task.done():
            # Not cancelled: its closes still have to reach the breaker and the DB.
            await asyncio.wait([self._reconcile_task], timeout=self.reconcile_wait_sec)
        # Tear down the dedicated Kronos executor (no-op when feature inert).
        if self._kronos_executor is not None:
            try:
                self._kronos_executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            self._kronos_executor = None
        if self.touch_task and not self.touch_task.done():
            self.touch_task.cancel()
            try:
                await self.touch_task
            except asyncio.CancelledError:
                pass
        self.touch_task = None
        if self.ws_stream is not None:
            try:
                self.ws_stream.stop()
            except Exception as e:
                log.warning(f"ws kline stop error: {e}")
            self.ws_stream = None
        self.running = False
        log.info("🛑 Bot runner stopped")
        bus.publish("bot_stopped")
        await db.log_audit("bot_stopped", {})

    async def restart(self) -> None:
        """Stop + start sequence. Useful when config changes externally."""
        await self.stop()
        await self.start()

    # ─────────────────────────────────────────────────────────────
    # Main loop
    # ─────────────────────────────────────────────────────────────

    async def _run_loop(self) -> None:
        interval = self.cfg["operation"]["check_interval_sec"]
        log.info(f"Loop interval: {interval}s")

        loop = asyncio.get_running_loop()

        while not self.stopped:
            t0 = loop.time()
            self.cycle_count += 1
            try:
                bus.publish("cycle_start", cycle_n=self.cycle_count)
                # R-13 (2026-07-18): bus.publish yalnız WS'e gider — overseer'ın
                # rule_cycle_gap'i log DOSYASINDAN okur; yapısal satırı da yay.
                log_event(log, "cycle_start", cycle_n=self.cycle_count)

                # Reconcile first (sync ccxt — run in thread)
                if self.order_mgr and not self.cfg["operation"]["dry_run"]:
                    # Shielded: stop() cancels this loop, not the reconcile.
                    self._reconcile_task = asyncio.create_task(self._reconcile(self._run_id))
                    await asyncio.shield(self._reconcile_task)

                    # Update database for any audited P&L corrections
                    detailed_corrections = getattr(self.order_mgr, "_detailed_pnl_corrections", None)
                    if detailed_corrections:
                        for corr in list(detailed_corrections):
                            try:
                                await db.update_trade_audited_pnl(
                                    pnl_usdt=corr["new_pnl"],
                                    order_id=corr.get("order_id"),
                                    trace_id=corr.get("trace_id"),
                                    symbol=corr.get("symbol")
                                )
                                log.info(
                                    f"DB PnL corrected for {corr.get('symbol')} "
                                    f"({corr.get('order_id') or corr.get('trace_id')}): "
                                    f"est={corr.get('old_pnl'):.4f} → exchange={corr.get('new_pnl'):.4f}"
                                )
                            except Exception as db_err:
                                log.warning(f"Failed to persist audited PnL correction: {db_err}")
                        detailed_corrections.clear()

                # Multi-instance heartbeat and dead instance reaping (PR #236)
                await self.instance_mgr.heartbeat()
                reaped = await db.reap_dead_instances()
                if reaped > 0:
                    log.info(f"Reaped {reaped} dead instances")

                # Run scan cycle
                await self._in_thread(self._scan_universe)

                duration_ms = int((loop.time() - t0) * 1000)
                self.last_cycle_duration_ms = duration_ms
                self.last_cycle_at = self._now_iso()
                self.runtime_state.update_loop_tick()        # NEW — Aşama 2 Step 2
                bus.publish(
                    "cycle_end",
                    cycle_n=self.cycle_count,
                    duration_ms=duration_ms,
                    open_positions=len(self.order_mgr.positions) if self.order_mgr else 0,
                )

            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.error(f"Cycle error: {e}", exc_info=True)
                bus.publish("error", message=str(e))
                self.runtime_state.set_fatal_exception()    # NEW — sticky flag for healthz

            # Sleep until next cycle (cancellable)
            elapsed = loop.time() - t0
            sleep_for = max(0.0, interval - elapsed)
            try:
                await self._sleep_or_ws_close(sleep_for)
            except asyncio.CancelledError:
                raise

    async def _reconcile(self, run_id: int) -> None:
        """run_id comes from the loop: a stop() can land before this task first runs."""
        closed = await self._in_thread(self._reconcile_and_book, run_id=run_id)
        self.runtime_state.update_exchange_ping()    # exchange is reachable
        await self._persist_closes(closed or [])

    def _reconcile_and_book(self) -> list:
        """Book in the reconcile thread, which ends even if the event loop does not wait."""
        closed = self.order_mgr.reconcile()
        for pos in closed:
            self._sync_reconciled_close_to_logical(pos)
        # Here, not in the scan: that runs once per candle and the next audit
        # sweep would drop what it had not picked up.
        try:
            self.orch.apply_pnl_corrections()
        except Exception:       # the closes above must still reach the DB
            log.exception("Passing PnL corrections to the breaker failed")
        return closed

    async def _sleep_or_ws_close(self, timeout: float) -> bool:
        """Döngü uykusu; event_scan açıkken entry mumu WS'te kapanınca erken uyanır."""
        wake = self._ws_wake
        if wake is None:
            await asyncio.sleep(timeout)
            return False
        try:
            await asyncio.wait_for(wake.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return False
        # Binance kapanan mumu REST'ten servis edene kadar (eski 2 sn tamponla aynı) +
        # aynı kapanışın diğer sembol mesajları gelsin; event ANCAK SONRA temizlenir.
        await asyncio.sleep(2.0)
        wake.clear()
        return True

    def _ws_on_close(self, sym: str, tf: str, bar: dict, recv_ms: int) -> None:
        """WS thread'inden: entry mumu kapandı → ana döngüyü uyandır."""
        if tf != self.cfg["timeframes"]["entry"] or self._ws_wake is None or self._ws_loop is None:
            return
        try:
            self._ws_loop.call_soon_threadsafe(self._ws_wake.set)
        except RuntimeError:
            pass

    async def _touch_loop(self) -> None:
        """Intrabar fitil/temas girişi: WS oluşan bar high/low → orchestrator."""
        ws_cfg = ((self.cfg or {}).get("data_feed") or {}).get("ws") or {}
        interval = max(0.2, float(ws_cfg.get("touch_interval_sec", 1.0)))
        max_age_ms = int(ws_cfg.get("touch_max_age_ms", 5000))
        tf_entry = self.cfg["timeframes"]["entry"]
        while not self.stopped:
            try:
                await self._in_thread(self._touch_scan, tf_entry, max_age_ms)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning(f"[touch] loop error: {e}")
            await asyncio.sleep(interval)

    def _touch_scan(self, tf_entry: str, max_age_ms: int) -> int:
        """Sync — executor thread. Bekleyen adayı olan sembollerde dokunuş kontrolü."""
        ws, orch = self.ws_stream, self.orch
        if ws is None or orch is None:
            return 0
        fired = 0
        now_ms = int(time.time() * 1000)
        for sym in orch.touch_watch_symbols():
            bar = ws.latest_bar(sym, tf_entry)
            if bar is None or now_ms - bar["recv_ms"] > max_age_ms:
                continue
            fired += orch.on_intrabar_touch(sym, price=bar["c"], bar_high=bar["h"],
                                            bar_low=bar["l"], bar_open_ts=bar["t"],
                                            now_ms=now_ms)
        return fired

    def _ws_start(self) -> None:
        """Opsiyonel kline WS (T-20261104-11, Faz 1: yalnız GÖLGE).

        `data_feed.ws.enabled` (varsayılan false). Karar/emir yolu REST'te kalır;
        akış yalnız REST'e karşı parite + gecikme ölçümü için çalışır.
        """
        try:
            ws_cfg = ((self.cfg or {}).get("data_feed") or {}).get("ws") or {}
            if not ws_cfg.get("enabled", False) or not self.universe:
                return
            from exchange.ws_klines import KlineStream
            tf = self.cfg["timeframes"]
            tfs = [tf["entry"], tf["mtf"], tf["htf"]]
            event_scan = bool(ws_cfg.get("event_scan", False))
            if event_scan:
                self._ws_loop = asyncio.get_running_loop()
                self._ws_wake = asyncio.Event()
            self.ws_stream = KlineStream(
                self.universe.resolve(), tfs,
                testnet=bool(self.cfg["exchange"].get("testnet", False)),
                on_close=self._ws_on_close if event_scan else None,
            )
            self._ws_counts = {"ok": 0, "mismatch": 0, "missing": 0}
            self.ws_stream.start()
            log.info(f"📡 WS kline shadow feed started ({len(tfs)} TF, shadow-only)")
        except Exception as e:
            self.ws_stream = None
            log.warning(f"WS kline feed failed to start (non-critical): {e}")

    def _ws_shadow_check(self, sym: str, tf_entry: str, df_entry) -> None:
        """REST son kapanmış barı ile WS kapanış barını karşılaştır (yalnız log)."""
        ws = self.ws_stream
        if ws is None or df_entry is None or len(df_entry) == 0:
            return
        try:
            open_ms = int(df_entry.index[-1].value // 1_000_000)
            wb = ws.closed_bar(sym, tf_entry, open_ms)
            if wb is None:
                self._ws_counts["missing"] += 1
                log.info(f"[ws shadow] {sym} {tf_entry} bar {open_ms}: WS'te yok (age_ms={ws.age_ms()})")
                return
            last = df_entry.iloc[-1]
            same = all(
                abs(float(last[c]) - wb[k]) <= 1e-9 * max(1.0, abs(wb[k]))
                for c, k in (("open", "o"), ("high", "h"), ("low", "l"), ("close", "c"))
            )
            lag_ms = int(time.time() * 1000) - wb["recv_ms"]
            self._ws_counts["ok" if same else "mismatch"] += 1
            level = log.info if same else log.warning
            level(f"[ws shadow] {sym} {tf_entry} parity={'OK' if same else 'MISMATCH'} "
                  f"ws_seen_before_rest_ms={lag_ms} counts={self._ws_counts}")
        except Exception as e:
            log.debug(f"ws shadow check skipped: {e}")

    def _scan_universe(self) -> None:
        """Sync part — runs in executor thread."""
        if not self.universe or not self.orch or not self.order_mgr or not self.client:
            return

        symbols = self.universe.resolve()
        if not symbols:
            return

        tf = self.cfg["timeframes"]
        limit = tf.get("kline_limit", 500)

        # Candle-close synchronization: only scan when a new entry candle closes.
        # We add a 2-second buffer to allow Binance's backend to process and serve the closed candle.
        tf_entry = tf.get("entry", "15m")
        try:
            entry_tf_ms = _timeframe_ms(tf_entry)
        except Exception as e:
            log.error(f"Invalid entry timeframe format '{tf_entry}': {e}. Defaulting to 15m (900_000ms).")
            entry_tf_ms = 900_000

        now_ms = int(time.time() * 1000)
        current_candle_ts = ((now_ms - 2000) // entry_tf_ms) * entry_tf_ms

        if self.last_scan_candle_ts != 0 and current_candle_ts <= self.last_scan_candle_ts:
            # Still in the same candle. Skip OHLCV fetching and SMC scan to save API weight and eliminate delay.
            return

        # Update scanned candle timestamp
        self.last_scan_candle_ts = current_candle_ts
        log.info(f"⏳ New entry candle closed (boundary: {current_candle_ts} ms). Scanning symbol universe...")

        for sym in symbols:
            if self.stopped:
                self.last_scan_candle_ts = 0    # the next run scans this candle in full
                return
            try:
                df_htf = self.client.fetch_ohlcv(sym, tf["htf"], limit)
                df_mtf = self.client.fetch_ohlcv(sym, tf["mtf"], limit)
                df_entry = self.client.fetch_ohlcv(sym, tf["entry"], limit)
                self._ws_shadow_check(sym, tf["entry"], df_entry)
                df_daily = None
                try:
                    df_daily = self.client.fetch_ohlcv(sym, "1d", 100)
                except Exception:
                    pass

                balance = None
                if not self.cfg["operation"]["dry_run"]:
                    try:
                        balance = self.client.get_balance()
                    except Exception as e:
                        # C1: balance stays None on failure (downstream guard fail-closes,
                        # blocks new entries). Only add observability so the silent
                        # trading-halt is visible; do NOT substitute a fabricated value.
                        log.warning(
                            f"[{sym}] balance fetch failed: {e} — skipping new entries this cycle (balance=None)"
                        )

                result = self.orch.run_cycle(
                    symbol=sym,
                    df_htf=df_htf, df_mtf=df_mtf, df_entry=df_entry,
                    df_daily=df_daily, balance=balance,
                )

                # Periyodik equity snapshot — son sembolde tut (cross-thread schedule)
                if balance is not None and sym == symbols[-1] and self.loop:
                    asyncio.run_coroutine_threadsafe(
                        db.record_equity_snapshot(
                            balance=balance,
                            open_positions_count=len(self.order_mgr.positions),
                        ),
                        self.loop,
                    )

            except Exception as e:
                log.error(f"[{sym}] cycle failed: {e}", exc_info=True)

    # ─────────────────────────────────────────────────────────────
    # Event handlers
    # ─────────────────────────────────────────────────────────────

    def _mirror_breaker_to_db(self, breaker_dict: dict) -> None:
        """Sync sink wired into SafeOrchestrator._persist_state — schedules a
        best-effort UPSERT of the breaker summary into Supabase breaker_state.

        Cross-thread safe (run_coroutine_threadsafe), fire-and-forget, and fully
        guarded: a missing pool/loop or any failure is swallowed so it can never
        perturb the trading cycle. Disk StateStore remains authoritative.
        """
        if not self.loop or not db.pool:
            return
        try:
            asyncio.run_coroutine_threadsafe(
                db.upsert_breaker_state(breaker_dict), self.loop,
            )
        except Exception as e:
            log.warning(f"_mirror_breaker_to_db schedule failed (ignored): {e}")

    def _start_instance_registration(self):
        """Lazy instance registration retry in background thread."""
        import threading
        import time

        def _loop():
            while not getattr(self, "_shutdown", False):
                try:
                    if self.instance_mgr and not self.instance_mgr._registered:
                        if self.instance_mgr.register():
                            log.info("Instance registration succeeded")
                            return
                except Exception as e:
                    log.warning(f"Registration retry: {e}")
                time.sleep(30)

        threading.Thread(target=_loop, daemon=True).start()

    def _on_position_change(self, event_type: str, pos: Position) -> None:
        """Sync callback from OrderManager — bridge to async event bus + DB.

        Also fires Telegram notifications (best-effort, fire-and-forget) so
        the operator gets immediate visibility without polling. Notifier calls
        swallow exceptions internally; a failed Telegram POST will NEVER
        propagate back into the trading loop. See backend/notifications/__init__.py
        for the contract.
        """
        payload = {
            "symbol": pos.symbol,
            "direction": pos.direction,
            "entry": pos.entry,
            "exit": pos.exit_price or None,
            "sl": pos.sl,
            "tp1": pos.tp1,
            "tp2": pos.tp2,
            "size": pos.size,
            "pnl_usdt": pos.pnl_usdt or None,
            "exit_reason": pos.exit_reason or None,
            "opened_at": pos.opened_at,
            "closed_at": pos.closed_at or None,
        }
        bus.publish(event_type, **payload)

        # Before Telegram, which can block for seconds. An operator close is
        # reported only here: reconcile() never sees that position again.
        if event_type == "position_closed" and \
                pos.exit_reason not in _ORCHESTRATOR_BOOKED_REASONS:
            self._sync_reconciled_close_to_logical(pos)

        # Telegram notifications — wrapped in try so any unexpected formatting
        # bug cannot break DB persistence below.
        try:
            if event_type == "position_opened":
                self.notifier.notify_position_opened(
                    symbol=pos.symbol, direction=pos.direction,
                    entry=pos.entry, sl=pos.sl, tp1=pos.tp1, tp2=pos.tp2,
                    size=pos.size,
                )
            elif event_type == "tp1_hit":
                self.notifier.notify_tp1_hit(
                    symbol=pos.symbol, direction=pos.direction, entry=pos.entry,
                )
            elif event_type == "position_closed":
                self.notifier.notify_position_closed(
                    symbol=pos.symbol, direction=pos.direction,
                    entry=pos.entry, exit_price=pos.exit_price or 0.0,
                    pnl_usdt=pos.pnl_usdt or 0.0,
                    exit_reason=pos.exit_reason or "UNKNOWN",
                    size=pos.size,
                )
            elif event_type == "position_rolled_back":
                # PR B — post-placement verify force-closed the entry because SL
                # could not be confirmed. Surface it as a close alert so the
                # operator sees the forced flatten immediately (not just in logs).
                self.notifier.notify_position_closed(
                    symbol=pos.symbol, direction=pos.direction,
                    entry=pos.entry, exit_price=pos.exit_price or 0.0,
                    pnl_usdt=pos.pnl_usdt or 0.0,
                    exit_reason="VERIFY_ROLLBACK (SL unconfirmed)",
                    size=pos.size,
                )
        except Exception as e:
            log.warning(f"Telegram notification dispatch failed: {e}")

        # Community channel posts — separate try so an ops-notifier failure can't
        # suppress it and vice-versa. No size / balance / USD PnL is passed.
        try:
            if event_type == "position_opened":
                self.community.post_trade_opened(
                    symbol=pos.symbol, direction=pos.direction,
                    entry=pos.entry, sl=pos.sl, tp1=pos.tp1, tp2=pos.tp2,
                    setup=getattr(pos, "entry_setup_source", None),
                )
            elif event_type == "tp1_hit":
                self.community.post_trade_tp1(
                    symbol=pos.symbol, direction=pos.direction,
                    entry=pos.entry, price=pos.tp1,
                )
            elif event_type == "position_closed":
                # position_rolled_back (verify rollback) is ops-only: customers
                # see only real opens, TP1 and real closes.
                self.community.post_trade_closed(
                    symbol=pos.symbol, direction=pos.direction,
                    entry=pos.entry, exit_price=pos.exit_price,
                    reason=(pos.exit_reason or None),
                )
        except Exception as e:
            log.warning(f"Community Telegram dispatch failed: {e}")

        # Persist to DB (best-effort, fire-and-forget cross-thread)
        if not self.loop:
            return  # Test env or pre-startup — skip persistence
        try:
            if event_type == "position_opened":
                future = asyncio.run_coroutine_threadsafe(
                    db.record_trade_open(
                        symbol=pos.symbol, direction=pos.direction,
                        entry=pos.entry, sl=pos.sl, tp1=pos.tp1, tp2=pos.tp2,
                        size=pos.size,
                        # B-11 fix (2026-07-17): skor confluence_details içinde
                        # taşınıyordu ama kolon parametresi hiç geçilmiyordu —
                        # trades.confluence her canlı trade'de NULL kalıyor,
                        # /api/history ve warehouse sorguları skoru göremiyordu.
                        confluence=(getattr(pos, "confluence_details", None) or {}).get("score"),
                        binance_order_id=pos.order_id or None,
                        trace_id=getattr(pos, "trace_id", None),
                        bar_ts_ms=getattr(pos, "bar_ts_ms", None),
                        # SMC v2 telemetry (PR #S5) — defensive getattr so legacy
                        # in-flight Position instances at deploy-time still
                        # serialize cleanly; v1 callers pass None throughout.
                        entry_setup_source=getattr(pos, "entry_setup_source", None),
                        tp1_target_type=getattr(pos, "tp1_target_type", None),
                        tp2_target_type=getattr(pos, "tp2_target_type", None),
                        bars_to_pullback=getattr(pos, "bars_to_pullback", None),
                        # Phase 3.2 warehouse telemetry — market-state at entry
                        initial_sl=getattr(pos, "sl", None),
                        adx_value=getattr(pos, "adx_value", None),
                        atr_value=getattr(pos, "atr_value", None),
                        funding_rate=getattr(pos, "funding_rate", None),
                        confluence_details=getattr(pos, "confluence_details", None),
                    ),
                    self.loop,
                )
                
                # Kronos advisory on a real trade open — only when enabled AND
                # "trade_open" is an opted-in trigger. The analysis still records
                # against the trade_id (inert in prod's DB-less mode) and/or
                # broadcasts to Telegram, entirely off the trade-decision path.
                if self._kronos_enabled and "trade_open" in self._kronos_run_on:
                    conf_details = getattr(pos, "confluence_details", None) or {}
                    confluence = conf_details.get("score") or 0
                    reasons = conf_details.get("reasons") or []

                    def on_open_persisted(fut):
                        try:
                            trade_id = fut.result()
                            if trade_id and self.loop:
                                asyncio.run_coroutine_threadsafe(
                                    self._run_kronos_analysis(
                                        trade_id=trade_id,
                                        symbol=pos.symbol,
                                        direction=pos.direction,
                                        entry=pos.entry,
                                        sl=pos.sl,
                                        tp1=pos.tp1,
                                        tp2=pos.tp2,
                                        confluence=confluence,
                                        reasons=reasons,
                                    ),
                                    self.loop
                                )
                        except Exception as persist_err:
                            log.warning(f"Failed to trigger Kronos after trade open: {persist_err}")

                    future.add_done_callback(on_open_persisted)
            elif event_type == "position_closed":
                pnl_pct = ((pos.exit_price - pos.entry) / pos.entry * 100) if pos.direction == "LONG" else \
                          ((pos.entry - pos.exit_price) / pos.entry * 100)
                asyncio.run_coroutine_threadsafe(
                    db.record_trade_close(
                        symbol=pos.symbol, exit_price=pos.exit_price,
                        pnl_usdt=pos.pnl_usdt, pnl_pct=pnl_pct,
                        reason=pos.exit_reason,
                        trace_id=getattr(pos, "trace_id", None),
                        mae_pct=getattr(pos, "mae_pct", None),
                        mfe_pct=getattr(pos, "mfe_pct", None),
                    ),
                    self.loop,
                )
                # Audit dispatch — fire-and-forget, runs AFTER record_trade_close.
                # Delays 2s to let the DB row commit before audit's tier-1
                # trace_id query runs. Engine itself never raises.
                asyncio.run_coroutine_threadsafe(
                    self._audit_after_delay(pos),
                    self.loop,
                )
        except Exception as e:
            log.warning(f"DB persist failed: {e}")

    async def _audit_after_delay(self, pos: Position) -> None:
        """Run audit AFTER record_trade_close commits.

        Delay is small (2s) — enough for the prior `record_trade_close`
        coroutine to flush its INSERT, not enough to materially delay anything.

        AuditEngine.score_closed_trade itself never raises, so this wrapper
        is mostly a sequencing primitive.
        """
        try:
            await asyncio.sleep(2.0)
            await self.audit_engine.score_closed_trade(pos)
        except Exception as e:
            log.warning(f"Audit dispatch failed for {pos.symbol}: {e}")

    def _sync_reconciled_close_to_logical(self, pos: Position) -> None:
        """Exchange-side reconcile kapanışını mantıksal lifecycle + breaker'a
        idempotent senkronize et.

        Neden: reconcile() borsadaki TP/SL fill'lerini yakalar ama bu kapanışlar
        CircuitBreaker'ın daily/consecutive-loss sayaçlarına akmıyordu (breaker
        sadece lifecycle-kapanışlarını görüyordu). Bu, gerçek SL serilerinde
        breaker'ı kör bırakıyordu (Y2 bulgusu).

        Idempotent: dedup tamamen LOGICAL pozisyonun _reported_to_breaker
        flag'i üzerinden yürür — STEP5 (safe_orchestrator:741-746) ile PAYLAŞILAN
        tek doğruluk kaynağı. record_trade ve flag, açık logical eşleşmesi
        bulunan blokun İÇİNDE yaşar; aksi halde STEP5'in zaten kapatıp saydığı
        bir kapanış reconcile tarafından İKİNCİ kez sayılırdı (cross-path
        double-count — Y2 düzeltmesini bozar, breaker'ı erken trip ettirir).

        Döngü sırası (reconcile ÖNCE, sonra STEP5) bunu doğru + kayıpsız kılar:
        reconcile logical'ı hâlâ AÇIK görür → bir kez kaydeder + logical'ı
        flag'ler → STEP5 sonradan flag'i görüp atlar.
        """
        if self.orch is None:
            return
        try:
            with self.orch.breaker.lock:
                # Event and reconcile() list both report a close; the second one
                # must not close another logical record of the same side.
                if getattr(pos, "_reported_to_breaker", False) is True:
                    return
                logical = self.orch.lifecycle.same_direction_open(pos.symbol, pos.direction)
                if logical is not None and not getattr(logical, "_reported_to_breaker", False):
                    self.orch.lifecycle.close_position(logical, pos.exit_price, pos.exit_reason)
                    self.orch._journal_record_exit(logical, pos.exit_price, pos.exit_reason)
                    # E-5 (2026-07-18): trade_id threadlenir — audit producer'la
                    # (exchange/__init__.py audit_realized_pnl) AYNI anahtar ifadesi,
                    # böylece PnL düzeltmesi ledger'da id ile TAM kaydı bulur.
                    self.orch.breaker.record_trade(
                        pos.pnl_usdt,
                        trade_id=pos.order_id or f"{pos.symbol}-{pos.opened_at}",
                        confirmed=getattr(pos, "pnl_unconfirmed", False) is not True)
                    logical._reported_to_breaker = True
                    pos._reported_to_breaker = True
                    log.info(
                        f"Reconcile→breaker sync: {pos.symbol} {pos.direction} "
                        f"pnl=${pos.pnl_usdt:.2f} reason={pos.exit_reason}"
                    )
                    # The scan persists only once per entry candle; a restart before
                    # it would bring this position back open and uncounted.
                    self.orch._persist_state()
            # else: açık logical eşleşme yok → ya STEP5 zaten kapatıp saydı
            # (logical flag set; same_direction_open kapalı pos için None döner),
            # ya da bot-takipli bir trade hiç değildi (orphan/manual). Her iki
            # durumda da breaker'a KAYDETME — cross-path double-count'u önler.
        except Exception as e:
            log.warning(f"Reconcile→breaker sync failed for {pos.symbol}: {e}")

    async def _persist_closes(self, closed: list) -> None:
        """Book every reconciled close (breaker + disk), then write them to the DB.

        In this order because stop() can cancel this task at any await.
        """
        for pos in closed:
            self._sync_reconciled_close_to_logical(pos)
        for pos in closed:
            await self._persist_close(pos)

    async def _persist_close(self, pos: Position) -> None:
        """Async DB write for reconciled closes (already emitted in OrderManager)."""
        pnl_pct = ((pos.exit_price - pos.entry) / pos.entry * 100) if pos.direction == "LONG" else \
                  ((pos.entry - pos.exit_price) / pos.entry * 100)
        await db.record_trade_close(
            symbol=pos.symbol, exit_price=pos.exit_price,
            pnl_usdt=pos.pnl_usdt, pnl_pct=pnl_pct, reason=pos.exit_reason,
            trace_id=getattr(pos, "trace_id", None),
            mae_pct=getattr(pos, "mae_pct", None),
            mfe_pct=getattr(pos, "mfe_pct", None),
        )

    # ─────────────────────────────────────────────────────────────
    # Public API for /api endpoints
    # ─────────────────────────────────────────────────────────────

    def status_snapshot(self) -> dict:
        breaker = "UNKNOWN"
        if self.orch:
            try:
                breaker = self.orch.breaker.status.state.value
            except Exception:
                pass
        return {
            "running": self.running and not self.stopped,
            "cycle_count": self.cycle_count,
            "last_cycle_at": self.last_cycle_at,
            "last_cycle_duration_ms": self.last_cycle_duration_ms,
            "breaker_state": breaker,
            "open_positions": len(self.order_mgr.positions) if self.order_mgr else 0,
            "config_path": os.environ.get("EFLOUD_CONFIG_PATH", CONFIG_PATH_DEFAULT),
            "testnet": self.cfg.get("exchange", {}).get("testnet", True) if self.cfg else True,
            "dry_run": self.cfg.get("operation", {}).get("dry_run", True) if self.cfg else True,
            "last_error": self.last_error,
        }

    @staticmethod
    def _now_iso() -> str:
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).isoformat()

    async def _run_sentiment_loop(self) -> None:
        """Periodically calls Gemini AI macro sentiment analyzer every 4 hours."""
        from engine.ai.sentiment import fetch_and_save_sentiment
        
        # Give some initial delay on startup so it doesn't block the main trading thread startup
        await asyncio.sleep(5.0)
        
        while not self.stopped:
            # Provider resolved by the LLM factory (config → LLM_PROVIDER env →
            # claude). Skip only when the *resolved* provider has no key — a
            # hard-coded ANTHROPIC/GEMINI check would silently skip a working
            # OpenRouter/MiniMax deployment.
            llm_cfg = self.cfg.get("agent_team") or self.cfg.get("llm") or {}
            from engine.agents.llm import provider_key_present, resolve_provider, PROVIDER_KEY_ENV

            _provider = resolve_provider(llm_cfg)
            if not provider_key_present(llm_cfg):
                log.warning(
                    "⚠️ No LLM API key configured for provider '%s' (%s unset). "
                    "Skipping periodic sentiment analysis update.",
                    _provider, PROVIDER_KEY_ENV.get(_provider, "ANTHROPIC_API_KEY"),
                )
            else:
                try:
                    log.info("♻️ Triggering macro sentiment analysis (LLM)...")
                    res = await fetch_and_save_sentiment(
                        llm_config=llm_cfg,
                        state_dir=(self.cfg.get("operation") or {}).get("state_dir", "./state"),
                    )
                    log.info(f"✅ AI Sentiment updated: {res.get('macro_sentiment', 'NEUTRAL')} (FGI: {res.get('fear_and_greed', 50)})")
                    # reload orchestrator's sentiment state in real time!
                    if self.orch:
                        self.orch.load_ai_sentiment()
                except Exception as e:
                    log.error(f"❌ Error updating AI sentiment: {e}", exc_info=True)
            
            # Wait 4 hours (14400 seconds), checking every 10 seconds for stopped flag
            for _ in range(1440):
                if self.stopped:
                    break
                await asyncio.sleep(10)

    # ─────────────────────────────────────────────────────────────
    # Kronos advisory layer (default-OFF, additive, advisory-only)
    # ─────────────────────────────────────────────────────────────

    _BAR_SECONDS = {
        "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
        "1h": 3600, "2h": 7200, "4h": 14400, "6h": 21600, "12h": 43200, "1d": 86400,
    }

    def _init_kronos(self) -> None:
        """Read the ``kronos:`` config block and build bounded concurrency primitives.

        Default-OFF: an absent block or ``enabled: false`` leaves the feature fully
        inert (no executor, no Semaphore, no cache, no wiring). Called once from
        ``start()`` inside the running loop, so ``asyncio.Semaphore()`` binds cleanly.
        """
        cfg = self.cfg.get("kronos", {}) or {}
        self._kronos_cfg = cfg
        self._kronos_enabled = bool(cfg.get("enabled", False))
        run_on = cfg.get("run_on", ["trade_open"]) or []
        self._kronos_run_on = {str(x).strip().lower() for x in run_on}
        self._kronos_available = True
        self._kronos_last_run = {}
        self._kronos_inflight = set()

        if not self._kronos_enabled:
            log.info("Kronos advisory layer INERT (kronos.enabled=false or block absent)")
            self._kronos_executor = None
            self._kronos_sem = None
            self._kronos_cache = None
            return

        max_conc = max(1, int(cfg.get("max_concurrency", 1)))
        # DEDICATED bounded executor: Kronos torch subprocesses can NEVER starve
        # the shared default pool that reconcile()/_scan_universe()/DB writes/
        # notifier.send() depend on. This is the core OOM/starvation guard.
        self._kronos_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=max_conc, thread_name_prefix="kronos"
        )
        self._kronos_sem = asyncio.Semaphore(max_conc)
        try:
            from utils.cache import SentimentCache
            self._kronos_cache = SentimentCache(cache_dir="state/cache/kronos")
        except Exception:
            self._kronos_cache = None
        log.info(
            "🔮 Kronos advisory layer ENABLED (run_on=%s, data_source=%s, "
            "max_concurrency=%d, cooldown=%ss, provider via make_llm_client)",
            sorted(self._kronos_run_on),
            cfg.get("data_source", "yfinance"),
            max_conc,
            int(cfg.get("cooldown_sec", 3600)),
        )

    def _kronos_bar_bucket(self) -> int:
        """Coarse time bucket (by forecast interval) for per-symbol dedup/cache."""
        interval = str(self._kronos_cfg.get("interval", "1h"))
        secs = self._BAR_SECONDS.get(interval, 3600)
        return int(time.time() // secs)

    def _kronos_should_run(self, key: tuple) -> bool:
        """Dedup + cooldown gate: skip if in-flight or within cooldown_sec of last run."""
        if key in self._kronos_inflight:
            return False
        cooldown = float(self._kronos_cfg.get("cooldown_sec", 3600))
        last = self._kronos_last_run.get(key)
        if last is not None and (time.time() - last) < cooldown:
            return False
        return True

    async def _kronos_prewarm(self) -> None:
        """Build/warm the Kronos sub-venv + model OFF the trade path, once at startup.

        The 3-7 min first-run install (git clone + torch) can ONLY happen here,
        never on the first live signal. On any failure the feature self-disables
        (``_kronos_available = False``) so no live signal triggers a heavy bootstrap.
        """
        if not (self._kronos_enabled and self._kronos_executor):
            return
        cfg = self._kronos_cfg
        try:
            log.info("🔮 Kronos prewarm: building/warming sub-venv + model (off trade path)…")
            loop = asyncio.get_running_loop()
            res = await loop.run_in_executor(
                self._kronos_executor,
                run_kronos_prediction,
                "BTCUSDT",
                str(cfg.get("period", "1mo")),
                str(cfg.get("interval", "1h")),
                int(cfg.get("pred_len", 12)),
            )
            if res:
                self._kronos_available = True
                log.info("🔮 Kronos prewarm OK — advisory model ready.")
            else:
                self._kronos_available = False
                log.warning(
                    "🔮 Kronos prewarm returned no data — advisory layer DISABLED for this run."
                )
        except Exception as e:
            self._kronos_available = False
            log.warning(f"🔮 Kronos prewarm failed — advisory layer DISABLED for this run: {e}")

    def _on_signal_readonly(
        self,
        symbol: str,
        direction: str,
        entry: float,
        sl: float,
        tp1: float,
        tp2: Optional[float],
        confluence: int,
        reasons: list[str],
    ) -> None:
        """Triggered from NotificationManager on a read-only signal.

        Only wired when kronos.enabled AND "readonly" in run_on (see start()).
        The defensive guard here is belt-and-braces against a stale callback.
        """
        if not (self._kronos_enabled and self._kronos_available and self.loop):
            return
        asyncio.run_coroutine_threadsafe(
            self._run_kronos_analysis(
                trade_id=None,
                symbol=symbol,
                direction=direction,
                entry=entry,
                sl=sl,
                tp1=tp1,
                tp2=tp2,
                confluence=confluence,
                reasons=reasons,
            ),
            self.loop,
        )

    async def _run_kronos_analysis(
        self,
        trade_id: Optional[str],
        symbol: str,
        direction: str,
        entry: float,
        sl: float,
        tp1: float,
        tp2: Optional[float],
        confluence: int,
        reasons: list[str],
    ) -> None:
        """Run Kronos forecast + LLM synthesis, then persist (DB) / broadcast (Telegram).

        ADVISORY ONLY — the result NEVER feeds trade/sizing/SL-TP/confluence logic.
        Bounded by: enabled+available gate, per-(symbol,direction,bar) dedup+cooldown,
        a Semaphore (drop-if-busy, never queue), a DEDICATED executor (never the
        shared default pool), a synthesis timeout, and a result cache.
        """
        if not (self._kronos_enabled and self._kronos_available):
            return
        if self._kronos_executor is None or self._kronos_sem is None:
            return

        key = (symbol, direction, self._kronos_bar_bucket())
        if not self._kronos_should_run(key):
            log.debug(f"🔮 Kronos skip (dedup/cooldown): {key}")
            return
        # Drop, do NOT queue, when the single slot is busy — universe-wide signal
        # bursts must never pile up megabytes of pending torch loads.
        if self._kronos_sem.locked():
            log.debug(f"🔮 Kronos skip (busy): {symbol} {direction}")
            return

        try:
            async with self._kronos_sem:
                self._kronos_inflight.add(key)
                cfg = self._kronos_cfg
                loop = asyncio.get_running_loop()

                # 0) Cache — same symbol/direction within the same bar = no new info.
                cache_key = f"kronos:{symbol}:{direction}:{key[2]}"
                synthesis = None
                if self._kronos_cache is not None:
                    cached = self._kronos_cache.get(cache_key)
                    if cached:
                        synthesis = cached
                        log.debug(f"🔮 Kronos cache hit: {cache_key}")

                if synthesis is None:
                    log.info(f"🔮 [Kronos] Forecasting {symbol} {direction}…")
                    # data_source: binance → feed the bot's own closed-bar perp klines (no basis
                    # distortion, 100% symbol coverage); yfinance remains the fallback.
                    df = None
                    if str(cfg.get("data_source", "yfinance")).lower() == "binance" and self.client is not None:
                        try:
                            df = await loop.run_in_executor(
                                self._kronos_executor,
                                self.client.fetch_ohlcv,
                                symbol, str(cfg.get("interval", "1h")), 500,
                            )
                        except Exception as e:
                            log.warning(f"🔮 Kronos Binance fetch failed for {symbol}, falling back to yfinance: {e}")
                            df = None
                    kronos_data = await loop.run_in_executor(
                        self._kronos_executor, run_kronos_prediction,
                        symbol, str(cfg.get("period", "1mo")), str(cfg.get("interval", "1h")),
                        int(cfg.get("pred_len", 12)), df,
                    )

                    # 2) LLM synthesis via the provider factory (MiniMax in prod),
                    #    bounded by a hard timeout so a hung HTTP call can't pin a
                    #    worker for minutes. llm_cfg honours the global LLM_PROVIDER
                    #    lever even when no per-feature block is present.
                    llm_cfg = (
                        cfg.get("llm")
                        or self.cfg.get("llm")
                        or self.cfg.get("agent_team")
                        or {}
                    )
                    client = make_llm_client(llm_cfg)
                    synth_timeout = float(cfg.get("synth_timeout_sec", 30))
                    synthesis = await asyncio.wait_for(
                        loop.run_in_executor(
                            self._kronos_executor,
                            synthesize_signal_with_kronos,
                            symbol, direction, entry, sl, tp1, tp2,
                            confluence, reasons, kronos_data, client,
                        ),
                        timeout=synth_timeout,
                    )
                    # Carry the categorical band into the cached object so cache
                    # hits can render it without re-running the model.
                    synthesis["band"] = (kronos_data or {}).get("confidence_band", "WIDE")
                    if self._kronos_cache is not None and synthesis:
                        try:
                            self._kronos_cache.set(cache_key, synthesis)
                        except Exception:
                            pass

                comment = synthesis.get("comment", "")
                confidence = synthesis.get("confidence", confluence)
                source = synthesis.get("source", "llm")
                band = synthesis.get("band", "WIDE")
                log.info(
                    f"🔮 [Kronos] {symbol} synthesis done (band={band}, source={source})"
                )

                # 3) Telegram broadcast — the ONLY live surface in prod's DB-less
                #    mode. Categorical band by default (no fake 0-100 axis next to
                #    confluence); explicit ADVISORY label; [fallback] tag when the
                #    provider failed so a dead LLM is VISIBLE, not dressed up.
                if self.notifier and self.notifier.enabled:
                    show_num = bool(cfg.get("show_numeric_confidence", False))
                    fb_tag = " ⚠️[fallback]" if source == "fallback" else ""
                    if show_num:
                        head = f"SMC Confluence: `{confluence}/100` | Kronos Güven: *`{confidence}%`*{fb_tag}"
                    else:
                        head = f"SMC Confluence: `{confluence}/100` | Kronos Bandı: *`{band}`*{fb_tag}"
                    tg_text = (
                        f"🔮 *Sentez Analizi (ADVISORY): {symbol} {direction}*\n"
                        f"{head}\n"
                        f"_Bu analiz danışmanlıktır — işlem kararını ETKİLEMEDİ._\n\n"
                        f"{comment}"
                    )
                    await loop.run_in_executor(self._kronos_executor, self.notifier.send, tg_text)

                # 4) DB persist — inert in prod's DB-less mode (pool is None →
                #    early return); advisory telemetry only.
                if trade_id:
                    try:
                        await db.update_trade_kronos_data(trade_id, comment, int(confidence))
                    except Exception as db_err:
                        log.warning(f"🔮 Kronos DB update failed for {trade_id}: {db_err}")
        except asyncio.TimeoutError:
            log.warning(f"🔮 Kronos synthesis timed out for {symbol} — skipped.")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error(f"🔮 Kronos background analysis error for {symbol}: {e}", exc_info=True)
        finally:
            self._kronos_last_run[key] = time.time()
            self._kronos_inflight.discard(key)


# Module singleton
runner = BotRunner()
