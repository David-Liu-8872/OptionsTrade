"""Replay subsets of recorded paper fills, without backfilling missing alternatives."""
import argparse
import json
from datetime import date
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.models import SimPortfolioState
from app.sim.entry_guards import cooldowns, day_gate, entry_issue

ROOT = Path(__file__).resolve().parents[2]
BOOKS = ("mixed/blend_cost", "mixed/trend_cost", "mixed/blend", "mixed/trend", "natural", "control")


def history(book, rev):
    path = f"data/sim_shadows/v2/{book}.json"
    ids = subprocess.check_output(["git","rev-list","--reverse",rev,"--",path], cwd=ROOT, text=True)
    states = []
    with subprocess.Popen(["git","cat-file","--batch"],cwd=ROOT,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as git:
        for sha in ids.splitlines():
            git.stdin.write(f"{sha}:{path}\n".encode())
            git.stdin.flush()
            size = int(git.stdout.readline().split()[-1])
            state = SimPortfolioState.model_validate_json(git.stdout.read(size))
            git.stdout.read(1)
            if not state.total_runs or (states and states[-1].snapshot_id == state.snapshot_id):
                continue
            if state.total_runs != len(states)+1:
                raise ValueError(f"Incomplete history for {book}")
            states.append(state)
        git.stdin.close()
    if not states:
        raise ValueError(f"No history for {book}")
    return states


def replay(states, cap=None, *, stop=True, limits=True):
    capital = states[0].config.initial_capital
    equity = peak = capital
    worst = 0
    gate = SimpleNamespace(total_equity=capital, risk_session=None)
    kept = set()
    observed = set()
    stale = 0
    for s in states:
        stamp = s.last_updated_at
        closed = [p for p in s.closed_positions if p.pos_id in kept]
        realized = sum(p.net_pnl_dollars for p in closed)
        live = [p for p in s.open_positions if p.pos_id in kept]
        equity = capital + realized + sum(p.net_pnl_dollars for p in live)
        blocked = cooldowns(closed, date.fromisoformat(stamp[:10])) if limits else {}
        paused = limits and day_gate(gate, stamp[:10], equity)
        for p in s.open_positions:
            if p.pos_id in observed:
                continue
            if p.opened_at != stamp or not p.marks_reliable:
                raise ValueError("Missing entry snapshot")
            observed.add(p.pos_id)
            if paused or p.symbol in blocked:
                continue
            issue = entry_issue(p, s.config.model_copy(update={"max_friction_pct": cap or 100}))
            if stop and issue == "instant_stop":
                continue
            if cap is not None and issue == "friction":
                continue
            projected = equity + p.net_pnl_dollars
            if limits and projected <= round(gate.day_base*.98,2):
                continue
            equity = projected
            kept.add(p.pos_id)
        gate.total_equity = equity
        if any(not p.marks_reliable for p in live):
            stale += 1
        else:
            peak = max(peak,equity)
            worst = max(worst,100*(1-equity/peak))
        if not limits and not stop and cap is None and abs(s.total_equity-equity) > .001:
            raise ValueError(f"Control mismatch at {stamp}")
    if len(observed) != states[-1].entries_accepted:
        raise ValueError("Missing fills")
    return dict(entries=len(kept), closed=len(closed), realized=round(realized,2),
                floating=round(equity-capital-realized,2), pnl=round(equity-capital,2),
                max_dd_pct=round(worst,3), stale=stale)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rev",default="HEAD")
    ap.add_argument("--output",type=Path)
    args = ap.parse_args()
    rev = subprocess.check_output(["git","rev-parse","--verify",args.rev+"^{commit}"],cwd=ROOT,text=True).strip()
    report = dict(source=rev,books={})
    for book in BOOKS:
        states = history(book, rev)
        rows = dict(original=replay(states,stop=False,limits=False),
                    instant_only=replay(states,limits=False), no_cap=replay(states))
        for cap in (15,20,25,30,35,40,50,60):
            rows[str(cap)]=replay(states,cap)
        report["books"][book]=dict(start=states[0].last_updated_at,end=states[-1].last_updated_at,
                                    samples=len(states),rows=rows)
        print(book, 'entries / pnl / drawdown %')
        for k,v in rows.items():
            print(k,v['entries'],v['pnl'],v['max_dd_pct'])
    if args.output:
        args.output.write_text(json.dumps(report,indent=2)+"\n")


if __name__ == "__main__":
    main()
