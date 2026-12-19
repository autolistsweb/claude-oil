"""Spider bridge: the live loop between MT4 and the swarm.

    MT4 EA writes  swarm_<SYM>_<TF>_bars.csv      ->  this process
    this process writes swarm_<SYM>_<TF>_decision.csv  ->  MT4 EA
    MT4 EA writes  swarm_<SYM>_<TF>_outcomes.csv  ->  this process (learning)

One swarm per symbol/timeframe. One shared clock spider. Every trade the EA
reports teaches the spiders that voted for it, and teaches the clock spider
which time windows actually pay.

Run:  python bridge.py            (foreground, Ctrl+C to stop)
      python bridge.py --once     (single pass, used by tests)
"""
from __future__ import annotations

import argparse
import csv
import json
import signal
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from session_spider import SessionSpider
from swarm import FEATURE_NAMES, N_FEATURES, Swarm

# ---------------------------------------------------------------- config
CONFIG_PATH = Path(__file__).resolve().parent.parent / "swarm_config.json"

DEFAULT_CONFIG = {
    "mt4_files_dir": "",                 # filled by installer; MQL4\\Files of your terminal
    "symbols": ["XAUUSD", "USOil"],     # must match Market Watch exactly
    "timeframes": ["M1", "M5", "M15", "M30", "H1"],
    "timezone_offset_hours": 0,          # broker bar time minus UTC (IG MT4 is usually +0)
    "min_net_score": 0.35,
    "learning_rate": 0.05,
    "poll_seconds": 1.0,
    "state_save_seconds": 30,
    "max_decision_age_seconds": 120,
    "trade_mode": "paper",               # paper | live  (paper = decisions written, EA still demo-gated)
}


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError) as exc:
            print(f"config read failed: {exc}")
    return cfg


# ---------------------------------------------------------------- bar buffer
@dataclass
class Buffer:
    """Rolling bar history per symbol/timeframe, rebuilt from the EA's file."""
    symbol: str
    tf: str
    stamp_sig: str = ""
    bars: object = None
    seen_times: list[int] = field(default_factory=list)

    @property
    def prefix(self) -> str:
        return f"swarm_{self.symbol}_{self.tf}_"

    def refresh(self, files_dir: Path) -> bool:
        """Return True when at least one new closed bar arrived."""
        path = files_dir / f"{self.prefix}bars.csv"
        if not path.exists():
            return False

        sig = f"{path.stat().st_size}:{path.stat().st_mtime_ns}"
        if sig == self.stamp_sig:
            return False
        self.stamp_sig = sig

        rows = read_csv_tail(path, 900)
        if len(rows) < 80:
            return False

        t, o, h, l, c, v, s = [], [], [], [], [], [], []
        for r in rows:
            try:
                ts = parse_stamp(r["time"])
                t.append(ts)
                o.append(float(r["open"]))
                h.append(float(r["high"]))
                l.append(float(r["low"]))
                c.append(float(r["close"]))
                v.append(float(r.get("tick_volume", 0) or 0))
                s.append(float(r.get("spread", 0) or 0))
            except (KeyError, ValueError):
                continue
        if len(t) < 80:
            return False

        order = sorted(range(len(t)), key=lambda k: t[k])
        take = lambda a: np.asarray([a[k] for k in order], dtype=np.float64)  # noqa: E731

        from bardata import Bars

        self.bars = Bars(
            symbol=self.symbol,
            tf=self.tf,
            time=np.asarray([t[k] for k in order], dtype=np.int64),
            open=take(o), high=take(h), low=take(l), close=take(c),
            volume=take(v), spread=take(s),
        )
        new = not (self.seen_times and self.seen_times[-1] == self.bars.time[-1])
        self.seen_times = list(self.bars.time.astype(int))
        return new and self.bars is not None


def read_csv_tail(path: Path, limit: int) -> list[dict]:
    try:
        with path.open(newline="", encoding="utf-8", errors="replace") as fh:
            reader = csv.DictReader(fh)
            rows = list(reader)
        return rows[-limit:]
    except OSError:
        return []


def parse_stamp(text: str) -> int:
    text = text.strip()
    for fmt in ("%Y.%m.%d %H:%M", "%Y.%m.%d %H:%M:%S", "%Y.%m.%d:%H:%M"):
        try:
            return int(datetime.strptime(text, fmt).replace(tzinfo=timezone.utc).timestamp())
        except ValueError:
            continue
    raise ValueError(f"bad stamp {text!r}")


# ---------------------------------------------------------------- bridge
class Bridge:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.files_dir = Path(cfg["mt4_files_dir"]) if cfg["mt4_files_dir"] else None
        self.buffers: dict[str, Buffer] = {}
        self.swarms: dict[str, Swarm] = {}
        self.clock = SessionSpider(offset_hours=int(cfg["timezone_offset_hours"]))
        self.pending: dict[str, dict] = {}      # symbol_tf -> last decision awaiting an outcome
        self.state_dir = Path(__file__).resolve().parent / "state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.counts = {"decisions": 0, "outcomes": 0, "blocked": 0}

        for symbol in cfg["symbols"]:
            for tf in cfg["timeframes"]:
                key = f"{symbol}_{tf}"
                self.buffers[key] = Buffer(symbol, tf)
                swarm = Swarm()
                swarm.clock = self.clock          # one clock shared by every chart
                self.swarms[key] = swarm
        self.load_state()

    # ---- state ---------------------------------------------------------
    def state_path(self, key: str) -> Path:
        return self.state_dir / f"swarm_{key}.json"

    @property
    def session_path(self) -> Path:
        return self.state_dir / "session.json"

    def load_state(self) -> None:
        if self.session_path.exists():
            try:
                self.clock = SessionSpider.from_dict(json.loads(self.session_path.read_text(encoding="utf-8")))
                for swarm in self.swarms.values():
                    swarm.clock = self.clock
            except (json.JSONDecodeError, OSError, TypeError):
                pass

        for key, swarm in self.swarms.items():
            path = self.state_path(key)
            if not path.exists():
                continue
            try:
                swarm.load(json.loads(path.read_text(encoding="utf-8")))
            except (json.JSONDecodeError, OSError, TypeError):
                pass

    def save_state(self) -> None:
        for key, swarm in self.swarms.items():
            try:
                payload = swarm.to_dict()
                payload.pop("session", None)     # session lives in its own file
                self.state_path(key).write_text(json.dumps(payload), encoding="utf-8")
            except OSError:
                pass
        try:
            self.session_path.write_text(json.dumps(self.clock.to_dict()), encoding="utf-8")
        except OSError:
            pass

    # ---- decision ------------------------------------------------------
    def act_on_bar(self, key: str, buf: Buffer, swarm: Swarm) -> None:
        bars = buf.bars
        i = len(bars) - 1
        if i < 30:
            return

        votes = swarm.votes_on(bars, i)
        if not votes:
            return
        decision = swarm.decide(bars, i, votes)
        if decision is None:
            return
        if decision.net_score < self.cfg["min_net_score"]:
            return

        # the EA must be able to place this order — reject anything it cannot honour
        if not geometry_is_placeable(bars, i, decision):
            self.counts["blocked"] += 1
            return

        self.pending[key] = {
            "seq": int(time.time()),
            "spider_id": decision.spider_id,
            "pattern": decision.pattern,
            "direction": decision.direction,
            "entry": decision.entry,
            "stop": decision.stop,
            "target": decision.target,
            "feats": decision.feats,
            "bar_index": i,
            "written_at": int(time.time()),
        }
        self.write_decision(buf, decision, self.pending[key]["seq"])
        self.counts["decisions"] += 1

    def write_decision(self, buf: Buffer, decision, seq: int) -> None:
        if self.files_dir is None:
            return
        row = [
            seq,
            buf.symbol,
            buf.tf,
            decision.direction,
            f"{decision.entry:.6f}",
            f"{decision.stop:.6f}",
            f"{decision.target:.6f}",
            decision.spider_id,
            decision.pattern,
            f"{decision.net_score:.4f}",
            ";".join(decision.session_labels),
            int(time.time()),
        ]
        path = self.files_dir / f"{buf.prefix}decision.csv"
        try:
            path.write_text(",".join(row) + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"decision write failed: {exc}")

    # ---- learning ------------------------------------------------------
    def learn_from_outcomes(self, key: str, buf: Buffer, swarm: Swarm) -> None:
        if self.files_dir is None:
            return
        path = self.files_dir / f"{buf.prefix}outcomes.csv"
        if not path.exists():
            return
        marker = self.state_dir / f"outcome_seen_{key}.txt"
        last = 0
        if marker.exists():
            try:
                last = int(marker.read_text(encoding="utf-8").strip() or 0)
            except ValueError:
                last = 0

        rows = read_csv_tail(path, 200)
        seen = 0
        for r in rows:
            try:
                ticket = int(r["ticket"])
            except (KeyError, ValueError):
                continue
            if ticket <= last:
                continue
            seen = max(seen, ticket)

            try:
                seq = int(str(r.get("seq", "")).strip() or 0)
            except ValueError:
                seq = 0
            spider_id = (r.get("spider") or "").strip()

            try:
                profit = float(r.get("profit", 0) or 0)
            except ValueError:
                profit = 0.0

            pend = self.pending.get(key)
            matched = pend is not None and (
                (seq and seq == pend["seq"]) or (not seq and spider_id == pend["spider_id"])
            )

            if matched:
                denom = abs(pend["target"] - pend["entry"])
                pnl_atr = 0.0
                if denom > 0:
                    move = (float(r.get("close_price", 0) or 0) - pend["entry"]) * pend["direction"]
                    pnl_atr = float(np.clip(move / denom, -1.5, 2.0))
                label = 1.0 if pnl_atr > 0 else -1.0

                from swarm import Decision as SDecision
                dec = SDecision(
                    direction=pend["direction"],
                    entry=pend["entry"],
                    stop=pend["stop"],
                    target=pend["target"],
                    spider_id=pend["spider_id"],
                    pattern=pend["pattern"],
                    net_score=0.0,
                    voters=pend.get("voters") or [pend["spider_id"]],
                    votes=[],
                    feats=pend["feats"],
                    bar_index=pend["bar_index"],
                )
                swarm.learn(dec, pend["feats"], label, lr=self.cfg["learning_rate"])
                swarm.record_outcome(spider_id, pnl_atr)
                if buf.bars is not None and pend["bar_index"] < len(buf.bars):
                    self.clock.observe_trade(buf.bars, pend["bar_index"], pend["direction"], pnl_atr)
                self.counts["outcomes"] += 1
                self.pending.pop(key, None)
            else:
                # outcome we cannot trace to a live decision (manual close, restart)
                self.counts["outcomes"] += 1

        if seen:
            marker.write_text(str(seen), encoding="utf-8")

    # ---- timezone calibration -----------------------------------------
    def calibrate_offsets(self) -> dict[str, int]:
        """Derive each chart's broker offset from the data instead of trusting config.

        Bar timestamps from MT4 are broker time, not UTC. The tell: every broker
        has a thin, high-spread, low-volume window, and in real UTC that window
        sits centred around ~22:00 (New York shut, Sydney not yet properly open).
        So find the trough in the broker-hour signature and read the offset off it.
        """
        results: dict[str, int] = {}
        for key, buf in self.buffers.items():
            bars = buf.bars
            if bars is None or len(bars) < 500:
                continue

            vol_by_hour = np.zeros(24)
            spread_by_hour = np.zeros(24)
            count_by_hour = np.zeros(24)
            for stamp, vol, spread in zip(bars.time, bars.volume, bars.spread):
                h = (int(stamp) // 3600) % 24
                vol_by_hour[h] += vol
                spread_by_hour[h] += spread
                count_by_hour[h] += 1

            usable = count_by_hour > 5
            if usable.sum() < 12:
                continue

            mean_vol = np.where(usable, vol_by_hour / np.maximum(count_by_hour, 1), np.inf)
            mean_spread = np.where(usable, spread_by_hour / np.maximum(count_by_hour, 1), 0.0)

            # thinner + wider = the quiet window
            vol_rank = mean_vol / max(mean_vol[np.isfinite(mean_vol)].min(), 1e-9)
            score = vol_rank - mean_spread / max(mean_spread.max(), 1e-9)

            # cheapest 4 consecutive broker hours, wrapping midnight
            best_start, best_total = 0, np.inf
            for start in range(24):
                hours = [(start + k) % 24 for k in range(4)]
                total = float(sum(score[h] for h in hours))
                if total < best_total:
                    best_total, best_start = total, start
            centre = (best_start + 2) % 24

            # centre corresponds to ~22:00 UTC -> broker time minus UTC
            offset = ((centre - 22 + 12) % 24) - 12
            results[key] = offset

        if results:
            counts: dict[int, int] = {}
            for value in results.values():
                counts[value] = counts.get(value, 0) + 1
            self.clock.offset_hours = max(counts.items(), key=lambda kv: kv[1])[0]
        return results

    # ---- main loop -----------------------------------------------------
    def step(self) -> None:
        for key, buf in self.buffers.items():
            if buf.refresh(self.files_dir):
                swarm = self.swarms[key]
                swarm.clock = self.clock
                self.learn_from_outcomes(key, buf, swarm)
                self.act_on_bar(key, buf, swarm)
            else:
                self.learn_from_outcomes(key, buf, self.swarms[key])

    def run(self) -> None:
        if self.files_dir is None or not self.files_dir.exists():
            print("mt4_files_dir is not set or does not exist.")
            print(f"edit {CONFIG_PATH}")
            return

        print(f"spider bridge  files={self.files_dir}")
        print(f"  symbols    : {', '.join(self.cfg['symbols'])}")
        print(f"  timeframes : {', '.join(self.cfg['timeframes'])}")
        print(f"  tz offset  : {self.cfg['timezone_offset_hours']}h (broker time minus UTC)")
        print(f"  spiders    : {len(next(iter(self.swarms.values())))} per chart")
        print(f"  mode       : {self.cfg['trade_mode']}")

        stop = {"want": False}

        def handle(signum, frame):
            stop["want"] = True

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, handle)
            except (ValueError, OSError):
                pass

        last_save = 0.0
        while not stop["want"]:
            try:
                self.step()
            except Exception as exc:  # keep the loop alive; the EA is trading off these files
                print(f"step error: {exc}")
            now = time.time()
            if now - last_save >= self.cfg["state_save_seconds"]:
                self.save_state()
                last_save = now
                print(
                    f"  decisions={self.counts['decisions']} outcomes={self.counts['outcomes']} "
                    f"blocked={self.counts['blocked']}"
                )
            time.sleep(self.cfg["poll_seconds"])

        self.save_state()
        print("bridge stopped, weights saved")


def geometry_is_placeable(bars, i: int, decision) -> bool:
    """Reject decisions whose stop/target sit in the noise band."""
    a = max(atr_value(bars, i), 1e-9)
    stop_dist = abs(decision.entry - decision.stop)
    target_dist = abs(decision.target - decision.entry)
    if stop_dist < 0.35 * a or target_dist < 0.5 * a:
        return False
    if target_dist / max(stop_dist, 1e-9) < 0.8:
        return False
    return True


def atr_value(bars, i: int, period: int = 14) -> float:
    from features import atr
    return atr(bars, i, period)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--files-dir")
    args = ap.parse_args()

    cfg = load_config()
    if args.files_dir:
        cfg["mt4_files_dir"] = args.files_dir

    bridge = Bridge(cfg)
    if args.once:
        if bridge.files_dir is None or not bridge.files_dir.exists():
            print("no mt4_files_dir")
            return 1
        bridge.step()
        bridge.save_state()
        print(bridge.counts)
        return 0
    bridge.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
