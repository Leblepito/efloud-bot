"""A scan already past its breaker check must not leave a position after a HALT.

Bug: the breaker is checked long before the entry order is sent. A kill switch
in between halted the breaker and closed what was tracked, then the scan sent
its order anyway. If the order was already on its way, the kill switch did not
see the position because it is tracked only after SL and TP are placed.
"""
import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import backend.api as api
from backend.bot_runner import BotRunner
from backend.tests.smc_v2.test_entry_order_placement import (
    _make_in_zone_candidate, _minimal_config)
from engine.safe_orchestrator import SafeOrchestrator
from engine.safety.breaker import BreakerState
from engine.smc_v2.setup_state import SetupStateStore
from tests.test_single_target_partial_fill import FakeExchange, make

LOSS = -7.0


class Exchange(FakeExchange):
    """Starts flat; `sell` opens the SHORT. `hook(type)` runs before each order."""

    def __init__(self):
        super().__init__(0.0, side="short", live=())
        self.hook = lambda _type: None
        self.entries = 0

    def fetch_positions(self, _symbols=None):
        return [{"symbol": "BTC/USDT:USDT", "side": "short", "contracts": self.contracts}]

    def create_order(self, sym, type_, side, amount, params=None):
        self.hook(type_)
        if type_ == "market" and side == "sell":
            self.entries += 1
            self.contracts += amount
            return {"id": "ENTRY", "filled": amount, "average": 105.0}
        return super().create_order(sym, type_, side, amount, params)


@pytest.fixture
def bot(tmp_path, monkeypatch):
    ex = Exchange()
    om, _, _ = make(ex)
    om.positions = []
    om.client.get_balance.return_value = 10000.0
    om.client.get_available_margin.return_value = 10000.0
    om.client.fetch_realized_pnl.return_value = {"ok": True, "net": LOSS}
    cfg = _minimal_config()
    cfg["exchange"] = {"leverage": 1}
    orch = SafeOrchestrator(cfg, state_dir=str(tmp_path), order_manager=om,
                            setup_state_store=SetupStateStore(tmp_path / "s.json"))
    runner = BotRunner()
    runner.notifier, runner.community = MagicMock(), MagicMock()
    runner.order_mgr, runner.client, runner.orch = om, om.client, orch
    om.on_position_change = runner._on_position_change
    monkeypatch.setattr(api, "runner", runner)
    monkeypatch.setattr(api, "db", MagicMock(
        log_audit=AsyncMock(), upsert_breaker_state=AsyncMock()))

    def enter():
        with patch("engine.smc_v2.tp_calc.calc_tp_targets",
                   return_value=(95.0, 90.0, {})):
            return orch._place_v2_entry_order(
                _make_in_zone_candidate(), current_price=105.0, entry_price=105.0)

    return SimpleNamespace(ex=ex, om=om, orch=orch, runner=runner, enter=enter)


def _pnls(orch):
    return [t["pnl"] for t in orch.breaker.trades_today]


def test_entry_is_sent_and_mirrored_without_a_halt(bot):
    assert bot.enter() is not None
    assert bot.ex.entries == 1
    assert len(bot.orch.lifecycle.open_positions()) == 1


def test_halt_after_the_breaker_check_blocks_the_order(bot):
    amount_to_precision = bot.ex.amount_to_precision

    def halt_then_round(*a):       # runs after every gate, just before the order
        bot.orch.breaker._halt("kill switch")
        return amount_to_precision(*a)

    bot.ex.amount_to_precision = halt_then_round

    assert bot.enter() is None
    assert bot.ex.entries == 0
    assert bot.orch.lifecycle.open_positions() == []


def test_unreadable_halt_state_blocks_the_order(bot):
    bot.om.entry_halted = MagicMock(side_effect=RuntimeError("boom"))

    assert bot.enter() is None
    assert bot.ex.entries == 0


def test_kill_switch_closes_an_entry_that_was_already_on_its_way(bot):
    """The kill switch starts while the entry is on the exchange but untracked."""
    results = []
    kill = threading.Thread(target=lambda: results.append(asyncio.run(api.kill_switch())))

    def start_kill(type_):
        if type_ == "STOP_MARKET" and not kill.ident:
            kill.start()
            kill.join(0.5)

    bot.ex.hook = start_kill

    bot.enter()
    kill.join(15)

    assert bot.ex.contracts == 0.0 and bot.om.positions == []
    assert (results[0]["closed"], results[0]["still_open"]) == (1, [])
    assert bot.orch.breaker.status.state is BreakerState.HALTED
    assert bot.orch.lifecycle.open_positions() == []
    assert _pnls(bot.orch) == [LOSS]


def test_kill_switch_reports_an_entry_it_could_not_wait_for(bot):
    bot.om.kill_entry_wait_sec = 0.0
    results = []

    def kill_midway(type_):
        if type_ == "STOP_MARKET" and not results:
            results.append(None)
            t = threading.Thread(
                target=lambda: results.append(asyncio.run(api.kill_switch())))
            t.start()
            t.join(5)

    bot.ex.hook = kill_midway

    bot.enter()

    assert results[1]["still_open"] == ["ENTRY IN FLIGHT"]


def test_failed_entry_does_not_leave_the_kill_switch_waiting(bot):
    bot.ex.hook = MagicMock(side_effect=RuntimeError("binance down"))

    assert bot.enter() is None
    assert bot.om.entry_in_flight is False


def test_position_closed_before_it_is_mirrored_is_booked_once(bot):
    """An operator close lands between tracking and the logical record."""
    handler = bot.om.on_position_change

    def close_on_open(event, pos):
        handler(event, pos)
        if event == "position_opened":
            assert bot.om.close_position(pos, "manual_mobile") is True

    bot.om.on_position_change = close_on_open

    bot.enter()
    bot.orch._report_closed_to_breaker([])

    assert bot.orch.lifecycle.open_positions() == []
    assert _pnls(bot.orch) == [LOSS]


def test_verify_does_not_protect_a_position_that_was_closed_meanwhile(bot):
    """Re-placing its SL would leave an order, or a rollback, on a flat symbol."""
    bot.om.enable_post_placement_verify, bot.om.verify_delay_sec = True, 0.01
    fetch = bot.om._fetch_protection_order_ids

    def close_then_fetch(symbol):
        if bot.om.positions:
            bot.om.close_position(bot.om.positions[0], "manual_mobile")
        return fetch(symbol)

    bot.om._fetch_protection_order_ids = close_then_fetch

    bot.enter()

    assert bot.ex.orders == {}
    assert bot.orch.lifecycle.open_positions() == []
    assert _pnls(bot.orch) == [LOSS]


def test_verify_leaves_a_position_alone_while_its_close_is_running(bot):
    """Flat on the exchange, but the close has not finished its bookkeeping yet."""
    bot.om.enable_post_placement_verify, bot.om.verify_delay_sec = True, 0.01
    closing, release = threading.Event(), threading.Event()

    def slow_pnl(*_a, **_kw):
        closing.set()
        release.wait(5)
        return {"ok": True, "net": LOSS}

    bot.om.client.fetch_realized_pnl.side_effect = slow_pnl
    fetch, threads = bot.om._fetch_protection_order_ids, []

    def fetch_during_close(symbol):
        if not threads:
            threads.append(threading.Thread(
                target=bot.om.close_position, args=(bot.om.positions[0], "manual_mobile")))
            threads[0].start()
            closing.wait(5)
            bot.ex.rejected = {"STOP_MARKET"}    # reduceOnly on a flat symbol
        return fetch(symbol)

    bot.om._fetch_protection_order_ids = fetch_during_close

    threading.Timer(0.3, release.set).start()

    bot.enter()
    threads[0].join(5)

    assert bot.ex.market == [bot.om.closed_positions[0].size]   # no rollback order
    assert bot.orch.lifecycle.open_positions() == []
    assert _pnls(bot.orch) == [LOSS]


def test_failed_close_lets_verify_protect_the_position_again(bot):
    bot.enter()
    pos = bot.om.positions[0]
    bot.ex.reject_market = True
    assert bot.om.close_position(pos, "manual_mobile") is False
    bot.ex.orders.clear()
    bot.om.enable_post_placement_verify, bot.om.verify_delay_sec = True, 0.01

    bot.om._verify_and_repair_protection(pos)

    assert bot.ex.placed("STOP_MARKET")


def test_entry_tracked_while_the_response_is_built_is_reported(bot, monkeypatch):
    """It leaves "in flight" just after the endpoint looked at tracked positions."""
    om = bot.om
    om.kill_switch = lambda: 0
    om._entering.add(1)
    snapshot, calls = om._positions_snapshot, []

    def tracked_after_second_look():
        result = snapshot()
        calls.append(1)
        if len(calls) == 2:
            om._entering.discard(1)
        return result

    om._positions_snapshot = tracked_after_second_look

    assert asyncio.run(api.kill_switch())["still_open"] == ["ENTRY IN FLIGHT"]


@pytest.mark.parametrize("new_sl", ["accepted", "refused"])
def test_verify_goes_on_when_the_close_it_waited_for_fails(bot, new_sl):
    """The SL is lost and the operator's close fails: the position must not stay bare."""
    bot.om.enable_post_placement_verify, bot.om.verify_delay_sec = True, 0.01
    sending, threads, market_orders = threading.Event(), [], []

    def fail_the_close(type_):
        if type_ != "market" or not threads:
            return
        market_orders.append(threading.current_thread() is threads[0])
        if market_orders[-1]:
            sending.set()
            time.sleep(0.3)
            raise RuntimeError("binance -1001")

    fetch = bot.om._fetch_protection_order_ids

    def fetch_during_close(symbol):
        if not threads:
            bot.ex.orders = {k: v for k, v in bot.ex.orders.items() if v[0] != "STOP_MARKET"}
            if new_sl == "refused":
                bot.ex.rejected = {"STOP_MARKET"}
            threads.append(threading.Thread(
                target=bot.om.close_position, args=(bot.om.positions[0], "manual_mobile")))
            threads[0].start()
            assert sending.wait(5)
        return fetch(symbol)

    bot.ex.hook = fail_the_close
    bot.om._fetch_protection_order_ids = fetch_during_close

    bot.enter()
    threads[0].join(5)

    has_sl = any(o[0] == "STOP_MARKET" for o in bot.ex.orders.values())
    if new_sl == "accepted":
        assert has_sl and bot.ex.contracts > 0
    else:
        assert bot.ex.contracts == 0


def test_second_closer_that_fails_does_not_end_the_wait_for_the_first(bot):
    """The first close filled and is still booking when a kill switch close is refused."""
    bot.om.enable_post_placement_verify, bot.om.verify_delay_sec = True, 0.01
    booking, release, threads = threading.Event(), threading.Event(), []

    def slow_pnl(*_a, **_kw):
        booking.set()
        release.wait(5)
        return {"ok": True, "net": LOSS}

    bot.om.client.fetch_realized_pnl.side_effect = slow_pnl
    fetch = bot.om._fetch_protection_order_ids

    def fetch_during_both(symbol):
        if not threads:
            pos = bot.om.positions[0]
            threads.append(threading.Thread(
                target=bot.om.close_position, args=(pos, "manual_mobile")))
            threads[0].start()
            assert booking.wait(5)
            bot.ex.rejected, bot.ex.reject_market = {"STOP_MARKET"}, True
            assert not bot.om._fallback_close(pos, 105.0, "KILL_SWITCH")
            threading.Timer(0.3, release.set).start()
        return fetch(symbol)

    bot.om._fetch_protection_order_ids = fetch_during_both

    bot.enter()
    threads[0].join(5)

    assert bot.orch.lifecycle.open_positions() == []
    assert _pnls(bot.orch) == [LOSS]
