"""One spider per pattern (requirement 2): each spider analyses the chart for
ONLY its own pattern, keeps its own age/stats, and can only propose the
entry/stop/target geometry that belongs to that pattern.

Fired votes carry the pattern id so the EA can trace a trade back to the spider
that suggested it (requirement 6).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from bardata import Bars
from pictures import PICTURES as _PICTURES
from pictures import Picture, load_pictures
from features import (
    Candle,
    atr,
    candle,
    equal_levels,
    last_unfilled_fvg,
    order_block,
    structure_dir,
    swing_highs,
    swing_lows,
)

BULL, BEAR, NEUTRAL = 1, -1, 0


def price_digits(b: Bars) -> int:
    peak = float(np.abs(b.close[max(0, len(b) - 200) :]).max()) if len(b) else 1.0
    return 2 if peak > 10 else 4


def fmt(b: Bars, v: float) -> str:
    return f"{v:.{price_digits(b)}f}"


def _align(other: Bars, stamp: int) -> int | None:
    idx = int(np.searchsorted(other.time, stamp, side="right")) - 1
    return idx if 0 <= idx < len(other) else None


@dataclass
class Vote:
    spider_id: str
    pattern: str
    family: str
    direction: int          # +1 buy / -1 sell / 0 context only
    conf: float             # detector confidence 0..1
    entry: float
    stop: float
    target: float
    reason: str = ""
    context_only: bool = False


# ==========================================================================
# candle detectors — each returns (ok, confidence)
# ==========================================================================

def det_hammer(b: Bars, i: int, a: float) -> tuple[bool, float]:
    c = candle(b, i)
    if c.range <= 0 or c.body <= 0:
        return False, 0.0
    if c.lower_wick >= 2.0 * c.body and c.upper_wick <= 0.30 * c.range:
        return True, min(1.0, c.lower_wick / (3.0 * c.body))
    return False, 0.0


def det_hanging_man(b: Bars, i: int, a: float) -> tuple[bool, float]:
    ok, conf = det_hammer(b, i, a)
    if not ok or i < 30:
        return False, 0.0
    # only bearish when price sits near the top of its recent range
    recent_hi = float(b.high[max(0, i - 30) : i + 1].max())
    recent_lo = float(b.low[max(0, i - 30) : i + 1].min())
    span = recent_hi - recent_lo
    if span <= 0:
        return False, 0.0
    pos = (c_close(b, i) - recent_lo) / span
    return (pos > 0.65, conf * pos)


def det_inverted_hammer(b: Bars, i: int, a: float) -> tuple[bool, float]:
    c = candle(b, i)
    if c.range <= 0 or c.body <= 0:
        return False, 0.0
    if c.upper_wick >= 2.0 * c.body and c.lower_wick <= 0.30 * c.range:
        prior = structure_dir(b, i, 60)
        return True, conf_at(conf_slope(prior), 0.6, 1.0)
    return False, 0.0


def det_shooting_star(b: Bars, i: int, a: float) -> tuple[bool, float]:
    c = candle(b, i)
    if c.range <= 0 or c.body <= 0:
        return False, 0.0
    if c.upper_wick >= 2.0 * c.body and c.lower_wick <= 0.30 * c.range:
        return True, min(1.0, c.upper_wick / (3.0 * c.body))
    return False, 0.0


def det_doji(b: Bars, i: int, a: float) -> tuple[bool, float]:
    c = candle(b, i)
    if c.range < 0.5 * a:
        return False, 0.0
    if c.body <= 0.10 * c.range:
        return True, 0.5
    return False, 0.0


def det_bull_engulf(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 1:
        return False, 0.0
    p, c = candle(b, i - 1), candle(b, i)
    if p.bear and c.bull and c.open <= p.close and c.close >= p.open and c.body > p.body:
        return True, min(1.0, c.body / max(p.body, 1e-9) / 2.5)
    return False, 0.0


def det_bear_engulf(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 1:
        return False, 0.0
    p, c = candle(b, i - 1), candle(b, i)
    if p.bull and c.bear and c.open >= p.close and c.close <= p.open and c.body > p.body:
        return True, min(1.0, c.body / max(p.body, 1e-9) / 2.5)
    return False, 0.0


def det_bull_harami(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 1:
        return False, 0.0
    p, c = candle(b, i - 1), candle(b, i)
    inside = c.high <= max(p.open, p.close) and c.low >= min(p.open, p.close)
    if inside and p.bear and p.body > 1.2 * c.body > 0:
        return True, 0.6
    return False, 0.0


def det_bear_harami(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 1:
        return False, 0.0
    p, c = candle(b, i - 1), candle(b, i)
    inside = c.high <= max(p.open, p.close) and c.low >= min(p.open, p.close)
    if inside and p.bull and p.body > 1.2 * c.body > 0:
        return True, 0.6
    return False, 0.0


def det_morning_star(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 2:
        return False, 0.0
    first, mid, last = candle(b, i - 2), candle(b, i - 1), candle(b, i)
    ok = (
        first.bear
        and mid.body <= 0.35 * max(a, 1e-9)
        and last.bull
        and last.close > (first.open + first.close) / 2.0
    )
    return (ok, 0.75 if ok else 0.0)


def det_evening_star(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 2:
        return False, 0.0
    first, mid, last = candle(b, i - 2), candle(b, i - 1), candle(b, i)
    ok = (
        first.bull
        and mid.body <= 0.35 * max(a, 1e-9)
        and last.bear
        and last.close < (first.open + first.close) / 2.0
    )
    return (ok, 0.75 if ok else 0.0)


def det_soldiers(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 2:
        return False, 0.0
    seq = [candle(b, k) for k in (i - 2, i - 1, i)]
    for j, c in enumerate(seq):
        if not c.bull or c.body < 0.5 * a:
            return False, 0.0
        if j:
            p = seq[j - 1]
            if not (p.open < c.open < p.close and c.close > p.close):
                return False, 0.0
    return True, 0.8


def det_crows(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 2:
        return False, 0.0
    seq = [candle(b, k) for k in (i - 2, i - 1, i)]
    for j, c in enumerate(seq):
        if not c.bear or c.body < 0.5 * a:
            return False, 0.0
        if j:
            p = seq[j - 1]
            if not (p.close < c.open < p.open and c.close < p.close):
                return False, 0.0
    return True, 0.8


def det_piercing(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 1:
        return False, 0.0
    p, c = candle(b, i - 1), candle(b, i)
    ok = p.bear and c.bull and c.open < p.low and p.open > c.close > (p.open + p.close) / 2.0
    return (ok, 0.65 if ok else 0.0)


def det_dark_cloud(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 1:
        return False, 0.0
    p, c = candle(b, i - 1), candle(b, i)
    ok = p.bull and c.bear and c.open > p.high and p.open < c.close < (p.open + p.close) / 2.0
    return (ok, 0.65 if ok else 0.0)


def _tweezer(b: Bars, i: int, a: float, want: int) -> tuple[bool, float]:
    if i < 1:
        return False, 0.0
    one, two = candle(b, i - 1), candle(b, i)
    tol = 0.3 * a
    if want == BULL and one.bear and two.bull and abs(one.low - two.low) <= tol:
        return True, 0.6
    if want == BEAR and one.bull and two.bear and abs(one.high - two.high) <= tol:
        return True, 0.6
    return False, 0.0


def det_tweezer_bottom(b: Bars, i: int, a: float) -> tuple[bool, float]:
    return _tweezer(b, i, a, BULL)


def det_tweezer_top(b: Bars, i: int, a: float) -> tuple[bool, float]:
    return _tweezer(b, i, a, BEAR)


def _marubozu(b: Bars, i: int, a: float, want: int) -> tuple[bool, float]:
    c = candle(b, i)
    if c.range < 1.2 * a:
        return False, 0.0
    if c.upper_wick > 0.08 * c.range or c.lower_wick > 0.08 * c.range:
        return False, 0.0
    if (want == BULL and c.bull) or (want == BEAR and c.bear):
        return True, min(1.0, c.range / (2.0 * a))
    return False, 0.0


def det_bull_marubozu(b: Bars, i: int, a: float) -> tuple[bool, float]:
    return _marubozu(b, i, a, BULL)


def det_bear_marubozu(b: Bars, i: int, a: float) -> tuple[bool, float]:
    return _marubozu(b, i, a, BEAR)


def _kicker(b: Bars, i: int, a: float, want: int) -> tuple[bool, float]:
    if i < 1:
        return False, 0.0
    p, c = candle(b, i - 1), candle(b, i)
    if want == BULL and p.bear and c.bull and c.open > p.open and c.body > p.body:
        return True, 0.7
    if want == BEAR and p.bull and c.bear and c.open < p.open and c.body > p.body:
        return True, 0.7
    return False, 0.0


def det_bull_kicker(b: Bars, i: int, a: float) -> tuple[bool, float]:
    return _kicker(b, i, a, BULL)


def det_bear_kicker(b: Bars, i: int, a: float) -> tuple[bool, float]:
    return _kicker(b, i, a, BEAR)


def _three_methods(b: Bars, i: int, a: float, want: int) -> tuple[bool, float]:
    if i < 4:
        return False, 0.0
    first, last = candle(b, i - 4), candle(b, i)
    mids = [candle(b, k) for k in (i - 3, i - 2, i - 1)]
    if want == BULL:
        if not (first.bull and last.bull):
            return False, 0.0
        ok = all(m.bear and m.body < first.body and m.low > first.close and m.high < last.close for m in mids)
        return (ok and last.close > (first.close + last.open) / 2.0, 0.65 if ok else 0.0)
    if not (first.bear and last.bear):
        return False, 0.0
    ok = all(m.bull and m.body < first.body and m.high < first.close and m.low > last.close for m in mids)
    return (ok and last.close < (first.close + last.open) / 2.0, 0.65 if ok else 0.0)


def det_rising_three(b: Bars, i: int, a: float) -> tuple[bool, float]:
    return _three_methods(b, i, a, BULL)


def det_falling_three(b: Bars, i: int, a: float) -> tuple[bool, float]:
    return _three_methods(b, i, a, BEAR)


def det_abandoned_baby(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 2:
        return False, 0.0
    first, mid, last = candle(b, i - 2), candle(b, i - 1), candle(b, i)
    doji = mid.body <= 0.12 * max(mid.range, 1e-9)
    bull = first.bear and mid.low > first.high and last.bull and mid.high < last.low and doji
    bear = first.bull and mid.high < first.low and last.bear and mid.low > last.high and doji
    return ((bull or bear), 0.9 if (bull or bear) else 0.0)


def det_tasuki_gap(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 2:
        return False, 0.0
    first, mid, last = candle(b, i - 2), candle(b, i - 1), candle(b, i)
    ok = (
        first.bull
        and mid.bull
        and mid.open > first.close
        and last.bear
        and last.open < mid.close
        and first.close < last.close < mid.close
        and mid.body > 0.6 * a
    )
    return (ok, 0.55 if ok else 0.0)


# ==========================================================================
# SMC detectors
# ==========================================================================

def det_sweep(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 5:
        return False, 0.0
    c = candle(b, i)
    tol = 0.3 * a
    for _, level in swing_highs(b, i - 1, 120):
        if c.high > level + tol and c.close < level and candle(b, i).body > 0.4 * c.range:
            return True, 0.7
    for _, level in swing_lows(b, i - 1, 120):
        if c.low < level - tol and c.close > level and candle(b, i).body > 0.4 * c.range:
            return True, 0.7
    return False, 0.0


def det_bos(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 5:
        return False, 0.0
    hs = swing_highs(b, i - 1, 90)
    ls = swing_lows(b, i - 1, 90)
    if len(hs) < 2 or len(ls) < 2:
        return False, 0.0
    c = candle(b, i)
    if c.close > hs[-1][1] and c.close - hs[-1][1] > 0.25 * a:
        return True, 0.7
    if c.close < ls[-1][1] and ls[-1][1] - c.close > 0.25 * a:
        return True, 0.7
    return False, 0.0


def det_choch(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 20:
        return False, 0.0
    before, now = structure_dir(b, i - 1, 90), structure_dir(b, i, 90)
    if (before, now) in ((BULL, BEAR), (BEAR, BULL)):
        return True, 0.7
    return False, 0.0


def det_fvg(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 2:
        return False, 0.0
    bull = b.high[i] > b.low[i - 2] and b.low[i] > b.high[i - 2] and b.high[i] - b.low[i - 2] > 0.5 * a
    bear = b.low[i] < b.high[i - 2] and b.high[i] > b.close[i] and b.high[i - 2] - b.low[i] > 0.5 * a
    if bull or bear:
        return True, 0.55
    return False, 0.0


def det_order_block(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 5:
        return False, 0.0
    ob = order_block(b, i, 60)
    if ob is None:
        return False, 0.0
    kind, lo, hi, k = ob
    c = candle(b, i)
    touched = (kind == "BULL" and c.low <= hi and c.close > lo) or (kind == "BEAR" and c.high >= lo and c.close < hi)
    return (touched, 0.7 if touched else 0.0)


def det_premium_discount(b: Bars, i: int, a: float) -> tuple[bool, float]:
    hs = [p for _, p in swing_highs(b, i, 140)]
    ls = [p for _, p in swing_lows(b, i, 140)]
    if not hs or not ls:
        return False, 0.0
    top, bottom = max(hs), min(ls)
    if top <= bottom:
        return False, 0.0
    pos = (b.close[i] - bottom) / (top - bottom)
    return (pos > 0.60 or pos < 0.40, 0.5)


def det_liquidity_void(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 1:
        return False, 0.0
    jump = abs(b.close[i] - b.close[i - 1])
    c = candle(b, i)
    return (jump > 2.5 * a and c.body > 0.8 * c.range, 0.5)


def det_wick_rejection(b: Bars, i: int, a: float) -> tuple[bool, float]:
    c = candle(b, i)
    if c.range < 1.0 * a:
        return False, 0.0
    if c.upper_wick > 0.6 * c.range or c.lower_wick > 0.6 * c.range:
        return True, 0.6
    return False, 0.0


def det_compression(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 80:
        return False, 0.0
    now, prior = atr(b, i, 14), atr(b, i - 60, 14)
    return (prior > 0 and now < 0.6 * prior, 0.5)


# ==========================================================================
# chart detectors
# ==========================================================================

def det_double_top(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 20:
        return False, 0.0
    hs, ls = swing_highs(b, i, 160), swing_lows(b, i, 160)
    if len(hs) < 2 or not ls:
        return False, 0.0
    p1, p2 = hs[-2][1], hs[-1][1]
    if abs(p1 - p2) > 0.4 * a:
        return False, 0.0
    troughs = [lo for idx, lo in ls if hs[-2][0] < idx <= hs[-1][0]]
    if not troughs:
        return False, 0.0
    neckline = max(troughs)
    c = candle(b, i)
    return (c.close < neckline - 0.15 * a, 0.75)


def det_double_bottom(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 20:
        return False, 0.0
    hs, ls = swing_highs(b, i, 160), swing_lows(b, i, 160)
    if len(ls) < 2 or not hs:
        return False, 0.0
    p1, p2 = ls[-2][1], ls[-1][1]
    if abs(p1 - p2) > 0.4 * a:
        return False, 0.0
    peaks = [hi for idx, hi in hs if ls[-2][0] < idx <= ls[-1][0]]
    if not peaks:
        return False, 0.0
    neckline = min(peaks)
    c = candle(b, i)
    return (c.close > neckline + 0.15 * a, 0.75)


def det_triple_top(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 30:
        return False, 0.0
    hs, ls = swing_highs(b, i, 200), swing_lows(b, i, 200)
    if len(hs) < 3 or not ls:
        return False, 0.0
    last3 = [p for _, p in hs[-3:]]
    if max(last3) - min(last3) > 0.5 * a:
        return False, 0.0
    troughs = [lo for idx, lo in ls if hs[-3][0] < idx <= hs[-1][0]]
    if not troughs:
        return False, 0.0
    return (candle(b, i).close < max(troughs) - 0.15 * a, 0.8)


def det_triple_bottom(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 30:
        return False, 0.0
    hs, ls = swing_highs(b, i, 200), swing_lows(b, i, 200)
    if len(ls) < 3 or not hs:
        return False, 0.0
    last3 = [p for _, p in ls[-3:]]
    if max(last3) - min(last3) > 0.5 * a:
        return False, 0.0
    peaks = [hi for idx, hi in hs if ls[-3][0] < idx <= ls[-1][0]]
    if not peaks:
        return False, 0.0
    return (candle(b, i).close > min(peaks) + 0.15 * a, 0.8)


def _h_and_s(b: Bars, i: int, a: float, inverse: bool) -> tuple[bool, float]:
    if i < 30:
        return False, 0.0
    if not inverse:
        piv = swing_highs(b, i, 200)
        if len(piv) < 3:
            return False, 0.0
        left, head, right = piv[-3][1], piv[-2][1], piv[-1][1]
        shape = head > left and head > right and abs(left - right) <= 0.5 * a
        if not shape:
            return False, 0.0
        troughs = [lo for idx, lo in swing_lows(b, i, 200) if piv[-3][0] < idx <= piv[-1][0]]
        if not troughs:
            return False, 0.0
        return (candle(b, i).close < max(troughs) - 0.15 * a, 0.85)
    piv = swing_lows(b, i, 200)
    if len(piv) < 3:
        return False, 0.0
    left, head, right = piv[-3][1], piv[-2][1], piv[-1][1]
    shape = head < left and head < right and abs(left - right) <= 0.5 * a
    if not shape:
        return False, 0.0
    peaks = [hi for idx, hi in swing_highs(b, i, 200) if piv[-3][0] < idx <= piv[-1][0]]
    if not peaks:
        return False, 0.0
    return (candle(b, i).close > min(peaks) + 0.15 * a, 0.85)


def det_hands(b: Bars, i: int, a: float) -> tuple[bool, float]:
    return _h_and_s(b, i, a, inverse=False)


def det_inverse_hands(b: Bars, i: int, a: float) -> tuple[bool, float]:
    return _h_and_s(b, i, a, inverse=True)


def _wedge(b: Bars, i: int, a: float, rising: bool) -> tuple[bool, float]:
    if i < 30:
        return False, 0.0
    hs, ls = swing_highs(b, i, 160), swing_lows(b, i, 160)
    if len(hs) < 2 or len(ls) < 2:
        return False, 0.0
    rising_struct = hs[-1][1] > hs[-2][1] and ls[-1][1] > ls[-2][1]
    falling_struct = hs[-1][1] < hs[-2][1] and ls[-1][1] < ls[-2][1]
    converging = (hs[-1][1] - ls[-1][1]) < 0.85 * (hs[-2][1] - ls[-2][1])
    want = rising_struct if rising else falling_struct
    if not (want and converging):
        return False, 0.0
    c = candle(b, i)
    broke_up = c.close > hs[-1][1] + 0.2 * a
    broke_down = c.close < ls[-1][1] - 0.2 * a
    return (broke_up or broke_down, 0.7 if (broke_up or broke_down) else 0.0)


def det_rising_wedge(b: Bars, i: int, a: float) -> tuple[bool, float]:
    return _wedge(b, i, a, rising=True)


def det_falling_wedge(b: Bars, i: int, a: float) -> tuple[bool, float]:
    return _wedge(b, i, a, rising=False)


def det_triangle(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 30:
        return False, 0.0
    hs, ls = swing_highs(b, i, 140), swing_lows(b, i, 140)
    if len(hs) < 2 or len(ls) < 2:
        return False, 0.0
    flat = 0.05 * a
    slope_res = (hs[-1][1] - hs[-2][1]) / max(1, hs[-1][0] - hs[-2][0])
    slope_sup = (ls[-1][1] - ls[-2][1]) / max(1, ls[-1][0] - ls[-2][0])
    res, sup = (hs[-1][1] + hs[-2][1]) / 2.0, (ls[-1][1] + ls[-2][1]) / 2.0
    if res <= sup:
        return False, 0.0
    c = candle(b, i)
    if abs(slope_res) < flat and slope_sup > flat and c.close > res + 0.2 * a:
        return True, 0.75
    if slope_res < -flat and abs(slope_sup) < flat and c.close < sup - 0.2 * a:
        return True, 0.75
    return (False, 0.0)


def det_channel(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 30:
        return False, 0.0
    hs, ls = swing_highs(b, i, 160), swing_lows(b, i, 160)
    if len(hs) < 2 or len(ls) < 2:
        return False, 0.0
    rise = hs[-1][1] - hs[-2][1]
    fall = ls[-1][1] - ls[-2][1]
    if abs(rise - fall) > 0.5 * a or abs(rise) < 0.05 * a:
        return False, 0.0
    return (True, 0.55)


def _flag(b: Bars, i: int, a: float, bull: bool) -> tuple[bool, float]:
    if i < 12:
        return False, 0.0
    pole_start = i - 10
    pole_end = i - 5
    if pole_start < 0:
        return False, 0.0
    if bull:
        pole = bars_slice_high(b, pole_start, pole_end) - bars_slice_low(b, pole_start, pole_end)
        recent_low = bars_slice_low(b, i - 4, i)
        recent_high = bars_slice_high(b, i - 4, i)
    else:
        pole = bars_slice_high(b, pole_start, pole_end) - bars_slice_low(b, pole_start, pole_end)
        recent_low = bars_slice_low(b, i - 4, i)
        recent_high = bars_slice_high(b, i - 4, i)
    if pole <= 0:
        return False, 0.0
    # a flag is a shallow counter-trend drift, then a break of the pole side
    flag_width = recent_high - recent_low
    shallow = flag_width < 0.5 * pole
    c = candle(b, i)
    if bull and shallow and c.close > recent_high:
        return True, 0.7
    if not bull and shallow and c.close < recent_low:
        return True, 0.7
    return False, 0.0


def bars_slice_high(b: Bars, start: int, end: int) -> float:
    s = max(0, start)
    return float(b.high[s : end + 1].max())


def bars_slice_low(b: Bars, start: int, end: int) -> float:
    s = max(0, start)
    return float(b.low[s : end + 1].min())


def det_bull_flag(b: Bars, i: int, a: float) -> tuple[bool, float]:
    return _flag(b, i, a, True)


def det_bear_flag(b: Bars, i: int, a: float) -> tuple[bool, float]:
    return _flag(b, i, a, False)


def det_cup_handle(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 40:
        return False, 0.0
    c = candle(b, i)
    # a cup: prior decline then recovery (U shape); handle: small pullback; now breakout
    mid = i - 30
    left_low = bars_slice_low(b, mid - 12, mid - 2)
    right_low = bars_slice_low(b, i - 6, i)
    left_high = bars_slice_high(b, mid - 14, mid - 10)
    right_high = bars_slice_high(b, i - 8, i)
    rounded = right_low > left_low and right_high > left_high
    if rounded and c.close > right_high:
        return True, 0.7
    return False, 0.0


def det_rectangle(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 25:
        return False, 0.0
    hs = [p for _, p in swing_highs(b, i - 5, 120)]
    ls = [p for _, p in swing_lows(b, i - 5, 120)]
    if len(hs) < 2 or len(ls) < 2:
        return False, 0.0
    top, bot = max(hs[-2:]), min(ls[-2:])
    flat = (max(hs[-2:]) - min(hs[-2:])) < 0.3 * a and (max(ls[-2:]) - min(ls[-2:])) < 0.3 * a
    if not flat or top - bot < 0.5 * a:
        return False, 0.0
    c = candle(b, i)
    if c.close > top:
        return True, 0.7
    if c.close < bot:
        return True, 0.7
    return False, 0.0


def det_rounding_bottom(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 35:
        return False, 0.0
    mid = i - 22
    lows = [bars_slice_low(b, k, k + 4) for k in range(mid - 12, mid, 2)]
    rising_tail = lows[-1] > lows[0]
    c = candle(b, i)
    recent_hi = bars_slice_high(b, i - 6, i)
    return (rising_tail and c.close > recent_hi, 0.7 if rising_tail else 0.0)


def det_diamond(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 40:
        return False, 0.0
    # expanding then contracting swings = diamond
    hs = swing_highs(b, i - 5, 200)
    ls = swing_lows(b, i - 5, 200)
    if len(hs) < 3 or len(ls) < 3:
        return False, 0.0
    w1 = hs[-2][1] - ls[-2][1]
    w0 = hs[-3][1] - ls[-3][1]
    w2 = hs[-1][1] - ls[-1][1]
    expanded_then_contracted = w1 > w0 and w2 < w1
    c = candle(b, i)
    if expanded_then_contracted and c.close < ls[-1][1]:
        return True, 0.7
    return False, 0.0


def det_broadening(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 40:
        return False, 0.0
    hs = swing_highs(b, i - 5, 240)
    ls = swing_lows(b, i - 5, 240)
    if len(hs) < 3 or len(ls) < 3:
        return False, 0.0
    w0 = hs[-3][1] - ls[-3][1]
    w2 = hs[-1][1] - ls[-1][1]
    if w2 <= w0:
        return False, 0.0
    c = candle(b, i)
    if c.close > hs[-1][1] or c.close < ls[-1][1]:
        return True, 0.7
    return False, 0.0


def det_sym_triangle(b: Bars, i: int, a: float) -> tuple[bool, float]:
    if i < 25:
        return False, 0.0
    hs = swing_highs(b, i - 5, 140)
    ls = swing_lows(b, i - 5, 140)
    if len(hs) < 2 or len(ls) < 2:
        return False, 0.0
    res = (hs[-1][1] + hs[-2][1]) / 2.0
    sup = (ls[-1][1] + ls[-2][1]) / 2.0
    if res <= sup:
        return False, 0.0
    c = candle(b, i)
    if c.close > res:
        return True, 0.7
    if c.close < sup:
        return True, 0.7
    return False, 0.0


# ==========================================================================
# helpers used by detectors
# ==========================================================================

def c_close(b: Bars, i: int) -> float:
    return float(b.close[i])


def conf_slope(direction: int) -> float:
    return 1.0 if direction == BULL else 0.4


def conf_at(value: float, lo: float, hi: float) -> float:
    return float(min(hi, max(lo, value)))


# ==========================================================================
# roster: registry id -> spider definition
#   playbook = (entry_atr, stop_atr, target_atr) in ATR units, the "diagram"
#   entry_atr > 0 means a limit pullback from the signal bar close
# ==========================================================================

@dataclass(frozen=True)
class Playbook:
    entry_atr: float
    stop_atr: float
    target_atr: float
    max_age_bars: int


@dataclass(frozen=True)
class SpiderDef:
    spider_id: str
    pattern: str
    family: str
    direction: int
    detect: object
    picture: Picture            # the one diagram this spider owns
    playbook: Playbook


def _c(spider_id, pattern, direction, detect, max_age=48) -> SpiderDef:
    picture = PICTURES_MAP[spider_id]
    return SpiderDef(
        spider_id,
        pattern,
        family_of(spider_id),
        direction,
        detect,
        picture,
        Playbook(picture.entry_atr, picture.stop_atr, picture.target_atr, max_age),
    )


def family_of(spider_id: str) -> str:
    base = "".join(ch for ch in spider_id[1:] if ch.isdigit())
    if not base:
        return "SMC"
    n = int(base)
    if n <= 5 or n == 1:
        return "Candlestick+SMC" if n == 1 else "SMC"
    if 6 <= n <= 15 or 65 <= n <= 76:
        return "Chart"
    if 40 <= n <= 64:
        return "Candlestick"
    return "SMC"


PICTURES_MAP = load_pictures()

ROSTER: tuple[SpiderDef, ...] = (
    # ---- candlestick: one spider, one picture each
    _c("P40", "Hammer", BULL, det_hammer),
    _c("P41", "Inverted Hammer", BULL, det_inverted_hammer),
    _c("P42", "Bullish Engulfing", BULL, det_bull_engulf),
    _c("P43", "Morning Star", BULL, det_morning_star),
    _c("P44", "Three White Soldiers", BULL, det_soldiers),
    _c("P45", "Piercing Line", BULL, det_piercing),
    _c("P46", "Bullish Harami", BULL, det_bull_harami),
    _c("P47", "Tweezer Bottom", BULL, det_tweezer_bottom),
    _c("P48", "Bullish Kicker", BULL, det_bull_kicker),
    _c("P49", "Bullish Marubozu", BULL, det_bull_marubozu),
    _c("P50", "Shooting Star", BEAR, det_shooting_star),
    _c("P51", "Hanging Man", BEAR, det_hanging_man),
    _c("P52", "Bearish Engulfing", BEAR, det_bear_engulf),
    _c("P53", "Evening Star", BEAR, det_evening_star),
    _c("P54", "Three Black Crows", BEAR, det_crows),
    _c("P55", "Dark Cloud Cover", BEAR, det_dark_cloud),
    _c("P56", "Bearish Harami", BEAR, det_bear_harami),
    _c("P57", "Tweezer Top", BEAR, det_tweezer_top),
    _c("P58", "Bearish Kicker", BEAR, det_bear_kicker),
    _c("P59", "Bearish Marubozu", BEAR, det_bear_marubozu),
    _c("P60", "Doji Indecision", NEUTRAL, det_doji),
    _c("P61", "Rising Three Methods", BULL, det_rising_three),
    _c("P62", "Falling Three Methods", BEAR, det_falling_three),
    _c("P63", "Abandoned Baby", NEUTRAL, det_abandoned_baby),
    _c("P64", "Upside Tasuki Gap", BULL, det_tasuki_gap),
    # ---- SMC
    _c("P02", "Liquidity Sweep", NEUTRAL, det_sweep),
    _c("P04", "BOS / MSS", NEUTRAL, det_bos),
    _c("P05", "Fair Value Gap", NEUTRAL, det_fvg),
    _c("P17", "CHoCH", NEUTRAL, det_choch),
    _c("P18", "Order Block", NEUTRAL, det_order_block),
    _c("P26", "Premium / Discount", NEUTRAL, det_premium_discount),
    _c("P34", "Liquidity Void", NEUTRAL, det_liquidity_void),
    _c("P35", "Wick Rejection", NEUTRAL, det_wick_rejection),
    _c("P39", "Range Compression", NEUTRAL, det_compression),
    # ---- chart
    _c("P06", "Double Top", BEAR, det_double_top, 96),
    _c("P07", "Double Bottom", BULL, det_double_bottom, 96),
    _c("P08", "Head & Shoulders", BEAR, det_hands, 96),
    _c("P09", "Inverse Head & Shoulders", BULL, det_inverse_hands, 96),
    _c("P10", "Rising Wedge", NEUTRAL, det_rising_wedge, 96),
    _c("P11", "Falling Wedge", NEUTRAL, det_falling_wedge, 96),
    _c("P12", "Triple Top", BEAR, det_triple_top, 120),
    _c("P13", "Triple Bottom", BULL, det_triple_bottom, 120),
    _c("P68", "Ascending Triangle", BULL, det_triangle, 96),
    _c("P69", "Descending Triangle", BEAR, det_triangle, 96),
    _c("P76", "Channel", NEUTRAL, det_channel, 96),
    # ---- expanded chart roster
    _c("P70", "Bullish Flag", BULL, det_bull_flag, 60),
    _c("P70b", "Bearish Flag", BEAR, det_bear_flag, 60),
    _c("P71", "Cup & Handle", BULL, det_cup_handle, 120),
    _c("P72", "Rectangle", NEUTRAL, det_rectangle, 96),
    _c("P73", "Rounding Bottom", BULL, det_rounding_bottom, 120),
    _c("P74", "Diamond Top", BEAR, det_diamond, 120),
    _c("P75", "Broadening Wedge", NEUTRAL, det_broadening, 120),
    _c("P65", "Symmetrical Triangle", NEUTRAL, det_sym_triangle, 96),
    _c("P66", "Head & Shoulders v2", NEUTRAL, det_hands, 96),
)

# context-only patterns inform the net but never trigger a trade
CONTEXT_IDS = frozenset({"P26", "P34", "P39", "P60"})
