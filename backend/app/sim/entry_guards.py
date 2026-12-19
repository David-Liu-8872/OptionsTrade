"""Pre-trade checks for the paired paper experiments. Never block exits."""
from datetime import date

from app.sim.market import calendar


def entry_issue(pos, cfg):
    # Compare like-for-like with the engine's gross premium stop. Check the
    # executable-side stress case even in the midpoint experiment.
    if (pos.natural_credit is None or pos.natural_debit is None or pos.natural_credit <= 0
            or pos.natural_debit >= round(pos.natural_credit * cfg.stop_loss_mult, 2)
            or pos.current_close_debit_dollars >= round(pos.gross_credit_dollars * cfg.stop_loss_mult, 2)):
        return "instant_stop"
    # Marked immediately on the SAME snapshot, with both fees already deducted.
    if -pos.net_pnl_dollars > pos.gross_credit_dollars * cfg.max_friction_pct / 100 + 1e-8:
        return "friction"
    return None


def cooldowns(closed, today):
    """Block remainder of stop date plus two (five after repeat) full sessions."""
    latest = {}
    for p in sorted(closed, key=lambda p: p.closed_at or "", reverse=True):
        if not p.closed_at or p.exit_reason == "DATA_QUALITY_VOID":
            continue
        recent = latest.setdefault(p.symbol, [])
        if len(recent) < 2:
            recent.append(p)
    blocked = {}
    for symbol, recent in latest.items():
        if not (recent[0].exit_reason or "").startswith("STOP_LOSS_"):
            continue
        streak = len(recent) == 2 and (recent[1].exit_reason or "").startswith("STOP_LOSS_")
        stop_day = date.fromisoformat(recent[0].closed_at[:10])
        resume = calendar().session_offset(stop_day.isoformat(), 6 if streak else 3).date()
        if today < resume:
            blocked[symbol] = resume.isoformat()
    return blocked


def day_gate(state, today, equity):
    """Latch for the session, even if the book later recovers."""
    if state.risk_session != today:
        state.risk_session = today
        state.day_base = state.total_equity
        state.paused_today = False
    if equity <= round(state.day_base * .98, 2):
        state.paused_today = True
    return state.paused_today
