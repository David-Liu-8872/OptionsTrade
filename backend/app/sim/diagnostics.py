"""Read-only V1 diagnostics. Model outputs never participate in orders or marks."""
from datetime import date, datetime
from statistics import correlation, linear_regression, mean, stdev

from scipy.optimize import brentq

from app.quant.bs_pricing import bs_price_and_greeks
from app.sim.market import ET, calendar, session_end


def daily_stats(curve):
    closes = {}
    for pt in curve:
        if pt.quality in ("stale", "unknown"):
            continue
        end = session_end(date.fromisoformat(pt.date))
        if end and datetime.fromisoformat(pt.timestamp).replace(tzinfo=ET) >= end:
            closes[pt.date] = pt
    points = list(closes.values())
    pairs = [(a, b) for a, b in zip(points, points[1:])
             if calendar().next_session(a.date).date().isoformat() == b.date
             and a.total_equity > 0 and min(a.spy_benchmark_equity, b.spy_benchmark_equity) > 0]
    y = [b.total_equity/a.total_equity-1 for a,b in pairs]
    x = [b.spy_benchmark_equity/a.spy_benchmark_equity-1 for a,b in pairs]
    down = [r for r,m in zip(y,x) if m < 0]
    stats = dict(n=len(y), down_days=len(down), down_avg=round(mean(down)*100, 3) if down else None,
                 beta=None, alpha=None, corr=None, sharpe=None)
    if len(y) >= 3 and stdev(x) > 1e-10:
        beta, intercept = linear_regression(x,y)
        stats.update(beta=round(beta,3), alpha=round(intercept*100,4))
        if stdev(y) > 1e-10:
            stats["corr"] = round(correlation(x,y),3)
    if len(y) >= 3 and stdev(y) > 1e-10:
        stats["sharpe"] = round(mean(y)/stdev(y),3)
    return stats


def attribution(pos):
    # Sequential repricing from entry to the latest mark. Infer IV from paired
    # midpoints at each endpoint, never substitute entry IV for missing prices.
    if not pos.marks_reliable or not pos.last_valid_at or pos.strategy == "covered_call":
        return None
    end = session_end(date.fromisoformat(pos.expiration))
    if not end:
        return None
    t0, t1 = [(end - datetime.fromisoformat(ts).replace(tzinfo=ET)).total_seconds()/31536000
              for ts in (pos.opened_at, pos.last_valid_at)]
    if not t0 >= t1 > 0:
        return None
    spot = time = vol = 0.
    for leg in pos.legs:
        if any(v is None for v in (leg.entry_bid, leg.entry_ask, leg.bid, leg.ask)):
            return None
        start = (leg.entry_bid + leg.entry_ask)/2
        finish = (leg.bid + leg.ask)/2
        def price(s, t, iv):
            return bs_price_and_greeks(s, leg.strike, t, iv, leg.option_type).price
        try:
            iv = brentq(lambda v: price(pos.spot_at_entry,t0,v)-start, .001, 5.)
            # Reject current quotes outside model bounds.
            if not price(pos.current_spot,t1,.001) <= finish <= price(pos.current_spot,t1,5.):
                return None
        except (ValueError, RuntimeError):
            return None
        shifted = price(pos.current_spot,t0,iv)
        aged = price(pos.current_spot,t1,iv)
        units = (1 if leg.action == "BUY" else -1)*100*pos.contracts
        spot += units*(shifted-start)
        time += units*(aged-shifted)
        vol += units*(finish-aged)
    parts = dict(spot=round(spot,2), time=round(time,2), vol=round(vol,2))
    parts["cost"] = round(pos.net_pnl_dollars-sum(parts.values()),2)
    return parts


def report(state):
    trades = [p for p in state.open_positions+state.closed_positions
              if p.exit_reason != "DATA_QUALITY_VOID"]
    return dict(asof=state.last_updated_at, stats=daily_stats(state.equity_curve),
                positions=[dict(id=p.pos_id, symbol=p.symbol, opened=p.opened_at, status=p.status,
                                pnl=p.net_pnl_dollars, parts=attribution(p)) for p in trades])
