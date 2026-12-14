#!/usr/bin/env python3
"""
One-shot ledger repair: void historically corrupted MSFT closes caused by dirty option quotes,
void any still-open positions with absurd entry credits, then recompute portfolio metrics.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.models import SimActivityEvent, SimPortfolioState  # noqa: E402
from app.sim.auto_trader import (  # noqa: E402
    SIM_STATE_PATH,
    _entry_credit_looks_corrupt,
    _now_str,
    load_or_init_sim_state,
    save_sim_state,
)

BAD_CLOSED_IDS = {
    "SIM-11250323-MSFT-445",  # inverted exit marks → fake 98% TP
    "SIM-11270937-MSFT-455",  # absurd 91%-of-width entry credit → fake +$358
    "SIM-11300937-AMZN-210",  # BS/missing-bid debit $195 while spot ~255 vs short 210 → fake SL
    "SIM-12010937-AMZN-215",  # 2x stop on tiny credit while still ~19% OTM (quote noise)
}


def _recompute(state: SimPortfolioState) -> SimPortfolioState:
    cfg = state.config
    # Rebuild win/loss + realized only from non-void closes
    wins = 0
    losses = 0
    realized = 0.0
    for cp in state.closed_positions:
        if cp.exit_reason == "DATA_QUALITY_VOID":
            continue
        realized = round(realized + cp.net_pnl_dollars, 2)
        if cp.net_pnl_dollars >= 0:
            wins += 1
        else:
            losses += 1

    unrealized = round(sum(p.net_pnl_dollars for p in state.open_positions), 2)
    total_equity = round(cfg.initial_capital + realized + unrealized, 2)
    collateral = round(sum(p.collateral_required for p in state.open_positions), 2)
    cash = round(max(0.0, total_equity - collateral), 2)
    total_closed = wins + losses
    win_rate = round((wins / total_closed) * 100.0, 1) if total_closed else 0.0

    # Patch latest equity curve point if present
    if state.equity_curve:
        last = state.equity_curve[-1]
        state.equity_curve[-1] = last.model_copy(
            update={
                "total_equity": total_equity,
                "cash_available": cash,
                "collateral_locked": collateral,
                "realized_pnl_cum": realized,
                "unrealized_pnl": unrealized,
                "open_positions_count": len(state.open_positions),
            }
        )

    state.realized_pnl_cum = realized
    state.unrealized_pnl = unrealized
    state.total_equity = total_equity
    state.total_return_dollars = round(total_equity - cfg.initial_capital, 2)
    state.total_return_pct = round(((total_equity - cfg.initial_capital) / cfg.initial_capital) * 100.0, 2)
    state.cash_available = cash
    state.collateral_locked = collateral
    state.utilization_pct = round((collateral / max(total_equity, 1.0)) * 100.0, 1)
    state.win_count = wins
    state.loss_count = losses
    state.win_rate_pct = win_rate
    return state


def main() -> None:
    state = load_or_init_sim_state(SIM_STATE_PATH)
    if state.peak_equity is not None:
        raise SystemExit("Legacy repair disabled on reconciled books")
    now_s = _now_str()
    events: list[SimActivityEvent] = []
    wiped = 0.0

    # 1) Void known bad closed MSFT trades
    fixed_closed = []
    for cp in state.closed_positions:
        if cp.pos_id in BAD_CLOSED_IDS and cp.exit_reason != "DATA_QUALITY_VOID":
            wiped = round(wiped + cp.net_pnl_dollars, 2)
            fixed_closed.append(
                cp.model_copy(
                    update={
                        "exit_reason": "DATA_QUALITY_VOID",
                        "exit_reason_label": "历史脏盘口作废（Put 倒挂 / 权利金不合理），盈亏冲回 0",
                        "net_pnl_dollars": 0.0,
                        "pnl_pct_of_credit": 0.0,
                        "current_close_debit_dollars": cp.entry_net_credit_dollars,
                        "exit_fee_dollars": 0.0,
                    }
                )
            )
            events.append(
                SimActivityEvent(
                    timestamp=now_s,
                    event_type="CLOSE",
                    symbol=cp.symbol,
                    summary=(
                        f"账本冲正 {cp.pos_id}：原记盈利 ${cp.net_pnl_dollars:+.2f} 因脏报价作废，"
                        f"盈亏重置为 $0.00"
                    ),
                    pnl_dollars=0.0,
                )
            )
        else:
            fixed_closed.append(cp)
    state.closed_positions = fixed_closed

    # 2) Void still-open positions with corrupt entry credits (e.g. AAPL +$182 on $5 width)
    keep_open = []
    for pos in state.open_positions:
        if _entry_credit_looks_corrupt(pos):
            voided = pos.model_copy(
                update={
                    "status": "CLOSED",
                    "closed_at": now_s,
                    "exit_reason": "DATA_QUALITY_VOID",
                    "exit_reason_label": "开仓盘口数据异常（权利金/倒挂不合理），作废本笔不计入胜负",
                    "current_close_debit_dollars": pos.entry_net_credit_dollars,
                    "exit_fee_dollars": 0.0,
                    "net_pnl_dollars": 0.0,
                    "pnl_pct_of_credit": 0.0,
                }
            )
            state.closed_positions.insert(0, voided)
            events.append(
                SimActivityEvent(
                    timestamp=now_s,
                    event_type="CLOSE",
                    symbol=pos.symbol,
                    summary=(
                        f"作废在途仓 {pos.pos_id}：开仓净收 ${pos.entry_net_credit_dollars:.2f} "
                        f"相对价差宽度不合理（脏盘口），盈亏记 $0 并释放仓位"
                    ),
                    pnl_dollars=0.0,
                )
            )
        else:
            keep_open.append(pos)
    state.open_positions = keep_open

    state = _recompute(state)
    state.last_updated_at = now_s
    if events:
        state.activity_log = (events + state.activity_log)[:120]
        state.activity_log.insert(
            0,
            SimActivityEvent(
                timestamp=now_s,
                event_type="MARK",
                symbol="PORTFOLIO",
                summary=(
                    f"数据质量冲正完成：冲回虚增盈利 ${wiped:.2f}；"
                    f"有效战绩 {state.win_count}胜/{state.loss_count}负；"
                    f"校正后净值 ${state.total_equity:,.2f}（{state.total_return_pct:+.2f}%）"
                ),
            ),
        )

    save_sim_state(state, SIM_STATE_PATH)
    # Also refresh static snapshot used by Pages fallback
    public = REPO_ROOT / "frontend" / "public" / "data"
    public.mkdir(parents=True, exist_ok=True)
    (public / "sim_portfolio.json").write_text(
        json.dumps(state.model_dump(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(
        f"Repaired. equity=${state.total_equity:.2f} realized=${state.realized_pnl_cum:.2f} "
        f"wins={state.win_count} losses={state.loss_count} open={len(state.open_positions)} "
        f"closed={len(state.closed_positions)} wiped=${wiped:.2f}"
    )


if __name__ == "__main__":
    main()
