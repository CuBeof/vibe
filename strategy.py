from dataclasses import dataclass
from decimal import Decimal
from enum import Enum, auto
from math import lcm
from typing import TYPE_CHECKING

from nautilus_trader.common import TimeEvent
from nautilus_trader.model import (
    AccountId,
    CryptoPerpetual,
    Currency,
    FundingRateUpdate,
    InstrumentId,
    OrderSide,
    OrderType,
    QuoteTick,
    Venue,
)
from nautilus_trader.trading import Strategy

from config import FundingRateArbitrageStrategyConfig

ZERO = Decimal(0)
NS = 1_000_000_000
MINUTE_NS = 60 * NS
CYCLE_TIMER = "funding-cycle"


@dataclass(frozen=True)
class FundingCycle:
    long_instrument_id: InstrumentId
    short_instrument_id: InstrumentId
    settlement_ns: int

    @property
    def instruments(self) -> tuple[InstrumentId, InstrumentId]:
        return self.long_instrument_id, self.short_instrument_id


@dataclass(frozen=True)
class Opportunity:
    cycle: FundingCycle
    rate: Decimal


@dataclass(frozen=True)
class TradeSizes:
    initial_target: Decimal
    max_hedge_qty: Decimal


@dataclass(frozen=True)
class Context:
    cycle: FundingCycle
    sizes: TradeSizes
    initial_margin: Decimal = ZERO


class MonitorPhase(Enum):
    OPENING = auto()
    MANAGING = auto()


class ExecutionMode(Enum):
    MAKER = auto()
    TAKER = auto()


@dataclass(frozen=True)
class Warmup:
    pass


@dataclass(frozen=True)
class Discover:
    pass


@dataclass(frozen=True)
class PrepareTrade:
    cycle: FundingCycle


@dataclass(frozen=True)
class Monitor:
    context: Context
    phase: MonitorPhase


@dataclass(frozen=True)
class AdjustPositions:
    context: Context
    target: Decimal
    reduce_only: bool
    mode: ExecutionMode = ExecutionMode.MAKER


@dataclass(frozen=True)
class Cleanup:
    cycle: FundingCycle


type TradingState = (
    Warmup | Discover | PrepareTrade | Monitor | AdjustPositions | Cleanup
)


@dataclass(frozen=True)
class LegSnapshot:
    position: Decimal
    bid: Decimal
    ask: Decimal
    size_increment: Decimal
    min_quantity: Decimal
    min_notional: Decimal


@dataclass(frozen=True)
class OrderDeltas:
    long_delta: Decimal
    short_delta: Decimal


def floor_size(quantity: Decimal, step: Decimal) -> Decimal:
    return (quantity // step) * step


def common_increment(left: Decimal, right: Decimal) -> Decimal:
    scale = 10 ** max(0, -left.as_tuple().exponent, -right.as_tuple().exponent)
    return Decimal(lcm(int(left * scale), int(right * scale))) / scale


def calculate_trade_sizes(
    *,
    notional: Decimal,
    leverage: int | Decimal,
    max_hedge_notional: Decimal,
    reference_price: Decimal,
    size_increment: Decimal,
) -> TradeSizes:
    return TradeSizes(
        floor_size(notional * leverage / reference_price, size_increment),
        floor_size(max_hedge_notional / reference_price, size_increment),
    )


def next_take_profit_target(
    *, long_leg: LegSnapshot, short_leg: LegSnapshot, initial_target: Decimal
) -> Decimal:
    smaller = min(abs(long_leg.position), abs(short_leg.position))
    step = common_increment(long_leg.size_increment, short_leg.size_increment)
    return floor_size(max(ZERO, smaller - initial_target * Decimal("0.2")), step)


def target_reached(
    *, long_position: Decimal, short_position: Decimal, target: Decimal
) -> bool:
    return long_position == target and short_position == -target


def leg_delta(leg: LegSnapshot, needed: Decimal, budget: Decimal) -> Decimal:
    if not needed or budget <= 0:
        return ZERO
    amount = floor_size(min(abs(needed), budget), leg.size_increment)
    remainder = abs(needed) - amount
    price = leg.bid if needed > 0 else leg.ask
    # Intentionally exceed the normal hedge budget to absorb an untradeable tail.
    if (
        amount
        and remainder
        and (remainder < leg.min_quantity or remainder * price < leg.min_notional)
    ):
        amount += remainder
    return amount.copy_sign(needed)


def calculate_order_deltas(
    *,
    long_leg: LegSnapshot,
    short_leg: LegSnapshot,
    target: Decimal,
    max_hedge_qty: Decimal,
) -> OrderDeltas:
    imbalance = long_leg.position + short_leg.position
    buy_budget = max(ZERO, max_hedge_qty - imbalance)
    sell_budget = max(ZERO, max_hedge_qty + imbalance)
    long_need = target - long_leg.position
    long_delta = leg_delta(
        long_leg, long_need, buy_budget if long_need > 0 else sell_budget
    )
    # Same-side orders share one budget even if both fill before the next quote.
    buy_budget -= max(ZERO, long_delta)
    sell_budget -= max(ZERO, -long_delta)
    short_need = -target - short_leg.position
    short_delta = leg_delta(
        short_leg, short_need, buy_budget if short_need > 0 else sell_budget
    )
    return OrderDeltas(long_delta, short_delta)


class FundingRateArbitrageStrategy(Strategy):
    if TYPE_CHECKING:

        @property
        def config(self) -> FundingRateArbitrageStrategyConfig: ...

    def __init__(self, config: FundingRateArbitrageStrategyConfig) -> None:
        super().__init__(config)
        self.trading_state: TradingState = Warmup()

    def on_start(self) -> None:
        self.trading_state = Warmup()
        for venue in ("BYBIT", "BINANCE"):
            account = self.portfolio.account(
                account_id=AccountId.from_str(f"{venue}-ACCOUNT-001")
            )
            if account is None:
                self.stop()
                self.shutdown_system(f"No {venue} account")
                return
            account.set_default_leverage(self.config.leverage)
        for pair in self.config.instrument_ids:
            for instrument_id in pair:
                if self.cache.instrument(instrument_id) is None:
                    self.stop()
                    self.shutdown_system(f"Instrument {instrument_id} not found")
                    return
                self.subscribe_funding_rates(instrument_id)

    def on_funding_rate(self, funding_rate: FundingRateUpdate) -> None:
        if isinstance(self.trading_state, Warmup):
            if any(
                self.cache.funding_rate(i) is None
                for pair in self.config.instrument_ids
                for i in pair
            ):
                return
            self.trading_state = Discover()
        if isinstance(self.trading_state, Discover):
            opportunity = self.find_best_opportunity(self.clock.timestamp_ns())
            if opportunity is None:
                return
            cycle = opportunity.cycle
            self.trading_state = PrepareTrade(cycle)
            self.clock.set_timer_ns(CYCLE_TIMER, NS, callback=self.on_time_event)
            for instrument_id in cycle.instruments:
                self.subscribe_quotes(instrument_id)

    def find_best_opportunity(self, now: int) -> Opportunity | None:
        best = None
        for binance_id, bybit_id in self.config.instrument_ids:
            a = self.cache.funding_rate(binance_id)
            b = self.cache.funding_rate(bybit_id)
            if (
                a is None
                or b is None
                or a.next_funding_ns is None
                or b.next_funding_ns is None
            ):
                continue
            settlement = min(a.next_funding_ns, b.next_funding_ns)
            if not 0 < settlement - now < self.config.open_before_mins * MINUTE_NS:
                continue
            binance_rate = a.rate if a.next_funding_ns == settlement else ZERO
            bybit_rate = b.rate if b.next_funding_ns == settlement else ZERO
            rate = abs(binance_rate - bybit_rate)
            if rate < Decimal("0.001"):
                continue
            if best and (settlement, -rate) >= (best.cycle.settlement_ns, -best.rate):
                continue
            ids = (
                (bybit_id, binance_id)
                if binance_rate > bybit_rate
                else (binance_id, bybit_id)
            )
            best = Opportunity(FundingCycle(*ids, settlement), rate)
        return best

    def on_quote(self, quote: QuoteTick) -> None:
        self.advance(self.clock.timestamp_ns(), quote.instrument_id)

    def on_time_event(self, event: TimeEvent) -> None:
        if event.name == CYCLE_TIMER:
            self.advance(self.clock.timestamp_ns())

    def advance(self, now: int, instrument_id: InstrumentId | None = None) -> None:
        state = self.trading_state
        match state:
            case PrepareTrade(cycle) | Cleanup(cycle):
                pass
            case Monitor(context) | AdjustPositions(context):
                cycle = context.cycle
            case _:
                return
        if instrument_id is not None and instrument_id not in cycle.instruments:
            return
        match state:
            case PrepareTrade():
                self.prepare_trade(cycle, now)
            case Monitor():
                self.monitor(state, now)
            case AdjustPositions():
                self.adjust_positions(state, now)
        if isinstance(self.trading_state, Cleanup):
            self.finish_cycle(cycle)

    def finish_cycle(self, cycle: FundingCycle) -> None:
        for i in cycle.instruments:
            self.unsubscribe_quotes(i)
        self.clock.cancel_timer(CYCLE_TIMER)
        self.trading_state = Discover()

    def get_perpetual(self, instrument_id: InstrumentId) -> CryptoPerpetual:
        instrument = self.cache.instrument(instrument_id)
        if not isinstance(instrument, CryptoPerpetual):
            raise TypeError(f"Expected perpetual for {instrument_id}")
        return instrument

    def read_leg(self, instrument_id: InstrumentId) -> LegSnapshot | None:
        quote = self.cache.quote(instrument_id)
        if quote is None:
            return None
        instrument = self.get_perpetual(instrument_id)
        return LegSnapshot(
            self.portfolio.net_position(instrument_id),
            quote.bid_price.as_decimal(),
            quote.ask_price.as_decimal(),
            instrument.size_increment.as_decimal(),
            instrument.min_quantity.as_decimal() if instrument.min_quantity else ZERO,
            instrument.min_notional.as_decimal() if instrument.min_notional else ZERO,
        )

    def prepare_trade(self, cycle: FundingCycle, now: int) -> None:
        if now >= cycle.settlement_ns:
            self.trading_state = Cleanup(cycle)
            return
        long_leg, short_leg = (self.read_leg(i) for i in cycle.instruments)
        if long_leg is None or short_leg is None:
            return
        notional = self.config.notional
        for venue in ("BYBIT", "BINANCE"):
            account = self.portfolio.account(Venue(venue))
            if account is None:
                return
            free = account.balance_free(Currency.from_str("USDT"))
            if free is None or free.as_decimal() < self.config.min_notional:
                self.stop()
                self.shutdown_system(f"Insufficient free USDT on {venue}")
                return
            notional = min(notional, free.as_decimal() * Decimal("0.9"))
        sizes = calculate_trade_sizes(
            notional=notional,
            leverage=self.config.leverage,
            max_hedge_notional=self.config.max_hedge,
            reference_price=max(long_leg.bid, short_leg.ask),
            size_increment=common_increment(
                long_leg.size_increment, short_leg.size_increment
            ),
        )
        if not sizes.initial_target or not sizes.max_hedge_qty:
            self.log.warning("Trade size or hedge budget rounds to zero")
            self.trading_state = Cleanup(cycle)
            return
        self.log.info(
            f"Preparing {cycle.long_instrument_id} long / {cycle.short_instrument_id} short: "
            f"target={sizes.initial_target}, max_hedge_qty={sizes.max_hedge_qty}"
        )
        self.trading_state = Monitor(Context(cycle, sizes, 2 * notional), MonitorPhase.OPENING)

    def monitor(self, state: Monitor, now: int) -> None:
        ctx = state.context
        age = now - ctx.cycle.settlement_ns
        if age >= self.config.force_close_taker_after_mins * MINUTE_NS:
            self.trading_state = AdjustPositions(ctx, ZERO, True, ExecutionMode.TAKER)
        elif age >= self.config.force_close_after_mins * MINUTE_NS:
            self.trading_state = AdjustPositions(ctx, ZERO, True)
        elif state.phase == MonitorPhase.OPENING:
            if age < 0:
                self.trading_state = AdjustPositions(
                    ctx, ctx.sizes.initial_target, False
                )
            else:
                self.trading_state = AdjustPositions(ctx, ZERO, True)
        elif any(self.portfolio.is_net_flat(i) for i in ctx.cycle.instruments):
            self.trading_state = AdjustPositions(ctx, ZERO, True)
        elif age >= self.config.close_after_mins * MINUTE_NS:
            pnls = [self.portfolio.unrealized_pnl(i) for i in ctx.cycle.instruments]
            if None in pnls:
                self.trading_state = AdjustPositions(
                    ctx, ZERO, True, ExecutionMode.TAKER
                )
            elif sum(p.as_decimal() for p in pnls) > 0:
                long_leg, short_leg = (self.read_leg(i) for i in ctx.cycle.instruments)
                if long_leg and short_leg:
                    target = next_take_profit_target(
                        long_leg=long_leg,
                        short_leg=short_leg,
                        initial_target=ctx.sizes.initial_target,
                    )
                    self.trading_state = AdjustPositions(ctx, target, True)

    def open_orders(self, instrument_id: InstrumentId) -> list:
        return self.cache.orders_open(
            instrument_id=instrument_id, strategy_id=self.strategy_id
        )

    def has_inflight(self, instrument_id: InstrumentId) -> bool:
        return (
            self.cache.orders_inflight_count(
                instrument_id=instrument_id, strategy_id=self.strategy_id
            )
            > 0
        )

    def adjust_positions(self, state: AdjustPositions, now: int) -> None:
        ctx = state.context
        ids = ctx.cycle.instruments
        positions = [self.portfolio.net_position(i) for i in ids]
        reached = target_reached(
            long_position=positions[0], short_position=positions[1], target=state.target
        )
        orders = [self.open_orders(i) for i in ids]
        if self.redirect_adjustment(state, now, reached, orders):
            return
        if reached:
            if any(self.has_inflight(i) for i in ids):
                return
            if any(orders):
                for i, book in zip(ids, orders):
                    if book:
                        self.cancel_all_orders(i)
            elif state.target == 0:
                self.trading_state = Cleanup(ctx.cycle)
            else:
                self.trading_state = Monitor(ctx, MonitorPhase.MANAGING)
            return

        if state.mode == ExecutionMode.TAKER:
            for i, position, book in zip(ids, positions, orders):
                if self.has_inflight(i):
                    continue
                if any(order.order_type != OrderType.MARKET for order in book):
                    self.cancel_all_orders(i)
                elif position and not book:
                    self.close_all_positions(i, reduce_only=True)
            return

        long_leg, short_leg = (self.read_leg(i) for i in ids)
        if long_leg is None or short_leg is None:
            return
        deltas = calculate_order_deltas(
            long_leg=long_leg,
            short_leg=short_leg,
            target=state.target,
            max_hedge_qty=ctx.sizes.max_hedge_qty,
        )
        for i, delta in zip(ids, (deltas.long_delta, deltas.short_delta)):
            if not self.has_inflight(i):
                self.chase_limit_order(i, delta, reduce_only=state.reduce_only)

    def redirect_adjustment(self, state, now, reached, orders) -> bool:
        if reached:
            return False
        ctx = state.context
        ids = ctx.cycle.instruments
        age = now - ctx.cycle.settlement_ns
        if state.mode == ExecutionMode.MAKER and (
            (not state.reduce_only and age >= 0)
            or (state.target and age >= self.config.force_close_after_mins * MINUTE_NS)
            or age >= self.config.force_close_taker_after_mins * MINUTE_NS
        ):
            for i, book in zip(ids, orders):
                if book and not self.has_inflight(i):
                    self.cancel_all_orders(i)
            phase = MonitorPhase.MANAGING if state.reduce_only else MonitorPhase.OPENING
            self.monitor(Monitor(ctx, phase), now)
            return True
        return False

    def chase_limit_order(
        self, instrument_id: InstrumentId, delta: Decimal, *, reduce_only: bool
    ) -> None:
        orders = self.open_orders(instrument_id)
        side = OrderSide.BUY if delta > 0 else OrderSide.SELL
        if orders and (
            not delta
            or len(orders) != 1
            or orders[0].side != side
            or orders[0].order_type != OrderType.LIMIT
            or orders[0].is_reduce_only != reduce_only
        ):
            self.cancel_all_orders(instrument_id)
            return
        if not delta:
            return
        quote = self.cache.quote(instrument_id)
        price = quote.bid_price if delta > 0 else quote.ask_price
        instrument = self.get_perpetual(instrument_id)
        if orders:
            order = orders[0]
            leaves = abs(delta)
            if price != order.price or leaves != order.leaves_qty.as_decimal():
                total = order.filled_qty.as_decimal() + leaves
                self.modify_order(
                    order.client_order_id,
                    quantity=instrument.make_qty(float(total)),
                    price=price,
                )
            return
        size = abs(delta)
        if not reduce_only and (
            (instrument.min_quantity and size < instrument.min_quantity.as_decimal())
            or (
                instrument.min_notional
                and size * price.as_decimal() < instrument.min_notional.as_decimal()
            )
        ):
            return
        self.submit_order(
            self.order_factory.limit(
                instrument_id=instrument_id,
                order_side=side,
                price=price,
                quantity=instrument.make_qty(float(size)),
                post_only=True,
                reduce_only=reduce_only,
            )
        )
