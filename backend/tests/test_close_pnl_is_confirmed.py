"""Only a PnL Binance has fully posted may count as a win in the breaker.

Three gaps on the close path:
1. After TP1 the read found TP1's REALIZED_PNL row and took it as the result of
   the whole position; the last leg's loss, not posted yet, was never booked and
   the "exchange" tag kept the audit away.
2. A failed income read booked the guessed exit in full, a guessed win included.
3. The audit's corrections never reached the breaker (flag off), and a sweep
   dropped the ones a scan had not picked up yet.
"""
import asyncio
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml

from backend.tests.test_operator_close_books_breaker import PATHS, bot  # noqa: F401
from engine.safety.breaker import CircuitBreaker
from exchange import BinanceClient

WEEK_MS = 7 * 24 * 3600 * 1000


class Binance:
    """Income rows and account trades, posted separately as on the exchange."""

    def __init__(self):
        self.income, self.trades, self.down = [], [], set()
        self.trade_calls = []

    def market(self, _sym):
        return {"id": "ETHUSDT"}

    def fapiPrivateGetIncome(self, p):
        if "income" in self.down:
            raise RuntimeError("binance -1001")
        return [r for r in self.income if r["incomeType"] == p["incomeType"]]

    def fapiPrivateGetUserTrades(self, p):
        self.trade_calls.append(p)
        if "trades" in self.down:
            raise RuntimeError("binance -1001")
        return [t for t in self.trades if p["startTime"] <= t["time"]
                <= p.get("endTime", float("inf"))]

    def fill(self, qty, pnl, posted=True, side="SELL", at=None):
        now = int(pd.Timestamp.now(tz="UTC").value // 1_000_000)
        self.trades.append({"side": side, "qty": str(qty), "realizedPnl": str(pnl),
                            "positionSide": "BOTH", "time": at or now})
        if posted:
            self.income.append({"incomeType": "REALIZED_PNL", "income": str(pnl)})


@pytest.fixture
def ex(bot):  # noqa: F811
    """LONG 5 @ 100, SL 95, TP1 110, TP2 120; opened an hour ago."""
    ex = Binance()
    client = BinanceClient.__new__(BinanceClient)
    client.market_type, client.exchange = "futures", ex
    bot.om.client.fetch_realized_pnl = client.fetch_realized_pnl
    bot.om.client.fetch_fills = client.fetch_fills
    bot.om.client.get_price.side_effect = None
    bot.om.client.get_price.return_value = 90.0
    bot.pos.opened_at = (pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=1)).isoformat()
    bot.orch.breaker.consecutive_losses = 2
    bot.orch.config = {"safety": {"breaker_backcorrect_consecutive": True}}
    return ex


def _closed_on_exchange(bot, *live):  # noqa: F811
    bot.ex.contracts = 0.0
    bot.ex.orders = {oid: None for oid in live}
    bot.runner._reconcile_and_book()


def _booked(bot):  # noqa: F811
    return [t["pnl"] for t in bot.orch.breaker.trades_today]


# ── 1. the last leg after TP1 ────────────────────────────────────────────────

def test_a_posted_tp1_does_not_hide_the_unposted_last_leg(bot, ex):  # noqa: F811
    ex.fill(2.5, 25.0)
    ex.fill(2.5, -37.5, posted=False)
    _closed_on_exchange(bot, "TP2-1")

    assert bot.pos.pnl_source == "estimated"            # the audit still looks at it
    assert _booked(bot) == [pytest.approx(-12.5)]       # both fills are known
    assert bot.orch.breaker.consecutive_losses == 3


def test_a_last_leg_missing_from_the_trades_too_is_estimated(bot, ex):  # noqa: F811
    ex.fill(2.5, 25.0)
    _closed_on_exchange(bot, "TP2-1")                   # SL 95: the rest lost 12.5
    assert _booked(bot) == [pytest.approx(12.5)]
    assert bot.pos.pnl_unconfirmed and bot.orch.breaker.consecutive_losses == 2


@pytest.mark.parametrize("down", [{"trades"}, {"income"}, {"trades", "income"}])
def test_without_a_full_read_a_win_is_not_confirmed(bot, ex, down):  # noqa: F811
    ex.fill(2.5, 25.0)
    ex.down = down
    _closed_on_exchange(bot, "SL-1")                    # looks like TP2: +100
    assert bot.pos.pnl_source == "estimated"
    assert _booked(bot)[0] <= 25.0
    assert bot.orch.breaker.consecutive_losses == 2


def test_fully_posted_legs_are_confirmed(bot, ex):  # noqa: F811
    ex.fill(2.5, 25.0)
    ex.fill(2.5, 50.0)
    ex.income.append({"incomeType": "COMMISSION", "income": "-1"})
    _closed_on_exchange(bot, "SL-1")
    assert (bot.pos.pnl_source, _booked(bot)) == ("exchange", [74.0])
    assert bot.orch.breaker.consecutive_losses == 0


# ── 2. failed income read ────────────────────────────────────────────────────

@pytest.mark.parametrize("close", PATHS)
def test_a_failed_read_does_not_book_a_guessed_win(bot, ex, close):  # noqa: F811
    ex.down = {"income", "trades"}
    bot.om.client.get_price.return_value = 103.0
    asyncio.run(close())
    assert _booked(bot) == [0.0]
    assert bot.orch.breaker.consecutive_losses == 2


@pytest.mark.parametrize("close", PATHS)
def test_a_failed_read_still_books_a_guessed_loss(bot, ex, close):  # noqa: F811
    ex.down = {"income", "trades"}
    asyncio.run(close())
    assert _booked(bot) == [-50.0]
    assert bot.orch.breaker.consecutive_losses == 3


def test_a_market_without_this_read_keeps_the_estimate(bot, ex):  # noqa: F811
    client = BinanceClient.__new__(BinanceClient)
    client.market_type = "spot"
    bot.om.client.fetch_realized_pnl = client.fetch_realized_pnl
    _closed_on_exchange(bot, "SL-1")
    assert _booked(bot) == [100.0] and not bot.pos.pnl_unconfirmed


# ── account trades ───────────────────────────────────────────────────────────

def test_trades_older_than_a_week_are_read_in_windows():
    """Binance rejects a userTrades window longer than 7 days."""
    ex, now = Binance(), int(pd.Timestamp.now(tz="UTC").value // 1_000_000)
    client = BinanceClient.__new__(BinanceClient)
    client.market_type, client.exchange = "futures", ex
    since = now - 2 * WEEK_MS
    ex.fill(1, 5.0, at=since + 1000)
    ex.fill(2, 7.0, at=now - 1000)
    ex.fill(9, 0.0, at=now - 1000, side="BUY")

    out = client.fetch_fills("ETH/USDT", "LONG", since, now)

    assert (out["ok"], out["closed_qty"], out["closed_pnl"]) == (True, 3.0, 12.0)
    assert all(p["endTime"] - p["startTime"] < WEEK_MS for p in ex.trade_calls)


def test_a_full_page_of_trades_is_not_trusted():
    ex = Binance()
    client = BinanceClient.__new__(BinanceClient)
    client.market_type, client.exchange = "futures", ex
    now = int(pd.Timestamp.now(tz="UTC").value // 1_000_000)
    for _ in range(1000):
        ex.fill(1, 1.0)
    assert client.fetch_fills("ETH/USDT", "LONG", now - 5000)["ok"] is False


# ── 3. corrections reach the breaker ─────────────────────────────────────────

def _audit_now(bot):  # noqa: F811
    bot.om.enable_pnl_audit, bot.om.pnl_audit_every_cycles = True, 1
    bot.runner._reconcile_and_book()


def test_the_audited_loss_reaches_the_daily_sum_and_the_disk(bot, ex):  # noqa: F811
    """Same sign: the old code only passed on corrections that changed it."""
    ex.down = {"income", "trades"}
    bot.om.client.get_price.return_value = 99.0
    asyncio.run(PATHS[0].values[0]())
    assert _booked(bot) == [-5.0]

    ex.down = set()
    ex.fill(5, -40.0)
    _audit_now(bot)

    assert _booked(bot) == [-40.0]
    assert bot.orch.breaker.consecutive_losses == 3
    saved = bot.orch.store.load("breaker")["trades_this_week"]
    assert [t["pnl"] for t in saved] == [-40.0]


def test_the_audited_win_resets_the_streak(bot, ex):  # noqa: F811
    ex.down = {"income", "trades"}
    bot.om.client.get_price.return_value = 103.0
    asyncio.run(PATHS[0].values[0]())
    ex.down = set()
    ex.fill(5, 15.0)
    _audit_now(bot)
    assert _booked(bot) == [15.0] and bot.orch.breaker.consecutive_losses == 0


def test_corrections_stay_out_of_the_breaker_when_switched_off(bot, ex):  # noqa: F811
    bot.orch.config["safety"]["breaker_backcorrect_consecutive"] = False
    bot.om._last_pnl_corrections = [("X", 1.0, -1.0)]
    bot.orch.breaker.record_trade(1.0, trade_id="X")
    bot.orch.apply_pnl_corrections()
    assert _booked(bot) == [1.0] and bot.om._last_pnl_corrections == []


@pytest.mark.parametrize("path", ["config.phase2_1k", "config.phase2_1k_demo"])
def test_v1_config_passes_corrections_on(path):
    with open(f"configs/{path}.yaml", encoding="utf-8") as f:
        assert yaml.safe_load(f)["safety"]["breaker_backcorrect_consecutive"] is True


# ── the streak after a correction ────────────────────────────────────────────

def _breaker(**kw):
    return CircuitBreaker(consecutive_loss_limit=3, starting_balance=1000.0, **kw)


def _reload(b):
    new = _breaker()
    new.restore_from_dict(b.to_dict())
    return new


@pytest.mark.parametrize("reload", [False, True])
def test_an_unconfirmed_zero_does_not_end_the_streak(reload):
    b = _breaker()
    b.record_trade(-1.0, trade_id="A")
    b.record_trade(0.0, trade_id="B", confirmed=False)
    b.record_trade(-1.0, trade_id="C")
    b = _reload(b) if reload else b
    b.record_trade_correction(-1.0, -2.0, trade_id="C")
    assert b.consecutive_losses == 2
    b.record_trade_correction(0.0, -1.0, trade_id="B")
    assert b.consecutive_losses == 3
    b.record_trade_correction(-1.0, 4.0, trade_id="B")
    assert b.consecutive_losses == 1


@pytest.mark.parametrize("reload", [False, True])
@pytest.mark.parametrize("reset", ["trip", "manual"])
def test_a_correction_does_not_count_an_acted_on_streak_again(reload, reset):
    """The pause already happened; its losses must not start a second one."""
    b = _breaker()
    for tid in "ABC":
        b.record_trade(-1.0, trade_id=tid)
    if reset == "trip":
        assert "consecutive" in b.check().reason
    else:
        b.manual_reset()
    b = _reload(b) if reload else b
    b.record_trade_correction(-1.0, -2.0, trade_id="C")
    assert b.consecutive_losses == 0
    b.record_trade(-1.0, trade_id="D")
    b.record_trade_correction(-1.0, -1.5, trade_id="D")
    assert b.consecutive_losses == 1


def test_a_correction_does_not_raise_the_peak():
    """The wallet already holds that money; a higher peak fakes a drawdown for 7 days."""
    b = _breaker()
    b.record_trade(0.0, trade_id="A", confirmed=False)
    b.sync_balance(1000.0)
    b.record_trade_correction(0.0, 50.0, trade_id="A")
    b.sync_balance(1000.0)
    assert b.peak_balance == 1000.0


def test_an_unknown_id_does_not_change_another_trade():
    b = _breaker()
    b.record_trade(0.0, trade_id="A", confirmed=False)
    b.record_trade_correction(0.0, -9.0, trade_id="GONE")
    assert [t["pnl"] for t in b.trades_this_week] == [0.0]


# ── closes the orchestrator books itself ─────────────────────────────────────

@pytest.mark.parametrize("how", ["REVERSE", "MAX_HOLD"])
def test_orchestrator_closes_book_the_exchange_result(bot, ex, how):  # noqa: F811
    bot.orch.order_manager = bot.om
    logical = bot.orch.lifecycle.positions[0]
    ex.fill(5, -20.0)
    if how == "REVERSE":
        assert bot.orch._handle_reverse(logical, bot.pos.symbol, 103.0)
    else:
        assert bot.orch._force_close_max_hold(logical, 103.0)
    bot.orch._report_closed_to_breaker([])
    assert _booked(bot) == [-20.0]
    assert bot.orch.breaker.consecutive_losses == 3


@pytest.mark.parametrize("how", ["REVERSE", "MAX_HOLD"])
def test_a_kill_switch_during_an_orchestrator_close_books_once(bot, ex, how):  # noqa: F811
    """The kill switch books any close that finished while it ran, on another thread."""
    bot.orch.order_manager = bot.om
    logical = bot.orch.lifecycle.positions[0]
    ex.fill(5, 20.0)
    close = bot.om._fallback_close

    def close_then_kill_switch_books(*a):
        done = close(*a)
        bot.runner._sync_reconciled_close_to_logical(bot.pos)
        return done

    bot.om._fallback_close = close_then_kill_switch_books
    if how == "REVERSE":
        assert bot.orch._handle_reverse(logical, bot.pos.symbol, 103.0)
    else:
        assert bot.orch._force_close_max_hold(logical, 103.0)
    bot.orch._report_closed_to_breaker([])
    assert _booked(bot) == [20.0]


def test_a_failed_save_of_a_correction_does_not_lose_the_close(bot, ex):  # noqa: F811
    def disk_full():
        raise OSError("no space left on device")

    bot.ex.contracts = 0.0
    bot.ex.orders = {"SL-1": None}
    bot.orch.apply_pnl_corrections = disk_full
    assert bot.runner._reconcile_and_book() == [bot.pos]


def test_a_zero_saved_by_an_older_version_does_not_end_the_streak():
    """That version did not save whether the PnL was confirmed."""
    b = _breaker()
    b.record_trade(-1.0, trade_id="A")
    b.record_trade(-1.0, trade_id="B")
    b.record_trade(0.0, trade_id="C", confirmed=False)
    b.record_trade(-1.0, trade_id="D")
    saved = b.to_dict()
    for t in saved["trades_this_week"]:
        del t["confirmed"], t["streak_done"]
    b = _breaker()
    b.restore_from_dict(saved)
    b.record_trade_correction(-1.0, -2.0, trade_id="D")
    assert b.consecutive_losses == 3
