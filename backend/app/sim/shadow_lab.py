"""
Parallel shadow paper books — same market clock as V1, different knobs.
Never touches data/sim_portfolio.json; no Bark/webhook alerts.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from app.models import SimConfig
from app.sim.diagnostics import report, daily_stats
from app.sim.mixed import PUT, CALL, IRON
from app.sim.market import MarketRound
from app.sim.auto_trader import (
    REPO_ROOT,
    load_or_init_sim_state,
    run_auto_sim_cycle,
)

SHADOW_DIR = REPO_ROOT / "data" / "sim_shadows" / "v2"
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
    _cfg(variant_id="control", variant_label="同期 V1 对照"),
    _cfg(variant_id="diversified", variant_label="分桶 · 到期周限额", diversify=True),
    _cfg(variant_id="regime", variant_label="SPY 均线 · 动态仓位", regime_filter=True),
    _cfg(variant_id="risk_cap", variant_label="单笔2% · 合计10%", spread_width=2,
         max_trade_risk_pct=2, max_book_risk_pct=10),
    _cfg(variant_id="natural", variant_label="对手价成交压力测试", natural_fill=True),
    _cfg(variant_id="cash", variant_label="现金对照 · 不计息", max_open_positions=0),
    _cfg(variant_id="dte14", variant_label="14DTE 离场", dte_exit_threshold=14),
    _cfg(
        variant_id="tp40",
        variant_label="止盈40% · 同V1其余",
        take_profit_pct=40.0,
    ),
    _cfg(
        variant_id="tp60",
        variant_label="止盈60%",
        take_profit_pct=60.0,
    ),
    _cfg(
        variant_id="balanced_delta",
        variant_label="平衡Delta · 止盈50%",
        risk_level="balanced",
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
        variant_label="仅上涨趋势",
        only_uptrend=True,
    ),
    _cfg(
        variant_id="wide_stop",
        variant_label="止损2.5x · 止盈50%",
        stop_loss_mult=2.5,
    ),
]


def _experiment(key, label, mode, strategies, natural=False):
    return _cfg(variant_id=key, variant_label=label, experiment=mode, diversify=True,
                spread_width=2, max_trade_risk_pct=2, max_book_risk_pct=10,
                allowed_strategies=strategies, natural_fill=natural, min_safety_score=0)


MIXED_VARIANTS = [
    _experiment("put", "偏多 · Put 价差", "single", [PUT]),
    _experiment("call", "偏空 · Call 价差", "single", [CALL]),
    _experiment("iron", "中性 · 铁鹰", "single", [IRON]),
    _experiment("blend", "三策略均衡", "blend", [PUT, CALL, IRON]),
    _experiment("trend", "随标的趋势切换", "trend", [PUT, CALL, IRON]),
    _experiment("blend_cost", "均衡 · 对手价", "blend", [PUT, CALL, IRON], True),
    _experiment("trend_cost", "趋势 · 对手价", "trend", [PUT, CALL, IRON], True),
    _experiment("reserve", "现金 · 不计息", "cash", []),
]


# Fresh controls are essential: the original mixed books already carry positions.
GUARD_VARIANTS = [
    original.model_copy(update={
        "variant_id": original.variant_id + ("_safe" if enabled else "_base"),
        "variant_label": original.variant_label + (" · 20%" if enabled else " · 对照"),
        "guard_entries": enabled,
    })
    for original in MIXED_VARIANTS if original.experiment in ("blend", "trend")
    for enabled in (False, True)
]


# Only vary the cost ceiling, keeping the other entry guards identical.
GUARD_VARIANTS += [
    cfg.model_copy(update={
        "variant_id": cfg.variant_id.removesuffix("_safe") + "_cap30",
        "variant_label": cfg.variant_label.removesuffix("20%") + "30%",
        "max_friction_pct": 30.,
    })
    for cfg in GUARD_VARIANTS if cfg.guard_entries and cfg.natural_fill
]


def _diagnostic(fn, source):
    # Optional analysis must not prevent the execution ledger from being published.
    try:
        return fn(source)
    except (ValueError, TypeError, ArithmeticError, IndexError, KeyError) as exc:
        logging.warning("Omitting %s (%s)", fn.__name__, type(exc).__name__)
        return None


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
        "stats": _diagnostic(daily_stats, state.equity_curve),
        "guarded": state.config.guard_entries,
        "max_friction_pct": state.config.max_friction_pct if state.config.guard_entries else None,
        "cooldown_until": state.cooldown_until,
        "blocked_entries": state.blocked_entries,
        "paused_today": state.paused_today,
        "variant_id": vid,
        "variant_label": label,
        "equity": state.total_equity,
        "started_at": state.started_at,
        "snapshot_id": state.snapshot_id,
        "stale": sum(not p.marks_reliable for p in state.open_positions),
        "entry_checks": state.entry_checks,
        "entries_accepted": state.entries_accepted,
        "utilization_pct": state.utilization_pct,
        "risk_pct": round(sum(p.max_loss_dollars for p in state.open_positions) / state.config.initial_capital * 100, 2),
        "spy_return_pct": state.spy_return_pct,
        "return_pct": state.total_return_pct,
        "realized_pnl": state.realized_pnl_cum,
        "unrealized_pnl": state.unrealized_pnl,
        "wins": state.win_count,
        "losses": state.loss_count,
        "win_rate_pct": state.win_rate_pct,
        "max_drawdown_pct": state.max_drawdown_pct,
        "open": len(state.open_positions),
        "holdings": [{"symbol": p.symbol, "strategy": p.strategy, "expiration": p.expiration}
                     for p in state.open_positions],
        "average_net": round(state.realized_pnl_cum / len(closed_real), 2) if closed_real else None,
        "worst_trade": min((p.net_pnl_dollars for p in closed_real), default=None),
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


def _board(directory, variants, window) -> dict[str, Any]:
    # Legacy V1 is shown on its own dashboard, never ranked against fresh books.
    rows: list[dict[str, Any]] = []
    for cfg in variants:
        path = directory / f"{cfg.variant_id}.json"
        if not path.exists():
            continue
        row = _summary_row(path, cfg)
        row["is_live_book"] = False
        rows.append(row)

    eligible = (len(rows) == len(variants)
                and len({(r["started_at"], r["snapshot_id"], r["total_runs"]) for r in rows}) == 1)
    rows.sort(key=lambda r: (not eligible or bool(r["stale"]), -r["return_pct"]))
    for i, r in enumerate(rows, start=1):
        r["rank"] = i if eligible and not r["stale"] else None

    payload = {
        "window": window,
        "generated_at_et": max((r["last_updated_at"] for r in rows), default=None),
        "note": "同日起步 · 共用行情 · 缺价或不同步不排名。现金组不计息，对手价组按买卖盘估算。"
                if eligible else "等待同一轮完整对照数据，暂不排名。",
        "variants": rows,
    }
    return payload


def write_shadow_leaderboard(portfolio=None) -> dict[str, Any]:
    payload = _board(SHADOW_DIR, SHADOW_VARIANTS, "v2")
    payload["mixed"] = _board(SHADOW_DIR / "mixed", MIXED_VARIANTS, "mixed")
    payload["guards"] = _board(SHADOW_DIR / "guards", GUARD_VARIANTS, "guards")
    if portfolio is not None:
        payload["diagnostics"] = _diagnostic(report, portfolio)
    SHADOW_LAB_PATH.parent.mkdir(parents=True, exist_ok=True)
    SHADOW_LAB_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return payload


def run_shadow_lab(
    *,
    allow_new_entries: bool = True,
    market: MarketRound,
    portfolio=None,
) -> dict[str, Any]:
    """Run one cycle for every shadow variant; rewrite leaderboard JSON."""
    SHADOW_DIR.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    books = [(SHADOW_DIR, cfg) for cfg in SHADOW_VARIANTS]
    books.extend((SHADOW_DIR / "mixed", cfg) for cfg in MIXED_VARIANTS)
    books.extend((SHADOW_DIR / "guards", cfg) for cfg in GUARD_VARIANTS)
    for directory, cfg in books:
        path = directory / f"{cfg.variant_id}.json"
        if not path.exists() and not allow_new_entries:
            continue
        state, executed, msg = run_auto_sim_cycle(
            allow_new_entries=allow_new_entries,
            market=market,
            state_path=path,
            config_override=cfg,
            send_alerts=False,
            pos_id_prefix=f"SH-{cfg.variant_id.upper()}",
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

    board = write_shadow_leaderboard(portfolio)
    board["cycle_results"] = results
    SHADOW_LAB_PATH.write_text(
        json.dumps(board, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return board
