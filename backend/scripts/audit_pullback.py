"""Reprice closed trades from individual raw legs and export dashboard aggregates."""
import argparse
import json
from pathlib import Path

import duckdb
import pandas as pd


def audit(folder, results, symbol):
    db = duckdb.connect(config={"threads": 4})
    base = folder / symbol
    db.read_parquet(str(base / "options_*.parquet")).create_view("chain")
    db.read_parquet(str(base / "underlying_prices.parquet")).create_view("spots")
    batches = {}
    legs = set()
    for stage in ("initial", "validation", "test"):
        data = json.loads((results / f"res-{symbol}-{stage}.json").read_text())
        assert data["symbol"] == symbol
        batches[stage] = data
        for trades in data["trades"].values():
            for t in trades:
                expiry, kind, strike = t["key"]
                for day in (t["opened"], t["closed"]):
                    if day == t["closed"] and t["reason"] == "settled":
                        continue
                    for k in (strike, strike + (-2 if kind == "put" else 2)):
                        legs.add((day, expiry, kind, k))
    db.register("requests", pd.DataFrame(sorted(legs), columns=["dt", "ex", "k", "s"]))
    quotes = {}
    for dt, ex, k, s, bid, ask in db.execute("""
        select r.*, round(bid*10000), round(ask*10000)
        from chain c join requests r on c.date::date=r.dt::date and
        c.expiration::date=r.ex::date and c.type=r.k and c.strike=r.s
        where symbol=? and bid>0 and ask>=bid and bid_size>0 and ask_size>0
    """, [symbol.upper()]).fetchall():
        key = dt, ex, k, s
        assert key not in quotes
        quotes[key] = int(bid), int(ask)
    assert quotes.keys() == legs
    spots = dict(db.execute("select date::date::varchar,close from spots").fetchall())
    db.close()
    count = 0
    for data in batches.values():
        for name, trades in data.pop("trades").items():
            row = data["rows"][name]
            fees = crossing = gross = 0
            for t in trades:
                expiry, kind, strike = t["key"]
                direction = 1 if kind == "put" else -1
                assert t["signal"] < t["opened"] < t["closed"]
                net = 0
                for side, day, field in [(direction, t["opened"], "entry"),
                                         (-direction, t["closed"], "exit")]:
                    if field == "exit" and t["reason"] == "settled":
                        assert day >= expiry
                        spot = spots[max(d for d in spots if d <= expiry)]
                        amount = round(min(2, max(0, direction*(strike-spot))) * 10000)
                        assert amount == t[field]
                        net += side * amount
                        gross += side * amount
                        continue
                    flow = 0
                    for sign, k in [(side, strike), (-side, strike-2*direction)]:
                        bid, ask = quotes[day, expiry, kind, k]
                        flow += sign * (bid if sign > 0 else ask)
                        gross += sign * (bid + ask) / 2
                        crossing += (ask - bid) / 2
                        fees += 68
                    assert flow == side * t[field]
                    net += flow - 136
                assert net == t["pnl"]
            assert len(trades) == row["n"]
            assert gross-crossing-fees == round(row["realized"]*100)
            count += len(trades)
            row.update(mid=gross/100, crossing=crossing/100, fees=fees/100,
                       delayed=row["events"].get("delayed_exit", 0),
                       settled=row["events"].get("settled", 0),
                       tight=row["tight"]["pnl"], stress=row["stress"]["pnl"])
            del row["events"], row["years"]
    print(symbol, count, "closed trades across overlapping runs")
    return batches


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("data", "results", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    report = {s: audit(args.data, args.results, s) for s in ("spy", "qqq", "iwm")}
    args.out.write_text(json.dumps(report, allow_nan=False, indent=2) + "\n")
