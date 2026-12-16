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
        ("PUT", 225.0): (1.70, 1.80, 1.75),
        ("PUT", 220.0): (1.40, 1.50, 1.45),
    }
    marked = _mark_position_to_market(pos, 260.0, chain)
    reason, _ = _check_exit_signal(marked, SimConfig())
    assert marked.marks_reliable and reason == "TAKE_PROFIT_50"


def test_stop_guard_does_not_rewrite_losses_or_skip_dte():
    from datetime import datetime
    from app.sim.market import ET
    clock = datetime(2026, 12, 14, 10, tzinfo=ET)
    p = _bull_put(spot=257, short=210, long=205, credit=49.64, short_mid=1.98, long_mid=1.45)
    p.expiration = "2027-01-15"
    book = {("PUT", 210): (3.4, 3.8, 0), ("PUT", 205): (1.5, 1.7, 0)}
    def mark(spot, quotes=book):
        return _mark_position_to_market(p, spot, quotes, clock=clock)
    assert mark(257).current_close_debit_dollars > 190
    assert _check_exit_signal(mark(257), SimConfig())[0] is None
    assert _check_exit_signal(mark(214), SimConfig())[0] == "STOP_LOSS_2X"
    assert mark(214).current_close_debit_dollars < mark(214).natural_debit
    p.expiration = "2027-01-04"
    assert _check_exit_signal(mark(257), SimConfig())[0] == "DTE_21_EXIT"
    for bad in [(0,0,1.6), (2,1,0), (4,4.1,0), (float("nan"),1,0), (1,3,0)]:
        m = mark(214, {**book, ("PUT",205): bad})
        assert not m.marks_reliable and _check_exit_signal(m, SimConfig())[0] is None
        assert m.net_pnl_dollars == p.net_pnl_dollars
        assert m.legs[0].current_mark == p.legs[0].current_mark


def test_expiry_early_close_and_holiday():
    from datetime import datetime
    from app.sim.market import ET
    from app.sim.auto_trader import is_us_options_market_open
    clock = datetime(2026,12,24,12,tzinfo=ET)
    p = _bull_put(spot=257, short=210, long=205, credit=49.64, short_mid=1.98, long_mid=1.45)
    p.expiration = "2026-12-24"
    assert not _mark_position_to_market(p,257,{},clock=clock,settlement=257).marks_reliable
    end = clock.replace(hour=13)
    assert is_us_options_market_open(end)[:2] == (True, True)
    assert not is_us_options_market_open(clock.replace(day=25))[0]
    assert not _mark_position_to_market(p,257,{},clock=end).marks_reliable
    m = _mark_position_to_market(p,257,{},clock=end,settlement=208)
    assert m.current_close_debit_dollars == 200
    assert _check_exit_signal(m, SimConfig())[0] == "EXPIRED"


def test_shared_shadow_books(tmp_path, monkeypatch):
    from datetime import datetime
    from app.sim import shadow_lab as lab
    from app.sim.market import ET, MarketRound
    monkeypatch.setattr(lab, "SHADOW_DIR", tmp_path/"books")
    monkeypatch.setattr(lab, "SHADOW_LAB_PATH", tmp_path/"board.json")
    clock = datetime(2026,12,14,10,tzinfo=ET)
    m = MarketRound(clock, {"SPY": dict(symbol="SPY",spot_price=700, sma_50=690,
                                        sma_200=670,chains=[],data_source="yfinance_live")})
    rows = lab.run_shadow_lab(market=m)["variants"]
    assert len(rows) == 13 and {r["snapshot_id"] for r in rows} == {clock.isoformat()}
    assert all(r["rank"] and r["equity"] == 10000 for r in rows)
    assert all(not r["executed"] for r in lab.run_shadow_lab(market=m)["cycle_results"])


def test_risk_limits():
    from types import SimpleNamespace
    from app.sim.risk import risk_allows, utilization_limit
    cfg = SimConfig(diversify=True, regime_filter=True, max_trade_risk_pct=2, max_book_risk_pct=10)
    cand = SimpleNamespace(symbol="MSFT", expiration="2027-01-15", max_loss_dollars=150)
    assert risk_allows(cfg,[],cand,200,10000)
    assert not risk_allows(cfg,[],cand,201,10000)
    assert not risk_allows(cfg,[cand],cand,150,10000)
    assert utilization_limit(cfg,dict(spot_price=630,sma_50=650,sma_200=640)) == 0


def test_exit_waits_for_complete_book_across_cycles(tmp_path):
    from datetime import datetime
    from app.sim.market import ET, MarketRound
    from app.sim.auto_trader import load_or_init_sim_state, save_sim_state, run_auto_sim_cycle
    path = tmp_path / "pending.json"
    clock = datetime(2026,12,14,10,tzinfo=ET)
    m = MarketRound(clock, {"SPY":{"spot_price":700}, "AMZN":{"spot_price":214}})
    state = load_or_init_sim_state(path, initial_market=m)
    p = _bull_put(spot=257, short=210, long=205, credit=49.64, short_mid=1.98, long_mid=1.45)
    p.expiration = "2027-01-04"
    state.open_positions = [p]
    save_sim_state(state,path)
    key = ("AMZN",p.expiration)
    m.quotes[key] = ({},clock.isoformat())
    def cycle():
        return run_auto_sim_cycle(market=m,state_path=path,send_alerts=False,allow_new_entries=False)[0]
    first = cycle()
    assert first.open_positions[0].pending_exit == "DTE" and not first.closed_positions
    assert first.equity_curve[-1].quality == "stale"
    m.clock += timedelta(minutes=30)
    m.quotes[key] = ({("PUT",210):(3.4,3.8,0),("PUT",205):(1.5,1.7,0)},m.clock.isoformat())
    second = cycle()
    assert not second.open_positions and second.closed_positions[0].exit_reason == "DTE_21_EXIT"
    assert second.total_equity == 10000 + second.realized_pnl_cum
    assert second.loss_count == 1 and cycle().total_runs == 2


def test_reject_old_synthetic_and_cross_day_snapshots(monkeypatch):
    from datetime import datetime
    from app.sim import market
    now = datetime.now(market.ET)
    good = dict(symbol="SPY",spot_price=700,spot_date=str(now.date()),
                data_source="yfinance_live",received_at=now.isoformat(),chains=[])
    rows = [good, dict(good,symbol="DIA",data_source="demo"),
            dict(good,symbol="QQQ",spot_date="2000-01-01"),
            dict(good,symbol="GLD",received_at=(now-timedelta(minutes=10)).isoformat())]
    monkeypatch.setattr(market,"fetch_batch_snapshots",lambda *a,**kw: rows)
    m = market.MarketRound.capture(SimConfig())
    assert list(m.snapshots) == ["SPY"]
    loads = []
    for _ in range(3):
        m.book("SPY","2027-01-15",lambda *key: loads.append(key) or {})
    assert len(loads) == 1


def test_spy_retry_bypasses_cache_and_keeps_other_quotes(monkeypatch):
    from app.sim import market
    now = market.datetime.now(market.ET)
    good = dict(symbol="SPY", data_source="yfinance_live", spot_price=700, chains=[],
                received_at=now.isoformat(), spot_date=str(now.date()))
    batch = [dict(good, symbol="IWM"), dict(good, spot_date="2000-01-01")]
    monkeypatch.setattr(market, "fetch_batch_snapshots", lambda *a, **kw: batch)
    waits = []
    monkeypatch.setattr(market.time, "sleep", waits.append)
    calls = []
    def fetch(symbol, *a, **kw):
        calls.append((symbol, kw))
        if len(calls) == 1:
            raise TimeoutError()
        return good
    monkeypatch.setattr(market, "fetch_ticker_snapshot", fetch)
    m = market.MarketRound.capture(SimConfig(), spy_retry_delays=(5,15,30))
    assert waits == [5,15]
    assert calls == [("SPY", {"prefer_moomoo": False, "bypass_cache": True})]*2
    assert set(m.snapshots) == {"SPY","IWM"}


def test_spy_outage_still_stops_cloud_cycle(monkeypatch):
    from app.sim import market
    from scripts import run_auto_sim as runner
    import pytest
    import sys
    monkeypatch.setattr(sys, "argv", ["run_auto_sim.py"])
    monkeypatch.setattr(runner, "is_us_options_market_open", lambda: (True,False,"open"))
    monkeypatch.setattr(runner, "run_auto_sim_cycle", lambda **kw: pytest.fail("unexpected ledger write"))
    monkeypatch.setattr(runner, "run_shadow_lab", lambda **kw: pytest.fail("unexpected shadow write"))
    monkeypatch.setattr(market, "fetch_batch_snapshots", lambda *a, **kw: [])
    monkeypatch.setattr(market, "fetch_ticker_snapshot", lambda *a, **kw: {"data_source":"demo"})
    waits = []
    monkeypatch.setattr(market.time, "sleep", waits.append)
    with pytest.raises(RuntimeError, match="SPY"):
        runner.main()
    assert waits == [5,15]
