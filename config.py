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
