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
