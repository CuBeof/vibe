from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Final

from nautilus_trader.model import (
    AccountId,
    CryptoPerpetual,
    Currency,
    FundingRateUpdate,
    InstrumentId,
    LimitOrder,
    OrderSide,
    OrderType,
    PositionClosed,
    Quantity,
    QuoteTick,
    Venue,
)
from nautilus_trader.trading import Strategy

from config import FundingRateArbitrageStrategyConfig

NS: Final[int] = 1_000_000_000


@dataclass
class Oppotunity:
    long_instrument_id: InstrumentId
    short_instrument_id: InstrumentId
    rate: Decimal
    next_funding_ns: int


@dataclass(frozen=True)
class Warmup:
    pass


@dataclass(frozen=True)
class Discover:
    pass


@dataclass(frozen=True)
class Prepare:
    long_instrument_id: InstrumentId
    short_instrument_id: InstrumentId
    settlement_ns: int


@dataclass(frozen=True)
class Hedge:
    long_instrument_id: InstrumentId
    short_instrument_id: InstrumentId
    target: Decimal
    max_hedge: Decimal
    settlement_ns: int


@dataclass(frozen=True)
class Close:
    long_instrument_id: InstrumentId
    short_instrument_id: InstrumentId
    max_hedge: Decimal
    force_close: bool = False


type TradingState = Warmup | Discover | Prepare | Hedge | Close


class FundingRateArbitrageStrategy(Strategy):
    if TYPE_CHECKING:

        @property
        def config(self) -> FundingRateArbitrageStrategyConfig: ...

    def __init__(self, config: FundingRateArbitrageStrategyConfig) -> None:
        super().__init__(config)
        self.trading_state: TradingState = Warmup()

    def on_start(self) -> None:
        bybit_account = self.portfolio.account(
            account_id=AccountId.from_str("BYBIT-ACCOUNT-001")
        )
        if bybit_account is None:
            self.stop()
            self.shutdown_system("No BYBIT account")
            return
        binance_account = self.portfolio.account(
            account_id=AccountId.from_str("BINANCE-ACCOUNT-001")
        )
        if binance_account is None:
            self.stop()
            self.shutdown_system("No BINANCE account")
            return

        bybit_account.set_default_leverage(self.config.leverage)
        binance_account.set_default_leverage(self.config.leverage)

        for binance_instrument_id, bybit_instrument_id in self.config.instrument_ids:
            binance_instrument = self.instrument(binance_instrument_id)
            bybit_instrument = self.instrument(bybit_instrument_id)

            if binance_instrument is None:
                self.log.error(f"Instrument {binance_instrument} not found")
                self.stop()
                self.shutdown_system(f"Instrument {binance_instrument} not found")
                return
            if bybit_instrument is None:
                self.log.error(f"Instrument {bybit_instrument_id} not found")
                self.stop()
                self.shutdown_system(f"Instrument {bybit_instrument_id} not found")
                return
            self.subscribe_funding_rates(binance_instrument_id)
            self.subscribe_funding_rates(bybit_instrument_id)

    def on_quote(self, quote: QuoteTick) -> None:
        self.maintain_position()

    def on_funding_rate(self, funding_rate: FundingRateUpdate) -> None:
        match self.trading_state:
            case Warmup():
                for binance_id, bybit_id in self.config.instrument_ids:
                    binance_funding = self.cache.funding_rate(binance_id)
                    bybit_funding = self.cache.funding_rate(bybit_id)
                    if binance_funding is None or bybit_funding is None:
                        return
                    self.trading_state = Discover()
            case Discover():
                oppotunity = self.get_best_oppotunity()
                self.log.info(f"Found oppotunity: {oppotunity}")
                if oppotunity and (
                    0
                    < oppotunity.next_funding_ns - funding_rate.ts_event
                    < self.config.open_before_mins * 60 * NS
                ):
                    self.subscribe_quotes(oppotunity.long_instrument_id)
                    self.subscribe_quotes(oppotunity.short_instrument_id)
                    self.trading_state = Prepare(
                        oppotunity.long_instrument_id,
                        oppotunity.short_instrument_id,
                        oppotunity.next_funding_ns,
                    )
            case Prepare(long_instrument_id, short_instrument_id, settlement_ns):
                bybit_account = self.portfolio.account(Venue("BYBIT"))
                if bybit_account is None:
                    return

                bybit_free_usdt = bybit_account.balance_free(Currency.from_str("USDT"))
                if (
                    bybit_free_usdt
                    and bybit_free_usdt.as_decimal() < self.config.min_notional
                ):
                    self.log.warning("BYBIT notional is not engough")
                    self.stop()
                    self.shutdown_system("BYBIT notional is not engough")
                    return
                binance_account = self.portfolio.account(Venue("BINANCE"))
                if binance_account is None:
                    return
                binance_free_usdt = binance_account.balance_free(
                    Currency.from_str("USDT")
                )
                if (
                    binance_free_usdt
                    and binance_free_usdt.as_decimal() < self.config.min_notional
                ):
                    self.log.warning("BINANCE notional is not engough")
                    self.stop()
                    self.shutdown_system("BINANCE notional is not engough")
                    return

                notional = min(
                    self.config.notional,
                    bybit_free_usdt.as_decimal() * Decimal("0.9"),
                    binance_free_usdt.as_decimal() * Decimal("0.9"),
                )
                hedge_parameters = self.calculate_hedge_parameters(
                    long_instrument_id, short_instrument_id, notional
                )
                if hedge_parameters is None:
                    return

                target, max_hedge = hedge_parameters
                self.trading_state = Hedge(
                    long_instrument_id=long_instrument_id,
                    short_instrument_id=short_instrument_id,
                    target=target,
                    max_hedge=max_hedge,
                    settlement_ns=settlement_ns,
                )

                self.log.info(
                    f"Start arbitrage: LONG: {long_instrument_id} - SHORT: {short_instrument_id} - TARGET: {target}"
                )

            case Hedge(
                long_instrument_id,
                short_instrument_id,
                target,
                max_hedge,
                settlement_ns,
            ):
                if (
                    funding_rate.ts_event - settlement_ns
                    > self.config.force_close_taker_after_mins * 60 * NS
                ):
                    self.cancel_all_orders(long_instrument_id)
                    self.cancel_all_orders(short_instrument_id)
                    self.close_all_positions(long_instrument_id)
                    self.close_all_positions(short_instrument_id)
                elif (
                    funding_rate.ts_event - settlement_ns
                    > self.config.force_close_after_mins * 60 * NS
                ):
                    self.cancel_all_orders(long_instrument_id)
                    self.cancel_all_orders(short_instrument_id)
                    self.trading_state = Close(
                        long_instrument_id,
                        short_instrument_id,
                        max_hedge=max_hedge,
                        force_close=True,
                    )
                elif (
                    funding_rate.ts_event - self.config.close_after_mins * 60 * NS
                    > settlement_ns
                ):
                    self.cancel_all_orders(long_instrument_id)
                    self.cancel_all_orders(short_instrument_id)
                    self.trading_state = Close(
                        long_instrument_id, short_instrument_id, max_hedge
                    )

    def on_position_closed(self, event: PositionClosed) -> None:
        match self.trading_state:
            case Close(long_instrument_id, short_instrument_id):
                long_position = self.portfolio.net_position(long_instrument_id)
                short_position = self.portfolio.net_position(short_instrument_id)

                if long_position == short_position == 0:
                    self.unsubscribe_quotes(long_instrument_id)
                    self.unsubscribe_quotes(short_instrument_id)
                    self.trading_state = Discover()
                    self.log.info("Position closed. Change to Discover")
            case _:
                self.log.error("Position closed but state is not `Closing`")

    def instrument(self, instrument_id: InstrumentId) -> CryptoPerpetual:
        i = self.cache.instrument(instrument_id)
        if i is None:
            raise ValueError(f"Instrument {instrument_id} not found")
        return i

    def get_best_oppotunity(self) -> Oppotunity | None:
        best = None
        for binance_instrument_id, bybit_instrument_id in self.config.instrument_ids:
            binance_funding = self.cache.funding_rate(binance_instrument_id)
            bybit_funding = self.cache.funding_rate(bybit_instrument_id)
            if binance_funding is None or bybit_funding is None:
                continue
            if (
                binance_funding.next_funding_ns is None
                or bybit_funding.next_funding_ns is None
            ):
                continue

            if binance_funding.next_funding_ns == bybit_funding.next_funding_ns:
                binance_rate = binance_funding.rate
                bybit_rate = bybit_funding.rate
            elif binance_funding.next_funding_ns < bybit_funding.next_funding_ns:
                binance_rate = binance_funding.rate
                bybit_rate = Decimal(0)
            else:
                binance_rate = Decimal(0)
                bybit_rate = bybit_funding.rate

            rate = abs(binance_rate - bybit_rate)
            if binance_rate > bybit_rate:
                long_id = bybit_instrument_id
                short_id = binance_instrument_id
            else:
                long_id = binance_instrument_id
                short_id = bybit_instrument_id
            next_funding_ns = min(
                binance_funding.next_funding_ns, bybit_funding.next_funding_ns
            )

            if rate >= 0.001 and (
                best is None
                or (
                    next_funding_ns < best.next_funding_ns
                    or (next_funding_ns == best.next_funding_ns and rate > best.rate)
                )
            ):
                best = Oppotunity(
                    long_instrument_id=long_id,
                    short_instrument_id=short_id,
                    rate=rate,
                    next_funding_ns=next_funding_ns,
                )
        return best

    def calculate_hedge_parameters(
        self,
        long_instrument_id: InstrumentId,
        short_instrument_id: InstrumentId,
        notional: Decimal,
    ) -> tuple[Decimal, Decimal] | None:
        long_quote = self.cache.quote(long_instrument_id)
        short_quote = self.cache.quote(short_instrument_id)
        if long_quote is None or short_quote is None:
            return
        long_instrument = self.instrument(long_instrument_id)
        short_instrument = self.instrument(short_instrument_id)
        long_size_precision = long_instrument.size_precision
        short_size_precision = short_instrument.size_precision
        size_precision = min(long_size_precision, short_size_precision)

        long_price = long_quote.bid_price.as_decimal()
        short_price = short_quote.ask_price.as_decimal()
        price = max(long_price, short_price)
        quantity = notional * self.config.leverage / price
        size = Quantity.from_decimal_dp(quantity, size_precision)

        max_hedge_quantity = self.config.max_hedge / price
        max_hedge_size = Quantity.from_decimal_dp(max_hedge_quantity, size_precision)
        return size.as_decimal(), max_hedge_size.as_decimal()

    def maintain_position(self):
        match self.trading_state:
            case Hedge(
                long_instrument_id,
                short_instrument_id,
                target,
                max_hedge,
                _settlement_ns,
            ):
                long_position = self.portfolio.net_position(long_instrument_id)
                short_position = self.portfolio.net_position(short_instrument_id)
                if long_position == -short_position == target:
                    return

                long_size, short_size = self.calculate_hedge_size(
                    long_instrument_id,
                    short_instrument_id,
                    target,
                    max_hedge,
                )
                self.chase_limit(long_instrument_id, long_size)
                self.chase_limit(short_instrument_id, short_size)

            case Close(long_instrument_id, short_instrument_id, max_hedge, force_close):
                long_position = self.portfolio.net_position(long_instrument_id)
                short_position = self.portfolio.net_position(short_instrument_id)

                long_upnl = self.portfolio.unrealized_pnl(long_instrument_id)
                short_upnl = self.portfolio.unrealized_pnl(short_instrument_id)

                self.log.info(f"long_upnl: {long_upnl}; short_upnl: {short_upnl}")

                if force_close or (
                    long_upnl
                    and short_upnl
                    and long_upnl.as_decimal() + short_upnl.as_decimal() > 0
                ):
                    self.log.info("Take profit")
                    long_size, short_size = self.calculate_hedge_size(
                        long_instrument_id, short_instrument_id, Decimal(0), max_hedge
                    )
                    self.chase_limit(long_instrument_id, long_size, reduce_only=True)
                    self.chase_limit(short_instrument_id, short_size, reduce_only=True)

    def calculate_hedge_size(
        self,
        long_instrument_id: InstrumentId,
        short_instrument_id: InstrumentId,
        target: Decimal,
        max_hedge: Decimal,
    ) -> tuple[Decimal, Decimal]:
        long_instrument = self.instrument(long_instrument_id)
        short_instrument = self.instrument(short_instrument_id)
        long_quote = self.cache.quote(long_instrument_id)
        short_quote = self.cache.quote(short_instrument_id)

        long_net_position = self.portfolio.net_position(long_instrument_id)
        short_net_position = self.portfolio.net_position(short_instrument_id)

        imbalance = long_net_position + short_net_position
        min_delta = -max_hedge - imbalance
        max_delta = max_hedge - imbalance

        # lượng cần đổi để về target, đã bị kẹp bởi ràng buộc lệch
        long_delta = min(max(target - long_net_position, min_delta), max_delta)
        short_delta = min(max(-target - short_net_position, min_delta), max_delta)

        is_increasing = min(long_net_position, -short_net_position) < target

        if is_increasing:
            long_delta = max(long_delta, Decimal(0))  # không bán long
            short_delta = min(short_delta, Decimal(0))  # không mua lại short
        elif long_delta * short_delta > Decimal(0):
            # chế độ giảm: 2 lệnh cùng đẩy độ lệch một hướng thì chia chung ngân sách
            if long_delta > Decimal(0):
                short_delta = min(short_delta, max_delta - long_delta)
            else:
                short_delta = max(short_delta, min_delta - long_delta)

        long_remaining = target - long_delta - long_net_position
        short_remaining = -target - short_delta - short_net_position

        if (
            long_instrument.min_quantity
            and long_remaining < long_instrument.min_quantity.as_decimal()
        ) or (
            long_quote
            and long_instrument.min_notional
            and long_remaining * long_quote.bid_price
            < long_instrument.min_notional.as_decimal()
        ):
            long_delta += long_remaining

        if (
            short_instrument.min_quantity
            and -short_remaining < short_instrument.min_quantity.as_decimal()
        ) or (
            short_quote
            and short_instrument.min_notional
            and -short_remaining * short_quote.ask_price
            < short_instrument.min_notional.as_decimal()
        ):
            short_delta -= short_remaining

        return long_delta, short_delta

    def chase_limit(
        self, instrument_id: InstrumentId, size: Decimal, reduce_only=False
    ):
        if size.is_zero():
            return

        quote = self.cache.quote(instrument_id)
        if quote is None:
            return

        instrument = self.instrument(instrument_id)
        if size < 0:
            side = OrderSide.SELL
            price = quote.ask_price
        else:
            side = OrderSide.BUY
            price = quote.bid_price

        quantity = instrument.make_qty(float(abs(size)))

        inflight_order_count = self.cache.orders_inflight_count(
            instrument_id=instrument_id
        )
        if inflight_order_count:
            return

        open_orders: list[LimitOrder] = self.cache.orders_open(
            instrument_id=instrument_id
        )

        order_to_modify = None
        orders_to_cancel = []
        for order in open_orders:
            if order.side == side and order.order_type == OrderType.LIMIT:
                if order_to_modify is None and (
                    order.price != price or order.quantity != quantity
                ):
                    order_to_modify = order.client_order_id
            else:
                orders_to_cancel.append(order.client_order_id)

        for order_id in orders_to_cancel:
            self.cancel_order(order_id)

        if order_to_modify:
            self.modify_order(order_to_modify, quantity=quantity, price=price)
        elif not open_orders:
            instrument = self.instrument(instrument_id)
            notional = price.as_decimal() * quantity.as_decimal()
            if (
                instrument.min_notional is None
                or notional >= instrument.min_notional.as_decimal()
            ):
                order = self.order_factory.limit(
                    instrument_id=instrument_id,
                    order_side=side,
                    price=price,
                    quantity=quantity,
                    post_only=True,
                    reduce_only=reduce_only,
                )
                self.submit_order(order)
