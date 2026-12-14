"""Entry-only limits for independent research portfolios."""
from datetime import date

BUCKETS = {
    "index": ({"SPY", "QQQ", "IWM", "DIA"}, 2),
    "growth": ({"AAPL", "MSFT", "AMZN", "GOOGL"}, 1),
    "gold": ({"GLD"}, 1),
    "bonds": ({"TLT"}, 1),
    "other": ({"KO", "JPM"}, 1),
}


def utilization_limit(cfg, spy):
    cap = cfg.max_total_utilization_pct
    if not cfg.regime_filter:
        return cap
    spot, fast, slow = spy["spot_price"], spy["sma_50"], spy["sma_200"]
    if not (spot > 0 and fast > 0 and slow > 0) or spot < slow:
        return 0
    if abs(spot / fast - 1) <= 0.01:
        return min(cap, 20)
    return min(cap, 30 if spot > fast > slow else 10)


def risk_allows(cfg, positions, cand, risk, equity):
    if cfg.max_trade_risk_pct and risk > equity * cfg.max_trade_risk_pct / 100:
        return False
    if cfg.max_book_risk_pct and risk + sum(p.max_loss_dollars for p in positions) > equity * cfg.max_book_risk_pct / 100:
        return False
    if not cfg.diversify:
        return True
    week = date.fromisoformat(cand.expiration).isocalendar()[:2]
    if sum(date.fromisoformat(p.expiration).isocalendar()[:2] == week for p in positions) >= 2:
        return False
    return any(cand.symbol in symbols and sum(p.symbol in symbols for p in positions) < limit
               for symbols, limit in BUCKETS.values())
