"""A close made by the operator must reach the breaker and the logical position.

Bug: POST /api/orders/close and the kill switch close through OrderManager,
which stops tracking the position. The event handler wrote the close to the DB
only and no later reconcile() saw the position again, so the breaker missed the
real loss and positions.json kept the logical position open. A later tick then
closed that leftover at a price it never traded at.

Everything runs on the real runner, order manager, lifecycle, breaker and store;
only the exchange is fake.
"""
import asyncio
import threading
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import backend.api as api
from backend.bot_runner import BotRunner
from backend.tests.test_reconciled_close_survives_restart import _orch
from engine.safety.breaker import BreakerState, CircuitBreaker
from tests.test_single_target_partial_fill import SYM, FakeExchange, make

LOSS = -7.0


@pytest.fixture
def bot(tmp_path, monkeypatch):
    """One tracked LONG, open on the exchange, in OrderManager and in lifecycle."""
    ex = FakeExchange(5.0, live=("SL-1", "TP-1", "TP2-1"))
    om, pos, _ = make(ex, tp2=120.0, tp2_order_id="TP2-1")
    om.client.fetch_realized_pnl.return_value = {"ok": True, "net": LOSS}
    runner = BotRunner()
    runner.notifier, runner.community = MagicMock(), MagicMock()
    runner.order_mgr, runner.client = om, om.client
    runner.orch = _orch(tmp_path)
    runner.orch.order_manager = om
    runner.orch.lifecycle.open_position(SYM, "LONG", 100.0, 5.0, 95.0, 110.0, 120.0)
    runner.orch._persist_state()
    om.on_position_change = runner._on_position_change
    monkeypatch.setattr(api, "runner", runner)
    monkeypatch.setattr(api, "db", MagicMock(
        check_mobile_idempotency=AsyncMock(return_value=False),
        record_mobile_idempotency=AsyncMock(), log_audit=AsyncMock(),
        upsert_breaker_state=AsyncMock()))
    monkeypatch.setattr(api, "_log_mobile_action", MagicMock())
    return SimpleNamespace(runner=runner, orch=runner.orch, om=om, pos=pos, ex=ex,
                           state_dir=tmp_path)


async def _api_close():
    return await api.close_position(api.ClosePositionBody(
        symbol=SYM, direction="LONG", idempotency_key="k-1"))


PATHS = [pytest.param(_api_close, id="orders_close"),
         pytest.param(api.kill_switch, id="kill_switch")]


def _pnls(orch):
    return [t["pnl"] for t in orch.breaker.trades_today]


def _restart(bot):
    orch = _orch(bot.state_dir)
    orch._restore_state()
    return orch


def _later_cycle(orch, price):
    """The part of the scan that can close and book a leftover logical position."""
    orch.lifecycle.on_tick({SYM: price})
    orch._report_closed_to_breaker([])


@pytest.mark.parametrize("close", PATHS)
def test_losing_close_is_booked_once_and_closes_the_logical_position(bot, close):
    assert asyncio.run(close())["ok"] is True

    assert bot.ex.market == [5.0] and bot.om.positions == []
    assert _pnls(bot.orch) == [LOSS]
    assert bot.orch.lifecycle.open_positions() == []


@pytest.mark.parametrize("close", PATHS)
def test_later_cycle_does_not_book_an_estimate_for_a_leftover(bot, close):
    asyncio.run(close())

    _later_cycle(bot.orch, price=90.0)   # below the SL of a leftover

    assert _pnls(bot.orch) == [LOSS]
    assert bot.orch.breaker.consecutive_losses == 1


@pytest.mark.parametrize("close", PATHS)
def test_close_and_daily_sum_survive_a_restart(bot, close):
    asyncio.run(close())

    orch = _restart(bot)
    _later_cycle(orch, price=90.0)

    assert orch.lifecycle.open_positions() == []
    assert _pnls(orch) == [LOSS]
    assert orch.breaker.consecutive_losses == 1
    assert orch.breaker.current_balance == 1000.0 + LOSS


def test_daily_loss_limit_still_trips_after_a_restart(bot):
    bot.om.client.fetch_realized_pnl.return_value = {"ok": True, "net": -50.0}
    asyncio.run(_api_close())
    breaker = _restart(bot).breaker

    status = breaker.check(now=breaker.trades_today[0]["ts"])

    assert status.state is BreakerState.TRIPPED and "Daily loss" in status.reason


def test_unreadable_trade_rows_do_not_block_the_halt_restore():
    good = {"pnl": -3.0, "ts": datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
            "trade_id": "A"}
    breaker = CircuitBreaker(starting_balance=1000.0)

    breaker.restore_from_dict({"state": "HALTED", "reason": "x",
                               "trades_this_week": [None, {"pnl": -1.0, "ts": "bad"}, good]})

    assert breaker.status.state is BreakerState.HALTED
    assert [t["trade_id"] for t in breaker.trades_today] == ["A"]


# ── exactly once ─────────────────────────────────────────────────────────────

def test_close_that_reconcile_also_returns_is_booked_once(bot, monkeypatch):
    """reconcile() closes emit the event and are in the returned list. A second
    logical record of the same side must not be closed by the second report."""
    monkeypatch.setattr("backend.bot_runner.db.record_trade_close", AsyncMock())
    bot.orch.lifecycle.open_position(SYM, "LONG", 101.0, 5.0, 95.0, 110.0, 120.0)
    bot.ex.contracts = 0.0

    asyncio.run(bot.runner._persist_closes(bot.om.reconcile()))

    assert _pnls(bot.orch) == [LOSS]
    assert len(bot.orch.lifecycle.open_positions()) == 1


def test_kill_switch_does_not_book_a_close_another_thread_is_still_finishing(bot):
    """tp2=None: tracking is dropped before the exit price and PnL are known."""
    bot.pos.tp2 = None
    dropped, go_on = threading.Event(), threading.Event()
    cancel, close_all = bot.om._cancel_position_siblings, bot.om.kill_switch

    def slow_cancel(*args, **kw):
        dropped.set()
        assert go_on.wait(10)
        return cancel(*args, **kw)

    other = threading.Thread(target=bot.om._fallback_close,
                             args=(bot.pos, 98.0, "SL_REPAIR_UNREACHABLE"))

    def close_all_during_the_other_close():
        other.start()
        assert dropped.wait(10)
        return close_all()

    bot.om._cancel_position_siblings = slow_cancel
    bot.om.kill_switch = close_all_during_the_other_close
    try:
        asyncio.run(api.kill_switch())
        booked_too_early = _pnls(bot.orch)
    finally:
        go_on.set()
        other.join(10)

    assert booked_too_early == []
    assert _pnls(bot.orch) == [LOSS]
    assert bot.orch.lifecycle.positions[0].exits[0].price == 98.0


def test_closed_at_is_set_after_the_exit_fields(bot):
    """The kill switch reads closed_at as "price, reason and PnL are final"."""
    seen = []

    class Watched(type(bot.pos)):
        def __setattr__(self, name, value):
            if name == "closed_at":
                seen.append((self.exit_price, self.exit_reason, self.pnl_usdt))
            super().__setattr__(name, value)

    bot.pos.__class__ = Watched
    bot.om._record_close(bot.pos, 98.0, "manual")

    assert seen == [(98.0, "manual", LOSS)]


@pytest.mark.parametrize("reason", ["MAX_HOLD", "REVERSE"])
def test_event_does_not_book_a_close_the_orchestrator_books_itself(bot, reason):
    assert bot.om._fallback_close(bot.pos, 98.0, reason) is True

    assert _pnls(bot.orch) == []
    assert len(bot.orch.lifecycle.open_positions()) == 1


@pytest.mark.parametrize("close", PATHS)
@pytest.mark.parametrize("reason", ["MAX_HOLD", "REVERSE"])
def test_operator_close_that_settles_a_pending_orchestrator_close_is_booked(bot, close, reason):
    """The MAX_HOLD order filled but its response was lost. The operator's close
    settles it under that old reason; the orchestrator will not book it."""
    bot.pos.tp2, bot.ex.lost_response = None, True
    assert bot.om._fallback_close(bot.pos, 98.0, reason) is False

    asyncio.run(close())

    assert bot.om.positions == [] and bot.pos.exit_reason == reason
    assert _pnls(bot.orch) == [LOSS]
    assert bot.orch.lifecycle.open_positions() == []


def test_scan_report_during_a_booking_does_not_count_twice(bot):
    """The booking has closed the logical position but not yet recorded the PnL."""
    reports = []

    def scan_runs_now(*_):
        t = threading.Thread(target=bot.orch._report_closed_to_breaker, args=([],))
        reports.append(t)
        t.start()
        t.join(0.3)

    bot.orch._journal_record_exit.side_effect = scan_runs_now

    asyncio.run(_api_close())
    for t in reports:
        t.join(5)

    assert _pnls(bot.orch) == [LOSS]


# ── the close itself ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("close", PATHS)
def test_booking_failure_does_not_break_the_close(bot, close):
    bot.orch.lifecycle.close_position = MagicMock(side_effect=RuntimeError("boom"))

    assert asyncio.run(close())["ok"] is True

    assert bot.ex.market == [5.0] and bot.om.positions == []
    bot.runner.notifier.notify_position_closed.assert_called_once()


@pytest.mark.parametrize("close", PATHS)
def test_failed_close_books_nothing(bot, close):
    bot.ex.reject_market = True
    try:
        asyncio.run(close())
    except api.HTTPException:
        pass

    assert _pnls(bot.orch) == []
    assert len(bot.orch.lifecycle.open_positions()) == 1


# ── kill-switch HALT ─────────────────────────────────────────────────────────

def test_halt_is_on_disk_before_the_first_close(bot):
    """A booked close frees its symbol, so entries must already be blocked."""
    seen = []
    send = bot.ex.create_order

    def create_order(*a, **kw):
        seen.append(_restart(bot).breaker.status.state)
        return send(*a, **kw)

    bot.ex.create_order = create_order

    res = asyncio.run(api.kill_switch())

    assert seen == [BreakerState.HALTED]
    assert res["persisted"] is True
    assert _restart(bot).breaker.status.state is BreakerState.HALTED


def test_closes_still_run_when_the_halt_cannot_be_persisted(bot):
    bot.orch._persist_state = MagicMock(side_effect=RuntimeError("disk full"))

    res = asyncio.run(api.kill_switch())

    assert (res["closed"], res["persisted"]) == (1, False)
    assert bot.orch.breaker.status.state is BreakerState.HALTED


def test_running_check_cannot_overwrite_a_halt(bot):
    """check() ends by writing OPEN; a HALT set meanwhile must win."""
    breaker, threads = bot.orch.breaker, []

    class HaltsWhenRead(dict):
        def get(self, *a):
            if not threads:
                t = threading.Thread(target=breaker._halt, args=("kill switch",))
                threads.append(t)
                t.start()
                t.join(0.3)
            return super().get(*a)

    now = datetime(2026, 1, 1, 12)
    breaker.trades_today = [HaltsWhenRead(pnl=-1.0, ts=now)]

    breaker.check(now=now)
    threads[0].join(5)

    assert breaker.status.state is BreakerState.HALTED


def test_older_snapshot_cannot_overwrite_a_persisted_halt(bot):
    """A scan persisting an OPEN snapshot must not land after the HALT's write."""
    orch, save, others = bot.orch, bot.orch.store.save, []

    def halt_and_persist():
        orch.breaker._halt("kill switch")
        orch._persist_state()

    def slow_save(key, data):
        if key == "breaker" and not others:
            t = threading.Thread(target=halt_and_persist)
            others.append(t)
            t.start()
            t.join(0.3)
        return save(key, data)

    orch.store.save = slow_save
    orch._persist_state()
    others[0].join(5)

    assert _restart(bot).breaker.status.state is BreakerState.HALTED


def test_trade_booked_while_a_check_drops_old_trades_is_kept(bot):
    """_cleanup_old_trades replaces the lists; a concurrent append must survive."""
    breaker, threads = bot.orch.breaker, []

    class SlowList(list):
        def __iter__(self):
            yield from list(super().__iter__())
            if not threads:
                t = threading.Thread(target=breaker.record_trade, args=(LOSS,))
                threads.append(t)
                t.start()
                t.join(0.3)

    breaker.trades_today = SlowList()
    breaker.check()
    threads[0].join(5)

    assert _pnls(bot.orch) == [LOSS]
