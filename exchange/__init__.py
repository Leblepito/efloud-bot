"""Binance exchange client + order manager — CCXT tabanlı."""

import ccxt
import functools
import json
import os
import threading
import time as _time
import uuid
import pandas as pd
import logging
from pathlib import Path
from urllib.parse import urlparse
from typing import Optional, Dict, List
from dataclasses import dataclass, field, asdict

# TradeJournal imported lazily inside OrderManager to avoid a hard import
# cycle (engine.journal stays optional for unit tests that don't need it).
# A TYPE_CHECKING-only import keeps the type hint readable.
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from engine.journal import TradeJournal

log = logging.getLogger("efloud.exchange")


def _strip_contract_suffix(symbol: str) -> str:
    """Normalize CCXT futures contract notation: 'FIL/USDT:USDT' → 'FIL/USDT'.

    CCXT returns linear futures symbols with a `:USDT` (or `:USDC`) suffix from
    `fetch_positions` and similar endpoints, but local Position objects are
    tracked in slash-only form. This helper bridges the two so symbol set
    comparisons (e.g. in reconcile) don't silently fail when both sides come
    from different CCXT call paths.
    """
    return symbol.split(":", 1)[0] if ":" in symbol else symbol


# Sentinel value set by _retry_tp_order when a TP order cannot be placed because
# the price has already passed the stop price (Binance -2021 'Order would
# immediately trigger'). This is a truthy string so that:
#   1. Sentinel check in downstream logic must be explicit via _is_real_oid().
#   2. Naive `if tp_order_id:` checks still treat it as "set, not empty".
#   3. String persists cleanly through JSON state serialization on Position fields.
_TP_UNREACHABLE_SENTINEL = "UNREACHABLE"


def _timeframe_ms(timeframe: str) -> int:
    """Timeframe string → milliseconds. '1m'→60_000, '4h'→14_400_000, '1d'→…."""
    tf = timeframe.lower().strip()
    unit_ms = {"m": 60_000, "h": 3_600_000, "d": 86_400_000, "w": 604_800_000}
    return int(tf[:-1]) * unit_ms[tf[-1]]


class BinanceClient:
    """CCXT ile Binance Futures/Spot bağlantısı."""

    def __init__(self, api_key: str = "", api_secret: str = "",
                 testnet: bool = True, market_type: str = "futures"):
        # CCXT 4.x binance only accepts 'spot|future|margin|delivery|option' for
        # options.defaultType. The bot uses 'futures' (plural) as its own internal
        # market_type label (40+ `== "futures"` comparisons across the codebase),
        # so we normalize here for CCXT and leave self.market_type unchanged.
        # Without this normalization, fetch_open_orders silently falls through
        # is_linear/is_inverse and routes to /api/v3/openOrders (spot) — see the
        # 2026-05-08 reconcile-blindspot incident.
        ccxt_default_type = "future" if market_type == "futures" else market_type
        opts = {
            "apiKey": api_key,
            "secret": api_secret,
            "enableRateLimit": True,
            "options": {"defaultType": ccxt_default_type},
        }
        if market_type == "futures":
            # CCXT ≥4.5 drift fix (2026-07-17): symbol-less fetch_open_orders()
            # (reconcile, post-placement verify, backend/api) no longer honors
            # defaultType='future' and silently routes to SPOT /api/v3/openOrders
            # → empty order set → the 2026-05-08 reconcile-blindspot class
            # (TP/SL "missing" on every cycle). Method-scoped override pins ONLY
            # fetchOpenOrders to USDM futures. Empirically verified on ccxt
            # 4.5.66: routes symbol-less fetch_open_orders to /fapi/v1/openOrders
            # while leaving fetch_ohlcv / fetch_ticker / market() plain-symbol
            # resolution (→ swap) byte-identical; harmless no-op on older CCXT
            # (same fapi routing either way). 'warnWithoutSymbol' is the ≥4.5
            # name of the symbol-less acknowledge flag; the legacy flat key
            # below stays for older CCXT versions.
            opts["options"]["fetchOpenOrders"] = {
                "type": "swap",
                "subType": "linear",
                "warnWithoutSymbol": False,
            }
        demo_futures = testnet and market_type == "futures"
        if testnet and not demo_futures:
            opts["sandbox"] = True

        self.exchange = ccxt.binance(opts)
        if demo_futures:
            # Binance USD-M testnet = Demo Trading (demo-fapi.binance.com). ccxt's
            # sandbox still targets testnet.binancefuture.com, which rejects
            # private requests as deprecated. Fail closed: a testnet client must
            # never reach a non-demo (mainnet) host.
            self.exchange.enable_demo_trading(True)
            bad = sorted(
                h or "?" for h in (
                    urlparse(u).hostname
                    for u in self.exchange.urls["api"].values()
                    if isinstance(u, str)
                )
                if not (h and h.startswith("demo-") and h.endswith(".binance.com"))
            )
            if bad:
                raise RuntimeError(
                    f"testnet client would reach non-demo host(s): {', '.join(bad)}"
                )
        # Suppress CCXT's "warning" about fetching open orders without a symbol
        # (we intentionally fetch all open orders for reconcile; CCXT raises this
        # as an exception which would otherwise break the reconcile loop).
        self.exchange.options["warnOnFetchOpenOrdersWithoutSymbol"] = False
        self.market_type = market_type
        self.testnet = testnet
        log.info(f"Binance {'testnet' if testnet else 'MAINNET'} | {market_type}")

    def fetch_ohlcv(self, symbol: str, timeframe: str, limit: int = 500) -> pd.DataFrame:
        """Kline data çek → DataFrame (yalnız KAPANMIŞ barlar)."""
        raw = self.exchange.fetch_ohlcv(symbol, timeframe, limit=limit)
        # C1: drop the still-forming (unclosed) last candle. CCXT returns the
        # current in-progress bar as the final row; the SMC engine reads
        # ``.iloc[-1]`` for CHoCH/BOS close crossings, entry price, SL local-low
        # and ATR, so acting on it repaints intra-bar — and that is invisible in
        # backtest, which feeds only closed bars. A bar is still forming when its
        # close time (open + tf) is in the future. Operate on the raw ms
        # timestamps to avoid naive-vs-tz epoch ambiguity. Single exchange choke
        # point → live + CLI both inherit closed-bar-only analysis. Backtest does
        # NOT use this path (it loads cached parquet of already-closed bars).
        if raw and len(raw) >= 2:
            tf_ms = _timeframe_ms(timeframe)
            now_ms = int(_time.time() * 1000)
            if raw[-1][0] + tf_ms > now_ms:
                raw = raw[:-1]
        df = pd.DataFrame(raw, columns=["timestamp", "open", "high", "low", "close", "volume"])
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
        df.set_index("timestamp", inplace=True)
        for c in ["open", "high", "low", "close", "volume"]:
            df[c] = df[c].astype(float)
        return df

    def to_ccxt_symbol(self, symbol: str) -> str:
        """CCXT exchange'e gönderilecek symbol formatı.

        Spot:    'BTC/USDT' → 'BTC/USDT'
        Futures: 'BTC/USDT' → 'BTC/USDT:USDT' (linear/USDM, collateral notation)

        defaultType=future ayarına rağmen CCXT'nin create_order'ı symbol'i
        spot olarak yorumluyor → /api/v3/order'a gidiyor (spot endpoint).
        ':USDT' suffix'i futures route'unu zorlar → /fapi/v1/order.
        """
        if self.market_type != "futures":
            return symbol
        if ":" in symbol:
            return symbol  # zaten formatted
        return f"{symbol}:USDT"

    def get_balance(self) -> float:
        """USDT total margin balance — mark-to-market equity (wallet + unrealized PnL).

        For futures: /fapi/v2/account 'totalMarginBalance' field. This is the right
        metric for risk breakers (emergency threshold, daily-loss, drawdown) because
        it captures both wallet cash AND unrealized PnL on open positions. Returning
        'availableBalance' here would falsely halt the breaker whenever positions are
        open (margin locked → availableBalance < threshold even when wallet is fine).

        Spot fallback returns USDT 'total' (free + locked) for the same reason.
        """
        if self.market_type == "futures":
            try:
                info = self.exchange.fapiPrivateV2GetAccount()
                return float(info.get("totalMarginBalance", 0))
            except Exception as e:
                log.warning(f"futures balance fetch failed: {e} — falling back to fetch_balance")
        b = self.exchange.fetch_balance()
        return float(b.get("USDT", {}).get("total", 0))

    def get_available_margin(self) -> float:
        """USDT available margin — free balance not locked in open positions.

        For futures: /fapi/v2/account 'availableBalance' field. This is the right
        metric for *new-position sizing decisions* — it answers "how much margin
        do I have left to deploy?" rather than "what's my total equity?".

        Note: get_balance() returns totalMarginBalance (wallet + unrealized PnL),
        which is the right metric for risk breakers (drawdown, daily-loss). The
        two methods serve different purposes; both are valid and intentional.

        Spot fallback returns USDT 'free' (not 'total'), since locked balance is
        economically committed and shouldn't size new entries.
        """
        if self.market_type == "futures":
            try:
                info = self.exchange.fapiPrivateV2GetAccount()
                return float(info.get("availableBalance", 0))
            except Exception as e:
                log.warning(f"futures available margin fetch failed: {e} — falling back to fetch_balance")
        b = self.exchange.fetch_balance()
        return float(b.get("USDT", {}).get("free", 0))

    def get_price(self, symbol: str) -> float:
        """Anlık fiyat."""
        t = self.exchange.fetch_ticker(symbol)
        return float(t["last"])

    def set_leverage(self, symbol: str, leverage: int):
        """Futures leverage ayarla — direct fapi endpoint kullanır.

        ccxt.set_leverage symbol parse'ında hata veriyor ('linear/inverse only').
        Bu yüzden direct /fapi/v1/leverage çağrısı yapıyoruz.
        """
        if self.market_type != "futures":
            return
        binance_sym = symbol.replace("/", "")
        try:
            self.exchange.fapiPrivatePostLeverage({
                "symbol": binance_sym,
                "leverage": int(leverage),
            })
            log.info(f"Leverage set: {symbol} → {leverage}x")
        except Exception as e:
            log.warning(f"Leverage set failed for {symbol}: {e}")

    def set_margin_mode(self, symbol: str, mode: str = "ISOLATED") -> bool:
        """Futures margin mode — direct /fapi/v1/marginType.

        ISOLATED: her pozisyon kendi margin'i ile, biri diğerini etkilemez.
        CROSSED: tüm bakiye paylaşılır.

        Bot için ISOLATED zorunlu — risk izolasyonu kritik.
        """
        if self.market_type != "futures":
            return False
        binance_sym = symbol.replace("/", "")
        target = mode.upper()  # CROSSED | ISOLATED

        # GET-first (like set_position_mode): skip the POST when the symbol is
        # already in the target margin mode. A redundant POST on a symbol that
        # has open positions/orders returns -4047 "Margin type cannot be changed
        # if there exists open orders" instead of the benign -4046 — which would
        # falsely look like a real failure. Checking first avoids that entirely
        # (and only the genuine flat-book change actually POSTs).
        try:
            risk = self.exchange.fapiPrivateV2GetPositionRisk({"symbol": binance_sym})
            cur = ""
            if isinstance(risk, list) and risk:
                cur = str(risk[0].get("marginType", "")).upper()  # CROSS | ISOLATED
            if cur == "CROSS":
                cur = "CROSSED"
            if cur and cur == target:
                log.debug(f"Margin mode already {target} for {symbol} (GET-first)")
                return True
        except Exception as e:
            log.debug(f"Margin GET-first check failed for {symbol}: {e} — will POST")

        try:
            self.exchange.fapiPrivatePostMarginType({
                "symbol": binance_sym,
                "marginType": target,
            })
            log.info(f"✅ Margin mode set: {symbol} → {mode}")
            return True
        except Exception as e:
            err_str = str(e).lower()
            # -4046 = "No need to change margin type" (zaten istenen modda)
            if "no need" in err_str or "already" in err_str or "-4046" in err_str:
                log.debug(f"Margin mode already {mode} for {symbol}")
                return True
            # -4047 = can't change with open orders. If we reach here the GET-first
            # check did not confirm a match (genuine mismatch on a non-flat book),
            # so this IS a real failure — keep it fatal so a true ISOLATED flip on
            # a non-flat book aborts startup rather than running half-applied.
            log.warning(f"Margin mode set failed for {symbol}: {e}")
            return False

    def set_position_mode(self, dual_side: bool = True) -> bool:
        """Set position mode: dualSidePosition (Hedge Mode) to True, or False for One-way."""
        if self.market_type != "futures":
            return False
        
        # First, query the current position side configuration to avoid POSTing when already set.
        # This prevents Binance from rejecting the request with -4067 (not allowed with open positions/orders)
        # even when the position mode already matches what we want.
        try:
            current_config = self.exchange.fapiPrivateGetPositionSideDual()
            if isinstance(current_config, dict):
                current_dual = current_config.get("dualSidePosition")
                # CCXT response value can be boolean True/False or string "true"/"false"
                is_currently_dual = str(current_dual).lower() == "true"
                if is_currently_dual == dual_side:
                    log.info(f"✅ Position mode is already verified as {'HEDGE' if dual_side else 'ONE_WAY'} via GET")
                    return True
        except Exception as q_err:
            log.warning(f"Failed to query current position mode: {q_err} (will attempt to set anyway)")

        try:
            self.exchange.fapiPrivatePostPositionSideDual({
                "dualSidePosition": "true" if dual_side else "false"
            })
            log.info(f"✅ Position mode set to {'HEDGE' if dual_side else 'ONE_WAY'}")
            return True
        except Exception as e:
            err_str = str(e).lower()
            # -4059 = "No need to change position side" (zaten istenen modda)
            if "no need" in err_str or "already" in err_str or "-4059" in err_str:
                log.debug(f"Position mode already {'HEDGE' if dual_side else 'ONE_WAY'}")
                return True
            log.warning(f"Position mode set failed: {e}")
            return False


    def get_open_positions(self, symbol: str = None) -> list:
        """Açık pozisyonları getir.

        Raises on transport/API failure — callers must distinguish 'no positions'
        from 'fetch failed'. Reconcile relies on this distinction: silently
        returning [] on exception caused the 2026-05-08 stacking bug where
        every API hiccup was interpreted as 'all positions closed', wiping
        local state and letting the next signal re-open + restack TP/SL trios.
        """
        if self.market_type != "futures":
            return []
        positions = self.exchange.fetch_positions([symbol] if symbol else None)
        return [p for p in positions if float(p.get("contracts", 0)) > 0]

    def fetch_realized_pnl(self, symbol: str, since_ms: int,
                           until_ms: Optional[int] = None) -> dict:
        """Sum REALIZED_PNL / COMMISSION / FUNDING_FEE for a symbol+window.

        Reads the USD-M income endpoint (fapiPrivateGetIncome). Soft-fails:
        any transport/API error returns ok=False with zeroed sums so the
        caller can fall back to its estimate — never raises into reconcile.

        ok=False, unposted=True and the costs in "net" when no REALIZED_PNL row is
        there: right after a close that means "not known yet", not 0.
        ok=False, unsupported=True on a market without this read.
        """
        if self.market_type != "futures":
            return {"realized_pnl": 0.0, "commission": 0.0, "funding": 0.0,
                    "net": 0.0, "ok": False, "unsupported": True}
        try:
            bn_sym = self.exchange.market(self.to_ccxt_symbol(symbol))["id"]
        except Exception:
            bn_sym = symbol.replace("/", "")

        totals = {"REALIZED_PNL": 0.0, "COMMISSION": 0.0, "FUNDING_FEE": 0.0}
        pnl_posted = False
        for income_type in totals:
            params = {"symbol": bn_sym, "incomeType": income_type,
                      "startTime": int(since_ms), "limit": 1000}
            if until_ms is not None:
                params["endTime"] = int(until_ms)
            try:
                rows = self.exchange.fapiPrivateGetIncome(params)
            except Exception as e:
                log.warning(f"fetch_realized_pnl({symbol},{income_type}) failed: {e}")
                return {"realized_pnl": 0.0, "commission": 0.0, "funding": 0.0,
                        "net": 0.0, "ok": False}
            for r in (rows or []):
                try:
                    totals[income_type] += float(r.get("income", 0) or 0)
                except (TypeError, ValueError):
                    continue
                if income_type == "REALIZED_PNL":
                    pnl_posted = True

        net = totals["REALIZED_PNL"] + totals["COMMISSION"] + totals["FUNDING_FEE"]
        return {"realized_pnl": totals["REALIZED_PNL"],
                "commission": totals["COMMISSION"],
                "funding": totals["FUNDING_FEE"],
                "net": net, "ok": pnl_posted, "unposted": not pnl_posted}

    def fetch_fills(self, symbol: str, direction: str, since_ms: int,
                    until_ms: Optional[int] = None) -> dict:
        """Account trades of a symbol+window: what the income rows must add up to.

        closed_qty / closed_pnl cover the fills that close `direction`, realized_pnl
        every fill (income rows do not name a side). ok=False if they are not all known.
        """
        week_ms = 7 * 24 * 3600 * 1000          # Binance's limit for one window
        end = int(until_ms) if until_ms is not None else int(_time.time() * 1000) + 5_000
        start = int(since_ms)
        out = {"ok": False, "closed_qty": 0.0, "closed_pnl": 0.0, "realized_pnl": 0.0}
        if end - start > 13 * week_ms:          # opened_at unknown, or past the history
            return out
        try:
            bn_sym = self.exchange.market(self.to_ccxt_symbol(symbol))["id"]
            close_side = "SELL" if direction == "LONG" else "BUY"
            while start <= end:
                rows = self.exchange.fapiPrivateGetUserTrades({
                    "symbol": bn_sym, "startTime": start,
                    "endTime": min(start + week_ms - 1, end), "limit": 1000})
                if len(rows) >= 1000:
                    return out
                for r in rows:
                    pnl = float(r["realizedPnl"])
                    out["realized_pnl"] += pnl
                    if r["side"] == close_side and r.get("positionSide", "BOTH") in ("BOTH", direction):
                        out["closed_qty"] += float(r["qty"])
                        out["closed_pnl"] += pnl
                start += week_ms
        except Exception as e:
            log.warning(f"fetch_fills({symbol}) failed: {e}")
            return out
        out["ok"] = True
        return out


@dataclass
class Position:
    symbol: str
    direction: str          # "LONG" | "SHORT"
    entry: float
    sl: float
    tp1: float
    # tp2 = None signals single-target mode (SMC v2, PR #S5.5). v1 always sets
    # a numeric tp2; v2 single-target setups set None so lifecycle.partial_close
    # TP1 branch full-closes and orchestrator cancels orphan SL.
    tp2: Optional[float]
    size: float             # Kontrat sayısı (toplam — TP1 hit'ten sonra yarısı remaining)
    order_id: str = ""
    sl_order_id: str = ""
    tp1_order_id: str = ""
    tp2_order_id: str = ""
    tp1_hit: bool = False   # TP1 fill oldu mu (server-side detect via reconcile)
    opened_at: str = ""
    closed_at: str = ""
    exit_reason: str = ""   # "TP1" | "TP2" | "SL" | "MANUAL" | "RECONCILED"
    exit_price: float = 0.0
    pnl_usdt: float = 0.0
    # PR C — exchange-truth PnL reconciliation. Defaults keep _restore() of
    # pre-PR-C order_manager_positions.json backward-compatible.
    realized_pnl_exchange: float = 0.0   # net realizedPnl pulled from Binance income endpoint
    commission_paid: float = 0.0         # summed COMMISSION income for this position's fills
    funding_paid: float = 0.0            # summed FUNDING_FEE income over the position lifetime
    pnl_source: str = "estimated"        # "estimated" until reconciled, then "exchange"
    pnl_unconfirmed: bool = False        # Binance had not posted the full PnL at the close
    trace_id: Optional[str] = None       # log correlation across orchestrator → DB
    bar_ts_ms: Optional[int] = None      # bar-aligned timestamp (UTC ms epoch)

    # Per-bar excursion tracking — mirrors engine.lifecycle.Position contract:
    # positive monotonic-max %, never decreasing. Surfaced to TradeJournal at
    # close so Phase 0 evidence can separate H2 (SL too tight) from H3 (price ran far).
    mae_pct: float = 0.0
    mfe_pct: float = 0.0

    # SMC v2 telemetry (PR #S5) — mirrors engine.lifecycle.Position. v1 callers
    # leave these None; v2 entry path (PR #71 _place_v2_entry_order) populates them.
    # Surfaced to DB trades table via bot_runner.position_opened wiring.
    entry_setup_source: Optional[str] = None   # "FVG_PULLBACK" | "OTE_RETRACE" | "V1_LEGACY" | None
    tp1_target_type:    Optional[str] = None   # "LIQUIDITY"    | "FVG_NEAR"    | "RR_PROJECTION" | None
    tp2_target_type:    Optional[str] = None   # "FVG_FAR"      | "FIB_EXT"     | "NONE"          | None
    bars_to_pullback:   Optional[int] = None   # bars elapsed AWAITING_PULLBACK → IN_ZONE

    # Warehouse telemetry (Phase 3.2) — market-state snapshot at entry time.
    # Persisted to DB for post-mortem analysis via bot_runner.position_opened.
    # All default None so existing callers remain unaffected.
    adx_value:          Optional[float] = None  # ADX indicator value at entry
    atr_value:          Optional[float] = None  # ATR indicator value at entry
    funding_rate:       Optional[float] = None  # Funding rate at entry (from exchange)
    confluence_details: Optional[dict]  = None  # Sub-scores, reasons, HTF/MTF biases

    # Single-target (tp2=None) partial closes; two-target positions never set these.
    closed_size: float = 0.0        # part of `size` already closed
    closed_pnl: float = 0.0         # gross PnL estimate of that part
    # Market close with unknown outcome: client_id, amount, price, reason,
    # closed_before (closed_size when it was sent) and contracts_before (exchange
    # contracts at that time, None if unreadable)
    pending_close: Optional[dict] = None
    # Replaced SL/TP ids not confirmed cancelled yet; retried until they are gone
    stale_order_ids: List[str] = field(default_factory=list)

    def update_excursion(self, high: float, low: float) -> None:
        """Update mae_pct/mfe_pct from this bar's price extremes.

        Same contract as engine.lifecycle.Position.update_excursion:
        LONG: adverse = bar low below entry; favorable = bar high above entry.
        SHORT: adverse = bar high above entry; favorable = bar low below entry.
        Monotonic max — values only grow. Zero or negative inputs ignored.
        """
        if self.entry <= 0 or high <= 0 or low <= 0:
            return
        if self.direction == "LONG":
            adverse = max(0.0, (self.entry - low) / self.entry * 100.0)
            favorable = max(0.0, (high - self.entry) / self.entry * 100.0)
        else:  # SHORT
            adverse = max(0.0, (high - self.entry) / self.entry * 100.0)
            favorable = max(0.0, (self.entry - low) / self.entry * 100.0)
        if adverse > self.mae_pct:
            self.mae_pct = adverse
        if favorable > self.mfe_pct:
            self.mfe_pct = favorable


def _marks_entry(method):
    """Let kill_switch() see an entry whose position is not tracked yet."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        me = threading.get_ident()
        self._entering.add(me)
        self._opening.add(me)
        try:
            return method(self, *args, **kwargs)
        finally:
            self._entering.discard(me)
            self._opening.discard(me)
    return wrapper


_closing_lock = threading.Lock()


def _marks_closing(method):
    """Pause the entry's SL/TP verify while the position is being closed."""
    @functools.wraps(method)
    def wrapper(self, pos, *args, **kwargs):
        # A count: two threads can close the same position at once.
        with _closing_lock:
            pos._closing = getattr(pos, "_closing", 0) + 1
        try:
            return method(self, pos, *args, **kwargs)
        finally:
            with _closing_lock:
                pos._closing -= 1
    return wrapper


class OrderManager:
    """Pozisyon açma + server-side TP/SL + reconciliation.

    v2.2 refactor:
    - TP1/TP2 server-side TAKE_PROFIT_MARKET orders (0ms execution)
    - reconcile() her cycle başı Binance ↔ local sync
    - check_positions() → backup polling fallback (network kopukluğu vs.)
    """

    def __init__(self, client: BinanceClient, dry_run: bool = True,
                 on_position_change=None, state_dir: Optional[str] = None,
                 orphan_protector=None,
                 trade_journal: "Optional[TradeJournal]" = None,
                 hedge_mode: bool = False,
                 max_entry_drift_pct: float = 0.0):
        self.client = client
        self.hedge_mode = hedge_mode
        self.dry_run = dry_run
        # Entry-drift guard: reject a market entry when the LIVE price has run
        # more than this % from the signal entry (or already past TP1), which
        # would leave the position SL-only with a TP that Binance rejects as
        # -2021 'would immediately trigger'. 0.0 = disabled (backward-compat).
        # See test_entry_drift_guard.py for the 2026-05-31 live incident.
        self.max_entry_drift_pct = max_entry_drift_pct
        # PR C — periodic PnL audit sweep (overridden by bot_runner wiring).
        self.enable_pnl_audit = True
        self.pnl_audit_every_cycles = 20
        self._pnl_audit_cycle = 0
        # PR B — post-placement protection verification. Default OFF in code
        # (like max_entry_drift_pct); bot_runner enables it from config (default
        # true) so unit tests that don't wire config keep the old behavior and
        # take no 2.5s verify sleeps.
        self.enable_post_placement_verify = False
        self.verify_delay_sec = 2.5
        self.verify_max_attempts = 3
        self.rollback_on_sl_failure = True
        self.positions: List[Position] = []
        # B1 (W1.4): positions listesine bot cycle thread'i + backend API tarafı
        # erişir. Bileşik diziler (kontrol-et-ve-sil, yürü-ve-sil, persist
        # snapshot'ı) RLock korumalı yardımcılardan geçer; kilit ASLA ağ I/O'su
        # boyunca tutulmaz. Tasarım: docs/dev/2026-07-15-b1-ordermanager-positions-lock.md
        self._positions_lock = threading.RLock()
        # Threads between the start of open_position() and tracking the position.
        self._entering: set = set()
        # Threads anywhere in open_position(), the SL/TP verify included.
        self._opening: set = set()
        # () -> bool, asked right before an entry order. Set by SafeOrchestrator;
        # BotRunner.stop() replaces it.
        self.entry_halted = None
        # (symbols) -> None, called by each reconcile() with the exchange positions
        # the bot does not track. Set by SafeOrchestrator when the lock is on.
        self.on_unknown_positions = None
        self.kill_entry_wait_sec = 10.0
        self.closed_positions: List[Position] = []  # son kapanan pozisyon history (DB'ye yazılır)
        # M4: per-sweep (trade_id, old_pnl, new_pnl) tuples produced by
        # audit_realized_pnl; drained by SafeOrchestrator STEP5 to back-correct
        # the breaker's consecutive-loss counter (default-OFF).
        self._last_pnl_corrections: list = []
        self.on_position_change = on_position_change  # callback (event_type, position) — WS push için
        self.orphan_protector = orphan_protector
        # Trade journal — writes a full TradeSnapshot (entry+exit atomically)
        # per closed trade in _record_close. None = no-op (backwards-compat for
        # backtest / unit-test paths). See PR fix/production-trade-journal +
        # feat/journal-order-manager-hook stack: this hook captures the bulk
        # of real production closes (TP1/TP2/SL/RECONCILED) that go through
        # OrderManager.reconcile() rather than SafeOrchestrator.
        self.trade_journal = trade_journal

        # Persistence — state_dir=None disables it (keeps old test fixtures working).
        # When set, self.positions is mirrored to a JSON file after every state
        # change so a restart picks up the same open positions and PositionGuard's
        # duplicate-direction check stays effective. See 2026-05-08 stacking bug
        # for why this matters in production.
        self._state_dir: Optional[Path] = Path(state_dir) if state_dir else None
        self._state_file: Optional[Path] = (
            self._state_dir / "order_manager_positions.json" if self._state_dir else None
        )
        if self._state_dir is not None:
            self._restore()

    # ─────────────────────────────────────────────────────────────
    # TP/SL Retry & Repair Helpers
    # ─────────────────────────────────────────────────────────────

    @staticmethod
    def _is_transient_error(exc: Exception) -> bool:
        """Return True if the exchange error is likely transient and retryable.

        Retryable: network timeout, rate limit, server overload, disconnected.
        Non-retryable: insufficient balance, invalid symbol, bad params, etc.
        """
        err = str(exc).lower()
        transient_markers = (
            "timeout", "timed out", "rate limit", "ratelimit",
            "-1001", "disconnected", "-1003", "too many",
            "-1015", "too many orders", "service unavailable",
            "503", "502", "504", "internal error", "network",
            "econnreset", "econnrefused", "epipe",
        )
        return any(m in err for m in transient_markers)

    @staticmethod
    def _is_unreachable_error(exc: Exception) -> bool:
        """Return True if the TP order is unreachable due to price already passed.

        Binance -2021 'Order would immediately trigger' means stop price is
        already past current market price. Repairing such TP is pointless —
        position is in profit zone. Sentinel handling prevents infinite retry
        loops (see PR #102a — LINK/USDT SHORT incident 2026-05-28 14:41 UTC).

        Markers:
          - binance code -2021
          - 'would immediately trigger' text (non-code variant)
        """
        err = str(exc).lower()
        unreachable_markers = (
            "-2021",
            "would immediately trigger",
        )
        return any(m in err for m in unreachable_markers)

    @staticmethod
    def _entry_drift_rejection(direction: str, live_price: float, entry: float,
                              tp1: float, max_drift_pct: float) -> Optional[str]:
        """Return a rejection reason if the live price has drifted too far from
        the signal entry to safely open, else None (allow).

        Two independent conditions, either of which rejects:
          1. |live - entry| / entry exceeds max_drift_pct — the market ran away
             from the signal; entering now chases a degraded reward.
          2. The live price has already reached/passed TP1 in the profit
             direction (LONG: live >= tp1, SHORT: live <= tp1) — the take-profit
             is unplaceable (Binance -2021) and the position would be SL-only.

        Fail-open: a non-positive entry/live or max_drift_pct <= 0 (disabled)
        returns None. NOTE (H4): the OrderManager.open_position CALL SITE owns
        price-fetch-failure semantics and fails CLOSED (rejects the entry) on a
        fetch exception or non-positive live price; this pure helper keeps its
        fail-open contract for callers that pass an already-validated price.
        """
        if max_drift_pct <= 0 or entry <= 0 or live_price <= 0:
            return None
        drift_pct = abs(live_price - entry) / entry * 100.0
        if drift_pct > max_drift_pct:
            return (f"entry drift {drift_pct:.2f}% > max {max_drift_pct:.2f}% "
                    f"(signal={entry:.6g}, live={live_price:.6g})")
        if tp1 and tp1 > 0:
            past_tp1 = ((direction == "LONG" and live_price >= tp1)
                        or (direction == "SHORT" and live_price <= tp1))
            if past_tp1:
                return (f"live {live_price:.6g} already past TP1 {tp1:.6g} "
                        f"({direction}) — TP unplaceable")
        return None

    @staticmethod
    def _is_real_oid(oid) -> bool:
        """Return True iff `oid` is a real Binance order id (not empty, not sentinel).

        Guards call-sites that interpret a truthy `position.order_id / .tp1_order_id
        / .sl_order_id` as a pending live order on Binance. Sentinel value
        `_TP_UNREACHABLE_SENTINEL` is truthy but represents "we tried, failed
        permanently, do not retry and do not interpret as live order".

        Use cases where this check is mandatory:
          - reconcile's TP1 fill detection (prevents false "TP1 hit" when
            sentinel set)
          - _estimate_exit_price's phantom TP2 hit detection
          - _cancel_position_siblings to avoid wasteful cancel_order() calls
            on a sentinel id
        """
        return bool(oid) and oid != _TP_UNREACHABLE_SENTINEL

    def _cancel_algo_order(self, algo_id: str) -> str:
        """Cancel a single server-side algo order (SL/TP) by its algoId.

        The bot places SL/TP via create_order(STOP_MARKET/TAKE_PROFIT_MARKET),
        which Binance routes to the conditional/algo system; create_order returns
        the *algoId* as `id`, so `pos.sl_order_id`/`tp1_order_id`/`tp2_order_id`
        ARE algoIds. The regular cancel_order(orderId) endpoint returns Binance
        -2011 'Unknown order sent' for an algoId — so algo orders MUST be
        cancelled via DELETE /fapi/v1/algo/futures/order (algoId). This is the
        root-cause fix for orphan SL/TP that survived position closes and for
        break-even moves that left a duplicate (un-cancelled) SL.

        Returns 'cancelled' | 'missing' | 'failed'.
        """
        try:
            self.client.exchange.fapiPrivateDeleteAlgoOrder({"algoId": algo_id})
            return "cancelled"
        except ccxt.OrderNotFound:
            return "missing"
        except Exception as e:  # noqa: BLE001 — best-effort cleanup, never propagate
            log.warning(f"[cleanup] algo-cancel failed for algoId={algo_id}: {e}")
            return "failed"

    def _cancel_order_any(self, oid: str, ccxt_sym: str) -> str:
        """Cancel an order by id, transparently handling BOTH regular orders
        and server-side algo orders (the SL/TP legs the bot places).

        Tries the regular cancel_order first; on OrderNotFound — which Binance
        also returns as -2011 'Unknown order sent' when an algoId is sent to the
        regular cancel endpoint — falls back to the algo-cancel endpoint.

        Returns 'cancelled' | 'missing' | 'failed'.
        """
        try:
            self.client.exchange.cancel_order(oid, ccxt_sym)
            return "cancelled"
        except ccxt.OrderNotFound:
            # Either genuinely gone, OR an algo order that hit the wrong endpoint
            # (-2011). Disambiguate by trying the algo-cancel endpoint.
            return self._cancel_algo_order(oid)
        except Exception:  # noqa: BLE001 — caller logs with label context
            return "failed"

    def _retry_tp_order(
        self,
        *,
        ccxt_sym: str,
        order_type: str,
        side: str,
        amount: float,
        params: dict,
        label: str,
        symbol: str,
        direction: str,
        entry_order_id: str,
        sl_order_id: str,
        price_display: float,
        tp1_order_id: str = "",
        max_attempts: int = 3,
        base_delay: float = 1.0,
    ) -> str:
        """Place a TP (or SL repair) order with retry on transient errors.

        Returns:
          - order_id (truthy string) on success
          - "" on exhausted retries (non-unreachable non-transient errors)
          - "UNREACHABLE" sentinel when Binance -2021 'would immediately
            trigger' — price already past TP target. Sentinel stops infinite
            repair loops (PR #102a).

        TP orders are reduceOnly — idempotent and safe to retry. If a previous
        attempt actually went through but we didn't see the response (timeout),
        placing a duplicate reduceOnly is harmless: Binance will either accept
        it (creating a second order that both reduce) or reject it if the
        position is already fully covered.

        Non-transient errors (insufficient balance, bad symbol) fail immediately
        without retry to avoid wasting attempts.
        """
        # Round stopPrice inside params using the exchange's price precision as a safety net
        if not self.dry_run and "stopPrice" in params:
            try:
                raw_price = params["stopPrice"]
                res = self.client.exchange.price_to_precision(ccxt_sym, raw_price)
                if res is not None:
                    params["stopPrice"] = float(res)
                    price_display = float(res)
            except Exception as e:
                log.warning(f"Failed to format stopPrice using exchange precision for {symbol} in _retry_tp_order: {e}")

        stop_price = params.get("stopPrice", price_display)
        for attempt in range(1, max_attempts + 1):
            try:
                order = self.client.exchange.create_order(
                    ccxt_sym, order_type, side, amount, params=params,
                )
                oid = order.get("id", "") if isinstance(order, dict) else ""
                log.info(
                    f"  ↳ {label} @ {price_display:.4f} (size={amount:.4f}) | "
                    f"order_id={oid}"
                    + (f" (attempt {attempt})" if attempt > 1 else "")
                )
                return oid
            except Exception as e:
                # Unreachable errors (price already past TP target) are a
                # special category — return sentinel immediately, no retry.
                if self._is_unreachable_error(e):
                    log.critical(
                        "order_manager.tp_unreachable: %s %s tp_leg=%s "
                        "entry_order_id=%s sl_order_id=%s error=%s — "
                        "position likely in profit zone, repair skipping",
                        symbol, direction, label,
                        entry_order_id, sl_order_id,
                        e,
                        extra={
                            "event": "order_manager.tp_unreachable",
                            "symbol": symbol,
                            "direction": direction,
                            "tp_leg": label,
                            "entry_order_id": entry_order_id,
                            "sl_order_id": sl_order_id,
                            "error": str(e),
                        },
                    )
                    return _TP_UNREACHABLE_SENTINEL
                is_transient = self._is_transient_error(e)
                if not is_transient or attempt == max_attempts:
                    log.warning(
                        "order_manager.tp_placement_failed_after_sl: %s %s "
                        "tp_leg=%s entry_order_id=%s sl_order_id=%s "
                        "tp1_order_id=%s error=%s attempts=%d/%d",
                        symbol, direction, label,
                        entry_order_id, sl_order_id, tp1_order_id,
                        e, attempt, max_attempts,
                        exc_info=True,
                        extra={
                            "event": "order_manager.tp_placement_failed_after_sl",
                            "symbol": symbol,
                            "direction": direction,
                            "tp_leg": label,
                            "entry_order_id": entry_order_id,
                            "sl_order_id": sl_order_id,
                            "tp1_order_id": tp1_order_id,
                            "error": str(e),
                            "attempt": attempt,
                            "max_attempts": max_attempts,
                            "retryable": is_transient,
                        },
                    )
                    return ""
                # Transient error, more attempts left — backoff and retry.
                delay = base_delay * (2 ** (attempt - 1))
                log.info(
                    f"  ↳ {label} attempt {attempt}/{max_attempts} failed "
                    f"(transient): {e} — retrying in {delay:.1f}s"
                )
                _time.sleep(delay)
        return ""  # unreachable but defensive

    def _exchange_contracts(self, pos: "Position", bn_positions: list) -> float:
        """Contracts the exchange shows for `pos`; 0.0 when it is not listed."""
        for p in bn_positions:
            if _strip_contract_suffix(p["symbol"]) != pos.symbol:
                continue
            if self.hedge_mode and str(p.get("side", "")).upper() not in (pos.direction, ""):
                continue
            return float(p.get("contracts", 0))
        return 0.0

    def _remaining_size(self, pos: "Position", bn_positions: list) -> float:
        """Open quantity of `pos`, read from the exchange.

        A partly filled order can leave any amount, so it cannot be derived from
        pos.size. Capped at the tracked size (half of it once TP1 of a two-target
        position filled, what is not closed yet for a single target): contracts
        added outside the bot are not ours to close.
        Falls back to the tracked size when the position is not listed.
        """
        if pos.tp2 is None:
            tracked = self._owned_size(pos)
        else:
            tracked = pos.size / 2 if pos.tp1_hit else pos.size
        contracts = self._exchange_contracts(pos, bn_positions)
        return min(contracts, tracked) if contracts > 0 else tracked

    @staticmethod
    def _owned_size(pos: "Position") -> float:
        """Contracts of `pos` not closed yet. Rounded: float noise such as
        0.3 - 0.1 = 0.19999999999999998 would be truncated a whole step down."""
        return round(max(pos.size - pos.closed_size, 0.0), 8)

    def _book_closed_up_to(self, pos: "Position", closed: float, price: float) -> None:
        """Raise `closed_size` of a tp2=None position to `closed`, at about `price`.

        Takes the new total, not a delta: reconcile and an API-thread close can
        both see the same fill, and it must count once.
        """
        sign = 1 if pos.direction == "LONG" else -1
        with self._plock():
            qty = round(closed - pos.closed_size, 8)
            if qty > 0:
                pos.closed_size = round(closed, 8)
                pos.closed_pnl += (price - pos.entry) * qty * sign

    def _lookup_close_fill(self, pos: "Position", client_id: str) -> Optional[float]:
        """Filled quantity of a market close by its client id; None if unknown.

        Contract counts cannot answer this: an SL fill or a manual trade changes
        them too.
        """
        try:
            order = self.client.exchange.fetch_order(
                None, self.client.to_ccxt_symbol(pos.symbol),
                params={"origClientOrderId": client_id})
        except ccxt.OrderNotFound:
            return 0.0                          # never reached the exchange
        except Exception as e:
            log.warning(f"Close lookup failed for {pos.symbol}: {e}")
            return None
        if not isinstance(order, dict) or order.get("status") == "open":
            return None
        try:
            return float(order["filled"])
        except (KeyError, TypeError, ValueError):
            return None

    def _settle_pending_close(self, pos: "Position") -> Optional[bool]:
        """Resolve a market close of unknown outcome.

        Returns True if it closed all the bot owned, False if it did not (what
        filled is booked), None while still unknown.
        """
        pending = pos.pending_close
        if pending is None:
            return False
        filled = self._lookup_close_fill(pos, pending["client_id"])
        if filled is None:
            return None
        with self._plock():
            if pos.pending_close is not pending:
                return None                     # another thread moved on meanwhile
            self._book_closed_up_to(
                pos, pending["closed_before"] + filled, pending["price"])
            pos.pending_close = None
        return filled >= pending["amount"] - 1e-9

    def _resend_is_safe(self, pos: "Position", contracts: Optional[float]) -> bool:
        """Whether a close may be sent although an earlier one is unconfirmed.

        Only if every contract is the bot's: none were outside when the earlier
        close was sent and none are now. Then whatever is open is the remainder.
        """
        with self._plock():
            pending = pos.pending_close
            if pending is None or not contracts or pending["contracts_before"] is None:
                return False
            if (pending["contracts_before"] > pos.size - pending["closed_before"] + 1e-9
                    or contracts > self._owned_size(pos) + 1e-9):
                return False
            self._book_closed_up_to(pos, pos.size - contracts, pending["price"])
            pos.pending_close = None
            return True

    def _book_exchange_reduction(self, pos: "Position", contracts: float,
                                 live_ids: set) -> None:
        """Book a tp2=None reduction seen by reconcile at the leg that caused it."""
        if pos.pending_close is not None:
            return                              # that close may explain it
        reduced = self._owned_size(pos) - contracts
        if contracts <= 0 or reduced <= 1e-9:
            return
        if self._is_real_oid(pos.sl_order_id) and pos.sl_order_id not in live_ids:
            price = pos.sl
        elif self._is_real_oid(pos.tp1_order_id) and pos.tp1_order_id not in live_ids:
            price = pos.tp1
        else:                                   # both legs live: closed by hand
            try:
                price = float(self.client.get_price(pos.symbol))
            except Exception:
                price = pos.entry
        self._book_closed_up_to(pos, pos.size - contracts, price)
        log.info(f"RECONCILE: {pos.symbol} {pos.direction} reduced by {reduced:.8g} "
                 f"@ ~{price:.6g}, {contracts:.8g} left")

    def _unclosed_after_market(self, pos: "Position", order, amount: float,
                               before: Optional[float]) -> Optional[str]:
        """Why a market close is not confirmed complete, or None if it is.

        Trusts the order's filled amount; without a full fill there, re-reads the
        position and compares it with what should be left (`before` - `amount`,
        so contracts added outside the bot do not count as unclosed).
        """
        try:
            if float(order.get("filled") or 0) >= amount:
                return None
        except (AttributeError, TypeError, ValueError):
            pass
        try:
            left = self._exchange_contracts(pos, self.client.get_open_positions())
        except Exception as e:
            return f"close not confirmed, position read failed: {e}"
        if left > max((before or 0.0) - amount, 0.0) + 1e-9:
            return f"partly filled, exchange still shows {left}"
        return None

    def _unclosed_single_target(self, pos: "Position", order,
                                pending: dict) -> Optional[str]:
        """`_unclosed_after_market` for tp2=None, which also keeps the books.

        Looks the order up when the response shows no full fill. A partial fill
        is booked, so a retry sends only the rest; an unknown one stays pending.
        """
        amount = pending["amount"]
        try:
            filled = float(order.get("filled") or 0)
        except (AttributeError, TypeError, ValueError):
            filled = 0.0
        if filled < amount:
            filled = max(filled, self._lookup_close_fill(pos, pending["client_id"]) or 0.0)
        if filled >= amount:
            return None
        if filled > 0:
            self._book_closed_up_to(pos, pending["closed_before"] + filled, pending["price"])
            return f"partly filled: {filled} of {amount}"
        why = self._unclosed_after_market(pos, order, amount, pending["contracts_before"])
        if why:
            pos.pending_close = pending
        return why

    @staticmethod
    def _algo_rows(algo_orders: list) -> dict:
        """algoId -> (live quantity, clientAlgoId); quantity 0.0 if unreadable."""
        out = {}
        for a in algo_orders:
            try:
                qty = float(a.get("quantity") or 0)
            except (TypeError, ValueError):
                qty = 0.0
            out[str(a.get("algoId", ""))] = (qty, a.get("clientAlgoId"))
        return out

    def _resize_single_target_orders(self, pos: "Position", live: dict,
                                     bn_positions: list) -> None:
        """Shrink the live SL/TP of a tp2=None position to the open quantity.

        Binance's docs do not say whether an oversized reduceOnly stop is trimmed
        or rejected at trigger, and hedge mode has no reduceOnly at all, so the
        quantity is kept exact. The new order goes in before the old one is
        cancelled; if it is refused (also -2022/-2021) the old one stays and the
        next cycle tries again. One attempt only: the old order still protects.
        The client id is derived from the order being replaced, so a replacement
        whose response was lost is found and adopted instead of placed twice.
        """
        if pos.pending_close is not None:
            return                              # open quantity unknown: touch nothing
        ccxt_sym = self.client.to_ccxt_symbol(pos.symbol)
        pos.stale_order_ids = [
            oid for oid in pos.stale_order_ids
            if oid in live and self._cancel_order_any(oid, ccxt_sym) == "failed"]

        try:
            target = float(self.client.exchange.amount_to_precision(
                ccxt_sym, self._remaining_size(pos, bn_positions)))
        except Exception as e:
            log.warning(f"Resize skipped for {pos.symbol}, old SL/TP kept: {e}")
            return
        if target <= 0:
            return

        for label, attr, order_type, stop in (
                ("SL_RESIZE", "sl_order_id", "STOP_MARKET", pos.sl),
                ("TP1_RESIZE", "tp1_order_id", "TAKE_PROFIT_MARKET", pos.tp1)):
            old_oid = getattr(pos, attr)
            if old_oid not in live:
                continue                        # none, or just placed
            old_qty = live[old_oid][0]
            if old_qty == 0.0:
                log.warning(f"{label}: live quantity of {old_oid} ({pos.symbol}) "
                            f"unreadable, order kept as is")
            if old_qty <= target + 1e-9:
                continue
            client_id = uuid.uuid5(uuid.NAMESPACE_OID, "|".join((
                label, pos.symbol, pos.direction, old_oid))).hex
            new_oid = next((oid for oid, (_, cid) in live.items() if cid == client_id), "")
            if not new_oid:
                params = {"stopPrice": stop, "clientAlgoId": client_id}
                if self.hedge_mode:
                    params["positionSide"] = pos.direction
                else:
                    params["reduceOnly"] = True
                new_oid = self._retry_tp_order(
                    ccxt_sym=ccxt_sym, order_type=order_type,
                    side="sell" if pos.direction == "LONG" else "buy",
                    amount=target, params=params, label=label,
                    symbol=pos.symbol, direction=pos.direction,
                    entry_order_id=pos.order_id, sl_order_id=pos.sl_order_id,
                    price_display=stop, tp1_order_id=pos.tp1_order_id, max_attempts=1,
                )
            if not self._is_real_oid(new_oid):
                log.warning(f"{label} failed for {pos.symbol}: keeping {old_oid} "
                            f"(size {old_qty:.8g}, open {target:.8g})")
                continue
            # Atomic with the discard in _fallback_close (API thread): either it
            # sees the new id and cancels it, or we see the close and do.
            with self._plock():
                tracked = pos in self.positions
                if tracked:
                    setattr(pos, attr, new_oid)
                    pos.stale_order_ids.append(old_oid)
            if not tracked:
                self._cancel_order_any(new_oid, ccxt_sym)
                return
            self._persist()                     # a restart must know both ids
            if self._cancel_order_any(old_oid, ccxt_sym) == "failed":
                log.warning(f"{label}: old order {old_oid} of {pos.symbol} not "
                            f"cancelled, retrying next cycle")
            else:
                pos.stale_order_ids.remove(old_oid)

    def _repair_missing_protection_orders(
        self, bn_order_ids: set, algo_fetch_ok: bool = True,
        bn_positions: Optional[list] = None,
    ) -> List[Position]:
        """Re-send TP1/TP2 orders for positions that have empty order IDs.

        ``algo_fetch_ok`` reports whether this cycle's algo-order fetch
        succeeded. When it failed, ``bn_order_ids`` holds NO algoIds, so every
        live SL/TP (which ARE algoIds) would falsely look 'absent' — the
        set-but-absent SL repair is suppressed to avoid re-placing a still-live
        SL (duplicate-SL churn on a transient API hiccup).

        ``bn_positions`` (this cycle's exchange positions) sizes the orders of a
        single-target position to what is really open. Two-target sizing does
        not use it.

        Called from reconcile() after the TP1-hit detection pass. This is the
        safety net that catches:
        - Historical positions opened before the TP retry fix
        - Positions where all 3 retry attempts were exhausted
        - Positions created during a crash/restart window

        Only attempts repair when:
        1. Position is open (still in self.positions)
        2. The position hasn't been TP1-hit (for TP1 repair)
        3. The order ID is empty (never successfully placed)
        4. tp2 is not None (for TP2 repair; single-target has no TP2)

        Returns the positions closed at market here (-2021), so
        reconcile() reports them and the breaker/lifecycle see the close.
        """
        closed: List[Position] = []
        for pos in self._positions_snapshot():  # F4: _fallback_close listeyi mutasyona uğratır
            ccxt_sym = self.client.to_ccxt_symbol(pos.symbol)
            reverse_side = "sell" if pos.direction == "LONG" else "buy"
            is_single_target = pos.tp2 is None
            open_size = (self._remaining_size(pos, bn_positions or [])
                         if is_single_target else pos.size)
            tp1_size = open_size if is_single_target else pos.size / 2
            tp2_size = 0.0 if is_single_target else pos.size - tp1_size

            # Round sizes using the exchange's amount precision to avoid stepSize/lotSize errors on Binance
            if not self.dry_run:
                try:
                    res1 = self.client.exchange.amount_to_precision(ccxt_sym, tp1_size)
                    if res1 is not None:
                        tp1_size = float(res1)
                    if not is_single_target:
                        res2 = self.client.exchange.amount_to_precision(ccxt_sym, tp2_size)
                        if res2 is not None:
                            tp2_size = float(res2)
                except Exception as e:
                    log.warning(f"Failed to format TP sizes using exchange precision for {pos.symbol}: {e}")

            # ── Repair SL if missing (highest priority — unprotected position) ──
            # "Missing" = never placed (empty id) OR placed-then-vanished: the
            # tracked algoId is no longer in the live order set (bn_order_ids,
            # which includes algoIds). The latter catches an SL that was
            # cancelled/lost while the position stayed open (exchange-side
            # cancel, failed BE-move, a stray cancel-all). Closes are processed
            # BEFORE repair, so a still-open position whose SL is absent
            # genuinely lost it (an SL fill would have closed the position).
            # UNREACHABLE sentinel is excluded via _is_real_oid (do not churn).
            # Gated on algo_fetch_ok: if the algo fetch failed this cycle,
            # bn_order_ids has no algoIds and every live SL would look absent.
            sl_absent_on_exchange = (
                algo_fetch_ok
                and self._is_real_oid(pos.sl_order_id)
                and pos.sl_order_id not in bn_order_ids
            )
            if not pos.sl_order_id or sl_absent_on_exchange:
                if sl_absent_on_exchange:
                    # Stale id: clear it so _retry_tp_order treats this as a
                    # fresh placement and overwrites with the new algoId below.
                    pos.sl_order_id = ""
                log.critical(
                    "order_manager.repair_missing_sl: %s %s "
                    "— re-sending protection order",
                    pos.symbol, pos.direction,
                    extra={
                        "event": "order_manager.repair_missing_sl",
                        "symbol": pos.symbol,
                        "direction": pos.direction,
                    },
                )
                # SL repair TAM boyutu korur (emir tamamen kayıp dalı — yarı
                # boyut çıplak pozisyon riski yaratır). Sadece TP1/TP2 ile
                # simetrik precision rounding uygula (stepSize hatası önlenir).
                sl_amount = open_size
                if not self.dry_run:
                    try:
                        res_sl = self.client.exchange.amount_to_precision(ccxt_sym, sl_amount)
                        if res_sl is not None:
                            sl_amount = float(res_sl)
                    except Exception as e:
                        log.warning(
                            f"Failed to format SL size using exchange precision "
                            f"for {pos.symbol}: {e}"
                        )
                sl_repair_params = {"stopPrice": pos.sl}
                if self.hedge_mode:
                    sl_repair_params["positionSide"] = pos.direction
                else:
                    sl_repair_params["reduceOnly"] = True
                new_sl_oid = self._retry_tp_order(
                    ccxt_sym=ccxt_sym,
                    order_type="STOP_MARKET",
                    side=reverse_side,
                    amount=sl_amount,
                    params=sl_repair_params,
                    label="SL_REPAIR",
                    symbol=pos.symbol,
                    direction=pos.direction,
                    entry_order_id=pos.order_id,
                    sl_order_id="",
                    price_display=pos.sl,
                    tp1_order_id=pos.tp1_order_id or "",
                )
                if self._is_real_oid(new_sl_oid):
                    pos.sl_order_id = new_sl_oid
                elif new_sl_oid == _TP_UNREACHABLE_SENTINEL:
                    # F4 (2026-07-11 spec): SL repair'de -2021 = fiyat SL'nin zarar
                    # tarafında; pozisyon korumasız VE stop seviyesi aşılmış durumda.
                    # Sentineli saklamak repair'i kalıcı susturuyordu. Stop fiilen
                    # gerçekleşti → pozisyonu market-close et (fail-closed).
                    log.critical(
                        "order_manager.sl_repair_unreachable_closing: %s %s — price "
                        "already beyond SL; closing position at market (fail-closed)",
                        pos.symbol, pos.direction,
                        extra={"event": "order_manager.sl_repair_unreachable_closing",
                               "symbol": pos.symbol, "direction": pos.direction},
                    )
                    pos.sl_order_id = ""
                    if self._fallback_close(pos, pos.sl, "SL_REPAIR_UNREACHABLE"):
                        closed.append(pos)
                    continue

            # Repair TP1 if missing and not yet hit. A single target has no TP2
            # behind it, so a parked UNREACHABLE sentinel is tried again too.
            if not pos.tp1_hit and (
                not pos.tp1_order_id
                or (is_single_target and not self._is_real_oid(pos.tp1_order_id))
            ):
                log.critical(
                    "order_manager.repair_missing_tp: %s %s tp_leg=TP1 "
                    "— re-sending protection order",
                    pos.symbol, pos.direction,
                    extra={
                        "event": "order_manager.repair_missing_tp",
                        "symbol": pos.symbol,
                        "direction": pos.direction,
                        "tp_leg": "TP1",
                    },
                )
                tp1_params = {"stopPrice": pos.tp1}
                if self.hedge_mode:
                    tp1_params["positionSide"] = pos.direction
                else:
                    tp1_params["reduceOnly"] = True
                new_tp1_oid = self._retry_tp_order(
                    ccxt_sym=ccxt_sym,
                    order_type="TAKE_PROFIT_MARKET",
                    side=reverse_side,
                    amount=tp1_size,
                    params=tp1_params,
                    label="TP1_REPAIR",
                    symbol=pos.symbol,
                    direction=pos.direction,
                    entry_order_id=pos.order_id,
                    sl_order_id=pos.sl_order_id,
                    price_display=pos.tp1,
                )
                if is_single_target and new_tp1_oid == _TP_UNREACHABLE_SENTINEL:
                    # Price is already past the only target: the TP would have
                    # filled, so take it at market. If the close fails, the SL and
                    # tracking stay and the empty id retries next cycle.
                    log.critical(
                        "order_manager.tp_repair_unreachable_closing: %s %s — price "
                        "already past the only TP; closing position at market",
                        pos.symbol, pos.direction,
                        extra={"event": "order_manager.tp_repair_unreachable_closing",
                               "symbol": pos.symbol, "direction": pos.direction},
                    )
                    pos.tp1_order_id = ""
                    if self._fallback_close(pos, pos.tp1, "TP_REPAIR_UNREACHABLE"):
                        closed.append(pos)
                    continue
                if new_tp1_oid:
                    pos.tp1_order_id = new_tp1_oid

            # Repair TP2 if missing (only for dual-target)
            if not is_single_target and not pos.tp2_order_id:
                log.critical(
                    "order_manager.repair_missing_tp: %s %s tp_leg=TP2 "
                    "— re-sending protection order",
                    pos.symbol, pos.direction,
                    extra={
                        "event": "order_manager.repair_missing_tp",
                        "symbol": pos.symbol,
                        "direction": pos.direction,
                        "tp_leg": "TP2",
                    },
                )
                tp2_params = {"stopPrice": pos.tp2}
                if self.hedge_mode:
                    tp2_params["positionSide"] = pos.direction
                else:
                    tp2_params["reduceOnly"] = True
                new_tp2_oid = self._retry_tp_order(
                    ccxt_sym=ccxt_sym,
                    order_type="TAKE_PROFIT_MARKET",
                    side=reverse_side,
                    amount=tp2_size,
                    params=tp2_params,
                    label="TP2_REPAIR",
                    symbol=pos.symbol,
                    direction=pos.direction,
                    entry_order_id=pos.order_id,
                    sl_order_id=pos.sl_order_id,
                    price_display=pos.tp2,
                    tp1_order_id=pos.tp1_order_id,
                )
                if new_tp2_oid:
                    pos.tp2_order_id = new_tp2_oid

        return closed

    # ─────────────────────────────────────────────────────────────
    # Open / Close
    # ─────────────────────────────────────────────────────────────

    @staticmethod
    def _extract_filled_amount(entry_order: dict, fallback_size: float) -> float:
        """Return actual filled amount from an exchange order response.

        Binance/CCXT responses are not perfectly stable across endpoints and
        versions. Prefer fill fields when present; fall back to requested size
        so rollback still attempts to close the whole intended entry.
        """
        for key in ("filled", "executedQty", "amount", "origQty"):
            raw = entry_order.get(key) if isinstance(entry_order, dict) else None
            if raw in (None, ""):
                continue
            try:
                amount = float(raw)
            except (TypeError, ValueError):
                continue
            if amount > 0:
                return amount
        return fallback_size

    def _rollback_entry_after_protection_failure(
        self,
        ccxt_sym: str,
        rollback_side: str,
        rollback_size: float,
        symbol: str,
        direction: str,
        entry_order_id: str,
        original_error: Exception,
    ) -> bool:
        """Best-effort reduceOnly market close after SL placement failure.

        This is the critical orphan-prevention safety net: if the market entry
        filled but the protective SL could not be placed, immediately try to
        flatten the just-opened exchange position instead of leaving it live and
        untracked.
        """
        try:
            rollback_params = {}
            if self.hedge_mode:
                rollback_params["positionSide"] = direction
            else:
                rollback_params["reduceOnly"] = True
            rollback_order = self.client.exchange.create_order(
                ccxt_sym,
                "market",
                rollback_side,
                rollback_size,
                params=rollback_params,
            )
            log.critical(
                "order_manager.entry_rollback_after_sl_failure: %s %s entry_order_id=%s "
                "rollback_order_id=%s rollback_size=%s original_error=%s",
                symbol,
                direction,
                entry_order_id,
                rollback_order.get("id", "") if isinstance(rollback_order, dict) else "",
                rollback_size,
                original_error,
                extra={
                    "event": "order_manager.entry_rollback_after_sl_failure",
                    "symbol": symbol,
                    "direction": direction,
                    "entry_order_id": entry_order_id,
                    "rollback_size": rollback_size,
                    "rollback_order_id": rollback_order.get("id", "") if isinstance(rollback_order, dict) else "",
                    "original_error": str(original_error),
                },
            )
            return True
        except Exception as rollback_error:
            log.critical(
                "order_manager.entry_rollback_failed: %s %s entry_order_id=%s "
                "rollback_size=%s original_error=%s rollback_error=%s",
                symbol,
                direction,
                entry_order_id,
                rollback_size,
                original_error,
                rollback_error,
                exc_info=True,
                extra={
                    "event": "order_manager.entry_rollback_failed",
                    "symbol": symbol,
                    "direction": direction,
                    "entry_order_id": entry_order_id,
                    "rollback_size": rollback_size,
                    "original_error": str(original_error),
                    "rollback_error": str(rollback_error),
                },
            )
            return False

    @_marks_entry
    def open_position(self, symbol: str, direction: str, size: float,
                      entry: float, sl: float, tp1: float,
                      tp2: Optional[float],
                      trace_id: Optional[str] = None,
                      bar_ts_ms: Optional[int] = None,
                      *,
                      entry_setup_source: Optional[str] = None,
                      tp1_target_type: Optional[str] = None,
                      tp2_target_type: Optional[str] = None,
                      bars_to_pullback: Optional[int] = None,
                      adx_value: Optional[float] = None,
                      atr_value: Optional[float] = None,
                      funding_rate: Optional[float] = None,
                      confluence_details: Optional[dict] = None) -> Optional[Position]:
        """Yeni pozisyon aç + server-side SL + TP1 (yarı) + TP2 (yarı) yerleştir.

        trace_id / bar_ts_ms: optional log-correlation + bar-alignment metadata
        forwarded into the Position dataclass; bot_runner persists them through
        the cross-thread DB callback. Both default to None for backwards compat
        (orchestrator paths that don't yet thread them through).

        SMC v2 telemetry kwargs (PR #S5, keyword-only): forwarded into the
        Position dataclass and persisted by bot_runner; default None preserves
        v1 callers.
        """
        side = "buy" if direction == "LONG" else "sell"
        reverse_side = "sell" if direction == "LONG" else "buy"
        # Single-target mode (tp2=None) gives TP1 the full size; no split.
        is_single_target = tp2 is None
        tp1_size = size if is_single_target else size / 2
        tp2_size = 0.0 if is_single_target else size - tp1_size

        if self.dry_run:
            tp2_str = "NONE(single-target)" if tp2 is None else f"{tp2:.2f}"
            log.info(f"[DRY] {direction} {symbol} size={size:.4f} @ {entry:.2f} | "
                     f"SL={sl:.2f} TP1={tp1:.2f} TP2={tp2_str}")
            pos = Position(symbol, direction, entry, sl, tp1, tp2, size,
                           opened_at=pd.Timestamp.now(tz="UTC").isoformat(),
                           trace_id=trace_id, bar_ts_ms=bar_ts_ms,
                           entry_setup_source=entry_setup_source,
                           tp1_target_type=tp1_target_type,
                           tp2_target_type=tp2_target_type,
                           bars_to_pullback=bars_to_pullback,
                           adx_value=adx_value,
                           atr_value=atr_value,
                           funding_rate=funding_rate,
                           confluence_details=confluence_details)
            self._positions_add(pos)
            self._persist()
            self._emit("position_opened", pos)
            return pos

        # Entry-drift guard — reject if the live price has run too far from the
        # signal before we market-enter (would otherwise open SL-only with a TP
        # Binance rejects as -2021). FAIL-CLOSED (H4): the same Binance flakiness
        # that causes drift also breaks the price fetch, so a missing/zero/NaN
        # price must BLOCK the entry rather than open blind. It retries next cycle
        # once price is readable. (Only active when max_entry_drift_pct > 0.)
        if self.max_entry_drift_pct > 0:
            try:
                live_price = float(self.client.get_price(symbol))
            except Exception as e:
                log.warning(f"🚫 [{symbol}] Entry rejected — drift-guard price fetch failed: {e} (fail-closed; retries next cycle)")
                return None
            if not (live_price > 0):
                log.warning(f"🚫 [{symbol}] Entry rejected — drift-guard live price unavailable ({live_price}); fail-closed")
                return None
            reject_reason = self._entry_drift_rejection(
                direction, live_price, entry, tp1, self.max_entry_drift_pct,
            )
            if reject_reason:
                log.warning(f"🚫 [{symbol}] Entry rejected — {reject_reason}")
                return None

        # CCXT'nin futures route'una gitmesi için symbol'i collateral notation ile sar
        ccxt_sym = self.client.to_ccxt_symbol(symbol)

        # Round sizes and prices using the exchange's precision to avoid filter/lotSize/PRICE_FILTER errors on Binance
        if not self.dry_run:
            try:
                # 1) Round prices
                entry = float(self.client.exchange.price_to_precision(ccxt_sym, entry))
                sl = float(self.client.exchange.price_to_precision(ccxt_sym, sl))
                tp1 = float(self.client.exchange.price_to_precision(ccxt_sym, tp1))
                if tp2 is not None:
                    tp2 = float(self.client.exchange.price_to_precision(ccxt_sym, tp2))
            except Exception as e:
                log.warning(f"Failed to format entry/SL/TP prices using exchange precision for {symbol}: {e}")

            try:
                # 2) Round sizes — F7 (2026-07-11 spec): önce TOPLAM boyutu step'e
                # yuvarla (entry emri de bu boyutla gider), sonra TP1 = round(size/2),
                # TP2 = size - TP1 (kalan; step-hizalı). Eski sıra iki yarımı bağımsız
                # truncate ediyordu → step-uyumsuz boyutlarda hiçbir TP'nin
                # kapatmadığı dust kalıntısı ve hiç tam kapanmayan pozisyon.
                res_total = self.client.exchange.amount_to_precision(ccxt_sym, size)
                if isinstance(res_total, str):
                    size = float(res_total)
                if is_single_target:
                    tp1_size = size
                else:
                    res1 = self.client.exchange.amount_to_precision(ccxt_sym, size / 2)
                    tp1_size = float(res1) if isinstance(res1, str) else size / 2
                    tp2_size = size - tp1_size
            except Exception as e:
                log.warning(f"Failed to format TP sizes using exchange precision for {symbol}: {e}")

        # Build parameters for CCXT orders
        params = {}
        if self.hedge_mode:
            params["positionSide"] = direction  # "LONG" or "SHORT"

        # Last look: the caller's breaker check can be many seconds old.
        if self._entry_is_halted():
            log.warning(f"🚫 [{symbol}] Entry rejected — breaker is HALTED or the bot is stopping")
            return None

        # 1) Market entry order. If this fails, nothing was opened and no
        # rollback is required.
        try:
            entry_order = self.client.exchange.create_order(
                ccxt_sym, "market", side, size, params=params
            )
        except Exception as e:
            log.error(f"Order failed for {symbol}: {e}", exc_info=True)
            return None

        oid = entry_order.get("id", "") if isinstance(entry_order, dict) else ""
        rollback_size = self._extract_filled_amount(entry_order, size)

        # Capture actual fill price (slippage tracking).
        # CCXT market orders return `average` (preferred) or `price` after fill.
        actual_entry = entry
        raw_avg = entry_order.get("average") or entry_order.get("price") or 0
        try:
            fill_price = float(raw_avg) if raw_avg else 0.0
        except (TypeError, ValueError):
            fill_price = 0.0
        if fill_price > 0:
            actual_entry = fill_price
            slip_pct = ((actual_entry - entry) / entry * 100) if entry else 0.0
            log.info(
                f"MARKET {direction} {symbol} size={size} fill={actual_entry:.4f} "
                f"(signal={entry:.4f}, slip={slip_pct:+.3f}%) | order_id={oid}"
            )
        else:
            log.info(f"MARKET {direction} {symbol} size={size} | order_id={oid}")

        # 2) Server-side SL — STOP_MARKET reduceOnly. Retry on transient errors
        # (same as TP). If exhausted, rollback the entry (flatten exchange position).
        sl_params = {"stopPrice": sl}
        if self.hedge_mode:
            sl_params["positionSide"] = direction
        else:
            sl_params["reduceOnly"] = True

        sl_oid = self._retry_tp_order(
            ccxt_sym=ccxt_sym,
            order_type="STOP_MARKET",
            side=reverse_side,
            amount=size,
            params=sl_params,
            label="SL",
            symbol=symbol,
            direction=direction,
            entry_order_id=oid,
            sl_order_id="",
            price_display=sl,
        )

        if not self._is_real_oid(sl_oid):
            # SL exhausted or unreachable (price already past SL level —
            # Binance -2021 'would immediately trigger') — both require
            # immediate rollback because the position is already at loss.
            self._rollback_entry_after_protection_failure(
                ccxt_sym=ccxt_sym,
                rollback_side=reverse_side,
                rollback_size=rollback_size,
                symbol=symbol,
                direction=direction,
                entry_order_id=oid,
                original_error=Exception(
                    f"SL placement {'unreachable (-2021)' if sl_oid == _TP_UNREACHABLE_SENTINEL else 'exhausted after retries'}"
                ),
            )
            return None

        log.info(f"  ↳ SL @ {sl:.4f} | order_id={sl_oid}")

        tp1_oid = ""
        tp2_oid = ""

        # 3) Server-side TP1 — TAKE_PROFIT_MARKET, half (or full for single-target),
        # reduceOnly. If TP placement fails after SL succeeds, keep local tracking
        # rather than orphaning a protected exchange position.
        # FIX: TP1 failure must NOT early-return — TP2 must still be attempted.
        # FIX: Retry with backoff for transient API errors (reduceOnly = idempotent).
        tp1_params = {"stopPrice": tp1}
        if self.hedge_mode:
            tp1_params["positionSide"] = direction
        else:
            tp1_params["reduceOnly"] = True
        tp1_oid = self._retry_tp_order(
            ccxt_sym=ccxt_sym,
            order_type="TAKE_PROFIT_MARKET",
            side=reverse_side,
            amount=tp1_size,
            params=tp1_params,
            label="TP1",
            symbol=symbol,
            direction=direction,
            entry_order_id=oid,
            sl_order_id=sl_oid,
            price_display=tp1,
        )

        # 4) Server-side TP2 — kalan yarı. Same policy as TP1: SL-protected
        # positions must remain tracked even when optional TP placement fails.
        # Single-target mode (tp2=None): skip TP2 placement entirely.
        # tp2_oid stays "" so reconcile / cleanup helper find no order to cancel.
        # FIX: TP2 is always attempted even when TP1 failed (early-return removed).
        if tp2 is None:
            log.info("  ↳ TP2 skipped (single-target setup)")
        else:
            tp2_params = {"stopPrice": tp2}
            if self.hedge_mode:
                tp2_params["positionSide"] = direction
            else:
                tp2_params["reduceOnly"] = True
            tp2_oid = self._retry_tp_order(
                ccxt_sym=ccxt_sym,
                order_type="TAKE_PROFIT_MARKET",
                side=reverse_side,
                amount=tp2_size,
                params=tp2_params,
                label="TP2",
                symbol=symbol,
                direction=direction,
                entry_order_id=oid,
                sl_order_id=sl_oid,
                price_display=tp2,
                tp1_order_id=tp1_oid,
            )

        pos = Position(
            symbol=symbol, direction=direction, entry=actual_entry,
            sl=sl, tp1=tp1, tp2=tp2, size=size,
            order_id=oid, sl_order_id=sl_oid,
            tp1_order_id=tp1_oid, tp2_order_id=tp2_oid,
            opened_at=pd.Timestamp.now(tz="UTC").isoformat(),
            trace_id=trace_id, bar_ts_ms=bar_ts_ms,
            entry_setup_source=entry_setup_source,
            tp1_target_type=tp1_target_type,
            tp2_target_type=tp2_target_type,
            bars_to_pullback=bars_to_pullback,
            adx_value=adx_value,
            atr_value=atr_value,
            funding_rate=funding_rate,
            confluence_details=confluence_details,
        )
        self._positions_add(pos)
        self._entering.discard(threading.get_ident())
        # PR B — confirm SL/TP actually landed on the exchange within seconds.
        # May market-close + remove pos from self.positions if SL can't be
        # confirmed (returns rolled_back); return None so callers treat the
        # entry as not-opened (same contract as the entry-drift reject).
        # C3: persist AFTER verify, not before. Persisting before verify meant a
        # crash in the verify window (~verify_delay×attempts) left the on-disk
        # state claiming a possibly-bare position is open+protected. Now only a
        # verified-protected position is written; the rollback path persists its
        # own flattened state inside _verify_and_repair_protection's finally.
        verify_result = self._verify_and_repair_protection(pos)
        if verify_result.get("rolled_back"):
            self._emit("position_rolled_back", pos)
            return None
        self._persist()
        if pos.closed_at:
            # Its close is already announced; an "opened" now would leave the
            # trade open in the DB for good.
            log.warning(f"[{symbol}] {direction} was closed while its entry was completing")
            return pos
        self._emit("position_opened", pos)
        return pos

    def _entry_is_halted(self) -> bool:
        if self.entry_halted is None:
            return False
        try:
            return bool(self.entry_halted())
        except Exception as e:
            log.error(f"HALT check failed: {e} — entry blocked (fail-closed)")
            return True

    @property
    def entry_in_flight(self) -> bool:
        return bool(self._entering)

    @property
    def entry_running(self) -> bool:
        return bool(self._opening)

    # ─────────────────────────────────────────────────────────────
    # Reconciliation — primary source of truth for closes
    # ─────────────────────────────────────────────────────────────

    def reconcile(self) -> List[Position]:
        """Her cycle başı: Binance ↔ local pozisyon karşılaştır.

        Returns: Bu cycle'da kapanmış pozisyonlar.

        Algorithm:
        - Binance positions fetch → "contracts" sayısı 0 olan = kapalı
        - Binance open orders fetch → TP1 order'ı listede yoksa = filled (TP1 hit)
        - Filled TP1 → SL'i break-even'a kaydır (eski SL cancel + yeni SL @ entry)
        """
        if self.dry_run:
            return []

        try:
            bn_positions = self.client.get_open_positions()
        except Exception as e:
            log.warning(f"Reconcile: positions fetch failed: {e}")
            return []

        bn_orders_raw: list = []
        bn_order_ids: set = set()
        orders_fetch_ok = True
        algo_fetch_ok = True
        try:
            bn_orders_raw = self.client.exchange.fetch_open_orders()
            bn_order_ids = {str(o.get("id", "")) for o in bn_orders_raw}
            # Also fetch algo orders (server-side TP/SL via /fapi/v1/algo/open-orders).
            # CCXT fetch_open_orders does NOT include algo orders — without this,
            # every reconcile cycle falsely declares TP1 filled because the algo
            # TP1 order is "missing" from the regular orders list. See 2026-05-09
            # LTC/ADA reconcile incident: bot moved SL to break-even on phantom TP1.
            try:
                algo_orders = self.client.exchange.fapiPrivateGetOpenAlgoOrders({})
                bn_order_ids.update(str(a.get("algoId", "")) for a in algo_orders)
            except Exception as e:
                algo_fetch_ok = False
                log.warning(f"Reconcile: algo orders fetch failed: {e} — TP1-hit detection may misfire")
        except Exception as e:
            log.warning(f"Reconcile: open orders fetch failed: {e}")
            orders_fetch_ok = False
            # bn_orders_raw stays []; bn_order_ids stays empty set
            # CRITICAL: do NOT use missing-order = filled logic when fetch failed —
            # that's how the 2026-05-08 stacking bug fired (every transient API
            # error tripped TP1-hit on every open position).

        # Binance'deki açık pozisyon symbol'leri ve yönleri (Hedge Mode uyumlu).
        # CCXT futures returns 'FIL/USDT:USDT'; bot tracks 'FIL/USDT'. Strip the
        # contract suffix so set membership matches local Position.symbol form.
        bn_open_symbols = {
            _strip_contract_suffix(p["symbol"])
            for p in bn_positions
            if float(p.get("contracts", 0)) > 0
        }
        bn_open_positions = {
            (_strip_contract_suffix(p["symbol"]), str(p.get("side", "")).upper())
            for p in bn_positions
            if float(p.get("contracts", 0)) > 0
        }

        # Orphan detection: positions on exchange but not tracked locally.
        # These typically arise from one of three scenarios:
        #   1. Manual position opened outside the bot (dashboard, mobile, API).
        #   2. Bot crashed after market entry but before persisting Position.
        #   3. State file corruption / loss / manual edit gone wrong.
        # We DO NOT auto-import: bot has no SL/TP/entry context for the orphan,
        # and may not own the trade decision. Instead emit a structured warning
        # event so an operator (or Hermes-style ops agent) can investigate and
        # either close the orphan manually, run a reconcile script with explicit
        # parameters, or accept it. See 2026-05-09 LTC/ADA orphan incident: bot
        # had only 3 of 5 exchange positions in state; manual `state_aggressive/
        # order_manager_positions.json` injection was needed.
        # Read before the snapshot: an entry is tracked before it stops being in flight.
        entry_running = self.entry_running
        local_symbols = {p.symbol for p in self._positions_snapshot()}
        orphan_symbols = bn_open_symbols - local_symbols
        if self.on_unknown_positions is not None and not entry_running:
            try:
                self.on_unknown_positions(orphan_symbols)
            except Exception as e:
                log.error(f"Unknown-position lock failed: {e}", exc_info=True)
        detected_orphans: list = []
        if orphan_symbols:
            for orphan in sorted(orphan_symbols):
                # Find the matching exchange position payload to enrich the warning.
                ex_pos = next(
                    (p for p in bn_positions
                     if _strip_contract_suffix(p["symbol"]) == orphan
                     and float(p.get("contracts", 0)) > 0),
                    None,
                )
                if ex_pos:
                    detected_orphans.append(ex_pos)
                    side = ex_pos.get("side", "?")
                    qty = ex_pos.get("contracts", 0)
                    entry_p = ex_pos.get("entryPrice", 0)
                    upnl = ex_pos.get("unrealizedPnl", 0)
                    log.warning(
                        f"⚠️  ORPHAN POSITION DETECTED: {orphan} {side} qty={qty} "
                        f"entry={entry_p} upnl={upnl} — NOT in local state. "
                        f"Bot will NOT manage SL/TP for this position. "
                        f"Manual reconcile required if this was a bot-opened trade."
                    )
                else:
                    log.warning(f"⚠️  ORPHAN POSITION DETECTED: {orphan} — details unavailable")

        if (self.orphan_protector is not None and detected_orphans
                and orders_fetch_ok and algo_fetch_ok):
            try:
                actions = self.orphan_protector.protect_cycle(detected_orphans, algo_orders if 'algo_orders' in locals() else [])
                for act in actions:
                    log.info(
                        f"orphan_protect[{act.symbol}]: {act.action}"
                        + (f" sl={act.sl_price}" if act.sl_price else "")
                        + (f" error={act.error}" if act.error else "")
                    )
            except Exception as e:
                log.warning(f"orphan_protector failed during reconcile: {e}", exc_info=True)
        elif self.orphan_protector is not None and detected_orphans:
            # The regular or algo open-orders fetch failed this cycle, so the live
            # id set is incomplete and SL coverage is UNKNOWABLE. Skip orphan
            # protection rather than infer 'missing SL' from an empty set — that
            # would place a DUPLICATE close-position SL on a position that may
            # already have an algo-SL which merely failed to fetch. Mirrors the
            # _repair_missing_protection_orders algo_fetch_ok guard. The orphan is
            # still warned above for the operator.
            log.warning(
                f"orphan_protect skipped for {len(detected_orphans)} orphan(s): "
                f"order/algo fetch failed (orders_ok={orders_fetch_ok}, "
                f"algo_ok={algo_fetch_ok}) — cannot assess SL coverage this cycle"
            )

        closed_now: List[Position] = []

        for pos in self._positions_snapshot():
            # Normalization fallback for legacy/mock tests that don't pass 'side' parameter:
            if self.hedge_mode:
                is_open = (pos.symbol, pos.direction) in bn_open_positions or (pos.symbol, "") in bn_open_positions
            else:
                is_open = pos.symbol in bn_open_symbols

            if pos.tp2 is None:
                pending = pos.pending_close
                if self._settle_pending_close(pos):
                    # The close went through after all; what is still open on the
                    # exchange was added outside the bot.
                    self._cancel_position_siblings(
                        pos, self.client.to_ccxt_symbol(pos.symbol), reason="PENDING_CLOSE")
                    self._record_close(pos, pending["price"], reason=pending["reason"])
                    closed_now.append(pos)
                    self._positions_discard(pos)
                    continue

            if not is_open:
                # Pozisyon Binance'de kapanmış — TP2 / SL / manual close
                # Ordering note: _estimate_exit_price runs before
                # _cancel_position_siblings as defense-in-depth. Currently safe
                # either way because it reads `bn_order_ids` captured once at the
                # top of reconcile(), so cancellations don't mutate that local
                # set. But if _estimate_exit_price is ever changed to live-fetch
                # open orders, cancelling first would invalidate trigger
                # attribution (TP1/TP2/SL is inferred from which id is missing).
                # Keep this order.
                # Pass the ALGO-INCLUSIVE id set (bn_order_ids), not the
                # regular-only bn_orders_raw: SL/TP are algo orders, so a
                # regular-only set makes every leg look 'missing' → phantom TP2.
                # fetch_ok gates attribution off when either fetch failed.
                exit_price = self._estimate_exit_price(
                    pos, bn_order_ids, fetch_ok=(orders_fetch_ok and algo_fetch_ok)
                )
                # Cancel orphan sibling reduceOnly orders before dropping local state
                if not self.dry_run:
                    ccxt_sym = self.client.to_ccxt_symbol(pos.symbol)
                    self._cancel_position_siblings(pos, ccxt_sym, reason="RECONCILED")
                self._record_close(pos, exit_price, reason="RECONCILED")
                closed_now.append(pos)
                self._positions_discard(pos)
                continue

            # tp2=None: the only target closes everything, so TP1 cannot be "hit"
            # while contracts are open. Clears the flag persisted by older code.
            if pos.tp2 is None:
                pos.tp1_hit = False
                if orders_fetch_ok and algo_fetch_ok:
                    self._book_exchange_reduction(
                        pos, self._exchange_contracts(pos, bn_positions), bn_order_ids)

            # Pozisyon hâlâ açık — TP1 fill kontrolü
            # Only run when the open-orders fetch succeeded; otherwise an empty
            # bn_order_ids (from a failed fetch) would falsely declare TP1 filled.
            # B-1 fix (2026-07-17): ALSO gated on algo_fetch_ok — live TP ids are
            # algoIds (see comment at the fetch above), so a transient algo-fetch
            # failure empties the algo half of bn_order_ids and every live TP1
            # would look "missing" → id cleared → same-cycle repair stacks a
            # duplicate TAKE_PROFIT_MARKET next to the still-live original
            # (2026-05-08 stacking class; SL path was already gated via
            # sl_absent_on_exchange, TP paths were not). Cost: TP1-hit/BE-move
            # detection waits for the next cycle with a clean algo fetch —
            # same fail-safe tradeoff the SL repair gate accepts.
            if orders_fetch_ok and algo_fetch_ok and self._is_real_oid(pos.tp1_order_id) and not pos.tp1_hit:
                if pos.tp1_order_id not in bn_order_ids:
                    # TP1 order is missing from exchange. Verify if it was actually filled.
                    bn_size = self._exchange_contracts(pos, bn_positions)
                    
                    # If size is reduced (indicating a fill), mark as hit.
                    # Standard size reduction is by half (pos.size / 2). 
                    # If bn_size <= pos.size * 0.7, treat as filled.
                    # Single target (tp2=None): a reduced size is a partial fill, not
                    # a completed TP — keep the SL and re-place the TP for the rest.
                    is_filled = False
                    if pos.tp2 is not None and bn_size > 0 and bn_size <= pos.size * 0.7:
                        is_filled = True
                        
                    if is_filled:
                        pos.tp1_hit = True
                        log.info(f"RECONCILE: TP1 hit confirmed by size reduction for {pos.symbol}: {bn_size:.4f} <= {pos.size:.4f} * 0.7 → SL → break-even @ {pos.entry}")
                        if self._move_sl_to_breakeven(pos):
                            closed_now.append(pos)  # tp1_hit already emitted
                        else:
                            self._emit("tp1_hit", pos)
                        if self._is_real_oid(pos.sl_order_id):
                            bn_order_ids.add(pos.sl_order_id)
                    else:
                        # Order went missing but size is NOT reduced (meaning never filled/placed!),
                        # or a single-target TP filled only partly.
                        # Clear tp1_order_id to trigger repair in _repair_missing_protection_orders.
                        log.warning(
                            f"⚠️ RECONCILE: TP1 order {pos.tp1_order_id} is missing for {pos.symbol} "
                            f"but exchange size is still {bn_size:.4f} (expected full {pos.size:.4f}). "
                            f"Marking TP1 as lost to trigger repair."
                        )
                        pos.tp1_order_id = ""

            # Pozisyon hâlâ açık — TP2 missing check
            # B-1 fix (2026-07-17): algo_fetch_ok gate — see TP1 block above.
            if orders_fetch_ok and algo_fetch_ok and self._is_real_oid(pos.tp2_order_id):
                if pos.tp2_order_id not in bn_order_ids:
                    log.warning(
                        f"⚠️ RECONCILE: TP2 order {pos.tp2_order_id} is missing for {pos.symbol} "
                        f"while position is still open. Marking TP2 as lost to trigger repair."
                    )
                    pos.tp2_order_id = ""

        # 🔧 Repair missing protection orders:
        # If a position was opened but TP1/TP2 placement failed (transient API
        # error, early-return bug pre-fix, crash between entry and TP placement),
        # re-send the missing orders now. This is the safety net that ensures
        # every open position eventually gets full SL+TP protection.
        if orders_fetch_ok and not self.dry_run:
            closed_now.extend(self._repair_missing_protection_orders(
                bn_order_ids, algo_fetch_ok=algo_fetch_ok, bn_positions=bn_positions))
            if algo_fetch_ok:
                live_algo = self._algo_rows(algo_orders)
                for pos in self._positions_snapshot():
                    if pos.tp2 is None:
                        self._resize_single_target_orders(pos, live_algo, bn_positions)

        # 🧹 Fail-safe leftover order sweeper:
        # If there are open orders on Binance for a symbol, but we have:
        # 1. No active position tracked locally for this symbol.
        # 2. AND no active open position on the exchange for this symbol.
        # Then cancel all open orders for this symbol to prevent orphan leftovers!
        if orders_fetch_ok and not self.dry_run:
            active_symbols = {pos.symbol for pos in self._positions_snapshot()} | bn_open_symbols
            # (1) Regular leftover orders. Algo-aware cancel: a leftover whose id
            # is actually an algoId would fail cancel_order(-2011) → _cancel_order_any
            # falls back to the algo endpoint.
            for order in bn_orders_raw:
                ccxt_sym = order.get("symbol")
                if not ccxt_sym:
                    continue
                order_sym = _strip_contract_suffix(ccxt_sym)
                if order_sym and order_sym not in active_symbols:
                    oid = order.get("id")
                    if oid:
                        log.warning(
                            f"🧹 [cleanup] Leftover orphan order detected on {order_sym} "
                            f"(no active position locally or on exchange). Cancelling order {oid}..."
                        )
                        if self._cancel_order_any(oid, ccxt_sym) == "failed":
                            log.warning(
                                f"⚠️ [cleanup] Failed to cancel leftover order {oid} on {order_sym}"
                            )
            # (2) Leftover ALGO orders (server-side SL/TP). These are invisible to
            # fetch_open_orders, so a closed position's SL/TP can linger forever
            # as an orphan (the DOGE incident: TP filled, 2 STOP_MARKET SLs left).
            # Cancel any algo order whose symbol has no active position via the
            # algo-cancel endpoint. Algo symbols are bare ("DOGEUSDT") — compare
            # against the bare form of the active set.
            active_bn = {s.replace("/", "") for s in active_symbols}
            algo_list = algo_orders if ("algo_orders" in locals() and isinstance(algo_orders, list)) else []
            for a in algo_list:
                if not isinstance(a, dict):
                    continue
                algo_sym = a.get("symbol")
                algo_id = a.get("algoId")
                if not algo_sym or not algo_id or algo_sym in active_bn:
                    continue
                log.warning(
                    f"🧹 [cleanup] Leftover orphan ALGO order on {algo_sym} "
                    f"(no active position). Cancelling algoId={algo_id}..."
                )
                self._cancel_algo_order(str(algo_id))

        # Always persist after a reconcile pass so disk reflects latest exchange-derived
        # state (closes removed from list, tp1_hit flags flipped, sl_order_id updated).
        self._maybe_run_pnl_audit()
        self._persist()
        return closed_now

    def _cancel_position_siblings(
        self,
        pos: "Position",
        ccxt_sym: str,
        reason: str,
    ) -> dict:
        """Best-effort cancel SL + TP1 + TP2 reduceOnly orders for a position.

        Called from every full-close path (reconcile, fallback, kill switch).
        Each cancel is independent: failure of one does not block the others.

        Args:
            pos: the Position whose sibling orders should be cancelled
            ccxt_sym: CCXT futures symbol form (e.g. 'BTC/USDT:USDT')
            reason: short tag for the log line (e.g. 'RECONCILED', 'FALLBACK_CLOSE')

        Returns:
            dict with keys 'cancelled', 'failed', 'missing' — each a list of
            labels ('SL', 'TP1', 'TP2'). Useful for assertions and telemetry.
        """
        # `ccxt` is already imported at module scope (exchange/__init__.py:3)
        result = {"cancelled": [], "failed": [], "missing": []}
        for label, oid in [
            ("SL", pos.sl_order_id),
            ("TP1", pos.tp1_order_id),
            ("TP2", pos.tp2_order_id),
            *(("STALE", oid) for oid in pos.stale_order_ids),
        ]:
            if not self._is_real_oid(oid):
                result["missing"].append(label)
                continue
            # Use the algo-aware cancel: the bot's SL/TP are algo orders, so a
            # plain cancel_order(algoId) returns -2011 and leaves the order
            # resting. _cancel_order_any falls back to the algo-cancel endpoint.
            outcome = self._cancel_order_any(oid, ccxt_sym)
            if outcome == "failed":
                log.warning(
                    f"[cleanup] {pos.symbol}: failed to cancel {label} ({oid})"
                )
            result[outcome].append(label)
        cancelled_str = "+".join(result["cancelled"]) or "none"
        log.info(
            f"[cleanup] {pos.symbol}: cancelled {cancelled_str} (reason={reason})"
        )
        return result

    def _move_sl_to_breakeven(self, pos: Position) -> bool:
        """TP1 hit sonrası SL'i entry'ye kaydır (server-side cancel + new order).

        Single-target branch (SMC v2, PR #S5.5): when pos.tp2 is None, the
        lifecycle has already done a full close on TP1 (no remaining size to
        protect). Skip the BE move entirely and instead cancel orphan SL/TP2
        reduceOnly orders on the exchange to prevent them lingering forever.
        Inert under v1 (v1 always sets numeric tp2). Only valid once the exchange
        position is flat: reconcile does not call this for tp2=None while
        contracts are open, because it would cancel the live SL.

        Retry: New SL at breakeven uses _retry_tp_order (3 attempts, backoff).
        On exhaustion, sl_order_id is set to '' so reconcile's
        _repair_missing_protection_orders catches it on the next cycle.

        Returns True only when the remainder was closed at market here (-2021),
        so reconcile() reports the close to the breaker/lifecycle.
        """
        if self.dry_run:
            pos.sl = pos.entry
            return False

        ccxt_sym = self.client.to_ccxt_symbol(pos.symbol)

        if pos.tp2 is None:
            # Single-target mode: full close already done by lifecycle.
            # Cancel orphan SL (TP1 already filled; TP2 was never placed).
            self._cancel_position_siblings(pos, ccxt_sym, reason="TP1_FULL_CLOSE")
            return False

        # Step 1: Cancel old SL (best-effort — failure means it may already
        # be filled/cancelled server-side; new SL is a separate order).
        # Algo-aware: the old SL is an algo order, so cancel_order(algoId) alone
        # returns -2011 and leaves it resting → a duplicate SL after the BE move
        # (the orphan-SL bug). _cancel_order_any falls back to the algo endpoint.
        if self._is_real_oid(pos.sl_order_id):
            if self._cancel_order_any(pos.sl_order_id, ccxt_sym) == "failed":
                log.warning(f"SL cancel failed for {pos.symbol} (continuing)")

        # Step 2: Place new SL at breakeven with retry
        reverse_side = "sell" if pos.direction == "LONG" else "buy"
        remaining_size = pos.size / 2  # TP1 yarısı kapandı, kalan yarısı için SL
        try:
            res = self.client.exchange.amount_to_precision(ccxt_sym, remaining_size)
            if isinstance(res, str):
                remaining_size = float(res)
        except Exception as e:
            log.warning(f"Failed to format remaining SL size using exchange precision for {pos.symbol}: {e}")

        sl_params = {"stopPrice": pos.entry}
        if self.hedge_mode:
            sl_params["positionSide"] = pos.direction
        else:
            sl_params["reduceOnly"] = True

        new_sl_oid = self._retry_tp_order(
            ccxt_sym=ccxt_sym,
            order_type="STOP_MARKET",
            side=reverse_side,
            amount=remaining_size,
            params=sl_params,
            label="SL_BE",
            symbol=pos.symbol,
            direction=pos.direction,
            entry_order_id=pos.order_id,
            sl_order_id=pos.sl_order_id or "",
            price_display=pos.entry,
        )

        # Always update logical SL (lifecycle state stays consistent)
        pos.sl = pos.entry

        if self._is_real_oid(new_sl_oid):
            pos.sl_order_id = new_sl_oid
            log.info(f"  ↳ New SL @ break-even {pos.entry:.4f} | order_id={pos.sl_order_id}")
        elif new_sl_oid == _TP_UNREACHABLE_SENTINEL:
            # F3 (2026-07-11 spec): -2021 = fiyat ZATEN break-even'ın zarar tarafında.
            # Sentineli order id gibi saklamak repair'i kalıcı susturuyordu → kalan
            # yarım pozisyon stopsuz kalıyordu. Stop koşulu fiilen gerçekleşti:
            # fail-closed → kalanı market-close et.
            log.critical(
                "order_manager.be_sl_unreachable_closing: %s %s — price already "
                "beyond break-even; closing remainder at market (fail-closed)",
                pos.symbol, pos.direction,
                extra={"event": "order_manager.be_sl_unreachable_closing",
                       "symbol": pos.symbol, "direction": pos.direction},
            )
            pos.sl_order_id = ""
            return self._fallback_close(pos, pos.entry, "SL_BE_UNREACHABLE")
        else:
            # All retries exhausted — clear order_id so reconcile repairs
            pos.sl_order_id = ""
            log.warning(
                "order_manager.be_sl_placement_failed: %s %s — "
                "sl_order_id cleared, reconcile will repair on next cycle",
                pos.symbol, pos.direction,
                extra={
                    "event": "order_manager.be_sl_placement_failed",
                    "symbol": pos.symbol,
                    "direction": pos.direction,
                    "sl_price": pos.sl,
                },
            )
        return False

    def _estimate_exit_price(
        self, pos: Position, bn_order_ids: set, fetch_ok: bool = True
    ) -> float:
        """Reconcile sırasında exit price tahmin et.

        Hangi order tetiklendi? — canlı id set'inde olmayan TP/SL order'ı = filled.

        bn_order_ids MUST be the algo-inclusive id set (regular fetch_open_orders
        ids + fapiPrivateGetOpenAlgoOrders algoIds), because pos.sl/tp1/tp2_order_id
        are server-side ALGO ids. Passing a regular-orders-only set makes every algo
        leg look 'missing' and mis-attributes every close to TP2/SL — an SL-hit loss
        gets logged as a TP2 profit, feeding phantom PnL to the drawdown breaker.

        fetch_ok must be False when EITHER the regular or algo open-orders fetch
        failed this cycle: the set is then incomplete (a live leg can look missing),
        so we fall through to the current market price instead of a phantom TP2/SL
        attribution. Same when SL and TP2 are both gone (liquidation, or a close
        plus cancel-all by hand): no id says which one filled.
        """
        # Only attribute a triggered leg when the live id set is trustworthy.
        tp2_gone = self._is_real_oid(pos.tp2_order_id) and pos.tp2_order_id not in bn_order_ids
        sl_gone = self._is_real_oid(pos.sl_order_id) and pos.sl_order_id not in bn_order_ids
        if fetch_ok and not (tp2_gone and sl_gone):
            if tp2_gone:
                return pos.tp2  # TP2 hit
            if sl_gone:
                return pos.sl   # SL hit
            if self._is_real_oid(pos.tp1_order_id) and pos.tp1_order_id not in bn_order_ids and not pos.tp1_hit:
                return pos.tp1
        # Fetch failed, or no leg identifiably missing → current market price.
        try:
            return self.client.get_price(pos.symbol)
        except Exception:
            return pos.entry

    def _read_realized_pnl(self, pos: Position, since_ms: int,
                           until_ms: Optional[int] = None) -> dict:
        """fetch_realized_pnl(), with ok=True only once every leg is posted.

        After TP1 its row alone looks like a result while the last leg is missing,
        so the account trades must cover the whole size and match the rows.
        """
        window = {} if until_ms is None else {"until_ms": until_ms}
        try:
            res = self.client.fetch_realized_pnl(pos.symbol, since_ms=since_ms, **window)
        except Exception:
            res = {"ok": False}
        # A real BinanceClient returns dicts; mock/absent clients are not checked.
        if not isinstance(res, dict):
            return {"ok": False, "unsupported": True}
        if res.get("unsupported"):
            return res
        fetch_fills = getattr(self.client, "fetch_fills", None)
        fills = fetch_fills(pos.symbol, pos.direction, since_ms, until_ms) if fetch_fills else None
        if not isinstance(fills, dict):
            return res
        complete = (fills["ok"] and fills["closed_qty"] >= pos.size * 0.999
                    and abs(fills["realized_pnl"] - res.get("realized_pnl", 0.0)) <= 0.01)
        return {**res, "ok": bool(res.get("ok")) and complete, "fills": fills}

    def _record_close(self, pos: Position, exit_price: float, reason: str) -> None:
        """Pozisyon kapanış metadata'sını doldur ve event emit et.

        PR C: prefer Binance net realizedPnl (realizedPnl - commission - funding)
        over the gross estimate. Falls back to the estimate (and tags
        pnl_source="estimated") when the exchange read soft-fails.
        """
        is_long = pos.direction == "LONG"
        pnl_pct = ((exit_price - pos.entry) / pos.entry * 100) if is_long else \
                  ((pos.entry - exit_price) / pos.entry * 100)
        # Single target: parts that already closed keep their own price.
        size = self._owned_size(pos) if pos.tp2 is None else pos.size
        est_pnl_usdt = (exit_price - pos.entry) * size if is_long else \
                       (pos.entry - exit_price) * size
        est_pnl_usdt += pos.closed_pnl

        # Exchange-truth PnL (soft-fail → keep estimate).
        pnl_usdt = est_pnl_usdt
        pos.pnl_source = "estimated"
        try:
            since_ms = int(pd.Timestamp(pos.opened_at).value // 1_000_000) if pos.opened_at else 0
        except Exception:
            since_ms = 0
        res = self._read_realized_pnl(pos, since_ms)
        if res.get("ok"):
            pnl_usdt = res["net"]
            pos.realized_pnl_exchange = res.get("realized_pnl", 0.0)
            pos.commission_paid = res.get("commission", 0.0)
            pos.funding_paid = res.get("funding", 0.0)
            pos.pnl_source = "exchange"
        elif not res.get("unsupported") and not getattr(self, "dry_run", False):
            # The exit is a guess. A guessed loss counts; a guessed win waits for
            # the audit, or it could reset the loss streak and hide a daily trip.
            fills = res.get("fills") or {}
            if fills.get("ok"):
                rest = max(pos.size - fills["closed_qty"], 0.0)
                move = (exit_price - pos.entry) if is_long else (pos.entry - exit_price)
                pnl_usdt = fills["closed_pnl"] + min(0.0, move * rest)
            else:
                pnl_usdt = min(0.0, est_pnl_usdt, res.get("realized_pnl", 0.0))
            pnl_usdt += res.get("commission", 0.0) + res.get("funding", 0.0)
            pos.pnl_unconfirmed = True

        pos.exit_reason = reason
        pos.exit_price = exit_price
        pos.pnl_usdt = pnl_usdt
        # Last: the kill switch and the entry thread read it as "fields are final".
        pos.closed_at = pd.Timestamp.now(tz="UTC").isoformat()

        log.info(
            f"{reason}: {pos.symbol} {pos.direction} | "
            f"Entry={pos.entry:.4f} Exit={exit_price:.4f} | "
            f"PnL={pnl_pct:+.2f}% (${pnl_usdt:+.2f}) [{pos.pnl_source}]"
        )

        self.closed_positions.append(pos)
        self._journal_record_close(pos, exit_price, reason)
        self._emit("position_closed", pos)

    def _fetch_protection_order_ids(self, symbol: str):
        """Return (set_of_order_ids, ok). Merges regular open orders + algo
        (server-side TP/SL) orders, using the SAME account-wide fetch shape as
        reconcile() (fetch_open_orders() -> [{id}], fapiPrivateGetOpenAlgoOrders({})
        -> [{algoId}]) so a symbol-form mismatch can't read a live leg as
        missing. Membership is tested by order-id, so account-wide is fine.
        ok=False on a regular- OR algo-orders fetch failure so the caller does not
        misread a transient error as 'all orders gone' (and never force-closes
        a healthy position on a read failure).
        """
        ids = set()
        try:
            for o in (self.client.exchange.fetch_open_orders() or []):
                oid = o.get("id") if isinstance(o, dict) else None
                if oid is not None:
                    ids.add(str(oid))
        except Exception as e:
            log.warning(f"verify: fetch_open_orders failed for {symbol}: {e}")
            return set(), False
        try:
            algo = self.client.exchange.fapiPrivateGetOpenAlgoOrders({}) or []
            for a in algo:
                oid = a.get("algoId") or a.get("id") if isinstance(a, dict) else None
                if oid is not None:
                    ids.add(str(oid))
        except Exception as e:
            # SL/TP live as algo orders: without this read a live leg looks
            # missing → duplicate re-place / false market-close. Fail closed,
            # same rule as reconcile's algo_fetch_ok gate.
            log.warning(f"verify: algo-order fetch failed for {symbol}: {e}")
            return set(), False
        return ids, True

    def _wait_while_closing(self, pos: "Position", timeout: float = 60.0) -> None:
        """A close in progress only pauses the SL verify: if it fails, verify goes on."""
        deadline = _time.monotonic() + timeout
        while getattr(pos, "_closing", 0) and not pos.closed_at \
                and _time.monotonic() < deadline:
            _time.sleep(0.05)

    def _verify_and_repair_protection(self, pos: "Position") -> dict:
        """Confirm SL/TP orders are live on the exchange shortly after entry.

        Per attempt: re-query live orders; latch each leg 'secured' once it is
        confirmed present OR successfully (re)placed; re-place a confirmed-missing
        leg AT MOST ONCE (avoids stacking duplicate SL/TP when the algo endpoint
        merely lags). Fallback after attempts:
        - SL never secured AND at least one read succeeded → cancel siblings +
          market-close (never hold bare). The sibling-cancel is essential: TP1/TP2
          may already be live, so closing without it would orphan reduceOnly orders.
        - only TP unsecured → tolerate; store the -2021 sentinel (NOT blank) so
          reconcile's repair skips it instead of churning.
        - NO read ever succeeded (network partition) → DO NOT rollback. Forcing a
          close on a position whose SL is really live would be the worst outcome;
          tolerate and let reconcile handle it once reads recover (mirrors
          reconcile's own 'missing != filled when fetch failed' rule).

        Gated by enable_post_placement_verify. No-op (skipped) when disabled or
        dry_run. Returns a dict summary for logging/tests.
        """
        if not getattr(self, "enable_post_placement_verify", False) or self.dry_run:
            return {"skipped": True, "sl_ok": True}

        ccxt_sym = self.client.to_ccxt_symbol(pos.symbol)
        reverse_side = "sell" if pos.direction == "LONG" else "buy"
        # Latching flags — once True they stay True (a later lagging read or a
        # successful re-place can only confirm, never un-confirm, a leg).
        sl_secured = tp1_secured = False
        tp2_secured = pos.tp2 is None         # no TP2 leg = nothing to secure
        sl_tried = tp1_tried = tp2_tried = False   # re-place at most once per leg
        any_fetch_ok = False

        for attempt in range(1, max(1, self.verify_max_attempts) + 1):
            if self.verify_delay_sec > 0:
                _time.sleep(self.verify_delay_sec)
            ids, fetched_ok = self._fetch_protection_order_ids(pos.symbol)
            if getattr(pos, "_closing", 0):
                self._wait_while_closing(pos)
                if not pos.closed_at:          # that close failed; the read is stale
                    ids, fetched_ok = self._fetch_protection_order_ids(pos.symbol)
            if pos.closed_at:                  # nothing left to protect
                return {"skipped": True, "sl_ok": True}
            if not fetched_ok:
                continue                       # don't judge legs on a failed read
            any_fetch_ok = True

            # Confirm-present latches (a leg with no real id needs no protection).
            if (not self._is_real_oid(pos.sl_order_id)) or pos.sl_order_id in ids:
                sl_secured = True
            if (not self._is_real_oid(pos.tp1_order_id)) or pos.tp1_order_id in ids:
                tp1_secured = True
            if pos.tp2 is not None and (
                    (not self._is_real_oid(pos.tp2_order_id)) or pos.tp2_order_id in ids):
                tp2_secured = True

            if sl_secured and tp1_secured and tp2_secured:
                return {"skipped": False, "sl_ok": True, "tp1_ok": True,
                        "tp2_ok": True, "attempts": attempt}

            # Re-place confirmed-missing legs, once each.
            if not sl_secured and not sl_tried:
                sl_tried = True
                sl_params = {"stopPrice": pos.sl}
                if self.hedge_mode:
                    sl_params["positionSide"] = pos.direction
                else:
                    sl_params["reduceOnly"] = True
                new_sl = self._retry_tp_order(
                    ccxt_sym=ccxt_sym, order_type="STOP_MARKET", side=reverse_side,
                    amount=pos.size, params=sl_params, label="SL",
                    symbol=pos.symbol, direction=pos.direction,
                    entry_order_id=pos.order_id, sl_order_id="", price_display=pos.sl,
                )
                if self._is_real_oid(new_sl):
                    pos.sl_order_id = new_sl
                    sl_secured = True

            if not tp1_secured and not tp1_tried:
                tp1_tried = True
                tp1_params = {"stopPrice": pos.tp1}
                if self.hedge_mode:
                    tp1_params["positionSide"] = pos.direction
                else:
                    tp1_params["reduceOnly"] = True
                tp1_size = pos.size if pos.tp2 is None else pos.size / 2
                new_tp1 = self._retry_tp_order(
                    ccxt_sym=ccxt_sym, order_type="TAKE_PROFIT_MARKET", side=reverse_side,
                    amount=tp1_size, params=tp1_params, label="TP1",
                    symbol=pos.symbol, direction=pos.direction,
                    entry_order_id=pos.order_id, sl_order_id=pos.sl_order_id,
                    price_display=pos.tp1,
                )
                if self._is_real_oid(new_tp1):
                    pos.tp1_order_id = new_tp1
                    tp1_secured = True
                elif new_tp1 == _TP_UNREACHABLE_SENTINEL:
                    # Price already past TP1 → unplaceable. Store the sentinel
                    # (not blank) so reconcile/_is_real_oid skips it and does not
                    # churn re-repairing (PR #102a contract).
                    pos.tp1_order_id = _TP_UNREACHABLE_SENTINEL
                    tp1_secured = True

            if pos.tp2 is not None and not tp2_secured and not tp2_tried:
                tp2_tried = True
                tp2_params = {"stopPrice": pos.tp2}
                if self.hedge_mode:
                    tp2_params["positionSide"] = pos.direction
                else:
                    tp2_params["reduceOnly"] = True
                new_tp2 = self._retry_tp_order(
                    ccxt_sym=ccxt_sym, order_type="TAKE_PROFIT_MARKET", side=reverse_side,
                    amount=pos.size / 2, params=tp2_params, label="TP2",
                    symbol=pos.symbol, direction=pos.direction,
                    entry_order_id=pos.order_id, sl_order_id=pos.sl_order_id,
                    price_display=pos.tp2, tp1_order_id=pos.tp1_order_id,
                )
                if self._is_real_oid(new_tp2):
                    pos.tp2_order_id = new_tp2
                    tp2_secured = True
                elif new_tp2 == _TP_UNREACHABLE_SENTINEL:
                    pos.tp2_order_id = _TP_UNREACHABLE_SENTINEL
                    tp2_secured = True

            if sl_secured and tp1_secured and tp2_secured:
                return {"skipped": False, "sl_ok": True, "tp1_ok": True,
                        "tp2_ok": True, "attempts": attempt}

        # Attempts exhausted — fallback decision.
        if not any_fetch_ok:
            # Could not read the exchange at all → never force-close (would be
            # the network-partition false-close). Tolerate; reconcile recovers.
            log.warning(
                "verify.no_read_tolerated: %s %s — could not confirm SL/TP "
                "(all reads failed); leaving to reconcile", pos.symbol, pos.direction,
            )
            return {"skipped": False, "sl_ok": True, "tolerated_no_read": True}

        if not sl_secured:
            self._wait_while_closing(pos)
        if not sl_secured and self.rollback_on_sl_failure and not pos.closed_at:
            log.critical(
                "verify.sl_unconfirmed_rollback: %s %s entry=%s — cancelling "
                "siblings + market-closing to avoid a bare position",
                pos.symbol, pos.direction, pos.order_id,
                extra={"event": "verify.sl_unconfirmed_rollback",
                       "symbol": pos.symbol, "direction": pos.direction},
            )
            try:
                # Cancel any already-live TP1/TP2 (and SL) first so the market
                # close does not leave orphaned reduceOnly orders on a flat symbol.
                self._cancel_position_siblings(pos, ccxt_sym, reason="VERIFY_ROLLBACK")
                self._rollback_entry_after_protection_failure(
                    ccxt_sym=ccxt_sym, rollback_side=reverse_side,
                    rollback_size=pos.size, symbol=pos.symbol,
                    direction=pos.direction, entry_order_id=pos.order_id,
                    original_error=Exception("SL unconfirmed after post-placement verify"),
                )
            finally:
                self._positions_discard(pos)
                self._persist()
            return {"skipped": False, "sl_ok": False, "rolled_back": True}

        if not (tp1_secured and tp2_secured):
            log.warning(
                "verify.tp_unconfirmed_tolerated: %s %s — SL is live; reconcile "
                "will keep retrying TP", pos.symbol, pos.direction,
            )
        return {"skipped": False, "sl_ok": sl_secured,
                "tp1_ok": tp1_secured, "tp2_ok": tp2_secured}

    def _maybe_run_pnl_audit(self) -> None:
        """Tick the cycle counter; run the audit sweep every N cycles."""
        if not self.enable_pnl_audit:
            return
        self._pnl_audit_cycle += 1
        if self._pnl_audit_cycle % max(1, self.pnl_audit_every_cycles) != 0:
            return
        try:
            self.audit_realized_pnl(window_hours=24)
        except Exception as e:
            log.warning(f"pnl_audit sweep failed: {e}")

    def audit_realized_pnl(self, window_hours: int = 24) -> int:
        """Re-reconcile recently-closed positions still tagged 'estimated'.

        Pulls exchange income for each estimated close within the window and
        upgrades pnl_usdt to net exchange truth. Returns the number corrected.
        Soft-fails per position so one bad read never aborts the sweep.

        Limitation: closed_positions is in-memory (not persisted/restored), so
        the sweep only reaches closes from the current process lifetime. A close
        that soft-failed to 'estimated' just before a restart keeps its estimate
        in the journal and the breaker (an unconfirmed one never resets the streak).
        """
        try:
            cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=window_hours)
        except Exception:
            return 0
        corrected = 0
        self._last_pnl_corrections = []  # M4: fresh per sweep
        self._detailed_pnl_corrections = []
        for pos in self.closed_positions:
            if pos.pnl_source == "exchange":
                continue
            if not pos.closed_at:
                continue
            try:
                closed_ts = pd.Timestamp(pos.closed_at)
                if closed_ts < cutoff:
                    continue
                since_ms = int(pd.Timestamp(pos.opened_at).value // 1_000_000)
                # Bound the income window to THIS position's lifetime (+5s for
                # fill-time posting lag) so a later trade on the same symbol
                # cannot have its realizedPnl/commission misattributed here.
                until_ms = int(closed_ts.value // 1_000_000) + 5_000
            except Exception:
                continue
            res = self._read_realized_pnl(pos, since_ms, until_ms)
            if not res.get("ok"):
                continue
            old = pos.pnl_usdt
            pos.pnl_usdt = res["net"]
            pos.realized_pnl_exchange = res.get("realized_pnl", 0.0)
            pos.commission_paid = res.get("commission", 0.0)
            pos.funding_paid = res.get("funding", 0.0)
            pos.pnl_source = "exchange"
            pos.pnl_unconfirmed = False
            corrected += 1
            self._last_pnl_corrections.append(
                (pos.order_id or f"{pos.symbol}-{pos.opened_at}", old, pos.pnl_usdt)
            )
            self._detailed_pnl_corrections.append({
                "order_id": pos.order_id,
                "symbol": pos.symbol,
                "trace_id": getattr(pos, "trace_id", None),
                "old_pnl": old,
                "new_pnl": pos.pnl_usdt
            })
            log.info(
                "pnl_audit: corrected %s %s est=%.4f → exchange=%.4f",
                pos.symbol, pos.direction, old, pos.pnl_usdt,
            )
            # Idempotent in-place journal update — NOT _journal_record_close,
            # which would append a duplicate entry row (no dedup in record_entry).
            if self.trade_journal is not None:
                trade_id = pos.order_id or f"{pos.symbol}-{pos.opened_at}"
                self.trade_journal.update_realized_pnl(
                    trade_id, realized_pnl=pos.pnl_usdt, pnl_source="exchange",
                    realized_pnl_exchange=pos.realized_pnl_exchange,
                    commission_paid=pos.commission_paid,
                    funding_paid=pos.funding_paid,
                )
        return corrected

    def _journal_record_close(self, pos: Position, exit_price: float, reason: str) -> None:
        """Write a full TradeSnapshot (entry+exit atomically) to TradeJournal.

        No-op when self.trade_journal is None. trade_id derives from the
        exchange order_id (or a symbol-timestamp fallback when missing).
        bars_held is 0 here; per-bar tracking arrives in a follow-up PR.
        MAE/MFE likewise. Wrapped in try/except so journal failures degrade
        to a log warning — never break the close flow.
        """
        if self.trade_journal is None:
            return
        # Lazy import to keep engine.journal a soft dependency.
        from engine.journal import TradeSnapshot

        trade_id = pos.order_id or f"{pos.symbol}-{pos.opened_at}"
        try:
            snap = TradeSnapshot(
                trade_id=trade_id,
                symbol=pos.symbol,
                direction=pos.direction,
                timeframe="",
                entry_timestamp=pos.opened_at,
                entry_price=pos.entry,
                sl_initial=pos.sl,
                tp1_initial=pos.tp1,
                tp2_initial=pos.tp2,
                position_size=pos.size,
                htf_bias="",
                intent_score_entry=0,
                intent_label_entry="",
                confluence_score=0,
                pnl_source=pos.pnl_source,
                realized_pnl_exchange=pos.realized_pnl_exchange,
                commission_paid=pos.commission_paid,
                funding_paid=pos.funding_paid,
            )
            self.trade_journal.record_entry(snap)
            self.trade_journal.record_exit(
                trade_id=trade_id,
                exit_price=exit_price,
                exit_reason=reason,
                realized_pnl=pos.pnl_usdt,
                bars_held=0,
                mfe_pct=pos.mfe_pct,
                mae_pct=pos.mae_pct,
            )
        except Exception as e:
            log.warning(f"trade_journal write failed for {pos.symbol} {trade_id}: {e}")

    # ─────────────────────────────────────────────────────────────
    # Backup polling (network/order issues fallback)
    # ─────────────────────────────────────────────────────────────

    def check_positions(self) -> list:
        """Backup polling — sadece network/Binance kopukluğunda devreye girer.

        Server-side TP/SL primary path. Bu fonksiyon defensive fallback:
        eğer reconcile() çalışmadıysa veya order'lar yerleşmediyse polling ile
        yedek koruma. Production'da nadiren tetiklenir.
        Returns the positions it closed: reconcile() never sees them again.
        """
        closed = []
        for pos in self._positions_snapshot():
            try:
                price = self.client.get_price(pos.symbol)
            except Exception:
                continue

            is_long = pos.direction == "LONG"

            # SL fallback
            if (is_long and price <= pos.sl) or (not is_long and price >= pos.sl):
                log.warning(f"Polling SL hit detected for {pos.symbol} (server-side missed?)")
                if self._fallback_close(pos, price, "SL_POLL"):
                    closed.append(pos)
                continue

            # TP2 fallback — guard against single-target Position (tp2=None).
            # Mirrors engine/lifecycle.py:on_tick TP2 guard added in PR #S5.
            if pos.tp2 is not None and (
                (is_long and price >= pos.tp2) or (not is_long and price <= pos.tp2)
            ):
                log.warning(f"Polling TP2 hit detected for {pos.symbol} (server-side missed?)")
                if self._fallback_close(pos, price, "TP2_POLL"):
                    closed.append(pos)
        return closed

    @_marks_closing
    def _fallback_close(self, pos: Position, price: float, reason: str) -> bool:
        """Polling fallback: market close + cancel pending TP/SL orders.

        F5 (2026-07-11 spec): close emri BAŞARISIZSA abort — siblings iptal
        edilmez, tracking düşürülmez (aksi hâlde pozisyon hem korumasız hem
        izlenmez kalıyordu). False döner; çağıran retry/alarm kararını verir.
        F6: TP1 sonrası kalan gerçek miktar gönderilir — full pos.size
        reduceOnly'de Binance -2022 ile reddedilir (yarısı zaten kapalı).
        The remainder is read from the exchange; if that read fails, the tracked
        size is sent (a reject keeps SL and tracking).
        A close that is not confirmed complete also counts as failed. For a single
        target (tp2=None) what did fill is booked, so a retry sends only the rest.
        """
        already_closed: Optional[bool] = False
        if not self.dry_run and pos.tp2 is None and pos.pending_close is not None:
            pending = pos.pending_close
            already_closed = self._settle_pending_close(pos)
            if already_closed:
                price, reason = pending["price"], pending["reason"]

        if not self.dry_run:
            close_side = "sell" if pos.direction == "LONG" else "buy"
            ccxt_sym = self.client.to_ccxt_symbol(pos.symbol)
            contracts_before = None
            close_amount = self._remaining_size(pos, [])
            try:
                bn_positions = self.client.get_open_positions()
                contracts_before = self._exchange_contracts(pos, bn_positions)
                close_amount = self._remaining_size(pos, bn_positions)
            except Exception as e:
                log.warning(f"Remaining-size read failed for {pos.symbol}: {e} — using tracked size")
            try:
                res = self.client.exchange.amount_to_precision(ccxt_sym, close_amount)
                if isinstance(res, str):
                    close_amount = float(res)
            except Exception:
                pass
            try:
                if already_closed is None and not self._resend_is_safe(pos, contracts_before):
                    # It may have filled: sending again could close contracts the
                    # bot does not own.
                    raise RuntimeError("earlier close still unconfirmed")
                close_params = {}
                if self.hedge_mode:
                    close_params["positionSide"] = pos.direction
                else:
                    close_params["reduceOnly"] = True
                if pos.tp2 is not None:
                    order = self.client.exchange.create_order(
                        ccxt_sym, "market", close_side, close_amount,
                        params=close_params)
                    unclosed = self._unclosed_after_market(
                        pos, order, close_amount, contracts_before)
                    if unclosed:
                        raise RuntimeError(unclosed)
                elif not already_closed:
                    pending = {"client_id": f"close-{uuid.uuid4().hex[:24]}",
                               "amount": close_amount, "price": price,
                               "reason": reason, "closed_before": pos.closed_size,
                               "contracts_before": contracts_before}
                    close_params["newClientOrderId"] = pending["client_id"]
                    try:
                        order = self.client.exchange.create_order(
                            ccxt_sym, "market", close_side, close_amount,
                            params=close_params)
                    except Exception as e:
                        # A lost response is not a reject: it may have filled.
                        if isinstance(e, ccxt.OperationFailed) or self._is_transient_error(e):
                            pos.pending_close = pending
                        raise
                    unclosed = self._unclosed_single_target(pos, order, pending)
                    if unclosed:
                        raise RuntimeError(unclosed)
            except Exception as e:
                log.critical(
                    "order_manager.fallback_close_failed: %s %s reason=%s error=%s "
                    "— aborting cleanup; SL/TP siblings and tracking PRESERVED",
                    pos.symbol, pos.direction, reason, e,
                    extra={"event": "order_manager.fallback_close_failed",
                           "symbol": pos.symbol, "direction": pos.direction,
                           "reason": reason},
                )
                if pos.tp2 is None:
                    self._persist()
                return False

            if pos.tp2 is None:
                # Before the cancels, so a concurrent resize cannot add an order
                # after them (see _resize_single_target_orders).
                self._positions_discard(pos)
            # Pending order cleanup — DRY via shared helper
            self._cancel_position_siblings(pos, ccxt_sym, reason=f"FALLBACK_{reason}")

        if reason == "SL_BE_UNREACHABLE":
            # TP1 filled in this same reconcile: announce it before the close.
            # Not earlier, callbacks block on Telegram and the order must not wait.
            self._emit("tp1_hit", pos)
        self._record_close(pos, price, reason)
        self._positions_discard(pos)
        self._persist()
        return True

    def close_position(self, pos: Position, reason: str = "manual") -> bool:
        """Close a single tracked position at market with orphan cleanup.

        Returns True if attempted, False if not tracked.
        Used by mobile API for manual position closing.
        """
        if pos not in self._positions_snapshot():
            return False
        try:
            price = self.client.get_price(pos.symbol)
        except Exception:
            price = pos.entry  # fallback for PnL record
        return self._fallback_close(pos, price, reason)

    def close_orphan(self, symbol: str, direction: str) -> dict:
        """Close an untracked orphan position at market (reduceOnly + sibling cleanup).

        Mobile endpoint için public API: Binance'te var ama local'de olmayan
        pozisyonları güvenli kapatır. Aynı sembol/direction için diğer hedge-mode
        sibling pozisyonlarını da temizler (_cancel_position_siblings).

        Returns: dict with keys:
            - 'closed': True if close order submitted, False otherwise
            - 'reason': short tag ('not_found', 'zero_size', 'closed', 'failed')
            - 'message': human-readable status
        """
        if not self.client:
            return {"closed": False, "reason": "no_client", "message": "Binance client not initialized"}

        try:
            # Binance'te açık pozisyonları kontrol et
            bn_positions = self.client.get_open_positions()
            match = next(
                (
                    bp
                    for bp in bn_positions
                    if _strip_contract_suffix(bp.get("symbol", "")) == _strip_contract_suffix(symbol)
                    and str(bp.get("side", "")).upper() == direction
                ),
                None,
            )

            if not match:
                return {"closed": False, "reason": "not_found", "message": f"Orphan position not found: {symbol} {direction}"}

            contracts = float(match.get("contracts", 0))
            if contracts <= 0:
                return {"closed": False, "reason": "zero_size", "message": f"Position size zero: {symbol} {direction}"}

            close_side = "sell" if direction == "LONG" else "buy"
            ccxt_sym = self.client.to_ccxt_symbol(match.get("symbol", ""))
            # F15 (2026-07-11): reduceOnly + positionSide birlikte -1106 verir —
            # repo genelindeki XOR pattern'i uygula.
            close_params = {}
            if self.hedge_mode:
                close_params["positionSide"] = direction
            else:
                close_params["reduceOnly"] = True

            # Sibling cleanup: aynı sembol için karşı taraftaki küçük pozisyonları iptal et
            self._cancel_position_siblings_by_direction(symbol, direction)

            # Market close emri gönder
            order = self.client.exchange.create_order(
                ccxt_sym, "market", close_side, contracts, params=close_params
            )

            log.info(
                f"Closed orphan position: {symbol} {direction} size={contracts} "
                f"order_id={order.get('id', '') if isinstance(order, dict) else ''}"
            )
            return {
                "closed": True,
                "reason": "closed",
                "message": f"Orphan position closed: {symbol} {direction} size={contracts}",
                "order_id": order.get("id", "") if isinstance(order, dict) else "",
            }

        except Exception as e:
            log.error(f"close_orphan failed for {symbol} {direction}: {e}")
            return {"closed": False, "reason": "failed", "message": str(e)}

    def _cancel_position_siblings_by_direction(self, symbol: str, keep_direction: str) -> None:
        """Cancel small sibling positions in hedge mode (örn: LONG kapatırken micro SHORT iptal).

        Best-effort: hata durumunda pozisyon kapatma işlemine devam et.
        Hedge mode'da aynı sembol için hem LONG hem SHORT pozisyonlar olabilir.
        Ana pozisyonu kapatırken karşı taraftaki küçük sibling pozisyonları temizler.

        Args:
            symbol: Trading sembolü (örn: 'BTCUSDT')
            keep_direction: Korunacak yön ('LONG' veya 'SHORT')
        """
        if not self.hedge_mode:
            return  # One-way mode'da sibling pozisyonlar yok

        try:
            open_orders = self.client.exchange.fetch_open_orders(symbol)
            cancel_side = "SHORT" if keep_direction == "LONG" else "LONG"

            cancelled_count = 0
            for order in open_orders:
                info = order.get("info", {})
                # Sibling order'ları tespit et:
                # 1. Karşı taraf (LONG kapatırken SHORT, veya tersi)
                # 2. Hedge mode'da positionSide yanlış eşleşiyorsa
                side = info.get("side", "").upper()
                position_side = info.get("positionSide", "").upper()

                if side == cancel_side or position_side == cancel_side:
                    try:
                        self.client.exchange.cancel_order(order["id"], symbol)
                        cancelled_count += 1
                        log.debug(
                            f"Cancelled sibling order: {order['id']} "
                            f"side={side} positionSide={position_side}"
                        )
                    except Exception as e:
                        log.debug(f"Failed to cancel sibling order {order.get('id')}: {e}")

            if cancelled_count > 0:
                log.info(
                    f"Cancelled {cancelled_count} sibling order(s) for {symbol} "
                    f"(kept {keep_direction})"
                )

        except Exception as e:
            log.warning(f"Sibling order cleanup failed for {symbol}: {e}")
            # Best-effort: pozisyon kapatma işlemine devam et

    def kill_switch(self) -> int:
        """Tüm açık pozisyonları piyasa fiyatından kapat + tüm pending order'ları iptal et.

        Frontend kill switch butonunun çağıracağı endpoint. Returns: kapatılan pozisyon sayısı.
        A failed or partly filled close is not counted: it keeps its SL and stays tracked.
        An entry already on its way is closed as soon as it is tracked; the caller must
        HALT first so that no new one starts.
        """
        count = failed = 0
        tried: list = []
        deadline = _time.monotonic() + self.kill_entry_wait_sec
        while True:
            # Read before the snapshot: an entry is tracked before it stops being in flight.
            waiting = self.entry_in_flight and _time.monotonic() < deadline
            for pos in self._positions_snapshot():
                if any(pos is t for t in tried):
                    continue
                tried.append(pos)
                try:
                    price = self.client.get_price(pos.symbol)
                except Exception:
                    price = pos.entry  # fallback
                if self._fallback_close(pos, price, "KILL_SWITCH"):
                    count += 1
                else:
                    failed += 1
            if not waiting:
                break
            _time.sleep(0.05)
        if self.entry_in_flight:
            log.critical("KILL SWITCH: an entry is still in flight and may open a position")
        log.error(f"⛔ KILL SWITCH activated: closed {count} positions, {failed} still open")
        return count

    # ─────────────────────────────────────────────────────────────
    # Helpers
    # ─────────────────────────────────────────────────────────────

    def _emit(self, event: str, position: Position) -> None:
        """Event callback (WebSocket push için)."""
        if self.on_position_change:
            try:
                self.on_position_change(event, position)
            except Exception as e:
                log.warning(f"Event callback failed: {e}")

    @property
    def open_count(self) -> int:
        return len(self._positions_snapshot())

    # ─────────────────────────────────────────────────────────────
    # Persistence — opt-in via state_dir
    # ─────────────────────────────────────────────────────────────

    # ── B1 (W1.4): positions kritik-bölge yardımcıları ──────────────────
    # Tüm liste mutasyonları ve bileşik okumalar bu üçünden geçer; kilit kapsamı
    # yalnız liste işlemidir (ağ çağrısı / json serialization DIŞARIDA kalır).
    def _plock(self) -> "threading.RLock":
        """Kilidi tembel getir: bazı testler OrderManager'ı __init__'siz kurar
        (OrderManager.__new__) — attribute yoksa burada oluşturulur.
        dict.setdefault GIL altında atomiktir → tek-lock garantisi."""
        return self.__dict__.setdefault("_positions_lock", threading.RLock())

    def _positions_add(self, pos: "Position") -> None:
        with self._plock():
            self.positions.append(pos)

    def _positions_discard(self, pos: "Position") -> bool:
        """Atomik kontrol-et-ve-sil; listede yoksa False (çifte-silme yarışına dayanıklı)."""
        with self._plock():
            if pos in self.positions:
                self.positions.remove(pos)
                return True
            return False

    def _positions_snapshot(self) -> "List[Position]":
        """Yürüyüş/serialization/üyelik testi için tutarlı kopya."""
        with self._plock():
            return self.positions[:]

    def _persist(self) -> None:
        """Atomically write self.positions to disk (no-op if state_dir not set)."""
        if self._state_file is None:
            return
        try:
            self._state_dir.mkdir(parents=True, exist_ok=True)
            # E-1 fix (2026-07-17): per-writer unique tmp. _persist runs both on
            # the bot executor thread (reconcile/open) AND on the FastAPI loop
            # thread (kill-switch, /orders/close → _fallback_close) with no lock
            # held during I/O (B1 design: no I/O under _plock). A SHARED tmp name
            # let two concurrent writers truncate/rename each other's file →
            # corrupt state promoted → next restart quarantines it and boots with
            # ZERO positions (reconcile blindness, 2026-05-08 class). Unique tmp
            # keeps every write self-contained; last os.replace wins with a
            # complete, valid snapshot.
            tmp = self._state_file.with_suffix(
                f".json.tmp.{os.getpid()}.{threading.get_ident()}"
            )
            payload = {"positions": [asdict(p) for p in self._positions_snapshot()]}
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(payload, f, indent=2, default=str)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self._state_file)
            except Exception:
                # Yarım kalan tmp'yi bırakma (best-effort).
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except Exception as e:
            log.error(f"OrderManager state persist failed: {e}")

    def _restore(self) -> None:
        """Load self.positions from state file. Corrupt files are quarantined."""
        if self._state_file is None or not self._state_file.exists():
            return
        try:
            with open(self._state_file, "r", encoding="utf-8") as f:
                payload = json.load(f)
            raw = payload.get("positions", [])
            restored: List[Position] = []
            for d in raw:
                # Tolerate unknown fields from older formats.
                fields = {f.name for f in Position.__dataclass_fields__.values()}
                clean = {k: v for k, v in d.items() if k in fields}
                restored.append(Position(**clean))
            with self._plock():
                self.positions = restored
            if restored:
                log.info(
                    f"♻️  OrderManager restored {len(restored)} position(s) from "
                    f"{self._state_file}: "
                    f"{[(p.symbol, p.direction, p.size) for p in restored]}"
                )
        except Exception as e:
            log.error(f"OrderManager restore failed: {e} — quarantining state file")
            try:
                bad = self._state_file.with_suffix(
                    f".corrupt.{int(pd.Timestamp.now().timestamp())}.json"
                )
                self._state_file.rename(bad)
            except Exception:
                pass
            with self._plock():
                self.positions = []
