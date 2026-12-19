"""Research only. Run with uv run --with duckdb python scripts/pullback.py --help."""
import argparse
from collections import Counter
from datetime import date
from pathlib import Path
from typing import NamedTuple
from urllib.request import urlopen
import json
import math

import numpy as np
import pandas as pd
import exchange_calendars as xc

REV = "37f6c456fe1a4775c875673fb8ef907d5cd2fd66"
END = "2025-12-12"
WINDOWS = {"initial": (2008,2016), "validation":(2017,2021), "test":(2022,2025)}
FILTERS = ("always","trend","dip","premium","both")
FEE = 136 # cents, two legs, one contract per leg
START = 1000000


VOL = {"spy":"VIX","qqq":"VXN","iwm":"RVX"}


def collect(folder,symbol):
    (folder/symbol).mkdir(exist_ok=True,parents=True)
    base=f"https://raw.githubusercontent.com/anahatsingh-ui/options-dataset-hist/{REV}/{symbol}"
    urls = {f"{symbol}/{f}.parquet":f"{base}/{f}.parquet" for f in
            ["underlying_prices"]+[f"options_{yr}" for yr in range(2008 if symbol=="spy" else 2011,2026)]}
    urls[VOL[symbol]+".csv"]=f"https://cdn.cboe.com/api/global/us_indices/daily_prices/{VOL[symbol]}_History.csv"
    if symbol=="iwm" and not (folder/"IWM.csv").exists():
        import yfinance as yf
        iwm=yf.Ticker("IWM").history(start="2010-01-01",end="2025-12-13",auto_adjust=False)
        iwm.index=iwm.index.strftime("%Y-%m-%d")
        iwm[["Close","Adj Close"]].to_csv(folder/"IWM.csv")
    for name,url in urls.items():
        path=folder/name
        if not path.exists():
            with urlopen(url,timeout=120) as r:
                tmp=path.with_suffix(".tmp")
                tmp.write_bytes(r.read())
                tmp.replace(path)


def features(df):
    s=df.adjusted_close
    logret=np.log(s).diff()
    rv=logret.rolling(21).std()*math.sqrt(252)*100
    draw=1-s/s.rolling(20).max()
    df=df.copy()
    df["always"]=True
    df["trend"]=s>s.rolling(200).mean()
    df["dip"]=df.trend & draw.between(.02,.08)
    df["premium"]=df.trend & (df.vix-rv>=2)
    df["both"]=df.dip & df.premium
    return df


class Quote(NamedTuple):
    expiry:date
    kind:str
    strike:float
    credit:int  # sell vertical at natural prices, cents per spread
    debit:int   # buy vertical
    delta:float
    liquid:bool

    def key(self):
        return self.expiry,self.kind,self.strike


def load(folder,lo,hi,symbol):
    if symbol!="spy":lo=max(lo,2011)
    import duckdb
    db=duckdb.connect(config={"threads":4,"memory_limit":"1GB"})
    end=min(f"{hi}-12-31",END)
    ix=xc.get_calendar("XNYS",start="2007-01-01",end="2025-12-31").sessions_in_range("2007-01-03",end).tz_localize(None)
    prices=db.read_parquet(str(folder/symbol/"underlying_prices.parquet")).df()
    prices.index=pd.to_datetime(prices.date)
    vix=pd.read_csv(folder/(VOL[symbol]+".csv"),index_col=0)
    vix.index=pd.to_datetime(vix.index,format="%m/%d/%Y")
    prices=prices.reindex(ix[ix.year>=lo-1])
    if symbol=="iwm":
        other=pd.read_csv(folder/"IWM.csv",index_col=0,parse_dates=True).reindex(prices.index)
        if not (prices.close/other.Close-1).abs().lt(.005).all():
            raise ValueError("IWM crosscheck failed")
        prices["adjusted_close"]=other["Adj Close"]
    prices["vix"]=vix.CLOSE
    if not prices[["close","adjusted_close"]].gt(0).all().all():
        raise ValueError("Missing signal inputs")
    df=features(prices).loc[str(lo):]
    df.index=df.index.date
    days=set(df.index)
    snapshots={}
    raw_dates=set()
    for year in range(lo,hi+1):
        db.read_parquet(str(folder/symbol/f"options_{year}.parquet")).create_view("raw",replace=True)
        raw_dates.update(x[0] for x in db.execute("select distinct date::date from raw").fetchall())
        # Unique standard legs only. Discard crossed, empty or ambiguous books.
        sql=f"""
        with legs as (
          select date::date as day, expiration::date as ex, type as k, strike as s,
            round(bid*10000)::int as b,round(ask*10000)::int as a,delta,
            open_interest >= 50 and (ask-bid)*2 <= .18*(ask+bid) as liquid
          from raw
          where expiration::date-date::date between 0 and 45 and symbol='{symbol.upper()}'
            and bid>0 and ask>=bid and bid_size>0 and ask_size>0
            and isfinite(ask) and isfinite(bid)
          qualify count(*) over(partition by day,ex,k,s)=1
        )
        select x.day,x.ex,x.k,x.s,x.b-y.a,x.a-y.b,x.delta,x.liquid and y.liquid
        from legs x join legs y on x.day=y.day and x.ex=y.ex and x.k=y.k
             and y.s=x.s+case when x.k='put' then -2 else 2 end
        where x.a+x.b>y.a+y.b and x.a-y.b between 1 and 20000
        """
        for day,*row in db.execute(sql).fetchall():
            if day in days:
                q=Quote(*row)
                snapshots.setdefault(day,{})[q.key()]=q
    db.close()
    audit=dict(days=len(days),missing_vol=int(df.vix.isna().sum()),missing=sorted(map(str,days-raw_dates)),
               excluded=sorted(map(str,raw_dates-days)),usable=len(snapshots))
    return df,snapshots,audit


def price(q,fee_slip):
    if q.kind=="put":
        return q.credit-fee_slip,q.debit+fee_slip
    return q.debit+fee_slip,q.credit-fee_slip


def admissible(q,cap,slip):
    entry,exit=price(q,slip)
    if not q.liquid or not 0 < entry < 20000 or not 0 < exit < 20000:
        return False
    if q.kind=="put" and exit>=2*entry:
        return False
    return abs(exit-entry)+2*FEE <= entry*cap/100


def pick(book,day,spot,kind,cap,slip,target=.20):
    choices=[]
    for q in book.values():
        dte=(q.expiry-day).days
        if q.kind!=kind or not 28<=dte<=45 or not admissible(q,cap,slip):
            continue
        if kind=="put":
            if q.strike>=spot or q.delta is None or not abs(q.delta+target)<=.05000001:
                continue
            distance=abs(q.delta+target)
        else:
            distance=abs(q.strike-spot)
            if distance>min(2,.01*spot):
                continue
        choices.append(((abs(dte-35),distance,q.debit-q.credit,q.key()),q))
    return min(choices)[1] if choices else None


def pnl(kind,entry,exit,settled=False):
    return (entry-exit if kind=="put" else exit-entry)-FEE*(1 if settled else 2)


def simulate(df,books,kind,signal,cap=30,slip=0,target=.20):
    pending=holding=reason=None
    cooldown=0
    realized=marked=0
    trades=[]
    events=Counter()
    curve=[]
    for i,(day,spot,enabled) in enumerate(df[["close",signal]].itertuples(name=None)):
        book=books.get(day,{})
        if holding:
            q=book.get(holding["key"])
            expiry,_,strike=holding["key"]
            if day>=expiry:
                if day!=expiry:
                    # Pre-2015 standard expirations may be Saturdays.
                    spot_at_expiry=df.iloc[i-1].close
                else:
                    spot_at_expiry=spot
                exit=round(10000*max(0,min(2,(strike-spot_at_expiry)*(1 if kind=="put" else -1))))
                marked=pnl(kind,entry,exit,True)
                reason="settled"
                events["settled"]+=1
            elif not q:
                events["missing_mark"]+=1
                if reason: events["delayed_exit"]+=1
                if (expiry-day).days<=21 and not reason:reason="time"
                curve.append(START+realized+marked)
                continue
            else:
                exit=price(q,slip)[1]
                marked=pnl(kind,entry,exit)
            if reason:
                trades.append(dict(**holding,closed=day,exit=exit,pnl=marked,reason=reason))
                realized+=marked
                if reason=="stop": cooldown=i+3
                holding=reason=None
                marked=0
        if pending:
            key,limit,signal_date=pending
            pending=None
            q=book.get(key)
            if q and admissible(q,cap,slip) and (q.expiry-day).days>21:
                entry,exit=price(q,slip)
                if (entry>=limit if kind=="put" else entry<=limit):
                    holding=dict(key=key,signal=signal_date,opened=day,entry=entry)
                    marked=pnl(kind,entry,exit)
                else: events["limit_miss"]+=1
            else: events["no_fill"]+=1
        if holding:
            if (holding["key"][0]-day).days<=21:reason="time"
            elif (exit>=2*entry if kind=="put" else marked<=-.5*entry):reason="stop"
            elif marked>=.5*(entry-FEE if kind=="put" else entry):reason="profit"
        elif enabled and i>=cooldown and i+1<len(df):
            chosen=pick(book,day,spot,kind,cap,slip,target)
            if chosen:
                limit=price(chosen,slip)[0]+(-200 if kind=="put" else 200)
                pending=chosen.key(),limit,day
                events["orders"]+=1
        curve.append(START+realized+marked)
    path=np.array([START]+curve)
    yearly=pd.Series(curve,index=df.index).groupby([x.year for x in df.index]).last()
    delta=yearly.diff().fillna(yearly.iloc[0]-START)
    gains=[t["pnl"] for t in trades]
    return dict(n=len(trades),open=int(bool(holding)),wins=sum(x>0 for x in gains),
                pnl=round((path[-1]-START)/100,2),realized=realized/100,unrealized=marked/100,
                double_fees=round((path[-1]-START-FEE*(2*(len(trades)+int(bool(holding)))-events["settled"]))/100,2),
                fixed_stress=round((path[-1]-START-200*(2*(len(trades)+int(bool(holding)))-events["settled"]))/100,2),
                dd=round(100*(1-path/np.maximum.accumulate(path)).max(),2),
                average=round(realized/100/len(trades),2) if trades else None,
                without_best=round((delta.sum()-delta.max())/100,2),
                years={str(k):v/100 for k,v in delta.items()},events=dict(events)),trades


def signal_check(df,signal):
    # Non-overlapping, next close through subsequent 10 / 21 sessions.
    p=df.adjusted_close.to_numpy()
    r,v=[],[]
    next_i=0
    for i,ok in enumerate(df[signal]):
        if not ok or i<next_i or i+21>=len(df) or not np.isfinite(df.vix.iloc[i]):
            continue
        r.append(100*(p[i+11]/p[i+1]-1))
        v.append((df.vix.iloc[i]/100)**2 - np.mean(np.diff(np.log(p[i:i+22]))**2)*252)
        next_i=i+22
    return dict(signals=int(df[signal].sum()),n=len(r),avg10=round(float(np.mean(r)),3) if r else None,
                variance_gap=round(float(np.mean(v)),5) if v else None)


def run(folder,stage,symbol):
    df,books,audit=load(folder,*WINDOWS[stage],symbol)
    print(stage,audit,flush=True)
    out=dict(symbol=symbol,start=str(df.index[0]),end=str(df.index[-1]),audit=audit,signals={},rows={},trades={})
    for signal in FILTERS:
        out["signals"][signal]=signal_check(df,signal)
        for name in ["put","call","put35"]:
            kind="call" if name=="call" else "put"
            target=.35 if name=="put35" else .20
            key=name+"_"+signal
            row,ts=simulate(df,books,kind,signal,target=target)
            row["stress"]=simulate(df,books,kind,signal,slip=200,target=target)[0]
            row["tight"]=simulate(df,books,kind,signal,cap=20,target=target)[0]
            out["rows"][key]=row
            out["trades"][key]=ts
            print(key,row["n"],row["pnl"],row["dd"],row["stress"]["pnl"],row["tight"]["pnl"],flush=True)
    return out


if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("--data",type=Path,required=True)
    ap.add_argument("--download",action="store_true")
    ap.add_argument("--symbol",choices=VOL,default="spy")
    ap.add_argument("--stage",choices=WINDOWS,required=True)
    ap.add_argument("--out",type=Path,required=True)
    args=ap.parse_args()
    if args.download:collect(args.data,args.symbol)
    report=run(args.data,args.stage,args.symbol)
    args.out.write_text(json.dumps(report,default=str,ensure_ascii=False,allow_nan=False))
