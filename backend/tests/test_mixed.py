from datetime import datetime
from types import SimpleNamespace

import pytest

from app.sim import mixed, shadow_lab
from app.sim.auto_trader import _mark_position_to_market, _check_exit_signal, run_auto_sim_cycle
from app.sim.market import MarketRound, ET, chain_lookup

CLOCK = datetime(2026, 12, 14, 13, tzinfo=ET)
EXP = "2027-01-15"


def market():
    def row(k, mid):
        return dict(strike=k, bid=mid-.02, ask=mid+.02, iv=.22,
                    open_interest=160, delta=.17 if k > 100 else -.17)
    chain = dict(expiration=EXP, dte=32, puts=[row(94, 1), row(92, .7)],
                 calls=[row(106, 1), row(108, .7)])
    snap = dict(symbol="SPY", name="SPY", sector="ETF", spot_price=100, sma_50=100,
                sma_200=95, data_source="yfinance_live", chains=[chain])
    return MarketRound(CLOCK, {"SPY": snap}, {("SPY", EXP):(chain_lookup(chain), CLOCK.isoformat())})


def open_book(tmp_path, key):
    cfg = next(c for c in shadow_lab.MIXED_VARIANTS if c.variant_id == key)
    state, ok, _ = run_auto_sim_cycle(market=market(), config_override=cfg,
                                      state_path=tmp_path/key, send_alerts=False)
    assert ok and len(state.open_positions) == 1
    return state.open_positions[0]


@pytest.mark.parametrize("key,prices", [
    ("iron", [(90,200),(93,100),(100,0),(107,100),(111,200)]),
    ("call", [(90,0),(106,0),(107,100),(112,200)]),
    ("put", [(90,200),(93,100),(111,0)]),
])
def test_payoffs(tmp_path,key,prices):
    p = open_book(tmp_path,key)
    assert p.collateral_required == 200
    assert p.max_loss_dollars == pytest.approx(200-p.entry_net_credit_dollars)
    if key == "iron":
        assert len(p.legs) == 4 and p.entry_fee_dollars == 2.72
        assert p.breakeven_price == 93.47 and p.upper_breakeven_price == 106.53
    if key == "call":
        assert p.breakeven_price == 106.27
    for spot, expected in prices:
        m = _mark_position_to_market(p,100,{},clock=datetime(2027,1,15,16,tzinfo=ET),settlement=spot)
        assert m.marks_reliable and m.current_close_debit_dollars == expected
        assert m.net_pnl_dollars == pytest.approx(p.entry_net_credit_dollars-expected)


def test_four_leg_atomicity_and_stop(tmp_path):
    p = open_book(tmp_path,"iron")
    lookup = market().quotes["SPY",EXP][0]
    for key in lookup:
        m = _mark_position_to_market(p,100,{k:v for k,v in lookup.items() if k!=key},clock=CLOCK)
        assert not m.marks_reliable and m.net_pnl_dollars == p.net_pnl_dollars
    lookup["CALL",108] = (1.05,1.09,0)
    assert not _mark_position_to_market(p,100,lookup,clock=CLOCK).marks_reliable
    lookup["CALL",106] = (2.05,2.09,0)
    m = _mark_position_to_market(p,100,lookup,clock=CLOCK)
    assert _check_exit_signal(m,shadow_lab.MIXED_VARIANTS[2])[0] == "STOP_LOSS_2X"


def test_cost_and_direction(tmp_path):
    p = open_book(tmp_path,"trend")
    stress = open_book(tmp_path,"trend_cost")
    assert p.strategy == stress.strategy == mixed.IRON
    assert stress.gross_credit_dollars == 52 and stress.current_close_debit_dollars == 68
    assert stress.net_pnl_dollars < p.net_pnl_dollars
    assert mixed.direction(dict(spot_price=100,sma_50=97,sma_200=92)) == mixed.PUT
    assert mixed.direction(dict(spot_price=90,sma_50=95,sma_200=98)) == mixed.CALL
    assert mixed.direction(dict(spot_price=90,sma_50=95,sma_200=91)) is None


def test_blend_balances_and_caps_each_type():
    items = [SimpleNamespace(strategy=k, priority=i, symbol=str(i), expiration=EXP, short_strike=92)
             for i,k in enumerate([mixed.PUT]*4+[mixed.CALL]*4+[mixed.IRON]*4)]
    portfolio = []
    for c in mixed.ordered(items,portfolio,"blend"):
        portfolio.append(c)
    assert [c.strategy for c in portfolio] == [mixed.PUT,mixed.CALL,mixed.IRON]*2


def test_independent_rank_windows(tmp_path,monkeypatch):
    monkeypatch.setattr(shadow_lab,"SHADOW_DIR",tmp_path/"books")
    monkeypatch.setattr(shadow_lab,"SHADOW_LAB_PATH",tmp_path/"board.json")
    m = market()
    m.snapshots["SPY"]["chains"] = []
    board = shadow_lab.run_shadow_lab(market=m)
    assert len(board["mixed"]["variants"]) == 8
    assert {r["snapshot_id"] for r in board["mixed"]["variants"]} == {CLOCK.isoformat()}
    (tmp_path/"books/mixed/put.json").unlink()
    board = shadow_lab.write_shadow_leaderboard()
    assert all(r["rank"] for r in board["variants"])
    assert all(r["rank"] is None for r in board["mixed"]["variants"])


def test_guarded_pair_starts_together_without_preloading(tmp_path,monkeypatch):
    monkeypatch.setattr(shadow_lab,"SHADOW_DIR",tmp_path/"books")
    monkeypatch.setattr(shadow_lab,"SHADOW_LAB_PATH",tmp_path/"board.json")
    m = market()
    monkeypatch.setattr("app.sim.auto_trader.build_candidates_for_ticker",lambda *args,**kwargs: [])
    assert not shadow_lab.run_shadow_lab(market=m,allow_new_entries=False)["guards"]["variants"]
    b = shadow_lab.run_shadow_lab(market=m)
    rows = b["guards"]["variants"]
    assert len(rows) == 10 and all(r["rank"] for r in rows)
    assert {r["snapshot_id"] for r in rows} == {CLOCK.isoformat()}
    assert all(r["open"] == 1 for r in rows if not r["guarded"])
    assert all(r["open"] == 0 and r["blocked_entries"]["friction"] for r in rows if r["guarded"])
    assert len(b["cycle_results"]) == 31


def test_market_calendar_cooldown_and_loss_latch():
    from datetime import date
    from app.sim.entry_guards import cooldowns,day_gate
    def closed(day,code="STOP_LOSS_2X"):
        return SimpleNamespace(symbol="GLD",closed_at=day+" 12:00:00",exit_reason=code)
    history = [closed("2026-12-24"),closed("2026-12-18","TAKE_PROFIT_50")]
    assert cooldowns(history,date(2026,12,29)) == {"GLD":"2026-12-30"}
    assert not cooldowns(history,date(2026,12,30))
    history[1] = closed("2026-12-18")
    assert cooldowns(history,date(2026,12,30)) == {"GLD":"2027-01-05"}
    state = SimpleNamespace(risk_session=None,total_equity=10000.)
    assert not day_gate(state,"2026-12-24",9800.01)
    assert day_gate(state,"2026-12-24",9800)
    assert day_gate(state,"2026-12-24",9990)
    state.total_equity = 9990
    assert not day_gate(state,"2026-12-28",9990)


def test_friction_threshold_and_immediate_stop():
    from app.sim.entry_guards import entry_issue
    cfg = shadow_lab.GUARD_VARIANTS[1]
    pos = SimpleNamespace(natural_credit=19,natural_debit=38,gross_credit_dollars=30,
                          current_close_debit_dollars=31,net_pnl_dollars=-6)
    assert entry_issue(pos,cfg) == "instant_stop"
    pos.natural_debit = 37.99
    assert entry_issue(pos,cfg) is None
    pos.net_pnl_dollars = -6.01
    assert entry_issue(pos,cfg) == "friction"


def test_guarded_trade_and_exit_during_pause(tmp_path):
    from app.sim.auto_trader import save_sim_state
    cfg = next(c for c in shadow_lab.GUARD_VARIANTS if c.variant_id=="blend_cost_safe")
    m = market()
    chain = m.snapshots["SPY"]["chains"][0]
    for leg in chain["puts"]+chain["calls"]:
        leg["bid"] = leg["ask"] = round((leg["bid"]+leg["ask"])/2,2)
    m.quotes["SPY",EXP] = (chain_lookup(chain),CLOCK.isoformat())
    path = tmp_path/"test.json"
    def run():
        return run_auto_sim_cycle(market=m,state_path=path,send_alerts=False,config_override=cfg)[0]
    s = run()
    assert len(s.open_positions)==1
    s.paused_today = True
    save_sim_state(s,path)
    m.clock = CLOCK.replace(minute=30)
    m.quotes["SPY",EXP][0]["PUT",94] = (1.5,1.5,0)
    s = run()
    assert not s.open_positions and s.closed_positions[0].exit_reason=="STOP_LOSS_2X"
    assert s.cooldown_until == {"SPY":"2026-12-17"}


def test_diagnostics_exclude_stale_and_nonconsecutive_days(tmp_path):
    from app.sim.diagnostics import daily_stats,attribution
    def pt(day,v,quality="snapshot",hour=16):
        d = f"2026-12-{day}"
        return SimpleNamespace(date=d,timestamp=f"{d} {hour}:07:00",quality=quality,
                               total_equity=v,spy_benchmark_equity=v)
    pts = [pt(10,100),pt(11,105),pt(14,103),pt(15,106),pt(16,101,"stale"),
           pt(17,110),pt(18,115,hour=12)]
    stats = daily_stats(pts)
    assert stats["n"]==3 and stats["beta"]==1 and stats["alpha"]==0
    assert stats["corr"]==1 and stats["down_days"]==1
    p = open_book(tmp_path,"iron")
    parts = attribution(p)
    assert sum(parts.values()) == pytest.approx(p.net_pnl_dollars)
    assert parts["spot"]==parts["time"]==parts["vol"]==0
    p.legs[0].entry_bid = None
    assert attribution(p) is None


def test_cost_pilot_only_changes_threshold_and_handles_boundary():
    from app.sim.entry_guards import entry_issue
    for mode in ("blend","trend"):
        configs = {c.variant_id:c for c in shadow_lab.GUARD_VARIANTS}
        baseline = configs[mode+"_cost_safe"]
        pilot = configs[mode+"_cost_cap30"]
        excluded = {"variant_label","variant_id","max_friction_pct"}
        assert baseline.model_dump(exclude=excluded) == pilot.model_dump(exclude=excluded)
        assert baseline.max_friction_pct == 20 and pilot.max_friction_pct == 30
        p = SimpleNamespace(natural_credit=30,natural_debit=36.28,gross_credit_dollars=30,
                            current_close_debit_dollars=36.28,net_pnl_dollars=-9)
        assert entry_issue(p, baseline) == "friction"
        assert entry_issue(p, pilot) is None
        p.net_pnl_dollars = -9.01
        assert entry_issue(p, pilot) == "friction"
        p.natural_debit = 60
        assert entry_issue(p, pilot) == "instant_stop"


def test_replay_uses_entry_mark_and_later_floating_pnl(tmp_path):
    from scripts.replay_costs import replay
    cfg = next(c for c in shadow_lab.GUARD_VARIANTS if c.variant_id == "blend_cost_base")
    m = market()
    chain = m.snapshots["SPY"]["chains"][0]
    chain["calls"] = []
    for leg in chain["puts"]:
        leg["bid"] += .01
        leg["ask"] -= .01
    m.quotes["SPY",EXP] = (chain_lookup(chain),CLOCK.isoformat())
    def run():
        return run_auto_sim_cycle(market=m,state_path=tmp_path/"cost",send_alerts=False,config_override=cfg)[0]
    first = run()
    assert len(first.open_positions) == 1
    m.clock = CLOCK.replace(minute=30)
    m.quotes["SPY",EXP][0]["PUT",94] = (1.09,1.11,0)
    second = run()
    states = [first,second]
    assert replay(states,20)["entries"] == 0
    kept = replay(states,30)
    assert kept["entries"] == 1 and kept["closed"] == 0
    assert kept["floating"] == second.open_positions[0].net_pnl_dollars
    assert kept["max_dd_pct"] == pytest.approx(round(-kept["floating"]/100,3))
