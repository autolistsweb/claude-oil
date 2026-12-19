"""Walk-forward swarm run: trains online on the first 60% of bars, reports on
the last 40% out-of-sample. Simulates fills from bar OHLC — a limit entry only
fills if the later bar actually traded through it.

    python -I run_swarm.py                      # every dataset in data/
    python -I run_swarm.py --symbol XAUUSD --tf M15
    python -I run_swarm.py --save-weights

Demo-only by construction: no live orders anywhere in this file.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np

from bardata import TF_MINUTES, available_datasets, load_bars
from spiders import BULL, BEAR
from swarm import FEATURE_NAMES, N_FEATURES, Swarm, spider_features

DOCS = Path(__file__).resolve().parent.parent / "docs"
RESULTS = Path(__file__).resolve().parent.parent / "data"


@dataclass
class OpenTrade:
    direction: int
    entry: float
    stop: float
    target: float
    opened_bar: int
    spider_id: str
    pattern: str
    entry_bar_offset: int
    voters: list[str]
    feats: dict[str, np.ndarray]
    session_labels: list[str]
    filled: bool = False


@dataclass
class RunStats:
    symbol: str
    tf: str
    bars: int
    trades: int
    wins: int
    net_atr: float
    max_drawdown_atr: float
    gross_win_atr: float
    gross_loss_atr: float
    skipped: dict[str, int]

    def hit_rate(self) -> float:
        return self.wins / self.trades if self.trades else 0.0

    def expectancy_atr(self) -> float:
        return self.net_atr / self.trades if self.trades else 0.0


def simulate(swarm: Swarm, bars, start: int, end: int, cfg: dict) -> RunStats:
    equity_atr = 0.0
    peak = 0.0
    max_dd = 0.0
    trades = 0
    wins = 0
    gross_win = 0.0
    gross_loss = 0.0
    skipped: dict[str, int] = {}
    open_trade: OpenTrade | None = None
    day_key = None
    day_pnl = 0.0
    halt = False

    for i in range(start, end):
        if open_trade is not None:
            closed, abandoned = settle(open_trade, bars, i, cfg)
            if abandoned:
                open_trade = None          # limit never filled: no trade, nothing learned
            elif closed is not None:
                equity_atr += closed
                peak = max(peak, equity_atr)
                max_dd = max(max_dd, peak - equity_atr)
                gross_win += closed if closed > 0 else 0.0
                gross_loss += closed if closed < 0 else 0.0
                day_pnl += closed
                trades += 1
                wins += 1 if closed > 0 else 0
                learn_from(swarm, bars, open_trade, closed, cfg)
                open_trade = None
            else:
                continue  # still open: no new entries while a position is open

        stamp = int(bars.time[i])
        key = stamp // 86_400
        if key != day_key:
            day_key, day_pnl = key, 0.0
            halt = False

        if halt:
            skipped["daily_brake"] = skipped.get("daily_brake", 0) + 1
            continue
        if day_pnl <= -cfg["daily_brake_atr"]:
            halt = True
            skipped["daily_brake"] = skipped.get("daily_brake", 0) + 1
            continue

        votes = swarm.votes_on(bars, i)
        if not votes:
            continue
        decision = swarm.decide(bars, i, votes)
        if decision is None:
            skipped["below_threshold"] = skipped.get("below_threshold", 0) + 1
            continue
        if decision.net_score < cfg["min_net_score"]:
            skipped["below_threshold"] = skipped.get("below_threshold", 0) + 1
            continue

        open_trade = OpenTrade(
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

    # close any still-open trade at the last bar so stats are honest
    if open_trade is not None:
        closed = _pnl_atr(open_trade, bars.close[end - 1], "timeout")
        equity_atr += closed
        peak = max(peak, equity_atr)
        max_dd = max(max_dd, peak - equity_atr)
        gross_win += closed if closed > 0 else 0.0
        gross_loss += closed if closed < 0 else 0.0
        trades += 1
        wins += 1 if closed > 0 else 0
        learn_from(swarm, bars, open_trade, closed, cfg)

    return RunStats(bars.symbol, bars.tf, end - start, trades, wins, equity_atr, max_dd, gross_win, gross_loss, skipped)


def _bias(votes) -> float:
    total = sum(v.direction * v.conf for v in votes)
    scale = sum(v.conf for v in votes) or 1.0
    return float(np.clip(total / scale, -1.0, 1.0))


def settle(trade: OpenTrade, bars, i: int, cfg: dict) -> tuple[float | None, bool]:
    """Resolve the trade using bars strictly after entry. Returns (pnl_atr, abandoned).

    A pending limit order first waits for a real fill (price trades through the
    limit). Once filled, subsequent bars resolve against stop and target. The
    fill bar itself never awards a target, because we cannot know the order of
    ticks inside the bar — pessimistic by design.
    """
    h, l = bars.high[i], bars.low[i]

    if i <= trade.opened_bar:
        return None, False

    if not trade.filled:
        if trade.entry_bar_offset == 0:
            trade.filled = True                     # market entry: filled immediately
        else:
            filled = (trade.direction == BULL and l <= trade.entry) or (
                trade.direction == BEAR and h >= trade.entry
            )
            if not filled:
                if i - trade.opened_bar > cfg["entry_timeout_bars"]:
                    return None, True               # never filled: no trade, nothing learned
                return None, False
            trade.filled = True
            # fill bar: only honour a stop, never award a target (tick order unknown)
            if trade.direction == BULL and l <= trade.stop:
                return _pnl_atr(trade, trade.stop, "stop"), False
            if trade.direction == BEAR and h >= trade.stop:
                return _pnl_atr(trade, trade.stop, "stop"), False
            return None, False

    if trade.direction == BULL:
        hit_stop = l <= trade.stop
        hit_target = h >= trade.target
    else:
        hit_stop = h >= trade.stop
        hit_target = l <= trade.target

    if hit_stop and hit_target:
        # ambiguous bar: assume the worse outcome (stop) — never claim the better one
        return _pnl_atr(trade, trade.stop, "stop"), False
    if hit_stop:
        return _pnl_atr(trade, trade.stop, "stop"), False
    if hit_target:
        return _pnl_atr(trade, trade.target, "target"), False
    return None, False


def _pnl_atr(trade: OpenTrade, exit_price: float, kind: str) -> float:
    a = abs(trade.target - trade.entry)
    if a <= 0:
        return 0.0
    move = (exit_price - trade.entry) * trade.direction
    return move / a


def learn_from(swarm: Swarm, bars, trade: OpenTrade, closed_atr: float, cfg: dict) -> None:
    label = 1.0 if closed_atr > 0 else -1.0
    swarm.learn(_Decisionish(trade), trade.feats, label, lr=cfg["learning_rate"])
    # the clock spider learns which time windows actually pay
    swarm.clock.observe_trade(bars, trade.opened_bar, trade.direction, closed_atr)
    swarm.record_outcome(trade.spider_id, closed_atr)
    for sid in trade.voters:
        if sid != trade.spider_id:
            swarm.record_outcome(sid, closed_atr * 0.25)


class _Decisionish:
    def __init__(self, trade: OpenTrade) -> None:
        self.spider_id = trade.spider_id
        self.voters = trade.voters


DEFAULTS = {
    "min_net_score": 0.35,
    "learning_rate": 0.05,
    "entry_timeout_bars": 6,
    "train_fraction": 0.6,
    "daily_brake_atr": 3.0,      # stop opening new trades after this much daily loss
}


# Scalper profile (the £100/day hunt): many small trades, tight targets,
# fast turnover. Entry/SL/TP are already in ATR units per picture; for a
# scalper we keep the picture's stop but take the target early and cap it so
# spread (the scalp killer) is covered before we bank.
SCALPER = {
    "min_net_score": 0.10,       # act on far more signals
    "learning_rate": 0.08,       # adapt faster from many small trades
    "entry_timeout_bars": 3,     # a scalp entry that isn't filled is gone
    "train_fraction": 0.6,
    "daily_brake_atr": 1.5,      # a bad day stops the scalper sooner
    "target_cap_atr": 0.8,       # bank at 0.8 ATR of profit, don't hold for the full 2-3
    "min_spread_cover": 2,       # never take a scalp whose target can't cover 2x the spread
}


def run_one(symbol: str, tf: str, cfg: dict) -> RunStats | None:
    bars = load_bars(symbol, tf)
    if bars is None or len(bars) < 800:
        return None
    swarm = Swarm.load_from_disk()
    swarm.target_cap_atr = cfg.get("target_cap_atr")
    split = int(len(bars) * cfg["train_fraction"])

    warm = simulate(swarm, bars, 60, split, cfg)                 # in-sample, learning
    cold = simulate(swarm, bars, split, len(bars), cfg)          # out-of-sample
    swarm.save()

    print(f"\n=== {symbol} {tf}  bars={len(bars):,} ===")
    print(f"  training  : trades={warm.trades:4d} hit={warm.hit_rate():.1%} net={warm.net_atr:+8.2f} ATR  dd={warm.max_drawdown_atr:.2f}")
    print(f"  OUT-OF-SAMPLE: trades={cold.trades:4d} hit={cold.hit_rate():.1%} net={cold.net_atr:+8.2f} ATR  dd={cold.max_drawdown_atr:.2f}  expectancy={cold.expectancy_atr():+.3f}")
    for k, v in sorted(cold.skipped.items()):
        print(f"    skipped {k}: {v}")
    return cold


def write_report(results: list[RunStats], swarm: Swarm) -> None:
    DOCS.mkdir(parents=True, exist_ok=True)
    rows = swarm.summary_rows()
    lines = ["# Swarm report", "", "Out-of-sample performance by spider dataset.", ""]
    if results:
        lines.append("| symbol | tf | bars | trades | hit% | net ATR | expectancy | max DD |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for r in results:
            lines.append(
                f"| {r.symbol} | {r.tf} | {r.bars:,} | {r.trades} | {r.hit_rate():.1%} | "
                f"{r.net_atr:+.2f} | {r.expectancy_atr():+.3f} | {r.max_drawdown_atr:.2f} |"
            )
    lines += ["", "## Spider track record (cumulative)", "",
              "| spider | pattern | family | signals | trades | hit% | net ATR | bias weight |",
              "|---|---|---|---|---|---|---|---|"]
    for row in rows:
        lines.append(
            f"| {row['spider_id']} | {row['pattern']} | {row['family']} | {row['signals']} | "
            f"{row['trades']} | {row['hit_rate']:.1%} | {row['pnl_atr']:+.2f} | {row['bias_weight']:+.3f} |"
        )
    session_rows = swarm.clock.report_rows()
    if session_rows:
        lines += ["", "## Time-zone spider — learned session behaviour", "",
                  "| symbol | tf | window | trades | hit% | net ATR | avg ATR | lean |",
                  "|---|---|---|---|---|---|---|---|"]
        for r in session_rows[:60]:
            lines.append(
                f"| {r['symbol']} | {r['tf']} | {r['bucket']} | {r['trades']} | "
                f"{r['hit']:.1%} | {r['net_atr']:+.2f} | {r['avg_atr']:.5f} | {r['lean']:+.2f} |"
            )
        lines.append("")
        lines.append("> lean: +1 = that window paid for longs, -1 = shorts.")

    lines += [
        "",
        f"Features per spider ({N_FEATURES}): {', '.join(FEATURE_NAMES)}",
        "",
        "> Weights are learned online. This run is demo/simulation only — no orders were placed.",
    ]
    (DOCS / "SWARM_REPORT.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"\nwrote {DOCS / 'SWARM_REPORT.md'}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol")
    ap.add_argument("--tf")
    ap.add_argument("--min-net-score", type=float, default=None)
    ap.add_argument("--learning-rate", type=float, default=None)
    ap.add_argument("--scalper", action="store_true", help="use the fast scalper profile (low gate, early target, tight brakes)")
    ap.add_argument("--reset", action="store_true", help="start weights from zero")
    ap.add_argument("--export-weights", action="store_true", help="also write spider_weights_mt4.json for the EA")
    args = ap.parse_args()

    from swarm import WEIGHTS_PATH
    if args.reset and WEIGHTS_PATH.exists():
        WEIGHTS_PATH.unlink()
        print("weights reset")

    cfg = dict(SCALPER if args.scalper else DEFAULTS)
    if args.min_net_score is not None:
        cfg["min_net_score"] = args.min_net_score
    if args.learning_rate is not None:
        cfg["learning_rate"] = args.learning_rate
    if args.scalper:
        cfg["target_cap_atr"] = SCALPER["target_cap_atr"]

    if args.symbol and args.tf:
        datasets = [(args.symbol, args.tf.upper(), 0)]
    else:
        datasets = available_datasets()

    if not datasets:
        print("No bar data in data/. Run SpiderHarvest.mq4 in MT4 first, then:")
        print("  copy bars_*.csv into spider-swarm/data/")
        return 1

    results = []
    for symbol, tf, _rows in datasets:
        stats = run_one(symbol, tf, cfg)
        if stats is not None:
            results.append(stats)

    if results:
        write_report(results, Swarm.load_from_disk())
        if args.export_weights:
            export_mt4_weights()
    return 0


def export_mt4_weights() -> None:
    """Convert Python weights to an MT4-readable CSV: spiders_<id>,weights..."""
    swarm = Swarm.load_from_disk()
    blob = swarm.to_dict()["spiders"]
    out = RESULTS / "spider_weights_mt4.csv"
    lines = ["spider_id,pattern,direction,bias," + ",".join(FEATURE_NAMES)]
    for sid, data in blob.items():
        lines.append(
            ",".join(
                [sid, f"\"{data['pattern']}\"", str(data["direction"]), f"{data['bias']:.6f}"]
                + [f"{w:.6f}" for w in data["weights"]]
            )
        )
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {out}  (copy into MQL4\\Files\\spider\\)")


if __name__ == "__main__":
    raise SystemExit(main())
