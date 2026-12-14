"""Read-only side-by-side quote check. Requires local OpenD and US options data."""
from datetime import date, datetime
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.models import SimPortfolioState
from app.providers.moomoo_client import moomoo_client
from app.sim.auto_trader import (
    SIM_STATE_PATH, _check_exit_signal, _fetch_live_chain_lookup, _mark_position_to_market,
    is_us_options_market_open,
)
from app.sim.market import ET, MarketRound, chain_lookup


def main():
    if not moomoo_client.is_port_open():
        raise SystemExit("OpenD 未连接，未对比，未写入账本。")
    if is_us_options_market_open()[:2] != (True, False):
        raise SystemExit("仅在美股盘中核对。")
    state = SimPortfolioState.model_validate_json(SIM_STATE_PATH.read_bytes())
    market = MarketRound.capture(state.config)
    for pos in state.open_positions:
        symbol, expiry = pos.symbol, pos.expiration
        spot = market.snapshots.get(symbol, {}).get("spot_price")
        dte = (date.fromisoformat(expiry) - market.clock.date()).days
        if not spot or dte < 0:
            print(symbol, expiry, "标的缺价或已过期")
            continue
        yahoo = market.book(symbol, expiry, _fetch_live_chain_lookup)
        chains = moomoo_client.fetch_option_chains(symbol, spot, dte, dte) or []
        mm = next((chain_lookup(c) for c in chains if c["expiration"] == expiry), {})
        row = dict(symbol=symbol, expiry=expiry, yahoo_spot=spot)
        for name, (quotes, stamp) in [("yahoo", yahoo), ("moomoo", (mm, datetime.now(ET).isoformat()))]:
            marked = _mark_position_to_market(pos, spot, quotes, clock=market.clock, received_at=stamp)
            row[name] = dict(received_at=stamp, issue=marked.mark_issue,
                             legs=[[l.option_type,l.strike,l.bid,l.ask] for l in marked.legs],
                             debit=marked.current_close_debit_dollars if marked.marks_reliable else None,
                             signal=_check_exit_signal(marked,state.config)[0])
        if row["yahoo"]["debit"] is not None and row["moomoo"]["debit"] is not None:
            row["debit_difference_usd"] = round(row["moomoo"]["debit"] - row["yahoo"]["debit"], 2)
        print(json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    main()
