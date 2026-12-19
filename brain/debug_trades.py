"""Diagnostic: replay the first few simulated trades bar-by-bar to find why the
settlement never reaches a target. Run:  python -I debug_trades.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np

from bardata import load_bars
from features import atr
from run_swarm import DEFAULTS, OpenTrade, settle
from swarm import Swarm


def main() -> int:
    bars = load_bars("XAUUSD", "H1")
    if bars is None:
        print("no data")
        return 1
    print(f"{bars.symbol} {bars.tf} bars={len(bars)}")

    swarm = Swarm()
    cfg = dict(DEFAULTS)
    shown = 0

    for i in range(30, len(bars) - 60):
        votes = swarm.votes_on(bars, i)
        if not votes:
            continue
        decision = swarm.decide(bars, i, votes)
        if decision is None or decision.net_score < cfg["min_net_score"]:
            continue

        a = atr(bars, i, 14)
        offset = decision.entry - bars.close[i]
        print(f"\n--- trade {shown + 1} at bar {i} spider {decision.spider_id} {decision.pattern} dir={decision.direction}")
        print(f"    ATR={a:.3f}  close={bars.close[i]:.2f}")
        print(f"    entry={decision.entry:.2f} (offset {offset:+.3f} = {offset / a:+.2f} ATR)")
        print(f"    stop ={decision.stop:.2f}  target={decision.target:.2f}")
        print(f"    stop dist={abs(decision.entry - decision.stop) / a:.2f} ATR  target dist={abs(decision.target - decision.entry) / a:.2f} ATR")

        trade = OpenTrade(
            direction=decision.direction,
            entry=decision.entry,
            stop=decision.stop,
            target=decision.target,
            opened_bar=i,
            spider_id=decision.spider_id,
            pattern=decision.pattern,
            entry_bar_offset=1 if decision.entry != bars.close[i] else 0,
            voters=decision.voters,
            feats=decision.feats,
            session_labels=decision.session_labels,
        )

        outcome = None
        for j in range(i + 1, min(i + 41, len(bars))):
            res, abandoned = settle(trade, bars, j, cfg)
            o, h, l, c = bars.open[j], bars.high[j], bars.low[j], bars.close[j]
            moved_up = (h - bars.close[i]) / a
            moved_dn = (bars.close[i] - l) / a
            tag = ""
            if abandoned:
                outcome = "ABANDONED"
                tag = " <- abandoned"
            elif res is not None:
                outcome = f"{'TARGET' if res > 0 else 'STOP'} pnl={res:+.3f}"
                tag = f" <- closed {outcome}"
            if j <= i + 8 or res is not None or abandoned:
                print(f"      bar+{j - i}: O={o:.2f} H={h:.2f} L={l:.2f} C={c:.2f}  +{moved_up:.2f}/-{moved_dn:.2f} ATR{tag}")
            if outcome is not None:
                break

        print(f"    => {outcome}")
        shown += 1
        if shown >= 6:
            break

    # distribution of outcomes if we keep going
    stops = targets = abandoned = open_at_end = 0
    for k in range(30, len(bars) - 60):
        votes = swarm.votes_on(bars, k)
        if not votes:
            continue
        decision = swarm.decide(bars, k, votes)
        if decision is None or decision.net_score < cfg["min_net_score"]:
            continue
        trade = OpenTrade(
            decision.direction, decision.entry, decision.stop, decision.target, k,
            decision.spider_id, decision.pattern,
            1 if decision.entry != bars.close[k] else 0, decision.voters, decision.feats, [],
        )
        done = False
        for j in range(k + 1, min(k + 41, len(bars))):
            res, ab = settle(trade, bars, j, cfg)
            if ab:
                abandoned += 1
                done = True
                break
            if res is not None:
                if res > 0:
                    targets += 1
                else:
                    stops += 1
                done = True
                break
        if not done:
            open_at_end += 1

    total = stops + targets + abandoned + open_at_end
    print(f"\noutcomes over {total} attempts: stops={stops} targets={targets} abandoned={abandoned} still_open={open_at_end}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
