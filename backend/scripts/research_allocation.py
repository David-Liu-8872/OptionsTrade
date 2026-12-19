"""Offline monthly allocation study. No orders, broker connection, or ledger writes."""
import argparse
import hashlib
import json
from pathlib import Path
from urllib.request import urlopen

import numpy as np
import pandas as pd

ASSETS = ["SPY","GLD","IEF","BIL","PUT"]
START = "2008-06-01"
END = "2026-12-18"
HIST_END = "2025-12-31"
SPLIT = "2018-01-01"
RULES = ("spy", "static", "trend", "overlay", "put", "selective", "bills", "sixty", "vol", "vol_put", "half", "thirty")


def collect(folder):
    import yfinance as yf
    folder.mkdir(parents=True,exist_ok=True)
    for sym in ASSETS[:4]:
        data = yf.Ticker(sym).history(start="2007-05-30",end="2026-12-19",auto_adjust=True)
        if data.empty:
            raise ValueError(sym)
        data.index = data.index.strftime("%Y-%m-%d")
        data[["Close"]].to_csv(folder/f"{sym}.csv")
    for sym in ["PUT","VIX"]:
        url = f"https://cdn.cboe.com/api/global/us_indices/daily_prices/{sym}_History.csv"
        with urlopen(url,timeout=30) as res:
            (folder/f"{sym}.csv").write_bytes(res.read())


def load(folder):
    cols = {}
    for sym in ASSETS+["VIX"]:
        raw = pd.read_csv(folder/f"{sym}.csv",index_col=0)
        raw.index = pd.to_datetime(raw.index,format="%m/%d/%Y" if sym in ("PUT","VIX") else "%Y-%m-%d")
        if not raw.index.is_unique:
            raise ValueError("Duplicate dates: "+sym)
        cols[sym] = raw[{"PUT":"PUT","VIX":"CLOSE"}.get(sym,"Close")]
    df = pd.DataFrame(cols).sort_index().loc["2007-05-30":END]
    # VIX also has observations on some US stock holidays.
    import exchange_calendars as xc
    sessions = xc.get_calendar("XNYS", start="2007-05-01",end=END).sessions_in_range("2007-05-30",END)
    df = df.reindex(sessions.tz_localize(None))
    if df.index[-1] != pd.Timestamp(END) or not np.isfinite(df.values).all() or (df <= 0).any().any():
        print(df[df.isna().any(axis=1)].head())
        raise ValueError("Incomplete or invalid prices")
    return df


def signals(df):
    # A new month is observable at execution. Only data through the prior close feed the signal.
    monthly = df.groupby(df.index.to_period("M")).last()
    trailing = monthly/monthly.shift(12)-1
    rv = np.log(df.SPY).diff().rolling(21).std()*np.sqrt(252)*100
    basket = df[ASSETS[:3]].pct_change() @ np.array([.6,.2,.2])
    basket_vol = basket.rolling(63).std()*np.sqrt(252)
    out = {}
    for i in range(1,len(df)):
        today, prev = df.index[i], df.index[i-1]
        if today < pd.Timestamp(START) or today.month == prev.month:
            continue
        r = trailing.loc[prev.to_period("M")]
        if r.isna().any() or not np.isfinite(rv.iloc[i-1]):
            raise ValueError("Signal missing")
        w = np.array([.6,.2,.2,0.,0.])
        trend = w.copy()
        for j,sym in enumerate(ASSETS[:3]):
            if r[sym] <= r.BIL:
                trend[3] += trend[j]
                trend[j] = 0.
        sell = trend[0] > 0 and df.VIX.iloc[i-1] > rv.iloc[i-1]
        overlay = trend.copy()
        if sell:
            overlay[0] -= .2
            overlay[4] = .2
        # Exploratory second pass. Same scale for the ETF and option proxy
        # so the marginal contribution of substituting PUT can be compared.
        scale = min(1., .10/max(float(basket_vol.iloc[i-1]),1e-9))
        scaled = w*scale
        scaled[3] = 1-scale
        scaled_put = scaled.copy()
        if df.VIX.iloc[i-1] > rv.iloc[i-1]:
            scaled_put[0] -= .2*scale
            scaled_put[4] = .2*scale
        out[today] = dict(half=np.array([.3,.1,.1,.5,0]),thirty=np.array([.3,0,0,.7,0]),
                          sixty=np.array([.6,0,0,.4,0]),vol=scaled,vol_put=scaled_put,trend=trend,static=w,overlay=overlay,spy=np.eye(5)[0],
                          selective=np.eye(5)[4 if sell else 3],put=np.eye(5)[4],bills=np.eye(5)[3])
    return out


def simulate(df, orders, rule, bps=5, put_bps=10):
    prices = df[ASSETS].loc[START:]
    pos = np.zeros(5)
    initial = 10000.
    result = []
    prior = None
    for day,price in zip(prices.index,prices.values):
        if prior is not None:
            pos *= price/prior
        if day in orders:
            target = orders[day][rule]
            if not np.isclose(target.sum(),1) or min(target)<0:
                raise ValueError("Invalid weight")
            value = pos.sum() if prior is not None else initial
            turnover = abs(value*target-pos).sum()
            # One-way charge per purchase/sale. Additional monthly option roll allowance.
            cost = (turnover*bps + value*target[4]*put_bps)/10000
            pos = (value-cost)*target
        if pos.sum() <= 0:
            raise ValueError("No initial order")
        prior = price
        result.append(pos.sum())
    return pd.Series(result,index=prices.index)


def stats(values,base):
    path = np.r_[base,values.values]
    rets = path[1:]/path[:-1]-1
    years = ((values.index[-1]-values.index[0]).days+1)/365.2425
    return dict(cagr=round(100*((path[-1]/base)**(1/years)-1),2),
                dd=round(100*(path/np.maximum.accumulate(path)-1).min(),2),
                vol=round(100*rets.std(ddof=1)*np.sqrt(252),2),
                end=round(10000*path[-1]/base,2))


def study(df):
    orders = signals(df)
    result = {"last_order":str(max(orders).date()), "start":START,"end":END,"split":SPLIT,"sessions":len(df.loc[START:]),
              "months":len(orders),"signal_months":sum(int(o["overlay"][4]>0) for o in orders.values()),
              "hash":hashlib.sha256(df.round(6).to_csv().encode()).hexdigest(),"rows":{}}
    for rule in RULES:
        v = simulate(df,orders,rule)
        pre = v[v.index < SPLIT]
        stress = simulate(df,orders,rule,bps=15,put_bps=30)
        annual = v.groupby(v.index.year).last()
        yearly = (annual/annual.shift(1,fill_value=10000)-1)*100
        recent = stats(v.loc["2026":],v.loc[HIST_END])
        recent["ret"] = round(100*(v.iloc[-1]/v.loc[HIST_END]-1),2)
        history = v.loc[:HIST_END]
        row = dict(full=stats(v.loc[:HIST_END],10000), early=stats(pre,10000),
                   late=stats(v.loc[SPLIT:HIST_END],pre.iloc[-1]),
                   stress=stats(stress.loc[SPLIT:HIST_END],stress[stress.index<SPLIT].iloc[-1]),
                   ytd=recent,
                   monthly={str(k):round(val,2) for k,val in v.groupby(v.index.to_period("M")).last().items()},
                   last_weights=dict(zip(ASSETS,orders[max(orders)][rule].round(5).tolist())),
                   annual={str(k):round(val,2) for k,val in yearly.items()})
        result["rows"][rule]=row
        print(rule,*(f"{row[w]['cagr']}% / {row[w]['dd']}%" for w in ['full','early','late','stress']))
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--data",type=Path,required=True)
    parser.add_argument("--download",action="store_true")
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    if args.download:
        collect(args.data)
    result=study(load(args.data))
    args.output.write_text(json.dumps(result,indent=2)+"\n")
