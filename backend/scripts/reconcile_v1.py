"""One-time valuation migration. Never rewrites fills. Run at repo root with full Git history."""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

PATH = Path("data/sim_portfolio.json")


def revalue(p):
    if p["strategy"] != "bull_put_spread" or not p.get("marks_reliable", True):
        return False
    debit = round(sum((1 if l["action"] == "SELL" else -1) * l["current_mark"]
                      for l in p["legs"]) * 100 * p["contracts"], 2)
    if not 0 < debit <= p["collateral_required"]:
        return False
    net = p["entry_net_credit_dollars"]
    pnl = round(net - debit - p["exit_fee_dollars"], 2)
    p.update(current_close_debit_dollars=debit, net_pnl_dollars=pnl,
             pnl_pct_of_credit=round(100*pnl/net, 1),
             breakeven_price=round(p["short_strike"] - net/(100*p["contracts"]), 2),
             max_loss_dollars=round(p["collateral_required"] - net, 2))
    return True


def versions():
    shas = subprocess.check_output(["git", "rev-list", "--reverse", "HEAD", "--", str(PATH)]).decode().split()
    with subprocess.Popen(["git", "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        for sha in shas:
            proc.stdin.write(f"{sha}:{PATH}\n".encode())
            proc.stdin.flush()
            size = int(proc.stdout.readline().split()[-1])
            state = json.loads(proc.stdout.read(size))
            proc.stdout.read(1)
            yield sha, state
        proc.stdin.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    raw = PATH.read_bytes()
    if raw != subprocess.check_output(["git", "show", f"HEAD:{PATH}"]):
        raise SystemExit("Refusing to overwrite uncommitted ledger")
    state = json.loads(raw)
    if state.get("peak_equity") is not None:
        raise SystemExit("Already migrated")
    base = state["config"]["initial_capital"]
    archived = {"source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"]).decode().strip(),
                "original_equity": state["total_equity"], "original_dd_pct": state["max_drawdown_pct"],
                "method": "Revalue stored leg marks excl. final void IDs. Not a fill replay. Gaps excluded.",
                "observations": []}
    voids = {p["pos_id"] for p in state["closed_positions"] if p["exit_reason"] == "DATA_QUALITY_VOID"}
    history = {}
    for sha, old in versions():
        stamp = old["last_updated_at"]
        if stamp < "2026-11-24 11:23:37" or old["started_at"] != state["started_at"]:
            continue
        positions = [p for p in old["open_positions"] if p["pos_id"] not in voids]
        if not all(revalue(p) for p in positions):
            continue
        realized = round(sum(p["net_pnl_dollars"] for p in old["closed_positions"] if p["pos_id"] not in voids), 2)
        unrealized = round(sum(p["net_pnl_dollars"] for p in positions), 2)
        equity = round(base + realized + unrealized, 2)
        locked = sum(p["collateral_required"] for p in positions)
        history[stamp] = dict(source=sha, old=old["total_equity"], total_equity=equity,
                              unrealized_pnl=unrealized, realized_pnl_cum=realized,
                              collateral_locked=locked, cash_available=round(equity-locked,2),
                              open_positions_count=len(positions))
    peak, worst = base, 0
    for stamp, item in sorted(history.items()):
        peak = max(peak, item["total_equity"])
        item["drawdown_pct"] = round(100*(peak-item["total_equity"])/peak, 2)
        worst = max(worst, item["drawdown_pct"])
        archived["observations"].append({"timestamp":stamp, **item})
    for pt in state["equity_curve"][1:]:
        item = history.get(pt["timestamp"])
        pt["quality"] = "reconstructed" if item else "unknown"
        if item:
            pt.update({k:v for k,v in item.items() if k in pt})
    last = state["equity_curve"][-1]
    if last["quality"] != "reconstructed" or not all(revalue(p) for p in state["open_positions"]):
        raise SystemExit("Latest marks not reconstructable")
    for p in state["open_positions"]:
        p.update(marks_reliable=False, mark_issue="历史双腿重算，待首轮有效盘口")
    for key in ("total_equity", "unrealized_pnl", "cash_available", "collateral_locked"):
        state[key] = last[key]
    eq = state["total_equity"]
    state.update(peak_equity=peak, max_drawdown_pct=worst, total_return_dollars=round(eq-base, 2),
                 total_return_pct=round(100*(eq/base-1), 2), utilization_pct=round(100*state["collateral_locked"]/eq,1))
    assert abs(eq-base-state["realized_pnl_cum"]-sum(p["net_pnl_dollars"] for p in state["open_positions"])) < .001
    state["activity_log"].insert(0, dict(event_type="MARK",symbol="AUDIT",timestamp=state["last_updated_at"],
        summary=f"历史估算重建 · 净值 ${eq:,.2f} · 之前日志保留原口径，未改变成交记录"))
    print("versions",len(history),"gaps",[x["timestamp"] for x in state["equity_curve"] if x.get("quality")=="unknown"],
          "equity",eq,"peak",peak,"drawdown",worst)
    if args.apply:
        for path, obj in [(PATH.with_name("v1_reconciliation.json"), archived), (PATH,state)]:
            path.write_text(json.dumps(obj,ensure_ascii=False,indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
