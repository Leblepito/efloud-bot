"""
Circuit Breaker — Bot'u kendinden koruma
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Senaryolar:
  1. Günlük zarar limiti aşıldı → günün geri kalanı dur
  2. Ardışık 3 SL → 2 saat cool-down
  3. Haftalık drawdown %8 → tam durdur, manual review
  4. Emergency balance threshold → HALT

Volatilite per-symbol RegimeDetector'da filtrelenir (VOLATILE → can_open_new_position=False),
burada global trip'lenmez — tek sembolün spike'ı tüm portföyü kilitlemesin.
"""

import functools
import logging
import math
import os
import threading
from dataclasses import dataclass, field
from typing import List, Optional
from datetime import datetime, timedelta, timezone
from enum import Enum

log = logging.getLogger("efloud.breaker")


def _naive_utc(dt: datetime) -> datetime:
    """Naive UTC (the breaker's internal clock form); aware values are converted."""
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _parse_dt(value) -> Optional[datetime]:
    """Parse an ISO datetime string back to datetime; pass through None/datetime."""
    if value is None or isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None


def _locked(method):
    """Run a CircuitBreaker method under `self.lock`."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)
    return wrapper


class BreakerState(Enum):
    OPEN = "OPEN"              # Trade açık, normal akış
    TRIPPED = "TRIPPED"          # Geçici durdurma (belli süre)
    HALTED = "HALTED"            # Tam durdurma, manual reset gerekli


@dataclass
class BreakerStatus:
    state: BreakerState
    reason: str = ""
    tripped_at: Optional[datetime] = None
    resume_at: Optional[datetime] = None
    metrics: dict = field(default_factory=dict)
    as_of: Optional[datetime] = None

    @property
    def can_trade(self) -> bool:
        if self.state == BreakerState.OPEN:
            return True
        if self.state == BreakerState.HALTED:
            return False
        # TRIPPED — zamanı geldiyse resume et. `as_of` is the sim-time the status
        # was evaluated at (backtest); None in live keeps the wall clock.
        ref = self.as_of or datetime.now(timezone.utc).replace(tzinfo=None)
        if self.resume_at and ref >= self.resume_at:
            return True
        return False


class CircuitBreaker:
    """
    Bot'un her cycle başında çağrılır.
    Trade edebilir miyim? diye sorar, cevap verir.
    """

    def __init__(self,
                 daily_loss_pct_limit: float = 3.0,
                 weekly_drawdown_pct_limit: float = 8.0,
                 consecutive_loss_limit: int = 3,
                 consecutive_loss_pause_minutes: int = 120,
                 starting_balance: float = None,
                 emergency_balance_threshold: float = None,
                 reserve_balance: float = 0.0,
                 drawdown_half_size_pct: float = None,
                 consecutive_loss_halt_limit: int = None):
        """
        emergency_balance_threshold: Mutlak USDT cinsinden — bakiye bunun altına düşerse HALT
                                      (daily/weekly yüzde limitlerine ek olarak)
        reserve_balance: Her zaman dokunulmayacak rezerv (yeni pozisyon açma engelleyici)
        drawdown_half_size_pct: bakiye tüm zamanların tepesinden bu % kadar düşünce yeni
                                 giriş boyutu yarıya iner (entry_size_factor). None / 0 = kapalı
        consecutive_loss_halt_limit: son 7 günde bu kadar ardışık kayıp → HALT (manual_reset ister).
                                 Kısa duraklamalar seriyi sıfırlamaz. None / 0 = kapalı
        """
        is_dev = os.environ.get("ENV", "dev") == "dev"
        if starting_balance is None:
            if not is_dev:
                raise ValueError("starting_balance must be explicitly configured in production mode")
            starting_balance = 10000.0
        elif starting_balance <= 0:
            raise ValueError("starting_balance must be positive")

        pct = drawdown_half_size_pct
        if pct is not None and (type(pct) not in (int, float) or not 0 <= pct < 100):
            raise ValueError(f"drawdown_half_size_pct must be in [0, 100), got {pct!r}")
        self.drawdown_half_size_pct = pct

        halt_limit = consecutive_loss_halt_limit
        if halt_limit is not None and (type(halt_limit) is not int or halt_limit < 0):
            raise ValueError(f"consecutive_loss_halt_limit must be a whole number >= 0, got {halt_limit!r}")
        self.consec_halt_limit = halt_limit

        self.daily_limit = daily_loss_pct_limit
        self.weekly_limit = weekly_drawdown_pct_limit
        self.consec_limit = consecutive_loss_limit
        self.consec_pause = consecutive_loss_pause_minutes
        self.starting_balance = starting_balance
        self.emergency_threshold = emergency_balance_threshold
        self.reserve_balance = reserve_balance

        # Operator closes and the kill switch run beside the scan thread. Callers
        # also hold it to book a close, or to snapshot and save, as one step.
        self.lock = threading.RLock()

        # State
        self.status = BreakerStatus(BreakerState.OPEN)
        self.trades_today: List[dict] = []
        self.trades_this_week: List[dict] = []
        self.consecutive_losses = 0
        self.peak_balance = starting_balance
        self.peak_set_at = datetime.now(timezone.utc).replace(tzinfo=None)
        self.current_balance = starting_balance
        # Highest synced equity. Unlike peak_balance it is never rebased (weekly
        # window, manual_reset) and ignores record_trade estimates.
        self.equity_peak = starting_balance

    @_locked
    def sync_balance(self, live_balance: float, now: Optional[datetime] = None):
        """Sync current_balance from live exchange data (mark-to-market equity).

        Without this, current_balance only updates via record_trade(pnl), which is
        REALIZED-only — so unrealized PnL on open positions would not be reflected,
        and the breaker would track a stale value drifting from the actual wallet.

        Updates peak_balance too (high-watermark for drawdown calc).

        Does NOT touch breaker state (HALTED stays HALTED until manual_reset). This
        is by design — HALT is a safety stop requiring human acknowledgment, not an
        automatic recovery on balance bounce.

        `now`: sim-time in backtest (stamps the new peak for the 7-day rebase);
        None in live keeps the wall clock.
        """
        self.current_balance = float(live_balance)
        self.equity_peak = max(self.equity_peak, self.current_balance)
        if self.current_balance > self.peak_balance:
            self.peak_balance = self.current_balance
            if now is not None:
                self.peak_set_at = _naive_utc(now)
            else:
                self.peak_set_at = datetime.now(timezone.utc).replace(tzinfo=None)

    @_locked
    def entry_size_factor(self) -> float:
        """Multiplier for a new entry's size: 1, 0.5 in a drawdown, or 0 (no entry)
        when the balance is unusable. Always 1 when the rule is off."""
        if not self.drawdown_half_size_pct:
            return 1.0
        if not (math.isfinite(self.current_balance) and self.current_balance > 0
                and math.isfinite(self.equity_peak)):
            return 0.0
        floor = self.equity_peak * (1 - self.drawdown_half_size_pct / 100)
        return 0.5 if self.current_balance <= floor else 1.0

    @_locked
    def record_trade(self, pnl: float, timestamp: Optional[datetime] = None,
                     trade_id: Optional[str] = None, confirmed: bool = True):
        """Kapanan trade kaydı.

        confirmed=False: the exit is a guess and the real PnL is not known yet, so
        this trade can extend the loss streak but never reset it.

        E-5 (2026-07-18): opsiyonel `trade_id` ledger dict'ine yazılır ki
        record_trade_correction float-değer yerine id ile eşleşebilsin (aynı
        pnl'li ikizlerde yanlış kaydın mutasyonu önlenir). Anahtar, audit
        producer'la AYNI ifadedir: `pos.order_id or f"{symbol}-{opened_at}"`
        (exchange/__init__.py audit_realized_pnl). id'siz çağrılar (orchestrator
        STEP5 logical yolu, eski call-site'lar) None taşır — davranış değişmez."""
        ts = timestamp or datetime.now(timezone.utc).replace(tzinfo=None)
        trade = {"pnl": pnl, "ts": ts, "trade_id": trade_id, "confirmed": confirmed}
        self.trades_today.append(trade)
        self.trades_this_week.append(trade)
        self.current_balance += pnl

        if self.current_balance > self.peak_balance:
            self.peak_balance = self.current_balance

        if pnl < 0:
            self.consecutive_losses += 1
            log.warning(f"Loss recorded: ${pnl:.2f} | Consecutive losses: {self.consecutive_losses}")
        elif confirmed:
            if self.consecutive_losses > 0:
                log.info(f"Winning trade — consecutive loss counter reset "
                         f"(was {self.consecutive_losses})")
            self.consecutive_losses = 0
        self._halt_on_streak()

    @_locked
    def record_trade_correction(self, old_pnl: float, new_pnl: float,
                                trade_id: Optional[str] = None):
        """M4: re-apply an exchange-truth PnL correction (from the audit sweep) to
        the breaker after a trade was already recorded with an estimate.

        A sign-flipped local estimate (a net-loss trade fed as a WIN) wrongly
        RESETS the consecutive-loss counter, weakening consecutive_loss_limit.
        Here we (1) adjust current_balance by the delta and (2) update the matching
        most-recent WEEK-ledger trade and RECOMPUTE the consecutive-loss counter
        from the trailing tail — the canonical "trailing losses" definition
        record_trade itself maintains. Fail-closed: the walk must SEE a trailing
        win to shorten the counter; exhausting the ledger without one can only
        keep or raise it (B3/W1.3 — older losses may have aged out of the ledger). This correctly restores a count the win-reset erased (e.g.
        loss, loss, est-win→0 then corrected to loss → 3), which a naive +1 cannot.

        The counter is recomputed PURELY from the corrected exchange-truth ledger:
        a win→loss correction restores a trailing loss the reset erased (earlier
        trip), and a genuine loss→win correction decrements it (clamped ≥0). No
        monotonic "only-adds" guarantee is implied — it simply tracks the corrected
        ledger. Trip/halt logic is unchanged — the next check() reads the new count."""
        # No new peak: the synced wallet already holds this money, and a peak above
        # it would read as a drawdown for the next 7 days.
        self.current_balance += (new_pnl - old_pnl)
        # B3 (W1.3, 2026-07-15): match + recompute HAFTA ledger'ında (7g).
        # trades_today 24h ROLLING penceredir: (1) pencereyi aşan seride bugünkü
        # kuyruk sayımı sayacı KISALTIYORDU (guard zayıflar), (2) >24h önce
        # kapanmış trade'in düzeltmesi today'de hiç eşleşmiyordu. Dict'ler
        # today/week arasında paylaşıldığı için week mutasyonu ikisini de günceller.
        #
        # E-5 (2026-07-18): eşleşme ÖNCE trade_id ile (audit'in ürettiği anahtar),
        # id yoksa/bulunamazsa ESKİ float-değer eşleşmesine düşülür. Değer-ikizi
        # kayıtlarda (iki BE 0.0, aynı tahminli iki trade) değer-eşleşmesi en
        # YENİ kaydı mutasyonluyordu; loss→win düzeltmesi yanlış kayda inince
        # tail-recompute gerçek seriden KISA sayabiliyordu (guard zayıflaması).
        # Fallback korunur: id'siz eski ledger kayıtları (.get — KeyError yok)
        # ve STEP5 logical yolu (id üretmiyor) birebir eski davranışta kalır.
        matched = False
        if trade_id is not None:
            for trade in reversed(self.trades_this_week):
                if trade.get("trade_id") == trade_id:
                    trade["pnl"], trade["confirmed"] = new_pnl, True
                    matched = True
                    break
        if not matched:
            for trade in reversed(self.trades_this_week):
                if trade_id is not None and trade.get("trade_id") is not None:
                    continue            # known to be another trade
                if abs(trade["pnl"] - old_pnl) < 1e-9:
                    trade["pnl"], trade["confirmed"] = new_pnl, True
                    break
        # Recompute trailing-loss count from the corrected week ledger. Yürüyüş
        # win görmeden ledger'ı tüketirse gerçek seri >= recomputed (daha eski
        # kayıplar ledger'dan düşmüş olabilir) → sayaç asla AŞAĞI çekilmez.
        # Görünür trailing win varsa recomputed esastır (loss→win azaltması).
        recomputed = 0
        saw_win = False
        # `streak_done` (a pause or manual reset already answered these losses) ends
        # the walk like a win; an unconfirmed non-loss is neither win nor loss.
        for trade in reversed(self.trades_this_week):
            if trade.get("streak_done"):
                saw_win = True
                break
            if trade["pnl"] < 0:
                recomputed += 1
            elif trade.get("confirmed", True):
                saw_win = True
                break
        if not saw_win:
            recomputed = max(recomputed, self.consecutive_losses)
        if recomputed != self.consecutive_losses:
            log.warning(
                f"PnL audit corrected (${old_pnl:.2f}→${new_pnl:.2f}); "
                f"consecutive losses {self.consecutive_losses}→{recomputed}"
            )
        self.consecutive_losses = recomputed
        self._halt_on_streak()

    @_locked
    def check(self, now: Optional[datetime] = None) -> BreakerStatus:
        """Mevcut durumu değerlendir ve breaker state güncelle.

        `now`: optional sim-time. Live mode passes None → wall-clock. Backtest
        engine passes the current bar timestamp so cooldowns resolve in sim-time
        rather than wall-clock (otherwise a 120-min cooldown wastes 120 REAL
        minutes of backtest while sim-time advances unbounded).

        An explicit `now` is stamped on the returned status (`as_of`) so its
        `can_trade` judges a TRIPPED pause at that sim-time; otherwise the
        wall clock (always past a sim resume_at) released every pause at once.

        With an explicit `now`, a weekly peak stamped after it (the wall-clock
        stamp from __init__) is moved back to `now`: a peak cannot be set in the
        sim future, and a future stamp blocked the 7-day rebase for the whole
        backtest. Live (now=None) is untouched.
        """
        if now is not None:
            # Assumes sim-time only moves forward (backtest drives `now` from an
            # ordered bar loop); a backwards `now` would pull the peak back.
            _now_naive = _naive_utc(now)
            if self.peak_set_at > _now_naive:
                self.peak_set_at = _now_naive
        status = self._evaluate(now)
        status.as_of = now
        return status

    def _evaluate(self, now: Optional[datetime]) -> BreakerStatus:
        if now is None:
            now = datetime.now(timezone.utc).replace(tzinfo=None)
        self._cleanup_old_trades(now)

        # Eğer zaten HALTED → manual reset bekler
        if self.status.state == BreakerState.HALTED:
            return self.status

        # Long losing streak: also checked during a pause, so before TRIPPED.
        self._halt_on_streak()
        if self.status.state == BreakerState.HALTED:
            return self.status

        # TRIPPED → süresi doldu mu?
        if self.status.state == BreakerState.TRIPPED:
            if self.status.resume_at and now >= self.status.resume_at:
                log.info(f"✅ Breaker RESUMED (was tripped: {self.status.reason})")
                self.status = BreakerStatus(BreakerState.OPEN)
            else:
                remaining = (self.status.resume_at - now).total_seconds() / 60 if self.status.resume_at else 0
                self.status.metrics["minutes_remaining"] = round(remaining, 1)
                return self.status

        # ── Yeni kontroller ──

        # 0. Emergency absolute balance threshold (mutlak USDT cinsinden)
        if self.emergency_threshold is not None and \
           self.current_balance < self.emergency_threshold:
            self._halt(f"Emergency: balance ${self.current_balance:.2f} < "
                        f"threshold ${self.emergency_threshold:.2f}")
            return self.status

        # 1. Daily loss — sum only trades since calendar midnight so the window
        # matches the calendar-midnight resume below. Summing the rolling-24h
        # trades_today instead left a late-day loss counted past midnight, so the
        # breaker immediately re-tripped at resume and the halt stretched ~1 extra
        # day (bug-hunt #11).
        _midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        today_trades = [t for t in self.trades_today if t["ts"] >= _midnight]
        # Skip trades with missing/None pnl (open positions, journal entry without
        # realized PnL). Bug-hunt #13: previously sum() raised TypeError when a
        # trade's pnl field was None, causing run_cycle to fail every tick.
        daily_pnl = sum(t["pnl"] for t in today_trades if t.get("pnl") is not None)
        daily_pct = (daily_pnl / self.starting_balance) * 100
        if daily_pct <= -self.daily_limit:
            tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0)
            self._trip(f"Daily loss {daily_pct:.2f}% exceeds -{self.daily_limit}%",
                        resume_at=tomorrow)
            return self.status

        # 2. Weekly drawdown (peak is a 7-day high-watermark: a peak older than
        # 7 days is rebased to the current balance, so the limit is truly weekly)
        _now_naive = _naive_utc(now)
        if (_now_naive - self.peak_set_at) > timedelta(days=7) and self.current_balance < self.peak_balance:
            log.info(f"Weekly peak {self.peak_balance:.2f} older than 7d -> rebased to {self.current_balance:.2f}")
            self.peak_balance = self.current_balance
            self.peak_set_at = _now_naive
        dd_pct = ((self.peak_balance - self.current_balance) / self.peak_balance) * 100
        if dd_pct >= self.weekly_limit:
            self._halt(f"Weekly drawdown {dd_pct:.2f}% reached limit {self.weekly_limit}%")
            return self.status

        # 3. Consecutive losses
        if self.consecutive_losses >= self.consec_limit:
            resume = now + timedelta(minutes=self.consec_pause)
            self._trip(f"{self.consecutive_losses} consecutive losses",
                        resume_at=resume)
            # Consec counter sıfırla ki aynı trip tekrar etmesin
            self._end_streak()
            return self.status

        # Her şey yolunda
        self.status = BreakerStatus(
            BreakerState.OPEN,
            metrics={
                "daily_pnl": round(daily_pnl, 2),
                "daily_pct": round(daily_pct, 2),
                "drawdown_pct": round(dd_pct, 2),
                "trades_today": len(today_trades),
            }
        )
        return self.status

    def _halt_on_streak(self) -> None:
        """HALT at consecutive_loss_halt_limit. Also called as each close is booked:
        several closes between two checks could end with a win that hides the streak."""
        if not self.consec_halt_limit or self.status.state == BreakerState.HALTED:
            return
        streak = self._loss_streak()
        if streak >= self.consec_halt_limit:
            self._halt(f"{streak} losses in a row (limit {self.consec_halt_limit})")

    def _loss_streak(self) -> int:
        """Losses in a row in the 7-day ledger, not cut by a pause as
        `consecutive_losses` is. Only a confirmed non-loss or a manual reset ends it."""
        streak = 0
        for trade in reversed(self.trades_this_week):
            if trade.get("reset_done"):
                break
            if trade["pnl"] < 0:
                streak += 1
            elif trade.get("confirmed", True):
                break
        return streak

    def _end_streak(self) -> None:
        """Zero the loss counter, also for later corrections of these trades."""
        self.consecutive_losses = 0
        for trade in self.trades_this_week:
            trade["streak_done"] = True

    def _trip(self, reason: str, resume_at: datetime):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        log.warning(f"🚨 BREAKER TRIPPED: {reason} | Resume at {resume_at.isoformat()}")
        self.status = BreakerStatus(
            state=BreakerState.TRIPPED,
            reason=reason,
            tripped_at=now,
            resume_at=resume_at,
        )

    @_locked
    def _halt(self, reason: str):
        log.error(f"⛔ BREAKER HALTED: {reason} | MANUAL RESET REQUIRED")
        self.status = BreakerStatus(
            state=BreakerState.HALTED,
            reason=reason,
            tripped_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )

    @_locked
    def manual_reset(self, reason: str = "manual"):
        log.info(f"🔧 Breaker manually reset: {reason}")
        self.status = BreakerStatus(BreakerState.OPEN)
        self._end_streak()
        for trade in self.trades_this_week:
            trade["reset_done"] = True
        # Drawdown reset: peak'i current ile eşitle ki yeniden HALT olmasın
        self.peak_balance = self.current_balance
        self.peak_set_at = datetime.now(timezone.utc).replace(tzinfo=None)

    def _cleanup_old_trades(self, now: datetime):
        """24h+ ve 7d+ eski trade kayıtlarını temizle."""
        day_ago = now - timedelta(hours=24)
        week_ago = now - timedelta(days=7)
        self.trades_today = [t for t in self.trades_today if t["ts"] > day_ago]
        self.trades_this_week = [t for t in self.trades_this_week if t["ts"] > week_ago]

    @_locked
    def to_dict(self) -> dict:
        return {
            "state": self.status.state.value,
            "reason": self.status.reason,
            "can_trade": self.status.can_trade,
            "consecutive_losses": self.consecutive_losses,
            "current_balance": round(self.current_balance, 2),
            "peak_balance": round(self.peak_balance, 2),
            "peak_set_at": self.peak_set_at.isoformat(),
            "equity_peak": round(self.equity_peak, 2),
            # tripped_at / resume_at make the HALTED/TRIPPED state recoverable
            # after a restart. Without them, restore_from_dict could not tell a
            # cooldown that already elapsed from one still pending, and a HALT's
            # audit trail (when it tripped) would be lost. ISO strings so the
            # dict survives a plain json.dump without a custom serializer.
            "tripped_at": self.status.tripped_at.isoformat() if self.status.tripped_at else None,
            "resume_at": self.status.resume_at.isoformat() if self.status.resume_at else None,
            "metrics": self.status.metrics,
            # Closed-trade ledger. Without it a restart zeroed today's losses and
            # the full daily limit was available again. trades_today is a subset
            # of the week list, so only the week list is written.
            "trades_this_week": [
                {"ts": _naive_utc(t["ts"]).isoformat(), "pnl": float(t["pnl"]),
                 "trade_id": t.get("trade_id"),
                 "confirmed": t.get("confirmed", True),
                 "streak_done": t.get("streak_done", False),
                 "reset_done": t.get("reset_done", False)}
                for t in self.trades_this_week if t.get("pnl") is not None
            ],
        }

    def restore_from_dict(self, d: dict) -> None:
        """Rebuild breaker state from a persisted to_dict() payload.

        Full-fidelity counterpart to to_dict(): restores not just the balance /
        peak / consecutive-loss counters (which the old partial restore handled)
        but the actual OPEN/TRIPPED/HALTED *state*, its reason, and the
        tripped_at / resume_at timestamps. This is the fix for the restart-
        un-halt safety gap (incident 2026-05-14): a HALTED breaker that is not
        restored as HALTED would let the bot resume trading on the next cycle
        without operator acknowledgment.

        Tolerant of legacy payloads written before this field set existed: if
        there is no usable "state" key, the balance/consec fields are still
        restored and the breaker stays OPEN (prior behavior).
        """
        # Legacy numeric/counter fields — restored regardless of state.
        self.current_balance = d.get("current_balance", self.current_balance)
        self.peak_balance = d.get("peak_balance", self.peak_balance)
        self.peak_set_at = _parse_dt(d.get("peak_set_at")) or self.peak_set_at
        self.equity_peak = d.get("equity_peak", self.peak_balance)  # absent in older files
        self.consecutive_losses = d.get("consecutive_losses", self.consecutive_losses)
        self._restore_trades(d.get("trades_this_week"))

        state_str = d.get("state")
        if not state_str:
            # Pre-fix breaker.json — no state recorded. Keep OPEN default.
            return
        try:
            state = BreakerState(state_str)
        except ValueError:
            log.warning(f"Unknown breaker state '{state_str}' in persisted dict — defaulting OPEN")
            return

        if state == BreakerState.OPEN:
            self.status = BreakerStatus(BreakerState.OPEN, metrics=d.get("metrics", {}))
            return

        self.status = BreakerStatus(
            state=state,
            reason=d.get("reason", ""),
            tripped_at=_parse_dt(d.get("tripped_at")),
            resume_at=_parse_dt(d.get("resume_at")),
            metrics=d.get("metrics", {}),
        )
        log.info(f"♻️  Restored breaker {state.value} state: {self.status.reason}")

    def _restore_trades(self, ledger) -> None:
        """Rebuild both trade lists; files written before the ledger have none.

        Must not raise: the caller swallows exceptions, so an error here would
        skip the HALTED/TRIPPED restore below it.
        """
        if not isinstance(ledger, list):
            return
        trades = []
        for t in ledger:
            try:
                pnl = float(t["pnl"])
                if not math.isfinite(pnl):  # NaN would switch the daily limit off
                    raise ValueError(f"non-finite pnl {pnl}")
                trades.append({"pnl": pnl,
                               "ts": _naive_utc(datetime.fromisoformat(t["ts"])),
                               "trade_id": t.get("trade_id"),
                               # Older files lack it: a saved 0 may be an unposted PnL.
                               "confirmed": t.get("confirmed", pnl != 0) is not False,
                               "streak_done": t.get("streak_done", False) is True,
                               "reset_done": t.get("reset_done", False) is True})
            except Exception as e:  # any type: see "Must not raise" above
                log.warning(f"Skipped unreadable breaker trade in persisted state: {e!r}")
        # Same dict objects in both lists, as in record_trade: a correction in
        # the week list must reach today's sum. check() prunes today to 24h.
        self.trades_this_week = trades
        self.trades_today = list(trades)

    def restore_from_db_row(self, row: Optional[dict]) -> None:
        """Apply a breaker_state DB-mirror row (migration 010) as a HALT fallback.

        Summary-level: the DB row only mirrors the halt flag + reason + timestamp,
        not the full TRIPPED cooldown machinery. Used on a box where the primary
        file StateStore was lost (VPS rebuild) so a HALT acknowledged by the
        operator is not silently forgotten. A non-halted (or missing) row is a
        no-op — the file StateStore stays authoritative.
        """
        if not row or not row.get("halted"):
            return
        self.status = BreakerStatus(
            state=BreakerState.HALTED,
            reason=row.get("halted_reason") or "restored from DB mirror",
            tripped_at=_parse_dt(row.get("halted_at")),
        )
        log.warning(f"♻️  Restored HALTED state from DB mirror: {self.status.reason}")
