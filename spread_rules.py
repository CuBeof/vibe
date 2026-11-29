from decimal import Decimal


def crossed_quotes(a_bid, a_ask, b_bid, b_ask):
    """Return the long leg index and the executable relative spread."""
    if not (0 < a_bid <= a_ask and 0 < b_bid <= b_ask):
        return None
    if b_bid > a_ask:
        return 0, (b_bid - a_ask) / a_ask
    if a_bid > b_ask:
        return 1, (a_bid - b_ask) / b_ask
    return None


def next_cashflow(long_rate, short_rate, long_qty, short_qty, long_px, short_px, now):
    """Estimate signed USDT at the next settlement using actual leg quantities."""
    rates = (long_rate, short_rate)
    if any(r is None or not r.next_funding_ns or r.next_funding_ns <= now for r in rates):
        return None
    due = min(r.next_funding_ns for r in rates)
    net = Decimal(0)
    if long_rate.next_funding_ns == due:
        net -= long_qty * long_px * long_rate.rate
    if short_rate.next_funding_ns == due:
        net += short_qty * short_px * short_rate.rate
    return due, net
