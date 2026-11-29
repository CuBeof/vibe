import unittest
from decimal import Decimal

from nautilus_trader.backtest import BacktestEngine, BacktestEngineConfig
from nautilus_trader.execution import FixedFeeModel
from nautilus_trader.model import (
    AccountType,
    CryptoPerpetual,
    Currency,
    FundingRateUpdate,
    Money,
    OmsType,
    Price,
    Quantity,
    QuoteTick,
    Symbol,
)

from config import FundingRateArbitrageStrategyConfig
from strategy import NS, AdjustPositions, Discover, FundingRateArbitrageStrategy


class SimulatedStrategy(FundingRateArbitrageStrategy):
    def on_start(self):
        # Simulated venue account IDs differ from the live client IDs in main.py.
        self.targets = []
        for pair in self.config.instrument_ids:
            for instrument_id in pair:
                self.subscribe_funding_rates(instrument_id)

    def advance(self, *args):
        super().advance(*args)
        if isinstance(self.trading_state, AdjustPositions):
            target = self.trading_state.target
            if not self.targets or self.targets[-1] != target:
                self.targets.append(target)


class CycleBacktest(unittest.TestCase):
    def test_quotes_and_timer_take_a_pair_through_repeated_exits(self):
        usdt = Currency.from_str("USDT")
        start = 1_800_000_000 * NS
        settlement = start + 35 * NS
        engine = BacktestEngine(
            BacktestEngineConfig(bypass_logging=True, run_analysis=False)
        )
        self.addCleanup(engine.dispose)
        config = FundingRateArbitrageStrategyConfig(
            leverage=1,
            close_after_mins=0,
            force_close_after_mins=0.15,
            force_close_taker_after_mins=0.25,
        )
        config.instrument_ids = (config.instrument_ids[0],)
        pair = config.instrument_ids[0]
        events = []
        for index, instrument_id in enumerate(pair):
            engine.add_venue(
                instrument_id.venue,
                OmsType.NETTING,
                AccountType.MARGIN,
                [Money(10000, usdt)],
                fee_model=FixedFeeModel(Money(0, usdt)),
            )
            engine.add_instrument(
                CryptoPerpetual(
                    instrument_id=instrument_id,
                    raw_symbol=Symbol("RAREUSDT"),
                    base_currency=Currency.from_str("RARE"),
                    quote_currency=usdt,
                    settlement_currency=usdt,
                    is_inverse=False,
                    price_precision=2,
                    size_precision=0,
                    price_increment=Price(0.01, 2),
                    size_increment=Quantity(1, 0),
                    ts_event=start,
                    ts_init=start,
                    min_quantity=Quantity(1, 0),
                )
            )
            events.append(
                FundingRateUpdate(
                    instrument_id,
                    Decimal("0.01") * index,
                    start,
                    start,
                    next_funding_ns=settlement,
                )
            )
            for tick in range(1, 320):
                ts = start + tick * NS // 5
                bid = 1.0 if tick % 4 < 2 else 1.04
                if ts > settlement:
                    bid += 0.2 if index == 0 else -0.2
                events.append(
                    QuoteTick(
                        instrument_id,
                        Price(bid, 2),
                        Price(bid + 0.01, 2),
                        Quantity(10000, 0),
                        Quantity(10000, 0),
                        ts,
                        ts,
                    )
                )
        engine.add_data(sorted(events, key=lambda event: event.ts_init))
        strategy = SimulatedStrategy(config)
        engine.add_strategy(strategy)
        engine.run()
        self.assertEqual(strategy.targets, [99, 79, 59, 39, 19, 0])
        self.assertIsInstance(strategy.trading_state, Discover)
        self.assertTrue(strategy.cache.orders())
        for instrument_id in pair:
            self.assertTrue(strategy.portfolio.is_net_flat(instrument_id))
            self.assertFalse(strategy.open_orders(instrument_id))
            self.assertFalse(strategy.has_inflight(instrument_id))
