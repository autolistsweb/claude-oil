"""Bar-math helpers shared by every spider. No lookahead: index i only sees <= i."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from bardata import Bars


@dataclass(frozen=True)
class Candle:
    open: float
    high: float
    low: float
    close: float
    body: float
    range: float
    upper_wick: float
    lower_wick: float
    bull: bool
    bear: bool
    mid: float


def candle(b: Bars, i: int) -> Candle:
    o, h, l, c = b.open[i], b.high[i], b.low[i], b.close[i]
    body = abs(c - o)
    rng = h - l
    mid = (h + l) / 2.0
    return Candle(
        open=o,
        high=h,
        low=l,
        close=c,
        body=body,
        range=rng,
        upper_wick=h - max(o, c),
        lower_wick=min(o, c) - l,
        bull=c > o,
        bear=c < o,
        mid=mid,
    )


def atr(b: Bars, i: int, period: int = 14) -> float:
    if i < 1:
        return b.high[0] - b.low[0]
    start = max(1, i - period + 1)
    prev_close = b.close[start - 1 : i]
    hi = b.high[start : i + 1]
    lo = b.low[start : i + 1]
    tr = np.maximum(hi - lo, np.maximum(np.abs(hi - prev_close), np.abs(lo - prev_close)))
    return float(tr.mean()) if tr.size else b.high[i] - b.low[i]


def sma(values: np.ndarray, i: int, period: int) -> float:
    start = max(0, i - period + 1)
    return float(values[start : i + 1].mean())


def stdev(values: np.ndarray, i: int, period: int) -> float:
    start = max(0, i - period + 1)
    seg = values[start : i + 1]
    return float(seg.std()) if seg.size > 1 else 0.0


def body_rank(b: Bars, i: int, period: int = 20) -> float:
    """0..1 — where this candle's body sits against the last `period` bodies."""
    cur = b.close[i] - b.open[i]
    start = max(0, i - period + 1)
    bodies = np.abs(b.close[start : i + 1] - b.open[start : i + 1])
    if bodies.size < 2:
        return 0.5
    top = bodies.max()
    return float(abs(cur) / top) if top > 0 else 0.0


def vol_rank(b: Bars, i: int, period: int = 20) -> float:
    start = max(0, i - period + 1)
    vols = b.volume[start : i + 1]
    avg = float(vols.mean()) if vols.size else 0.0
    return float(b.volume[i] / avg) if avg > 0 else 1.0


def swing_highs(b: Bars, i: int, lookback: int = 120, strength: int = 2) -> list[tuple[int, float]]:
    """Pivot highs in [i-lookback, i]. A pivot needs `strength` lower bars either side."""
    start = max(0, i - lookback)
    out: list[tuple[int, float]] = []
    for k in range(start + strength, i - strength + 1):
        hk = b.high[k]
        left = b.high[k - strength : k]
        right = b.high[k + 1 : k + strength + 1]
        if left.size == strength and right.size == strength and hk > left.max() and hk >= right.max():
            out.append((k, float(hk)))
    return out


def swing_lows(b: Bars, i: int, lookback: int = 120, strength: int = 2) -> list[tuple[int, float]]:
    start = max(0, i - lookback)
    out: list[tuple[int, float]] = []
    for k in range(start + strength, i - strength + 1):
        lk = b.low[k]
        left = b.low[k - strength : k]
        right = b.low[k + 1 : k + strength + 1]
        if left.size == strength and right.size == strength and lk < left.min() and lk <= right.min():
            out.append((k, float(lk)))
    return out


def equal_levels(values: list[float], tol_atr: float, atr_value: float) -> list[list[int]]:
    """Cluster level indices whose prices sit within tol_atr * ATR of each other."""
    tol = tol_atr * atr_value if atr_value > 0 else 0.0
    groups: list[list[int]] = []
    for idx, price in enumerate(values):
        placed = False
        for grp in groups:
            if abs(values[grp[0]] - price) <= tol:
                grp.append(idx)
                placed = True
                break
        if not placed:
            groups.append([idx])
    return [g for g in groups if len(g) >= 2]


def structure_dir(b: Bars, i: int, lookback: int = 60) -> int:
    """+1 higher-highs/higher-lows, -1 lower-highs/lower-lows, 0 unclear."""
    hs = [p for _, p in swing_highs(b, i, lookback)]
    ls = [p for _, p in swing_lows(b, i, lookback)]
    if len(hs) < 2 or len(ls) < 2:
        return 0
    up = (hs[-1] > hs[-2]) and (ls[-1] > ls[-2])
    down = (hs[-1] < hs[-2]) and (ls[-1] < ls[-2])
    if up:
        return 1
    if down:
        return -1
    return 0


def fvg_up(b: Bars, k: int) -> tuple[float, float] | None:
    """Bullish imbalance at k: bar k-1 low < bar k+1 high with a gap over bar k."""
    if k < 1 or k + 1 > len(b) - 1:
        return None
    lo = b.low[k - 1]
    hi = b.high[k + 1]
    if hi - lo > 0.5 * (b.high[k] - b.low[k]) and b.high[k] > lo and b.low[k] < hi and hi > b.high[k] and lo < b.low[k]:
        return (lo, hi)
    return None


def fvg_down(b: Bars, k: int) -> tuple[float, float] | None:
    if k < 1 or k + 1 > len(b) - 1:
        return None
    lo = b.low[k + 1]
    hi = b.high[k - 1]
    if hi - lo > 0.5 * (b.high[k] - b.low[k]) and b.high[k] < hi and b.low[k] > lo and lo < b.low[k] and hi > b.high[k]:
        return (lo, hi)
    return None


def last_unfilled_fvg(b: Bars, i: int, lookback: int = 80) -> tuple[str, float, float, int] | None:
    """Most recent imbalance at or before i that price has not fully traded back through."""
    for k in range(i, max(0, i - lookback) - 1, -1):
        gap = fvg_up(b, k)
        if gap is not None:
            lo, hi = gap
            walked = b.high[max(k + 1, i) : i + 1]
            if walked.size and walked.max() >= hi:
                continue
            return ("BULL", lo, hi, k)
        gap = fvg_down(b, k)
        if gap is not None:
            lo, hi = gap
            walked = b.low[max(k + 1, i) : i + 1]
            if walked.size and walked.min() <= lo:
                continue
            return ("BEAR", lo, hi, k)
    return None


def order_block(b: Bars, i: int, lookback: int = 60) -> tuple[str, float, float, int] | None:
    """Last opposite-direction candle before a break that moved price away decisively."""
    a = atr(b, i)
    if a <= 0:
        return None
    for k in range(i - 1, max(0, i - lookback), -1):
        cur = candle(b, k + 1)
        prev = candle(b, k)
        moved = abs(cur.close - cur.open) > 1.2 * a
        if not moved:
            continue
        if prev.bear and cur.close > prev.high:
            return ("BULL", prev.low, prev.high, k)
        if prev.bull and cur.close < prev.low:
            return ("BEAR", prev.low, prev.high, k)
    return None
