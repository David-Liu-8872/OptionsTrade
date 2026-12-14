"""Defined-risk paper experiments only. No order routing or broker permissions."""
from dataclasses import dataclass
from itertools import product
from math import isfinite

from app.models import OptionLeg
from app.quant.bs_pricing import estimate_moomoo_us_option_fee
from app.quant.strategies import _build_leg

PUT, CALL, IRON = "bull_put_spread", "bear_call_spread", "iron_condor"
LABELS = {PUT: "牛市 Put 价差", CALL: "熊市 Call 价差", IRON: "中性铁鹰"}


@dataclass
class Spread:
    symbol: str
    name: str
    spot_price: float
    data_source: str
    expiration: str
    dte: int
    strategy: str
    legs: list[OptionLeg]
    collateral_required: float
    gross_credit_dollars: float
    moomoo_fee_dollars: float
    priority: float

    @property
    def short_strike(self):
        return self.legs[0].strike

    @property
    def long_strike(self):
        return self.legs[1].strike

    @property
    def strategy_label(self):
        return LABELS[self.strategy]


def direction(snap):
    spot, fast, slow = (snap.get(k) for k in ("spot_price", "sma_50", "sma_200"))
    if not all(x and isfinite(x) and x > 0 for x in (spot, fast, slow)):
        return None
    if spot > fast * 1.01 and fast > slow:
        return PUT
    if spot < fast * .99 and fast < slow:
        return CALL
    return IRON if abs(spot / fast - 1) <= .01 else None


def _wings(snap, chain, kind, width):
    spot = snap["spot_price"]
    sign = 1 if kind == "CALL" else -1
    rows = {r["strike"]: r for r in chain.get(kind.lower()+"s", [])}
    choices = []
    for strike, row in rows.items():
        if sign * (strike - spot) < .005 * spot or row.get("open_interest", 0) < 50:
            continue
        hedge = rows.get(strike + sign * width)
        if not hedge or hedge.get("open_interest", 0) < 20:
            continue
        args = snap["symbol"], chain["expiration"], chain["dte"]
        short = _build_leg(*args, "SELL", kind, row, spot)
        if not short or not .12 <= sign * short.delta <= .22 or short.spread_pct > 18:
            continue
        long = _build_leg(*args, "BUY", kind, hedge, spot)
        if not long or long.spread_pct > 18 or short.bid <= long.ask:
            continue
        if not .08 <= (short.mid - long.mid) / width <= .35:
            continue
        # Lower is better. Compare proximity to target delta and execution friction.
        quality = abs(abs(short.delta) - .17) + (short.ask-short.bid+long.ask-long.bid)/width
        choices.append((quality, [short, long]))
    return sorted(choices, key=lambda item: item[0])[:2]


def candidates(snap, cfg):
    if snap.get("data_source") != "yfinance_live":
        return
    allowed = set(cfg.allowed_strategies)
    if cfg.experiment == "trend":
        allowed &= {direction(snap)}
    width = cfg.spread_width
    for chain in snap["chains"]:
        dte = chain["dte"]
        if not cfg.entry_min_dte <= dte <= cfg.entry_max_dte:
            continue
        earnings = snap.get("days_to_earnings")
        if cfg.exclude_earnings and earnings is not None and 0 <= earnings <= dte:
            continue
        puts = _wings(snap, chain, "PUT", width) if allowed & {PUT, IRON} else []
        calls = _wings(snap, chain, "CALL", width) if allowed & {CALL, IRON} else []
        pairs = [((p+c)/2, pl+cl) for (p, pl), (c, cl) in product(puts, calls)]
        for strategy, choices in [(PUT, puts), (CALL, calls), (IRON, pairs)]:
            if strategy not in allowed:
                continue
            for priority, legs in choices:
                gross = round(100 * sum(l.mid if l.action == "SELL" else -l.mid for l in legs), 2)
                yield Spread(snap["symbol"], snap["name"], snap["spot_price"], snap["data_source"],
                             chain["expiration"], dte, strategy, legs, width * 100, gross,
                             estimate_moomoo_us_option_fee(len(legs), 1), priority)


def ordered(items, positions, mode):
    # Re-evaluate counts after each successful entry. The engine appends to positions.
    items = sorted(items, key=lambda c: (c.priority, c.symbol, c.expiration, c.short_strike))
    while items:
        if mode == "blend":
            counts = {k: sum(p.strategy == k for p in positions) for k in LABELS}
            items = [c for c in items if counts[c.strategy] < 2]
            if not items:
                return
            idx = min(range(len(items)), key=lambda i: counts[items[i].strategy])
        else:
            idx = 0
        yield items.pop(idx)
