from decimal import Decimal

from nautilus_trader.model import InstrumentId
from nautilus_trader.trading import StrategyConfig


class FundingRateArbitrageStrategyConfig(StrategyConfig):
    def __init__(
        self,
        notional=Decimal(100),
        min_notional=Decimal(20),
        max_hedge=Decimal(10),
        leverage=5,
        open_before_mins=5,
        close_after_mins=1,
        force_close_after_mins=40,
        force_close_taker_after_mins=50,
        **kwargs,
    ):
        super().__init__()
        self.max_hedge = max_hedge

        self.min_notional = min_notional
        self.notional = notional
        self.leverage = leverage
        self.open_before_mins = open_before_mins
        self.close_after_mins = close_after_mins
        self.force_close_after_mins = force_close_after_mins
        self.force_close_taker_after_mins = force_close_taker_after_mins
        self.instrument_ids = (
            (
                InstrumentId.from_str("RAREUSDT-PERP.BINANCE"),
                InstrumentId.from_str("RAREUSDT-LINEAR.BYBIT"),
            ),
            (
                InstrumentId.from_str("INITUSDT-PERP.BINANCE"),
                InstrumentId.from_str("INITUSDT-LINEAR.BYBIT"),
            ),
            (
                InstrumentId.from_str("BLURUSDT-PERP.BINANCE"),
                InstrumentId.from_str("BLURUSDT-LINEAR.BYBIT"),
            ),
            (
                InstrumentId.from_str("BIGTIMEUSDT-PERP.BINANCE"),
                InstrumentId.from_str("BIGTIMEUSDT-LINEAR.BYBIT"),
            ),
            (
                InstrumentId.from_str("ACEUSDT-PERP.BINANCE"),
                InstrumentId.from_str("ACEUSDT-LINEAR.BYBIT"),
            ),
            (
                InstrumentId.from_str("THEUSDT-PERP.BINANCE"),
                InstrumentId.from_str("THEUSDT-LINEAR.BYBIT"),
            ),
            (
                InstrumentId.from_str("MOVEUSDT-PERP.BINANCE"),
                InstrumentId.from_str("MOVEUSDT-LINEAR.BYBIT"),
            ),
            (
                InstrumentId.from_str("MEUSDT-PERP.BINANCE"),
                InstrumentId.from_str("MEUSDT-LINEAR.BYBIT"),
            ),
            (
                InstrumentId.from_str("TLMUSDT-PERP.BINANCE"),
                InstrumentId.from_str("TLMUSDT-LINEAR.BYBIT"),
            ),
            (
                InstrumentId.from_str("CFGUSDT-PERP.BINANCE"),
                InstrumentId.from_str("CFGUSDT-LINEAR.BYBIT"),
            ),
            (
                InstrumentId.from_str("HAEDALUSDT-PERP.BINANCE"),
                InstrumentId.from_str("HAEDALUSDT-LINEAR.BYBIT"),
            ),
            (
                InstrumentId.from_str("SLXUSDT-PERP.BINANCE"),
                InstrumentId.from_str("SLXUSDT-LINEAR.BYBIT"),
            ),
            (
                InstrumentId.from_str("MMTUSDT-PERP.BINANCE"),
                InstrumentId.from_str("MMTUSDT-LINEAR.BYBIT"),
            ),
        )


class QuoteSpreadConfig(FundingRateArbitrageStrategyConfig):
    def __init__(
        self,
        open_before_mins=10,
        adverse_maker_before_secs=300,
        adverse_taker_before_secs=30,
        take_profit_rate=Decimal("0.005"),
        max_quote_age_secs=5,
        **kwargs,
    ):
        super().__init__(open_before_mins=open_before_mins, **kwargs)
        if not 0 < adverse_taker_before_secs < adverse_maker_before_secs:
            raise ValueError("Expected 0 < taker window < maker window")
        if open_before_mins <= 0 or max_quote_age_secs <= 0 or take_profit_rate <= 0:
            raise ValueError("Entry window, quote lifetime and profit rate must be positive")
        self.adverse_maker_before_secs = adverse_maker_before_secs
        self.adverse_taker_before_secs = adverse_taker_before_secs
        self.take_profit_rate = Decimal(str(take_profit_rate))
        self.max_quote_age_secs = max_quote_age_secs
