"""Offline tests for the research-only long-horizon portfolio calculations."""
import numpy as np
import pandas as pd
import pytest

from scripts.research_allocation import ASSETS, RULES, signals, simulate, stats


def fixture():
    days = pd.bdate_range("2007-05-30","2008-07-10")
    df = pd.DataFrame(100.,index=days,columns=ASSETS+["VIX"])
    df["SPY"] = np.linspace(80,100,len(days))
    df["GLD"] = np.linspace(100,80,len(days))
    df["IEF"] = np.linspace(90,100,len(days))
    df["VIX"] = 20.
    return df


def test_no_lookahead_or_leverage():
    df = fixture()
    orders = signals(df)
    first = pd.Timestamp("2008-06-02")
    assert min(orders)==first
    np.testing.assert_allclose(orders[first]["overlay"],[.4,0,.2,.2,.2])
    df.loc[first:, "SPY"] = 10.
    changed = signals(df)
    for name in RULES:
        np.testing.assert_equal(orders[first][name],changed[first][name])
        for weights in changed.values():
            assert weights[name].min() >= 0 and weights[name].sum() == pytest.approx(1)
    assert changed[pd.Timestamp("2008-07-01")]["overlay"][4] == 0


def test_switch_at_close_and_fees():
    df = fixture().loc["2008-06-02":"2008-06-04"]
    df["SPY"] = [100.,110.,70.]
    df["PUT"] = [100.,200.,220.]
    orders = {df.index[0]:{"test":np.eye(5)[0]},df.index[1]:{"test":np.eye(5)[4]}}
    path = simulate(df,orders,"test",bps=5,put_bps=10)
    assert path.iloc[0] == 9995
    assert path.iloc[1] == pytest.approx(9995*1.1*(1-.001-.001))
    assert path.iloc[2] == pytest.approx(path.iloc[1]*1.10)
    assert simulate(df,orders,"test",0,0).iloc[-1] == pytest.approx(12100)


def test_daily_drawdown_captures_intramonth_loss():
    values = pd.Series([9500.,12000.,9000.,13000.],index=pd.bdate_range("2018-01-02",periods=4))
    result = stats(values,10000)
    assert result["dd"] == -25 and result["end"] == 13000
