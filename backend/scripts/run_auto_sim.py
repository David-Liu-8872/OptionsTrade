#!/usr/bin/env python3
"""
Autonomous US Options Low-Risk Paper Trading Runner (US Eastern Time).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.main import run_screener  # noqa: E402
from app.models import ScreenerRequest  # noqa: E402
from app.providers.presets import PRESET_POOLS  # noqa: E402
from app.sim.market import MarketRound
from app.sim.auto_trader import load_or_init_sim_state, run_auto_sim_cycle, is_us_options_market_open  # noqa: E402
from app.sim.shadow_lab import run_shadow_lab, write_shadow_leaderboard  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Run 1 cycle of Moomoo US Options Auto-Simulation")
    parser.add_argument("--mark-only", action="store_true", help="Only mark open positions without opening new ones")
    parser.add_argument("--skip-sim", action="store_true", help="Skip trading cycle and only export static UI data")
    parser.add_argument("--export-static", action="store_true", help="Export static JSON snapshots for GitHub Pages")
    parser.add_argument("--skip-shadows", action="store_true", help="Skip parallel shadow-lab variant books")
    args = parser.parse_args()

    shadow_board = None
    executed = False
    if args.skip_sim:
        state = load_or_init_sim_state()
        print("Skipped trading cycle (--skip-sim); loaded existing portfolio state.")
        shadow_board = write_shadow_leaderboard(state)
    else:
        print("=== [1/3] Checking US Market Hours & Running Paper-Trading Cycle ===")
        state = load_or_init_sim_state()
        active, closing, _ = is_us_options_market_open()
        market = MarketRound.capture(state.config, spy_retry_delays=(5, 15)) if active else None
        if market and "SPY" not in market.snapshots:
            raise RuntimeError("SPY 缺少当日有效快照，暂停整轮，保留上次账本")
        state, executed, msg = run_auto_sim_cycle(
            allow_new_entries=not args.mark_only,
            market=market,
        )
        if not executed:
            print(f"⏭️ Skipped trading cycle: {msg}")
        else:
            print(
                f"✅ Executed at {state.last_updated_at} ET | Equity: ${state.total_equity:,.2f} "
                f"({state.total_return_pct:+.2f}%) | Open: {len(state.open_positions)} | "
                f"Closed: {len(state.closed_positions)} (WinRate {state.win_rate_pct:.1f}%)"
            )

        if executed and not args.skip_shadows:
            print("=== [2/3] Running shadow-lab variant books (no alerts, separate ledgers) ===")
            _, closing, _ = is_us_options_market_open(market.clock)
            shadow_board = run_shadow_lab(
                allow_new_entries=not args.mark_only and not closing,
                market=market, portfolio=state,
            )
            for row in (shadow_board["variants"] + shadow_board["mixed"]["variants"] + shadow_board["guards"]["variants"]):
                tag = "V1" if row.get("is_live_book") else row["variant_id"]
                print(
                    f"  #{row.get('rank', '-')} {tag}: "
                    f"${row['equity']:,.2f} ({row['return_pct']:+.2f}%) "
                    f"W/L {row['wins']}/{row['losses']} open={row['open']}"
                )

    if args.export_static:
        print("=== [3/3] Exporting Static JSON Snapshots for GitHub Pages ===")
        public_data_dir = REPO_ROOT / "frontend" / "public" / "data"
        public_data_dir.mkdir(parents=True, exist_ok=True)

        (public_data_dir / "sim_portfolio.json").write_text(
            json.dumps(state.model_dump(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if shadow_board is None:
            shadow_board = write_shadow_leaderboard(state)
        (public_data_dir / "sim_shadow_lab.json").write_text(
            json.dumps(shadow_board, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (public_data_dir / "presets.json").write_text(
            json.dumps({"pools": list(PRESET_POOLS.values())}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        scan_res = run_screener(
            ScreenerRequest(
                strategy="all",
                pool_id="beginner_etf",
                max_capital_per_trade=8000,
                min_dte=21,
                max_dte=46,
                risk_level="conservative",
                spread_width=5.0,
                exclude_earnings=True,
            )
        )
        (public_data_dir / "latest_scan.json").write_text(
            json.dumps(scan_res.model_dump(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"Static snapshots written to {public_data_dir}")


if __name__ == "__main__":
    main()
