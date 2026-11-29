import unittest
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

from nautilus_trader.model import OrderSide, OrderType

from strategy import (
    MINUTE_NS,
    AdjustPositions,
    Context,
    Discover,
    ExecutionMode,
    FundingCycle,
    LegSnapshot,
    Monitor,
    MonitorPhase,
    OrderDeltas,
    PrepareTrade,
    TradeSizes,
    Warmup,
    calculate_order_deltas,
    calculate_trade_sizes,
    common_increment,
    next_take_profit_target,
    target_reached,
)
from strategy import (
    FundingRateArbitrageStrategy as Strategy,
)


def leg(position, min_qty=1):
    return LegSnapshot(D(position), D(2), D(2), D(1), D(min_qty), D(0))


class SizingTests(unittest.TestCase):
    def test_unequal_steps(self):
        step = common_increment(D("0.02"), D("0.05"))
        self.assertEqual(step, D("0.10"))
        self.assertEqual(
            calculate_trade_sizes(
                notional=D(10),
                leverage=2,
                max_hedge_notional=D(3),
                reference_price=D(7),
                size_increment=step,
            ),
            TradeSizes(D("2.8"), D("0.4")),
        )

    def test_hedge_budget_and_explicit_dust_exception(self):
        for left, right, target, budget, minimum, expected in [
            (100, -100, 80, 5, 1, (-5, 5)),
            (6, -6, 0, 5, 2, (-6, 6)),
            (0, -10, 0, 2, 1, (0, 10)),
            (1, -1, 0, 5, 1, (-1, 1)),
        ]:
            with self.subTest(left=left, right=right):
                result = calculate_order_deltas(
                    long_leg=leg(left, minimum),
                    short_leg=leg(right, minimum),
                    target=D(target),
                    max_hedge_qty=D(budget),
                )
                self.assertEqual(result, OrderDeltas(*expected))

    def test_repeated_tranches(self):
        for pos, target in [(100, 80), (80, 60), (60, 40), (40, 20), (20, 0), (13, 0)]:
            self.assertEqual(
                next_take_profit_target(
                    long_leg=leg(pos), short_leg=leg(-pos), initial_target=D(100)
                ),
                target,
            )
        self.assertFalse(
            target_reached(long_position=D(1), short_position=D(-1), target=D(0))
        )


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.bot = MagicMock(spec=Strategy)
        self.cycle = FundingCycle("long", "short", 100 * MINUTE_NS)
        self.ctx = Context(self.cycle, TradeSizes(D(100), D(5)))
        self.bot.config = SimpleNamespace(
            instrument_ids=[("a", "b"), ("c", "d")],
            close_after_mins=1,
            force_close_after_mins=40,
            force_close_taker_after_mins=50,
        )
        self.positions = {"long": D(100), "short": D(-100)}
        self.books = {"long": [], "short": []}
        self.bot.portfolio.net_position.side_effect = self.positions.__getitem__
        self.bot.portfolio.is_net_flat.side_effect = lambda i: self.positions[i] == 0
        self.bot.read_leg.side_effect = lambda i: leg(self.positions[i])
        self.bot.open_orders.side_effect = self.books.__getitem__
        self.bot.has_inflight.return_value = False
        for name in ("advance", "prepare_trade", "monitor", "adjust_positions"):
            getattr(self.bot, name).side_effect = getattr(Strategy, name).__get__(
                self.bot
            )

    def test_warmup_waits_for_the_last_instrument(self):
        self.bot.trading_state = Warmup()
        self.bot.cache.funding_rate.side_effect = lambda i: (
            None if i == "d" else object()
        )
        Strategy.on_funding_rate(self.bot, None)
        self.assertIsInstance(self.bot.trading_state, Warmup)
        self.bot.find_best_opportunity.assert_not_called()
        self.bot.cache.funding_rate.side_effect = None
        self.bot.find_best_opportunity.return_value = SimpleNamespace(cycle=self.cycle)
        Strategy.on_funding_rate(self.bot, None)
        self.assertEqual(self.bot.trading_state, PrepareTrade(self.cycle))
        self.assertEqual(self.bot.subscribe_quotes.call_count, 2)
        self.bot.advance(self.cycle.settlement_ns)
        self.assertIsInstance(self.bot.trading_state, Discover)
        self.assertEqual(self.bot.unsubscribe_quotes.call_count, 2)

    def test_unfinished_open_expires_without_quote(self):
        self.positions.update(long=D(5), short=D(-2))
        self.bot.trading_state = AdjustPositions(self.ctx, D(100), False)
        self.bot.clock.timestamp_ns.return_value = self.cycle.settlement_ns
        Strategy.on_time_event(self.bot, SimpleNamespace(name="funding-cycle"))
        self.assertEqual(self.bot.trading_state, AdjustPositions(self.ctx, D(0), True))

    def test_partial_tranche_keeps_target_until_both_legs_finish(self):
        self.bot.trading_state = Monitor(self.ctx, MonitorPhase.MANAGING)
        self.bot.portfolio.unrealized_pnl.return_value.as_decimal.return_value = D(1)
        now = self.cycle.settlement_ns + MINUTE_NS
        self.bot.advance(now)
        self.assertEqual(self.bot.trading_state.target, 80)
        self.positions.update(long=D(90), short=D(-85))
        self.bot.advance(now)
        self.assertEqual(self.bot.trading_state.target, 80)
        self.positions.update(long=D(80), short=D(-80))
        self.bot.advance(now)
        self.assertIsInstance(self.bot.trading_state, Monitor)
        self.bot.advance(now)
        self.assertEqual(self.bot.trading_state.target, 60)

    def test_last_leg_partial_fill_and_market_deadline(self):
        self.bot.trading_state = AdjustPositions(self.ctx, D(80), True)
        now = self.cycle.settlement_ns + 50 * MINUTE_NS
        self.positions.update(long=D(0), short=D(-1))
        self.books["short"] = [SimpleNamespace(order_type=OrderType.LIMIT)]
        self.bot.advance(now)
        self.assertEqual(self.bot.trading_state.mode, ExecutionMode.TAKER)
        self.bot.cancel_all_orders.assert_called_with("short")
        self.bot.has_inflight.return_value = True
        self.bot.advance(now)
        self.bot.close_all_positions.assert_not_called()
        self.bot.has_inflight.return_value = False
        self.books["short"] = []
        self.bot.advance(now)
        self.bot.close_all_positions.assert_called_once_with("short", reduce_only=True)
        self.assertIsInstance(self.bot.trading_state, AdjustPositions)
        self.positions["short"] = D(0)
        self.books["short"] = [SimpleNamespace(order_type=OrderType.MARKET)]
        self.bot.advance(now)
        self.bot.unsubscribe_quotes.assert_not_called()
        self.books["short"] = []
        self.bot.advance(now)
        self.assertIsInstance(self.bot.trading_state, Discover)
        self.assertEqual(self.bot.unsubscribe_quotes.call_count, 2)

    def test_amend_partial_fill_uses_total_quantity(self):
        order = Mock(
            side=OrderSide.SELL,
            order_type=OrderType.LIMIT,
            is_reduce_only=True,
            client_order_id="o",
        )
        order.leaves_qty.as_decimal.return_value = D(4)
        order.filled_qty.as_decimal.return_value = D(6)
        self.books["long"] = [order]
        make_qty = self.bot.get_perpetual.return_value.make_qty
        Strategy.chase_limit_order(self.bot, "long", D(-2), reduce_only=True)
        make_qty.assert_called_once_with(8)
        self.bot.modify_order.assert_called_once()
        Strategy.chase_limit_order(self.bot, "long", D(0), reduce_only=True)
        self.bot.cancel_all_orders.assert_called_once_with("long")
