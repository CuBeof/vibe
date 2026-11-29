from spread_rules import crossed_quotes, next_cashflow
from strategy import (
    CYCLE_TIMER, NS, ZERO, AdjustPositions, Cleanup, Discover,
    ExecutionMode, FundingCycle, FundingRateArbitrageStrategy, Monitor,
    MonitorPhase, PrepareTrade, Warmup, next_take_profit_target,
)


class QuoteSpreadStrategy(FundingRateArbitrageStrategy):
    def __init__(self, config):
        super().__init__(config)
        self.exit_deadline = None
        self.initial_volume = ZERO
        self.realized_at_entry = ZERO

    def on_funding_rate(self, funding_rate):
        if isinstance(self.trading_state, Warmup):
            for pair in self.config.instrument_ids:
                for instrument in pair:
                    self.subscribe_quotes(instrument)
            self.trading_state = Discover()
            self.clock.set_timer_ns(CYCLE_TIMER, NS, callback=self.on_time_event)

    def on_time_event(self, event):
        if event.name != CYCLE_TIMER:
            return
        now = self.clock.timestamp_ns()
        if isinstance(self.trading_state, Discover):
            if any(self.has_exposure(pair) for pair in self.config.instrument_ids):
                return
            best = None
            for pair in self.config.instrument_ids:
                candidate = self.candidate(pair, now)
                if candidate and (best is None or candidate[0] > best[0]):
                    best = candidate
            if best:
                self.trading_state = PrepareTrade(best[1])
        self.advance(now)

    def quotes(self, ids, now):
        quotes = [self.cache.quote(i) for i in ids]
        if any(q is None or not 0 <= now - q.ts_event <= self.config.max_quote_age_secs * NS
               for q in quotes):
            return None
        return [(q.bid_price.as_decimal(), q.ask_price.as_decimal()) for q in quotes]

    def entry_settlement(self, ids, now):
        cutoff = now + self.config.adverse_maker_before_secs * NS
        rates = [self.cache.funding_rate(i) for i in ids]
        if any(r is None or r.next_funding_ns is None for r in rates):
            return None
        due = min(r.next_funding_ns for r in rates)
        return due if due > cutoff else None

    def candidate(self, pair, now):
        quotes = self.quotes(pair, now)
        if not quotes:
            return None
        cross = crossed_quotes(*quotes[0], *quotes[1])
        if not cross:
            return None
        long, spread = cross
        short = 1 - long
        ids = pair[long], pair[short]
        due = self.entry_settlement(ids, now)
        if due is None:
            return None
        return spread, FundingCycle(*ids, due)

    def has_exposure(self, instruments):
        return any(self.portfolio.net_position(i) or self.open_orders(i) or self.has_inflight(i)
                   for i in instruments)

    def prepare_trade(self, cycle, now):
        candidate = self.candidate(cycle.instruments, now)
        if (not candidate or candidate[1] != cycle
                or self.has_exposure(cycle.instruments)):
            self.trading_state = Cleanup(cycle)
            return
        super().prepare_trade(cycle, now)
        if isinstance(self.trading_state, Monitor):
            self.exit_deadline = None
            legs = [self.read_leg(i) for i in cycle.instruments]
            self.initial_volume = self.trading_state.context.sizes.initial_target * max(
                legs[0].bid, legs[1].ask
            )
            self.realized_at_entry = sum(self.realized(i) for i in cycle.instruments)

    def realized(self, instrument):
        pnl = self.portfolio.realized_pnl(instrument)
        return pnl.as_decimal() if pnl is not None else ZERO

    def risk_exit(self, ctx, now):
        ids = ctx.cycle.instruments
        if self.exit_deadline is None:
            legs = [self.read_leg(i) for i in ids]
            if None in legs:
                return None
            long, short = legs
            qty = ctx.sizes.initial_target
            # While opening, include intended exposure even before the first fill.
            opening = (isinstance(self.trading_state, AdjustPositions) and not self.trading_state.reduce_only
                       or isinstance(self.trading_state, Monitor) and self.trading_state.phase == MonitorPhase.OPENING)
            sizes = (qty, qty) if opening and not (long.position or short.position) else (
                abs(long.position), abs(short.position)
            )
            rates = [self.cache.funding_rate(i) for i in ids]
            event = next_cashflow(*rates, *sizes, long.bid, short.ask, now)
            if not event:
                return None
            due, net = event
            if net >= 0 or due - now > self.config.adverse_maker_before_secs * NS:
                return None
            self.exit_deadline = due
        taker = self.exit_deadline - now <= self.config.adverse_taker_before_secs * NS
        mode = ExecutionMode.TAKER if taker else ExecutionMode.MAKER
        return AdjustPositions(ctx, ZERO, True, mode)

    def monitor(self, state, now):
        ctx = state.context
        ids = ctx.cycle.instruments
        forced = self.risk_exit(ctx, now)
        if forced:
            self.trading_state = forced
        elif state.phase == MonitorPhase.OPENING:
            can_open = self.entry_settlement(ids, now) == ctx.cycle.settlement_ns
            target = ctx.sizes.initial_target if can_open else ZERO
            self.trading_state = AdjustPositions(ctx, target, not target)
        elif any(self.portfolio.is_net_flat(i) for i in ids):
            self.trading_state = AdjustPositions(ctx, ZERO, True)
        else:
            unrealized = [self.portfolio.unrealized_pnl(i) for i in ids]
            if None in unrealized:
                return
            pnl = sum(p.as_decimal() for p in unrealized)
            pnl += sum(self.realized(i) for i in ids) - self.realized_at_entry
            if pnl >= self.initial_volume * self.config.take_profit_rate:
                long, short = (self.read_leg(i) for i in ids)
                if long and short:
                    target = next_take_profit_target(
                        long_leg=long, short_leg=short, initial_target=ctx.sizes.initial_target,
                    )
                    self.trading_state = AdjustPositions(ctx, target, True)

    def redirect_adjustment(self, state, now, reached, orders):
        forced = self.risk_exit(state.context, now)
        if forced and forced != state:
            self.trading_state = forced
            self.adjust_positions(forced, now)
            return True
        if not state.reduce_only and not reached:
            cycle = state.context.cycle
            quotes = self.quotes(cycle.instruments, now)
            if (self.entry_settlement(cycle.instruments, now) != cycle.settlement_ns
                    or not quotes or quotes[1][0] <= quotes[0][1]):
                close = AdjustPositions(state.context, ZERO, True)
                self.trading_state = close
                self.adjust_positions(close, now)
                return True
        return False

    def finish_cycle(self, cycle):
        self.trading_state = Discover()
