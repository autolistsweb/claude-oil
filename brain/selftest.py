"""End-to-end check: synthesise bars, run the swarm, confirm decisions,
learning and the clock spider all move. Not a performance test — plumbing only.

    python -I selftest.py
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bardata import Bars
from pictures import PICTURES
from session_spider import SessionSpider, session_labels, utc_hour
from spiders import ROSTER
from swarm import FEATURE_NAMES, N_FEATURES, Swarm

SEED = 20261218


def synth_bars(symbol: str, tf: str, n: int = 4000, start_hour: int = 8) -> Bars:
    rng = random.Random(SEED)
    price = 2650.0 if "XAU" in symbol else 68.0
    step = 0.6 if "XAU" in symbol else 0.05
    times, o, h, l, c, v, s = [], [], [], [], [], [], []

    # bar timestamps in broker time; sessions are evaluated as UTC+0 here
    t = 1_735_689_600  # 2025-01-01 00:00 UTC
    tf_minutes = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60}[tf]

    for k in range(n):
        # random walk with occasional displacement and intraday session drift
        hour = ((t // 3600) % 24)
        drift = {7: 0.35, 8: 0.4, 12: 0.5, 13: 0.5, 14: 0.45, 15: 0.4,
                 0: -0.2, 1: -0.15, 22: -0.1}.get(hour, 0.0) * step
        shock = step * rng.choice([0.2, 0.4, 0.6, 1.4, 2.6, 4.5])
        direction = 1 if rng.random() < 0.5 + drift / (step or 1) * 0.2 else -1

        open_ = price
        close = price + direction * shock
        wick_up = step * rng.random() * 1.6
        wick_dn = step * rng.random() * 1.6
        high = max(open_, close) + wick_up
        low = min(open_, close) - wick_dn

        times.append(t)
        o.append(open_)
        h.append(high)
        l.append(low)
        c.append(close)
        v.append(int(200 + rng.random() * 900 * (1 if 7 <= hour < 21 else 0.4)))
        s.append(20 if 7 <= hour < 21 else 45)

        price = close
        t += tf_minutes * 60

    return Bars(
        symbol=symbol, tf=tf,
        time=np.asarray(times, dtype=np.int64),
        open=np.asarray(o), high=np.asarray(h), low=np.asarray(l), close=np.asarray(c),
        volume=np.asarray(v), spread=np.asarray(s),
    )


def main() -> int:
    print(f"spiders in roster : {len(ROSTER)}")
    print(f"picture specs     : {len(PICTURES)}")
    print(f"features          : {N_FEATURES} {FEATURE_NAMES}")

    assert len(ROSTER) == len(PICTURES), "every spider must own exactly one picture"
    assert {d.spider_id for d in ROSTER} == {p[0] for p in PICTURES}

    swarm = Swarm()
    print(f"swarm instantiated: {len(swarm)}")

    bars = synth_bars("XAUUSD", "M15")
    print(f"synthetic bars    : {len(bars)} ({bars.symbol} {bars.tf})")

    trades = 0
    wins = 0
    net_atr = 0.0
    fired: dict[str, int] = {}
    outcomes: list[tuple[str, float]] = []

    for i in range(30, len(bars)):
        votes = swarm.votes_on(bars, i)
        if not votes:
            continue
        for v in votes:
            fired[v.spider_id] = fired.get(v.spider_id, 0) + 1
        decision = swarm.decide(bars, i, votes)
        if decision is None or decision.net_score < 0.35:
            continue

        # crude settlement on later bars, purely to drive the learning path
        result = None
        for j in range(i + 1, min(i + 40, len(bars))):
            if decision.direction > 0:
                if bars.low[j] <= decision.stop:
                    result = -1.0
                    break
                if bars.high[j] >= decision.target:
                    result = 1.0
                    break
            else:
                if bars.high[j] >= decision.stop:
                    result = -1.0
                    break
                if bars.low[j] <= decision.target:
                    result = 1.0
                    break
        if result is None:
            continue

        swarm.learn(decision, decision.feats, result, lr=0.05)
        pnl = 1.0 if result > 0 else -(abs(decision.stop - decision.entry) / max(abs(decision.target - decision.entry), 1e-9))
        swarm.record_outcome(decision.spider_id, pnl)
        swarm.clock.observe_trade(bars, i, decision.direction, pnl)
        trades += 1
        wins += 1 if result > 0 else 0
        net_atr += pnl
        outcomes.append((decision.spider_id, pnl))

    print(f"simulated trades  : {trades}  hit={wins / trades if trades else 0:.1%}  net={net_atr:+.2f} ATR")
    print(f"spiders that fired: {len(fired)}")
    top = sorted(fired.items(), key=lambda kv: -kv[1])[:10]
    print("  busiest:", ", ".join(f"{k}={v}" for k, v in top))

    assert trades > 0, "swarm produced no decisions — detectors or gate are broken"
    assert len(fired) >= 5, "too few spiders ever fired"

    weights = swarm.to_dict()
    from swarm import PRIOR_WEIGHTS

    changed = sum(
        1
        for d in weights["spiders"].values()
        if any(abs(w - p) > 1e-9 for w, p in zip(d["weights"], PRIOR_WEIGHTS))
    )
    print(f"spiders whose weights moved from priors: {changed} / {len(ROSTER)}")
    assert changed > 0, "learning did not change any weights"

    session_rows = swarm.clock.report_rows()
    print(f"clock spider buckets: {len(session_rows)}")
    for row in session_rows[:8]:
        print(f"  {row['bucket']:24s} trades={row['trades']:3d} net={row['net_atr']:+.2f} lean={row['lean']:+.2f}")
    assert any(r["bucket"].startswith("overlap_") or r["bucket"].startswith("hour_") for r in session_rows)

    # persistence round-trip
    swarm.save(Path(__file__).resolve().parent / "_selftest_weights.json")
    reloaded = Swarm.load_from_disk(Path(__file__).resolve().parent / "_selftest_weights.json")
    a = swarm.to_dict()["spiders"]["P42"]["weights"]
    b = reloaded.to_dict()["spiders"]["P42"]["weights"]
    assert a == b, "weights did not round-trip"
    assert reloaded.clock.report_rows(), "clock state did not round-trip"
    (Path(__file__).resolve().parent / "_selftest_weights.json").unlink()
    print("weights + clock state round-trip: OK")

    print("\nselftest: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
