"""The clock spider (requirement: time-zone effects on the chart).

One dedicated spider that analyses ONLY when the world's sessions are awake and
what each window actually does to Gold and Oil. It learns online: every trade
that fires inside a session bucket teaches that bucket whether it is worth
trading, how volatile it is, and which way it tends to lean. Sessions overlap,
so a bar contributes to every bucket it belongs to (UTC hour, session,
overlap, day-of-week) — the spider keeps all of them and the net picks up the
combination.

Buckets are keyed symbol/timeframe first: Gold's London window and Oil's
London window are not the same animal.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

import numpy as np

from bardata import Bars

# Session windows in UTC. Broker times differ, so everything here is UTC and
# the EA converts using the bar timestamps MT4 gives it (which are broker time).
# Convert broker->UTC once in config; see TIMEZONE_OFFSET_HOURS in swarm_config.
SESSIONS: dict[str, tuple[int, int]] = {
    "sydney":   (21, 6),    # wraps midnight
    "tokyo":    (0, 8),
    "london":   (7, 16),
    "new_york": (12, 21),
}

OVERLAPS: dict[str, tuple[int, int]] = {
    "tokyo_london":  (7, 8),
    "london_new_york": (12, 16),
    "new_york_sydney": (21, 23),
}

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def utc_hour(bar_time: int, offset_hours: int = 0) -> int:
    """MT4 bar stamps are broker time. offset_hours = broker_time - UTC."""
    dt = datetime.fromtimestamp(bar_time + offset_hours * 3600, tz=timezone.utc)
    return dt.hour


def weekday_of(bar_time: int, offset_hours: int = 0) -> str:
    dt = datetime.fromtimestamp(bar_time + offset_hours * 3600, tz=timezone.utc)
    return WEEKDAYS[dt.weekday()]


def in_window(hour: int, start: int, end: int) -> bool:
    if start <= end:
        return start <= hour < end
    return hour >= start or hour < end      # wraps midnight


def session_labels(hour: int) -> list[str]:
    labels = [name for name, (s, e) in SESSIONS.items() if in_window(hour, s, e)]
    labels += [f"overlap_{name}" for name, (s, e) in OVERLAPS.items() if in_window(hour, s, e)]
    if not labels:
        labels = ["off_hours"]
    return labels


def session_quality_prior(hour: int) -> float:
    """Textbook prior before any learning: overlaps are the good windows."""
    labels = session_labels(hour)
    score = 0.35
    if "overlap_london_new_york" in labels:
        score = 0.95
    elif "london" in labels or "new_york" in labels:
        score = 0.75
    elif "tokyo" in labels:
        score = 0.55
    elif "overlap_tokyo_london" in labels:
        score = 0.65
    elif "off_hours" in labels:
        score = 0.15
    return score


@dataclass
class BucketStat:
    trades: int = 0
    wins: int = 0
    pnl_atr: float = 0.0
    atr_sum: float = 0.0
    atr_n: int = 0
    long_trades: int = 0
    short_trades: int = 0

    def hit_rate(self) -> float:
        return self.wins / self.trades if self.trades else 0.0

    def mean_atr(self) -> float:
        return self.atr_sum / self.atr_n if self.atr_n else 0.0

    def lean(self) -> float:
        total = self.long_trades + self.short_trades
        if not total:
            return 0.0
        return (self.long_trades - self.short_trades) / total


@dataclass
class SessionSpider:
    """Learns what each time window does per symbol/timeframe."""
    offset_hours: int = 0                 # broker time minus UTC
    buckets: dict[str, dict[str, BucketStat]] = field(default_factory=dict)
    learned_weight: float = 0.5           # how much to trust data over prior

    def _key(self, symbol: str, tf: str) -> dict[str, BucketStat]:
        table = self.buckets.setdefault(f"{symbol}_{tf}", {})
        return table

    def observe_bar(self, bars: Bars, i: int, atr_value: float) -> None:
        hour = utc_hour(int(bars.time[i]), self.offset_hours)
        keys = [f"hour_{hour:02d}"] + session_labels(hour) + [f"day_{weekday_of(int(bars.time[i]), self.offset_hours)}"]
        table = self._key(bars.symbol, bars.tf)
        for k in keys:
            stat = table.setdefault(k, BucketStat())
            stat.atr_sum += atr_value
            stat.atr_n += 1

    def observe_trade(self, bars: Bars, i: int, direction: int, pnl_atr: float) -> None:
        hour = utc_hour(int(bars.time[i]), self.offset_hours)
        keys = [f"hour_{hour:02d}"] + session_labels(hour) + [f"day_{weekday_of(int(bars.time[i]), self.offset_hours)}"]
        table = self._key(bars.symbol, bars.tf)
        for k in keys:
            stat = table.setdefault(k, BucketStat())
            stat.trades += 1
            stat.pnl_atr += pnl_atr
            stat.wins += 1 if pnl_atr > 0 else 0
            if direction > 0:
                stat.long_trades += 1
            else:
                stat.short_trades += 1

    # ---- what the net asks for ------------------------------------------------
    def quality(self, bars: Bars, i: int) -> float:
        """0..1 — how tradeable this window is, blending learned stats and prior."""
        hour = utc_hour(int(bars.time[i]), self.offset_hours)
        keys = [f"hour_{hour:02d}"] + session_labels(hour)
        table = self._key(bars.symbol, bars.tf)

        stats = [table[k] for k in keys if k in table and table[k].trades >= 4]
        prior = session_quality_prior(hour)
        if not stats:
            return prior

        learned = 0.0
        weight = 0.0
        for stat in stats:
            # net outcome per unit risk, squashed into 0..1
            edge = np.clip(stat.pnl_atr / max(stat.trades, 1), -1.0, 1.0)
            sample = min(1.0, stat.trades / 25.0)
            learned += (0.5 + 0.5 * edge) * sample
            weight += sample
        if weight <= 0:
            return prior
        learned /= weight
        blend = self.learned_weight * min(1.0, weight)
        return float(np.clip((1 - blend) * prior + blend * learned, 0.0, 1.0))

    def direction_lean(self, bars: Bars, i: int) -> float:
        """-1..1 — this window tends to pay for shorts or longs."""
        hour = utc_hour(int(bars.time[i]), self.offset_hours)
        keys = [f"hour_{hour:02d}"] + session_labels(hour)
        table = self._key(bars.symbol, bars.tf)
        total_lean = 0.0
        total_weight = 0.0
        for k in keys:
            stat = table.get(k)
            if stat is None or stat.trades < 6:
                continue
            w = min(1.0, stat.trades / 30.0)
            total_lean += stat.lean() * w
            total_weight += w
        if total_weight <= 0:
            return 0.0
        return float(np.clip(total_lean / total_weight, -1.0, 1.0))

    def is_news_quiet(self, bars: Bars, i: int) -> bool:
        """Very thin windows: weekends / late UTC — never trade there."""
        hour = utc_hour(int(bars.time[i]), self.offset_hours)
        return session_quality_prior(hour) <= 0.2

    # ---- persistence -----------------------------------------------------------
    def to_dict(self) -> dict:
        out: dict[str, dict[str, dict]] = {}
        for key, table in self.buckets.items():
            out[key] = {}
            for bucket, stat in table.items():
                out[key][bucket] = {
                    "trades": stat.trades,
                    "wins": stat.wins,
                    "pnl_atr": round(stat.pnl_atr, 4),
                    "avg_atr": round(stat.mean_atr(), 6),
                    "long": stat.long_trades,
                    "short": stat.short_trades,
                }
        return {"offset_hours": self.offset_hours, "buckets": out}

    @classmethod
    def from_dict(cls, blob: dict) -> "SessionSpider":
        spider = cls(offset_hours=int(blob.get("offset_hours", 0)))
        for key, table in blob.get("buckets", {}).items():
            inner = {}
            for bucket, data in table.items():
                inner[bucket] = BucketStat(
                    trades=int(data.get("trades", 0)),
                    wins=int(data.get("wins", 0)),
                    pnl_atr=float(data.get("pnl_atr", 0.0)),
                    atr_sum=float(data.get("avg_atr", 0.0)) * max(1, int(data.get("trades", 1))),
                    atr_n=max(1, int(data.get("trades", 1))),
                    long_trades=int(data.get("long", 0)),
                    short_trades=int(data.get("short", 0)),
                )
            spider.buckets[key] = inner
        return spider

    def report_rows(self) -> list[dict]:
        rows = []
        for key, table in self.buckets.items():
            symbol, _, tf = key.rpartition("_")
            for bucket, stat in table.items():
                if stat.trades == 0:
                    continue
                rows.append({
                    "symbol": symbol,
                    "tf": tf,
                    "bucket": bucket,
                    "trades": stat.trades,
                    "hit": round(stat.hit_rate(), 4),
                    "net_atr": round(stat.pnl_atr, 3),
                    "avg_atr": round(stat.mean_atr(), 6),
                    "lean": round(stat.lean(), 3),
                })
        rows.sort(key=lambda r: (r["symbol"], r["tf"], -r["net_atr"]))
        return rows
