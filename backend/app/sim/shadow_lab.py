"""
Parallel shadow paper books — same market clock as V1, different knobs.
Never touches data/sim_portfolio.json; no Bark/webhook alerts.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.models import SimConfig
from app.sim.auto_trader import (
    REPO_ROOT,
    load_or_init_sim_state,
    run_auto_sim_cycle,
)

SHADOW_DIR = REPO_ROOT / "data" / "sim_shadows"
SHADOW_LAB_PATH = REPO_ROOT / "data" / "sim_shadow_lab.json"

_ETF_WATCH = ["SPY", "QQQ", "IWM", "GLD", "TLT", "DIA"]
_FULL_WATCH = [
    "SPY", "QQQ", "IWM", "GLD", "TLT", "DIA",
    "AAPL", "MSFT", "GOOGL", "AMZN", "KO", "JPM",
]


def _cfg(**overrides: Any) -> SimConfig:
    base = dict(
        initial_capital=10000.0,
        max_open_positions=6,
        max_collateral_per_trade=2000.0,
        max_total_utilization_pct=60.0,
        min_safety_score=72,
        take_profit_pct=50.0,
        dte_exit_threshold=21,
        stop_loss_mult=2.0,
        strategy_filter="all",
        allowed_strategies=["bull_put_spread", "cash_secured_put"],
        risk_level="conservative",
        spread_width=5.0,
        entry_min_dte=24,
        entry_max_dte=45,
        only_uptrend=False,
        exclude_earnings=True,
        watchlist=list(_FULL_WATCH),
    )
    base.update(overrides)
    return SimConfig(**base)


# Frozen V1 stays on sim_portfolio.json. These are experiment arms only.
SHADOW_VARIANTS: list[SimConfig] = [
    _cfg(
        variant_id="tp40",
        variant_label="止盈40% · 同V1其余",
        take_profit_pct=40.0,
    ),
    _cfg(
        variant_id="tp60_dte14",
        variant_label="止盈60% · 14DTE离场",
        take_profit_pct=60.0,
        dte_exit_threshold=14,
    ),
    _cfg(
        variant_id="balanced_delta",
        variant_label="平衡Delta · 止盈50%",
        risk_level="balanced",
        min_safety_score=70,
    ),
    _cfg(
        variant_id="etf_bullput",
        variant_label="仅ETF · 只做牛市Put价差",
        watchlist=list(_ETF_WATCH),
        strategy_filter="bull_put_spread",
        allowed_strategies=["bull_put_spread"],
    ),
    _cfg(
        variant_id="strict_trend",
        variant_label="严格趋势 · 安全分≥80",
        min_safety_score=80,
        only_uptrend=True,
        allowed_strategies=["bull_put_spread"],
        strategy_filter="bull_put_spread",
    ),
    _cfg(
        variant_id="wide_stop",
        variant_label="止损2.5x · 止盈50%",
        stop_loss_mult=2.5,
    ),
]


def _summary_row(state_path: Path, cfg: SimConfig | None = None) -> dict[str, Any]:
    state = load_or_init_sim_state(state_path, default_config=cfg)
    closed_real = [
        p for p in state.closed_positions if p.exit_reason != "DATA_QUALITY_VOID"
    ]
    voids = sum(1 for p in state.closed_positions if p.exit_reason == "DATA_QUALITY_VOID")
    exit_counts: dict[str, int] = {}
    for p in state.closed_positions:
        key = p.exit_reason or "UNKNOWN"
        exit_counts[key] = exit_counts.get(key, 0) + 1
    label = state.config.variant_label
    vid = state.config.variant_id
    return {
        "variant_id": vid,
        "variant_label": label,
        "equity": state.total_equity,
        "return_pct": state.total_return_pct,
        "realized_pnl": state.realized_pnl_cum,
        "unrealized_pnl": state.unrealized_pnl,
        "wins": state.win_count,
        "losses": state.loss_count,
        "win_rate_pct": state.win_rate_pct,
        "max_drawdown_pct": state.max_drawdown_pct,
        "open": len(state.open_positions),
        "closed_real": len(closed_real),
        "voids": voids,
        "exit_counts": exit_counts,
        "days_running": state.days_running,
        "total_runs": state.total_runs,
        "last_updated_at": state.last_updated_at,
        "knobs": {
            "take_profit_pct": state.config.take_profit_pct,
            "dte_exit_threshold": state.config.dte_exit_threshold,
            "stop_loss_mult": state.config.stop_loss_mult,
            "min_safety_score": state.config.min_safety_score,
            "risk_level": state.config.risk_level,
            "only_uptrend": state.config.only_uptrend,
            "strategy_filter": state.config.strategy_filter,
            "watchlist_size": len(state.config.watchlist),
        },
    }


def write_shadow_leaderboard(*, include_v1: bool = True) -> dict[str, Any]:
    from app.sim.auto_trader import SIM_STATE_PATH

    rows: list[dict[str, Any]] = []
    if include_v1 and SIM_STATE_PATH.exists():
        v1 = _summary_row(SIM_STATE_PATH)
        v1["variant_id"] = "v1"
        v1["variant_label"] = "V1 Baseline（实盘纸交易）"
        v1["is_live_book"] = True
        rows.append(v1)

    for cfg in SHADOW_VARIANTS:
        path = SHADOW_DIR / f"{cfg.variant_id}.json"
        if not path.exists():
            continue
        row = _summary_row(path, cfg)
        row["is_live_book"] = False
        rows.append(row)

    rows.sort(key=lambda r: r["return_pct"], reverse=True)
    for i, r in enumerate(rows, start=1):
        r["rank"] = i

    payload = {
        "generated_at_et": rows[0]["last_updated_at"] if rows else None,
        "note": "影子盘与 V1 共用行情时钟，互不影响；样本不足时勿据此改 V1。",
        "variants": rows,
    }
    SHADOW_LAB_PATH.parent.mkdir(parents=True, exist_ok=True)
    SHADOW_LAB_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return payload


def run_shadow_lab(
    *,
    allow_new_entries: bool = True,
    force_when_closed: bool = False,
) -> dict[str, Any]:
    """Run one cycle for every shadow variant; rewrite leaderboard JSON."""
    SHADOW_DIR.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    for cfg in SHADOW_VARIANTS:
        path = SHADOW_DIR / f"{cfg.variant_id}.json"
        state, executed, msg = run_auto_sim_cycle(
            allow_new_entries=allow_new_entries,
            force_when_closed=force_when_closed,
            state_path=path,
            config_override=cfg,
            send_alerts=False,
            pos_id_prefix=f"SH-{cfg.variant_id[:6].upper()}",
        )
        results.append(
            {
                "variant_id": cfg.variant_id,
                "executed": executed,
                "message": msg,
                "equity": state.total_equity,
                "return_pct": state.total_return_pct,
                "open": len(state.open_positions),
            }
        )

    board = write_shadow_leaderboard(include_v1=True)
    board["cycle_results"] = results
    SHADOW_LAB_PATH.write_text(
        json.dumps(board, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return board
