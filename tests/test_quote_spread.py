import unittest
from decimal import Decimal as D
from types import SimpleNamespace as Obj
from unittest.mock import MagicMock

from quote_spread import QuoteSpreadStrategy
from spread_rules import crossed_quotes, next_cashflow
from strategy import (
    CYCLE_TIMER, NS, AdjustPositions, Context, Discover, PrepareTrade, ExecutionMode, FundingCycle, LegSnapshot,
    Monitor, MonitorPhase, TradeSizes,
)


def rate(value, due):
    return Obj(rate=D(value), next_funding_ns=due)


def money(value):
    return Obj(as_decimal=lambda: D(value))


class SpreadTests(unittest.TestCase):
    def test_direction_requires_executable_spread(self):
        self.assertEqual(crossed_quotes(90, 91, 92, 94)[0], 0)
        self.assertEqual(crossed_quotes(92, 94, 90, 91)[0], 1)
        self.assertIsNone(crossed_quotes(90, 93, 92, 94))

    def test_only_due_legs_contribute_to_funding(self):
        args = (5, 5, 100, 101, 0)
        self.assertEqual(next_cashflow(rate('.01', 100), rate('.02', 200), *args), (100, -5))
        self.assertEqual(next_cashflow(rate('.01', 100), rate('.02', 100), *args), (100, D('5.1')))
        self.assertEqual(next_cashflow(rate('-.01', 200), rate('-.02', 100), *args), (100, D('-10.1')))

    def setUp(self):
        self.bot = MagicMock(spec=QuoteSpreadStrategy)
        self.ctx = Context(FundingCycle("long", "short", 400 * NS), TradeSizes(D(5), D(1)), D(100))
        self.state = Monitor(self.ctx, MonitorPhase.MANAGING)
        self.bot.trading_state = self.state
        self.bot.exit_deadline = None
        self.bot.config = Obj(adverse_maker_before_secs=300, adverse_taker_before_secs=30,
                              take_profit_rate=D(".01"))
        self.bot.portfolio.is_net_flat.return_value = False
        self.bot.read_leg.side_effect = lambda i: LegSnapshot(
            D(5 if i == "long" else -5), D(100), D(101), D(1), D(1), D(0))
        self.bot.cache.funding_rate.side_effect = lambda i: rate(
            '.02' if i == "long" else '.001', 400 * NS)
        self.bot.risk_exit.side_effect = QuoteSpreadStrategy.risk_exit.__get__(self.bot)

    def test_only_best_pair_is_selected_until_flat_and_orders_settled(self):
        pairs = [("a", "b"), ("c", "d"), ("e", "f")]
        self.bot.config.instrument_ids = pairs
        event = Obj(name=CYCLE_TIMER)
        self.bot.clock.timestamp_ns.return_value = 0
        self.bot.has_exposure.side_effect = QuoteSpreadStrategy.has_exposure.__get__(self.bot)
        positions, orders, inflight = {}, {}, {}
        self.bot.portfolio.net_position.side_effect = lambda i: positions.get(i, 0)
        self.bot.open_orders.side_effect = lambda i: orders.get(i, [])
        self.bot.has_inflight.side_effect = lambda i: inflight.get(i, False)
        scores = dict(zip(pairs, (D(".01"), D(".03"), D(".02"))))
        self.bot.candidate.side_effect = lambda pair, now: (
            scores[pair], FundingCycle(*pair, 400 * NS))
        self.bot.trading_state = Discover()
        QuoteSpreadStrategy.on_time_event(self.bot, event)
        best = FundingCycle("c", "d", 400 * NS)
        self.assertEqual(self.bot.trading_state, PrepareTrade(best))
        self.bot.candidate.reset_mock()
        scores[pairs[0]] = D(".05")
        ctx = Context(best, self.ctx.sizes)
        for state in (PrepareTrade(best), Monitor(ctx, MonitorPhase.MANAGING),
                      AdjustPositions(ctx, D(4), True), AdjustPositions(ctx, 0, True)):
            self.bot.trading_state = state
            QuoteSpreadStrategy.on_time_event(self.bot, event)
            self.bot.candidate.assert_not_called()

        self.bot.trading_state = Discover()
        for remaining, value in ((positions, -1), (orders, ["closing"]), (inflight, True)):
            remaining["d"] = value
            QuoteSpreadStrategy.on_time_event(self.bot, event)
            self.bot.candidate.assert_not_called()
            remaining.clear()
        QuoteSpreadStrategy.on_time_event(self.bot, event)
        self.assertEqual(self.bot.trading_state, PrepareTrade(FundingCycle("a", "b", 400 * NS)))

    def test_entry_requires_more_than_exit_window_on_both_venues(self):
        self.bot.quotes.return_value = [(D(90), D(91)), (D(92), D(94))]
        self.bot.entry_settlement.side_effect = QuoteSpreadStrategy.entry_settlement.__get__(self.bot)
        for minutes in (3, 5, 9, 59, 120):
            for earlier in ("long", "short"):
                for funding in ("-.01", ".01"):
                    with self.subTest(minutes=minutes, earlier=earlier, funding=funding):
                        self.bot.cache.funding_rate.side_effect = lambda i: rate(
                            funding, (minutes if i == earlier else minutes + 60) * 60 * NS)
                        candidate = QuoteSpreadStrategy.candidate(self.bot, ("long", "short"), 0)
                        self.assertEqual(candidate is not None, minutes > 5)

    def test_unfinished_entry_stops_at_cutoff_even_with_favorable_funding(self):
        self.bot.cache.funding_rate.side_effect = lambda i: rate(
            "-.01" if i == "long" else ".01", 400 * NS)
        self.bot.entry_settlement.side_effect = QuoteSpreadStrategy.entry_settlement.__get__(self.bot)
        self.bot.quotes.return_value = [(D(90), D(91)), (D(92), D(94))]
        opening = AdjustPositions(self.ctx, D(5), False)
        self.bot.trading_state = opening
        self.assertFalse(QuoteSpreadStrategy.redirect_adjustment(self.bot, opening, 99 * NS, False, []))
        self.assertTrue(QuoteSpreadStrategy.redirect_adjustment(self.bot, opening, 100 * NS, False, []))
        self.bot.adjust_positions.assert_called_once_with(AdjustPositions(self.ctx, 0, True), 100 * NS)

    def test_maker_escalates_during_active_exit_even_if_rate_changes(self):
        self.assertIsNone(self.bot.risk_exit(self.ctx, 99 * NS))
        maker = self.bot.risk_exit(self.ctx, 100 * NS)
        self.assertEqual(maker, AdjustPositions(self.ctx, 0, True))
        self.bot.cache.funding_rate.side_effect = lambda i: rate('0', 800 * NS)
        QuoteSpreadStrategy.redirect_adjustment(self.bot, maker, 370 * NS, False, [])
        self.bot.adjust_positions.assert_called_once_with(
            AdjustPositions(self.ctx, 0, True, ExecutionMode.TAKER), 370 * NS)

    def test_cycle_pnl_threshold_and_holding_past_settlement(self):
        self.bot.cache.funding_rate.side_effect = lambda i: rate('-.01' if i == 'long' else '.01', 800 * NS)
        self.bot.realized_at_entry = D(100)
        self.bot.realized.return_value = D('50.25')
        self.bot.portfolio.unrealized_pnl.return_value = money('.249')
        QuoteSpreadStrategy.monitor(self.bot, self.state, 401 * NS)
        self.assertEqual(self.bot.trading_state, self.state)
        self.bot.portfolio.unrealized_pnl.return_value = money('.25')
        QuoteSpreadStrategy.monitor(self.bot, self.state, 401 * NS)
        self.assertEqual(self.bot.trading_state, AdjustPositions(self.ctx, 4, True))
