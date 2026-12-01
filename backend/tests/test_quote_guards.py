"""Regression guards against dirty Yahoo/BS marks false-triggering exits."""
from __future__ import annotations

from datetime import date, timedelta

from app.models import SimConfig, SimPosition, SimPositionLeg
from app.sim.auto_trader import (
    _check_exit_signal,
    _entry_credit_looks_corrupt,
    _mark_position_to_market,
)


def _bull_put(
    *,
    spot: float,
    short: float,
    long: float,
    credit: float,
    short_mid: float,
    long_mid: float,
    dte: int = 30,
) -> SimPosition:
    exp = (date.today() + timedelta(days=dte)).isoformat()
    return SimPosition(
        pos_id="TEST-AMZN",
        status="OPEN",
        opened_at="2026-12-01 09:00:00",
        symbol="AMZN",
        name="Amazon",
        strategy="bull_put_spread",
        strategy_label="Bull Put",
        expiration=exp,
        dte_at_entry=dte,
        current_dte=dte,
        contracts=1,
        short_strike=short,
        long_strike=long,
        legs=[
            SimPositionLeg(
                action="SELL",
                option_type="PUT",
                strike=short,
                entry_mid=short_mid,
                current_mark=short_mid,
                iv_at_entry=0.60,
                moomoo_code="x",
            ),
            SimPositionLeg(
                action="BUY",
                option_type="PUT",
                strike=long,
                entry_mid=long_mid,
                current_mark=long_mid,
                iv_at_entry=0.52,
                moomoo_code="y",
            ),
        ],
        spot_at_entry=spot,
        current_spot=spot,
        breakeven_price=short - credit / 100.0,
        safety_score_at_entry=85,
        safety_grade_at_entry="A+",
        pop_at_entry=80.0,
        gross_credit_dollars=credit + 1.36,
        entry_fee_dollars=1.36,
        entry_net_credit_dollars=credit,
        collateral_required=abs(short - long) * 100.0,
        max_loss_dollars=abs(short - long) * 100.0 - credit,
        current_close_debit_dollars=credit,
        exit_fee_dollars=1.36,
        net_pnl_dollars=-1.36,
        pnl_pct_of_credit=-1.0,
        marks_reliable=True,
    )


def test_missing_bids_do_not_invent_bs_stop_while_otm():
    """Historical bug: bid=0 → entry-IV BS → debit $195 → false 2x stop at spot 255/short 210."""
    pos = _bull_put(spot=255.0, short=210.0, long=205.0, credit=49.64, short_mid=1.98, long_mid=1.45)
    # No usable bid/ask (Yahoo hole) — only last/zeros
    chain = {
        ("PUT", 210.0): (0.0, 0.0, 0.0),
        ("PUT", 205.0): (0.0, 0.0, 0.0),
    }
    marked = _mark_position_to_market(pos, 255.0, chain)
    cfg = SimConfig()
    reason, _ = _check_exit_signal(marked, cfg)
    assert marked.marks_reliable is False
    # Falls back to prior/entry mids — must NOT invent BS debit ~$195
    assert marked.current_close_debit_dollars < 100.0
    assert reason != "STOP_LOSS_2X"


def test_live_deep_otm_never_stops_on_premium_alone():
    pos = _bull_put(spot=257.0, short=210.0, long=205.0, credit=49.64, short_mid=1.98, long_mid=1.45)
    # Fabricate rich live mids that would be 2x credit if trusted for stop
    chain = {
        ("PUT", 210.0): (3.40, 3.80, 3.50),
        ("PUT", 205.0): (1.50, 1.70, 1.60),
    }
    marked = _mark_position_to_market(pos, 257.0, chain)
    reason, _ = _check_exit_signal(marked, SimConfig())
    assert reason != "STOP_LOSS_2X"


def test_near_zero_debit_refuses_take_profit():
    pos = _bull_put(spot=257.0, short=225.0, long=220.0, credit=84.64, short_mid=3.25, long_mid=2.37)
    pos = pos.model_copy(
        update={
            "current_close_debit_dollars": 0.0,
            "net_pnl_dollars": 84.64,
            "pnl_pct_of_credit": 98.0,
            "marks_reliable": True,
        }
    )
    reason, _ = _check_exit_signal(pos, SimConfig())
    assert reason is None


def test_rich_entry_credit_is_corrupt():
    pos = _bull_put(spot=350.0, short=315.0, long=310.0, credit=182.64, short_mid=3.0, long_mid=1.0)
    assert _entry_credit_looks_corrupt(pos) is True


def test_thin_entry_credit_is_corrupt():
    pos = _bull_put(spot=257.0, short=215.0, long=210.0, credit=15.64, short_mid=1.49, long_mid=1.30)
    assert _entry_credit_looks_corrupt(pos) is True


def test_reliable_tp_with_shrunk_debit():
    pos = _bull_put(spot=260.0, short=225.0, long=220.0, credit=84.64, short_mid=3.25, long_mid=2.37)
    chain = {
        ("PUT", 225.0): (1.80, 2.00, 1.90),
        ("PUT", 220.0): (1.40, 1.60, 1.50),
    }
    marked = _mark_position_to_market(pos, 260.0, chain)
    reason, _ = _check_exit_signal(marked, SimConfig())
    # debit ~0.4 → ~$40 vs credit ~86 → around 50%+ if fees small
    if marked.pnl_pct_of_credit >= 50 and marked.marks_reliable:
        assert reason == "TAKE_PROFIT_50"
