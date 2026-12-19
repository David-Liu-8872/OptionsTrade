from __future__ import annotations

from datetime import date, datetime
import json
import math
import os
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests
import yfinance as yf

from app.models import (
    SimActivityEvent,
    SimConfig,
    SimEquityPoint,
    SimPortfolioState,
    SimPosition,
    SimPositionLeg,
)
from app.providers.market_data import fetch_ticker_snapshot
from app.sim.market import MarketRound, session_end, valid_spot
from app.sim import mixed, entry_guards
from app.sim.risk import risk_allows, utilization_limit
from app.quant.bs_pricing import estimate_moomoo_us_option_fee
from app.quant.strategies import build_candidates_for_ticker


US_EASTERN = ZoneInfo("America/New_York")
REPO_ROOT = Path(__file__).resolve().parents[3]
SIM_STATE_PATH = REPO_ROOT / "data" / "sim_portfolio.json"


def now_et() -> datetime:
    return datetime.now(US_EASTERN)


def _now_str() -> str:
    return now_et().strftime("%Y-%m-%d %H:%M:%S")


def _today_et() -> date:
    return now_et().date()


def _today_str() -> str:
    return _today_et().strftime("%Y-%m-%d")


def is_us_options_market_open(
    dt_et: datetime | None = None,
    *,
    allow_closing_settlement: bool = True,
) -> tuple[bool, bool, str]:
    cur = (dt_et or now_et()).astimezone(US_EASTERN)
    end = session_end(cur.date())
    if end is not None:
        minutes = (cur - end).total_seconds() / 60
        if cur.hour * 60 + cur.minute >= 575 and minutes < -1:
            return True, False, "盘中"
        if allow_closing_settlement and 0 <= minutes <= 35:
            return True, True, "收盘估值"
    return False, False, f"非交易窗口 {cur:%Y-%m-%d %H:%M} ET"


def load_or_init_sim_state(
    state_path: Path = SIM_STATE_PATH,
    *,
    default_config: SimConfig | None = None,
    initial_market: MarketRound | None = None,
) -> SimPortfolioState:
    if state_path.exists():
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        return SimPortfolioState(**raw)

    cfg = default_config or SimConfig()
    if initial_market:
        spy_spot = initial_market.snapshots["SPY"]["spot_price"]
        clock = initial_market.clock
    else:
        snap = fetch_ticker_snapshot("SPY", prefer_moomoo=False)
        if snap["data_source"] != "yfinance_live":
            raise ValueError("No SPY quote")
        spy_spot, clock = snap["spot_price"], now_et()
    if not valid_spot(spy_spot):
        raise ValueError("No SPY quote")
    now_s = clock.strftime("%Y-%m-%d %H:%M:%S")
    today_s = now_s[:10]
    init_pt = SimEquityPoint(
        timestamp=now_s,
        date=today_s,
        total_equity=cfg.initial_capital,
        cash_available=cfg.initial_capital,
        collateral_locked=0.0,
        realized_pnl_cum=0.0,
        unrealized_pnl=0.0,
        spy_benchmark_equity=cfg.initial_capital,
        drawdown_pct=0.0,
        open_positions_count=0,
    )
    state = SimPortfolioState(
        started_at=now_s,
        last_updated_at=now_s,
        days_running=1,
        total_runs=0,
        spy_entry_spot=spy_spot,
        spy_current_spot=spy_spot,
        config=cfg,
        total_equity=cfg.initial_capital,
        total_return_dollars=0.0,
        total_return_pct=0.0,
        spy_return_pct=0.0,
        cash_available=cfg.initial_capital,
        collateral_locked=0.0,
        utilization_pct=0.0,
        realized_pnl_cum=0.0,
        unrealized_pnl=0.0,
        win_count=0,
        loss_count=0,
        win_rate_pct=0.0,
        max_drawdown_pct=0.0,
        open_positions=[],
        closed_positions=[],
        equity_curve=[init_pt],
        activity_log=[
            SimActivityEvent(
                timestamp=now_s,
                event_type="INIT",
                symbol="PORTFOLIO",
                summary=f"初始化 30 天全自动模拟账户 (美东时间 ET)，起始本金 ${cfg.initial_capital:,.0f}，基准 SPY 入场价 ${spy_spot:.2f}",
            )
        ],
    )
    save_sim_state(state, state_path)
    return state


def save_sim_state(state: SimPortfolioState, state_path: Path = SIM_STATE_PATH) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    temp = state_path.with_suffix(".tmp")
    temp.write_text(
        json.dumps(state.model_dump(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temp.replace(state_path)


def _fetch_live_chain_lookup(symbol: str, expiration: str) -> dict[tuple[str, float], tuple[float, float, float]]:
    """Return {(option_type, strike): (bid, ask, lastPrice)} from live yfinance option chain."""
    lookup: dict[tuple[str, float], tuple[float, float, float]] = {}
    try:
        tk = yf.Ticker(symbol)
        if expiration not in (tk.options or []):
            return lookup
        oc = tk.option_chain(expiration)
        for opt_type, df in (("PUT", oc.puts), ("CALL", oc.calls)):
            if df is None or df.empty:
                continue
            for _, r in df.iterrows():
                strike = round(float(r["strike"]), 2)
                bid = float(r.get("bid") or 0.0)
                ask = float(r.get("ask") or 0.0)
                last_p = float(r.get("lastPrice") or 0.0)
                if math.isnan(bid):
                    bid = 0.0
                if math.isnan(ask):
                    ask = 0.0
                if math.isnan(last_p):
                    last_p = 0.0
                lookup[(opt_type, strike)] = (bid, ask, last_p)
    except Exception:
        pass
    return lookup


def _mark_position_to_market(
    pos: SimPosition,
    spot_price: float,
    chain_lookup: dict[tuple[str, float], tuple[float, float, float]],
    *,
    clock: datetime | None = None,
    received_at: str | None = None,
    natural_fill: bool = False,
    settlement: float | None = None,
) -> SimPosition:
    clock = clock or now_et()
    expiry = date.fromisoformat(pos.expiration)
    dte = max(0, (expiry - clock.date()).days)
    end = session_end(expiry) if not dte else None
    expired = not dte and (clock.date() > expiry or (end is not None and clock >= end))
    stamp = clock.strftime("%Y-%m-%d %H:%M:%S")
    legs = [leg.model_copy(update={"bid": None, "ask": None}) for leg in pos.legs]
    result = pos.model_copy(update={
        "legs": legs, "current_dte": dte, "received_at": received_at,
        "quote_source": "expiry_close" if expired else "yfinance_live",
        "marks_reliable": False, "natural_debit": None,
    })

    def unavailable(reason):
        # Keep the entire previous pair, never blend a new leg with an old one.
        result.mark_issue = reason
        return result

    if expired:
        if not valid_spot(settlement):
            result.pending_exit = "EXPIRED"
            return unavailable("等待到期日收盘价")
        spot_price = settlement
    if not valid_spot(spot_price):
        return unavailable("缺少当日标的行情")
    result.current_spot = round(spot_price, 2)
    prices, mids, natural = [], [], []
    issue = None
    for leg in legs:
        sign = 1 if leg.action == "SELL" else -1
        if expired:
            mark = max(0, leg.strike - spot_price) if leg.option_type == "PUT" else max(0, spot_price - leg.strike)
            prices.append(mark)
            mids.append(sign * mark)
            natural.append(sign * mark)
            continue
        bid, ask, _ = chain_lookup.get((leg.option_type, round(leg.strike, 2)), (0, 0, 0))
        if not (math.isfinite(bid) and math.isfinite(ask)):
            issue = "无效价格"
            continue
        leg.bid, leg.ask = bid, ask
        if bid <= 0 or ask < bid:
            issue = "缺少有效双边报价"
            continue
        mid = (bid + ask) / 2
        if (ask - bid) / mid > 0.35:
            issue = "单腿点差超过35%"
        mids.append(sign * mid)
        natural.append(ask if sign == 1 else -bid)
        prices.append((ask if sign == 1 else bid) if natural_fill else mid + sign * min(.05, .20 * (ask - bid)))
    if issue:
        return unavailable(issue)
    units = 100 * pos.contracts
    if pos.strategy in mixed.LABELS:
        width = abs(pos.short_strike - pos.long_strike)
        if pos.strategy == mixed.IRON and not expired:
            if any(not 0 < sum(mids[i:i+2]) < width for i in (0, 2)):
                return unavailable("铁鹰单侧价差倒挂或超宽")
        if not expired and not (0 < sum(mids) < width):
            return unavailable("组合倒挂或超过价差宽度")
        if not expired and sum(natural) > width + 1e-8:
            return unavailable("组合对手价超过价差宽度")
    for leg, price in zip(legs, prices):
        leg.current_mark = round(price, 2)
    debit = round(sum((1 if l.action == "SELL" else -1) * l.current_mark for l in legs) * units, 2)
    if debit < 0 or (not expired and debit == 0 and pos.strategy in mixed.LABELS):
        for l, old in zip(legs, pos.legs):
            l.current_mark = old.current_mark
        return unavailable("组合价格不可确认")
    fee = 0.0 if expired else estimate_moomoo_us_option_fee(len(legs), pos.contracts)
    stock = (spot_price - pos.spot_at_entry) * units if pos.strategy == "covered_call" else 0.0
    pnl = round(pos.entry_net_credit_dollars - debit - fee + stock, 2)
    return result.model_copy(update={
        "current_close_debit_dollars": debit, "exit_fee_dollars": fee,
        "natural_debit": round(sum(natural) * units, 2),
        "net_pnl_dollars": pnl, "pnl_pct_of_credit": round(100 * pnl / max(pos.entry_net_credit_dollars, .01), 1),
        "marks_reliable": True, "mark_issue": None, "last_valid_at": stamp,
    })


def _entry_credit_looks_corrupt(pos: SimPosition) -> bool:
    """Detect absurd entry credits that came from dirty quotes (e.g. 91% of spread width)."""
    if pos.strategy != "bull_put_spread" or not pos.long_strike:
        return False
    width = abs(pos.short_strike - pos.long_strike)
    if width <= 0:
        return False
    max_dollars = width * 100.0
    # Align with entry guard (≤35% of width): anything richer is almost always quote garbage
    if pos.entry_net_credit_dollars > max_dollars * 0.35:
        return True
    # Tiny credits (<6% of width) are hypersensitive to 2x stops / noise — treat as bad entry
    if pos.entry_net_credit_dollars < max_dollars * 0.06:
        return True
    if pos.legs and len(pos.legs) >= 2:
        short = next((l for l in pos.legs if l.action == "SELL"), None)
        long = next((l for l in pos.legs if l.action == "BUY"), None)
        if short and long and short.entry_mid <= long.entry_mid:
            return True
    return False


def _check_exit_signal(pos: SimPosition, cfg: SimConfig) -> tuple[str | None, str | None]:
    if not pos.marks_reliable:
        return None, None
    if pos.quote_source == "expiry_close":
        return "EXPIRED", "到期日收盘价模拟结算"
    # An invalid entry is a review item, never erase an existing position or its P&L.
    if pos.current_dte <= cfg.dte_exit_threshold:
        return f"DTE_{cfg.dte_exit_threshold}_EXIT", f"剩余 {pos.current_dte} 天，时间离场"
    if pos.current_close_debit_dollars >= pos.gross_credit_dollars * cfg.stop_loss_mult:
        if cfg.experiment == "legacy" and pos.strategy == "bull_put_spread" and pos.current_spot >= pos.short_strike * 1.03:
            return None, None
        return f"STOP_LOSS_{cfg.stop_loss_mult:g}X", f"买回成本达到 {cfg.stop_loss_mult:g} 倍权利金"
    if (pos.pnl_pct_of_credit >= cfg.take_profit_pct
            and pos.current_close_debit_dollars > max(2.0, pos.entry_net_credit_dollars * .02)):
        return f"TAKE_PROFIT_{cfg.take_profit_pct:g}", f"达到 {cfg.take_profit_pct:g}% 止盈目标"
    return None, None


def _compact_equity_curve(curve: list[SimEquityPoint], new_pt: SimEquityPoint) -> list[SimEquityPoint]:
    """
    Keep:
      - Point 0 (Initial $10,000 baseline)
      - For past dates (< new_pt.date): keep only the final closing snapshot of each date
      - For today (== new_pt.date): keep intraday 30-min snapshots (deduping identical timestamps)
    """
    if not curve:
        return [new_pt]

    baseline = curve[0]
    past_by_date: dict[str, SimEquityPoint] = {}
    today_pts: list[SimEquityPoint] = []

    for pt in curve[1:]:
        if pt.date < new_pt.date:
            past_by_date[pt.date] = pt
        elif pt.date == new_pt.date:
            if pt.timestamp[:16] != new_pt.timestamp[:16]:
                today_pts.append(pt)

    today_pts.append(new_pt)
    if len(today_pts) > 15:
        today_pts = today_pts[-15:]

    past_sorted = [past_by_date[d] for d in sorted(past_by_date.keys())]
    return [baseline] + past_sorted + today_pts


def _send_notifications_if_configured(state: SimPortfolioState, new_events: list[SimActivityEvent]) -> None:
    webhook_url = os.environ.get("SIM_WEBHOOK_URL", "").strip()
    bark_url = os.environ.get("BARK_URL", "").strip()
    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    if not webhook_url and not bark_url and not (tg_token and tg_chat):
        return

    trade_events = [e for e in new_events if e.event_type in ("OPEN", "CLOSE")]
    only_trades = os.environ.get("NOTIFY_ONLY_TRADES", "false").lower() == "true"
    if only_trades and not trade_events and not any(e.summary.startswith("风险提示") for e in new_events):
        return

    title = f"期权模拟净值 ${state.total_equity:,.2f} ({state.total_return_pct:+.2f}%)"
    event_lines = "\n".join(f"• [{e.event_type}] {e.symbol}: {e.summary}" for e in new_events[:6])
    text = (
        f"📊 Moomoo 美股期权自动模拟 ({state.last_updated_at} ET)\n"
        f"账户净值: ${state.total_equity:,.2f} ({state.total_return_pct:+.2f}% | 同期 SPY {state.spy_return_pct:+.2f}%)\n"
        f"在途: {len(state.open_positions)} 笔 | 胜率: {state.win_rate_pct:.1f}% ({state.win_count}胜/{state.loss_count}负)\n"
        f"动态:\n{event_lines or '• 盘中 30 分钟常规盯市完成'}"
    )

    if bark_url:
        try:
            endpoint = bark_url.rstrip("/")
            requests.post(
                endpoint,
                json={
                    "title": title,
                    "body": text,
                    "group": "OptionsTrade",
                    "url": "https://david-liu-8872.github.io/OptionsTrade/",
                },
                timeout=6,
            )
        except Exception:
            pass

    if webhook_url:
        try:
            payload: dict[str, Any] = {"text": text, "content": text, "msg_type": "text"}
            if "feishu" in webhook_url or "larksuite" in webhook_url:
                payload = {"msg_type": "text", "content": {"text": text}}
            requests.post(webhook_url, json=payload, timeout=6)
        except Exception:
            pass

    if tg_token and tg_chat:
        try:
            requests.post(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                json={"chat_id": tg_chat, "text": text},
                timeout=6,
            )
        except Exception:
            pass


def run_auto_sim_cycle(
    *,
    allow_new_entries: bool = True,
    state_path: Path = SIM_STATE_PATH,
    config_override: SimConfig | None = None,
    send_alerts: bool = True,
    pos_id_prefix: str = "SIM",
    market: MarketRound | None = None,
) -> tuple[SimPortfolioState, bool, str]:
    """
    Execute one autonomous paper-trading cycle in US Eastern Time.
    Returns (state, executed, status_message).
    """
    cfg = config_override or (load_or_init_sim_state(state_path).config if state_path.exists() else SimConfig())
    opened, closing, msg = is_us_options_market_open(market.clock if market else None)
    if not opened:
        # Even a manual request cannot trade or manufacture a closing print off-session.
        return load_or_init_sim_state(state_path, default_config=cfg), False, msg
    market = market or MarketRound.capture(cfg)
    clock = market.clock
    opened, closing, msg = is_us_options_market_open(clock)
    spy = market.snapshots.get("SPY")
    if not opened or not spy:
        if not state_path.exists():
            raise RuntimeError("Missing current SPY benchmark")
        return load_or_init_sim_state(state_path), False, msg if not opened else "SPY 当日行情不可用"
    state = load_or_init_sim_state(state_path, default_config=cfg, initial_market=market)
    if config_override is not None and state.config != config_override:
        raise ValueError("Shadow configuration changed. Start a new experiment window.")
    now_s = clock.strftime("%Y-%m-%d %H:%M:%S")
    today_s = now_s[:10]
    if closing and state.last_close_date == today_s:
        return state, False, "收盘估值已记录"
    if state.total_runs and state.last_updated_at >= now_s:
        return state, False, "重复或过时的快照"
    state.snapshot_id = clock.isoformat()
    state.missing_symbols = sorted(set(cfg.watchlist) - market.snapshots.keys())
    if closing:
        state.last_close_date = today_s
    allow_new_entries = allow_new_entries and not closing
    cycle_events: list[SimActivityEvent] = []
    still_open: list[SimPosition] = []
    for pos in state.open_positions:
        snap = market.snapshots.get(pos.symbol)
        expiry = date.fromisoformat(pos.expiration)
        expired = expiry < clock.date() or (expiry == clock.date() and closing)
        lookup, received = ({}, None) if expired or not snap else market.book(
            pos.symbol, pos.expiration, _fetch_live_chain_lookup)
        settlement = market.settlement(pos.symbol, pos.expiration) if expired else None
        marked = _mark_position_to_market(
            pos, snap["spot_price"] if snap else 0, lookup, clock=clock, received_at=received,
            natural_fill=cfg.natural_fill, settlement=settlement,
        )
        reason_code, reason_label = _check_exit_signal(marked, cfg)
        if closing and reason_code != "EXPIRED":
            reason_code = None
        if not reason_code:
            if marked.current_dte <= cfg.dte_exit_threshold:
                marked.pending_exit = "EXPIRED" if expired else "DTE"
            elif not marked.marks_reliable:
                marked.pending_exit = "REVIEW"
            elif marked.current_close_debit_dollars >= marked.gross_credit_dollars * cfg.stop_loss_mult:
                marked.pending_exit = "OTM_STOP_REVIEW"
            else:
                marked.pending_exit = None
            if marked.pending_exit or marked.mark_issue:
                issue = marked.mark_issue or ("待下一交易时段退出" if closing else "买回成本越线，仍处于虚值保护区")
                cycle_events.append(SimActivityEvent(timestamp=now_s, event_type="MARK",
                    symbol=pos.symbol, summary=f"风险提示 · {issue} · {marked.pending_exit}"))
            still_open.append(marked)
            continue
        marked.status = "CLOSED"
        marked.pending_exit = None
        marked.closed_at = now_s
        marked.exit_reason, marked.exit_reason_label = reason_code, reason_label
        state.closed_positions.insert(0, marked)
        cycle_events.append(SimActivityEvent(
            timestamp=now_s, event_type="CLOSE", symbol=marked.symbol,
            summary=f"模拟平仓 {marked.strategy_label} · {reason_label} · 净盈亏 ${marked.net_pnl_dollars:+.2f}",
            pnl_dollars=marked.net_pnl_dollars,
        ))

    valid = [p for p in state.closed_positions if p.exit_reason != "DATA_QUALITY_VOID"]
    state.win_count = sum(p.net_pnl_dollars > 0 for p in valid)
    state.loss_count = sum(p.net_pnl_dollars < 0 for p in valid)
    state.realized_pnl_cum = round(sum(p.net_pnl_dollars for p in valid), 2)
    state.open_positions = still_open

    # 2. Scan & open new non-overlapping top candidates
    open_symbols = {p.symbol for p in state.open_positions}
    current_collateral = sum(p.collateral_required for p in state.open_positions)
    prelim_equity = cfg.initial_capital + state.realized_pnl_cum + sum(p.net_pnl_dollars for p in state.open_positions)
    max_allowed_collateral = prelim_equity * utilization_limit(cfg, spy) / 100

    if cfg.guard_entries:
        state.cooldown_until = entry_guards.cooldowns(valid, clock.date())
        if entry_guards.day_gate(state, today_s, prelim_equity):
            allow_new_entries = False

    if (allow_new_entries and len(state.open_positions) < cfg.max_open_positions
            and all(p.marks_reliable for p in still_open)):
        closed_now = {e.symbol for e in cycle_events if e.event_type == "CLOSE"}
        snapshots = [market.snapshots[sym] for sym in cfg.watchlist if sym in market.snapshots
                     and sym not in open_symbols and sym not in closed_now]
        allowed = set(cfg.allowed_strategies)
        all_cands = []
        for snap in snapshots:
            if not snap.get("sector") or not snap.get("chains"):
                continue
            if (cfg.exclude_earnings and "ETF" not in snap["sector"]
                    and (snap.get("days_to_earnings") is None or snap["days_to_earnings"] < 0)):
                continue
            if cfg.experiment != "legacy":
                all_cands.extend(mixed.candidates(snap, cfg))
                continue
            cands = build_candidates_for_ticker(
                snap,
                strategy_filter=cfg.strategy_filter,
                max_capital=cfg.max_collateral_per_trade,
                min_dte=cfg.entry_min_dte,
                max_dte=cfg.entry_max_dte,
                risk_level=cfg.risk_level,
                spread_width=cfg.spread_width,
                exclude_earnings=cfg.exclude_earnings,
                only_uptrend=cfg.only_uptrend,
            )
            for c in cands:
                if c.strategy in allowed and c.safety.score_total >= cfg.min_safety_score:
                    all_cands.append(c)

        research = cfg.experiment != "legacy"
        if research:
            ranked = mixed.ordered(all_cands, state.open_positions, cfg.experiment)
        else:
            ranked = sorted(all_cands, key=lambda c: (
                c.safety.score_total * .72 + min(c.return_on_risk_pct, 25.) * .28), reverse=True)

        for cand in ranked:
            if len(state.open_positions) >= cfg.max_open_positions:
                break
            if cand.symbol in open_symbols:
                continue
            if current_collateral + cand.collateral_required > max_allowed_collateral:
                continue

            state.entry_checks += 1
            if cfg.guard_entries and cand.symbol in state.cooldown_until:
                state.blocked_entries["cooldown"] = state.blocked_entries.get("cooldown", 0) + 1
                continue
            key = (cand.symbol, cand.expiration)
            quotes, received = market.quotes.get(key, ({}, None))
            if not quotes or any((l.option_type, l.strike) not in quotes for l in cand.legs):
                continue
            natural_credit = round(100 * sum(l.bid if l.action == "SELL" else -l.ask for l in cand.legs), 2)
            if natural_credit <= 0:
                continue
            realistic_gross = natural_credit if cfg.natural_fill else round(cand.gross_credit_dollars - (len(cand.legs) if research else 2), 2)
            if research:
                # A midpoint less the slippage allowance cannot be worse than crossing the book.
                realistic_gross = max(realistic_gross, natural_credit)
            realistic_net_credit = round(realistic_gross - cand.moomoo_fee_dollars, 2)
            if research and (cand.collateral_required > cfg.max_collateral_per_trade
                             or realistic_net_credit < .06 * cand.collateral_required):
                continue
            risk = round(cand.collateral_required - realistic_net_credit, 2)
            if realistic_net_credit <= 10 or risk <= 0 or not risk_allows(
                    cfg, state.open_positions, cand, risk, prelim_equity):
                continue

            sim_legs = [
                SimPositionLeg(
                    action=l.action,
                    option_type=l.option_type,
                    strike=l.strike,
                    entry_mid=l.mid, entry_bid=l.bid, entry_ask=l.ask, entry_oi=l.open_interest,
                    current_mark=l.mid,
                    iv_at_entry=l.iv,
                    moomoo_code=l.moomoo_code,
                )
                for l in cand.legs
            ]
            exit_fee_est = estimate_moomoo_us_option_fee(len(sim_legs), 1)
            new_pos = SimPosition(
                pos_id=f"{pos_id_prefix}-{clock.strftime('%y%m%d%H%M%S')}-{cand.symbol}-{cand.short_strike:g}",
                status="OPEN",
                opened_at=now_s,
                symbol=cand.symbol,
                name=cand.name,
                strategy=cand.strategy,
                strategy_label=cand.strategy_label,
                expiration=cand.expiration,
                dte_at_entry=cand.dte,
                current_dte=cand.dte,
                contracts=1,
                short_strike=cand.short_strike,
                long_strike=cand.long_strike,
                legs=sim_legs,
                spot_at_entry=cand.spot_price,
                current_spot=cand.spot_price,
                breakeven_price=round(cand.short_strike + (1 if cand.strategy == mixed.CALL else -1)
                                      * realistic_net_credit / 100, 2),
                upper_breakeven_price=(round(cand.legs[2].strike + realistic_net_credit / 100, 2)
                                       if cand.strategy == mixed.IRON else None),
                safety_score_at_entry=None if research else cand.safety.score_total,
                safety_grade_at_entry="未评级" if research else cand.safety.grade,
                pop_at_entry=None if research else cand.pop_pct,
                gross_credit_dollars=realistic_gross,
                entry_fee_dollars=cand.moomoo_fee_dollars,
                entry_net_credit_dollars=realistic_net_credit,
                collateral_required=cand.collateral_required,
                max_loss_dollars=risk,
                current_close_debit_dollars=realistic_gross,
                exit_fee_dollars=exit_fee_est,
                net_pnl_dollars=0, pnl_pct_of_credit=0,
                entry_received_at=received, entry_source=cand.data_source, natural_credit=natural_credit,
            )
            new_pos = _mark_position_to_market(new_pos, cand.spot_price, quotes,
                clock=clock, received_at=received, natural_fill=cfg.natural_fill)
            if not new_pos.marks_reliable or _entry_credit_looks_corrupt(new_pos):
                continue

            if cfg.guard_entries:
                issue = entry_guards.entry_issue(new_pos, cfg)
                if issue is None and prelim_equity + new_pos.net_pnl_dollars <= round(state.day_base * .98, 2):
                    issue = "day_limit"
                if issue:
                    state.blocked_entries[issue] = state.blocked_entries.get(issue, 0) + 1
                    continue
            if research:
                projected = prelim_equity + new_pos.net_pnl_dollars
                if not risk_allows(cfg, state.open_positions, cand, risk, projected):
                    continue
                prelim_equity = projected
            state.entries_accepted += 1
            state.open_positions.append(new_pos)
            open_symbols.add(cand.symbol)
            current_collateral += cand.collateral_required

            strikes = " / ".join(f"{l.action} {l.strike:g}{l.option_type[0]}" for l in cand.legs)
            cycle_events.append(
                SimActivityEvent(
                    timestamp=now_s,
                    event_type="OPEN",
                    symbol=cand.symbol,
                    summary=(
                        f"自动建仓 {cand.strategy_label} ({cand.expiration}, {cand.dte}DTE) · "
                        f"{strikes} · "
                        f"净收权利金 +${realistic_net_credit:.2f} (担保 ${cand.collateral_required:,.0f})"
                    ),
                )
            )

    # 3. Recompute Portfolio Metrics & Equity Curve
    spy_now = spy["spot_price"]
    state.spy_current_spot = round(spy_now, 2)
    spy_bench_eq = round(cfg.initial_capital * (spy_now / max(state.spy_entry_spot, 1.0)), 2)

    collateral_locked = round(sum(p.collateral_required for p in state.open_positions), 2)
    unrealized_pnl = round(sum(p.net_pnl_dollars for p in state.open_positions), 2)
    total_equity = round(cfg.initial_capital + state.realized_pnl_cum + unrealized_pnl, 2)
    cash_available = round(max(0.0, total_equity - collateral_locked), 2)

    total_closed = state.win_count + state.loss_count
    win_rate = round((state.win_count / total_closed) * 100.0, 1) if total_closed > 0 else 0.0

    complete = all(p.marks_reliable for p in state.open_positions)
    peak_eq = state.peak_equity or cfg.initial_capital
    if complete:
        peak_eq = max(peak_eq, total_equity)
    state.peak_equity = peak_eq
    current_dd_pct = round(max(0, peak_eq - total_equity) / peak_eq * 100, 2)
    max_dd = max(state.max_drawdown_pct, current_dd_pct) if complete else state.max_drawdown_pct
    effective_ts = now_s
    eq_point = SimEquityPoint(
        quality="snapshot" if complete else "stale",
        session_close_et=session_end(clock.date()).isoformat() if closing else None,
        timestamp=effective_ts,
        date=today_s,
        total_equity=total_equity,
        cash_available=cash_available,
        collateral_locked=collateral_locked,
        realized_pnl_cum=state.realized_pnl_cum,
        unrealized_pnl=unrealized_pnl,
        spy_benchmark_equity=spy_bench_eq,
        drawdown_pct=current_dd_pct,
        open_positions_count=len(state.open_positions),
    )

    state.equity_curve = _compact_equity_curve(state.equity_curve, eq_point)

    if not cycle_events:
        mark_label = (
            "盘后估值"
            if closing
            else "盘中报价快照"
        )
        mark_ev = SimActivityEvent(
            timestamp=effective_ts,
            event_type="MARK",
            symbol="PORTFOLIO",
            summary=f"{mark_label}：在途 {len(state.open_positions)} 笔，浮动盈亏 ${unrealized_pnl:+.2f}，总净值 ${total_equity:,.2f}",
        )
        if (
            state.activity_log
            and state.activity_log[0].event_type == "MARK"
            and state.activity_log[0].timestamp[:16] == effective_ts[:16]
        ):
            state.activity_log[0] = mark_ev
        else:
            state.activity_log = ([mark_ev] + state.activity_log)[:120]
    else:
        state.activity_log = (cycle_events + state.activity_log)[:120]

    started_dt = datetime.strptime(state.started_at[:10], "%Y-%m-%d").date()
    state.days_running = max(1, (clock.date() - started_dt).days + 1)
    state.last_updated_at = effective_ts
    state.total_runs += 1
    state.total_equity = total_equity
    state.total_return_dollars = round(total_equity - cfg.initial_capital, 2)
    state.total_return_pct = round(((total_equity - cfg.initial_capital) / cfg.initial_capital) * 100.0, 2)
    state.spy_return_pct = round(((spy_now - state.spy_entry_spot) / max(state.spy_entry_spot, 1.0)) * 100.0, 2)
    state.cash_available = cash_available
    state.collateral_locked = collateral_locked
    state.utilization_pct = round((collateral_locked / max(total_equity, 1.0)) * 100.0, 1)
    state.unrealized_pnl = unrealized_pnl
    state.win_rate_pct = win_rate
    state.max_drawdown_pct = max_dd

    save_sim_state(state, state_path)
    if send_alerts:
        _send_notifications_if_configured(state, cycle_events)
    return state, True, "OK"


def reset_sim_portfolio(state_path: Path = SIM_STATE_PATH) -> SimPortfolioState:
    replacement = state_path.with_suffix(".reset")
    replacement.unlink(missing_ok=True)
    state = load_or_init_sim_state(replacement)
    replacement.replace(state_path)
    return state
