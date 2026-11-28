import asyncio

from nautilus_trader.adapters.binance import (
    BinanceDataClientConfig,
    BinanceDataClientFactory,
    BinanceEnvironment,
    BinanceExecutionClientConfig,
    BinanceExecutionClientFactory,
    BinanceProductType,
)
from nautilus_trader.adapters.bybit import (
    BybitDataClientConfig,
    BybitDataClientFactory,
    BybitEnvironment,
    BybitExecutionClientConfig,
    BybitExecutionClientFactory,
    BybitProductType,
)
from nautilus_trader.common import Environment
from nautilus_trader.live import LiveNode
from nautilus_trader.model import AccountId, TraderId

from config import FundingRateArbitrageStrategyConfig
from strategy import FundingRateArbitrageStrategy


async def main():
    node = (
        LiveNode.builder(
            "VIBE-001",
            trader_id=TraderId("VIBE-001"),
            environment=Environment.LIVE,
        )
        .add_data_client(
            None,
            BinanceDataClientFactory(),
            BinanceDataClientConfig(
                product_type=BinanceProductType.USD_M,
                environment=BinanceEnvironment.LIVE,
            ),
        )
        .add_exec_client(
            None,
            BinanceExecutionClientFactory(),
            BinanceExecutionClientConfig(
                account_id=AccountId.from_str("BINANCE-ACCOUNT-001"),
                product_type=BinanceProductType.USD_M,
                environment=BinanceEnvironment.LIVE,
            ),
        )
        .add_data_client(
            None,
            BybitDataClientFactory(),
            BybitDataClientConfig(
                product_types=[BybitProductType.LINEAR],
                environment=BybitEnvironment.MAINNET,
            ),
        )
        .add_exec_client(
            None,
            BybitExecutionClientFactory(),
            BybitExecutionClientConfig(
                account_id=AccountId.from_str("BYBIT-ACCOUNT-001"),
                product_types=[BybitProductType.LINEAR],
                environment=BybitEnvironment.MAINNET,
            ),
        )
        .build()
    )

    config = FundingRateArbitrageStrategyConfig(
        open_before_mins=5,
        log_command=False,
        log_event=False,
    )
    strategy = FundingRateArbitrageStrategy(config)
    node.add_strategy(strategy)

    await node.run_async()
    node.dispose()


def cli() -> None:
    asyncio.run(main())


if __name__ == "__main__":
    cli()
