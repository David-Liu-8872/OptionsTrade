from datetime import date
import numpy as np
import pandas as pd
from scripts.pullback import Quote, features, simulate, pnl, pick, price, admissible


def run(pairs,kind="put"):
    days = pd.bdate_range("2021-01-04", periods=len(pairs)).date
    frame = pd.DataFrame({"close":100.,"signal":[True]+[False]*(len(days)-1)},index=days)
    book = {}
    for day,pair in zip(days,pairs):
        if pair:
            q=Quote(date(2021,2,8),kind,95 if kind=="put" else 100,*pair,-.20,True)
            book[day]={q.key():q}
    return simulate(frame,book,kind,"signal")


def test_contract_units_and_roundtrip():
    # Put 114 bid 1.63, Put 112 ask 1.22, bought back later for 0.37.
    assert pnl("put",4100,3700)==128
    assert pnl("call",4100,3700)==-672
    assert pnl("put",4100,0,True)==3964
    assert pnl("put",4100,20000,True)==-16036


def test_signals_and_exits_use_next_close():
    row,trades=run([(4100,4500),(4000,4400),(8000,8500),None,(9000,9400)])
    t,=trades
    assert t["entry"]==4000 and t["exit"]==9400 and t["reason"]=="stop"
    assert row["events"]["delayed_exit"]==1
    assert row["pnl"]==-56.72 and row["fixed_stress"]==-60.72
    assert row["double_fees"]==-59.44


def test_debit_profit_and_late_gap():
    row,trades=run([(9000,9400),(9100,9500),(15100,15500),(13600,14000)],"call")
    assert trades[0]["reason"]=="profit" and row["pnl"]==38.28


def test_bad_price_and_missing_entry_cancel_order():
    for bad in [(3700,4000),None]:
        row,trades=run([(4100,4500),bad,(4100,4500)])
        assert not trades and row["open"]==0 and row["pnl"]==0


def test_entry_constraints_and_open_pnl():
    q=Quote(date(2021,2,8),"put",95,4000,4600,-.2,True)
    assert admissible(q,30,0) and not admissible(q,20,0)
    assert price(q,200)==(3800,4800)
    assert pick({q.key():q},date(2021,1,4),100,"put",30,0)==q
    row,trades=run([(4000,4600),(4000,4600)])
    assert row["pnl"]==-8.72 and not trades and row["open"]==1


def test_future_prices_cannot_change_signal():
    frame=pd.DataFrame(dict(adjusted_close=np.linspace(100,150,260),vix=30.))
    frame.loc[240,"adjusted_close"]=140
    before=features(frame)
    frame.loc[241:,"adjusted_close"]=1
    after=features(frame)
    assert before.loc[240,"both"]
    pd.testing.assert_series_equal(before.both[:241],after.both[:241])
