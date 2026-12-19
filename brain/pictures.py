"""Picture specs: every spider owns exactly ONE candlestick diagram that shows
its entry point, stop-loss, take-profit and exit. The diagram is not decoration
— it is the spec. Entry/SL/TP distances here are the numbers the EA uses, and
the same numbers render the picture.

shape = candle sequence drawn in the picture, in units of ATR:
  token = "dir:w:h"   dir b/bear, u/up, d/doji ; w = body, h = total range
"""
from __future__ import annotations

from dataclasses import dataclass

# (spider_id, pattern, direction, shape tokens, entry, sl, tp, exit_note)
# entry  : ATR offset from signal-bar close toward the trade (+ = pullback limit)
# sl     : ATR beyond the pattern's invalidation edge
# tp     : ATR from entry
PICTURES: list[tuple[str, str, int, str, float, float, float, str]] = [
    # ---------------- candlestick ----------------
    ("P40", "Hammer", 1, "d,bear_small,hammer", 0.15, 1.0, 2.0, "invalid if low breaks hammer low"),
    ("P41", "Inverted Hammer", 1, "d,doji_small,inverted", 0.15, 1.0, 2.0, "confirmed by next bar closing above inverted high"),
    ("P42", "Bullish Engulfing", 1, "bear,bull_big", 0.10, 1.2, 2.2, "invalid if engulf low breaks"),
    ("P43", "Morning Star", 1, "bear,bear_small,doji,bull_big", 0.20, 1.4, 2.8, "SL below star low; TP = first resistance"),
    ("P44", "Three White Soldiers", 1, "bull,bull,bull", 0.25, 1.5, 2.5, "exit early if 4th bull fails to open inside 3rd"),
    ("P45", "Piercing Line", 1, "bear,bull_pierce", 0.15, 1.1, 2.0, "invalid below bear low"),
    ("P46", "Bullish Harami", 1, "bear_big,doji_inside", 0.30, 1.0, 1.8, "entry only on break of harami high"),
    ("P47", "Tweezer Bottom", 1, "bear,doji,bull_same_low", 0.20, 1.0, 2.0, "SL below both lows"),
    ("P48", "Bullish Kicker", 1, "bear,gap_bull_big", 0.10, 1.3, 2.4, "SL below kicker open (the gap)"),
    ("P49", "Bullish Marubozu", 1, "bear_small,bull_marubozu", 0.30, 1.5, 2.0, "entry at 38% retrace of the marubozu body"),
    ("P50", "Shooting Star", -1, "bull_small,star_upper", 0.15, 1.0, 2.0, "invalid above star high"),
    ("P51", "Hanging Man", -1, "bull,bull_small,hammer_high_pos", 0.15, 1.0, 2.0, "SL above hanging-man high"),
    ("P52", "Bearish Engulfing", -1, "bull,bear_big", 0.10, 1.2, 2.2, "invalid if engulf high breaks"),
    ("P53", "Evening Star", -1, "bull,bull_small,doji,bear_big", 0.20, 1.4, 2.8, "SL above star high"),
    ("P54", "Three Black Crows", -1, "bear,bear,bear", 0.25, 1.5, 2.5, "exit early if a bull closes above prior open"),
    ("P55", "Dark Cloud Cover", -1, "bull,bear_dark", 0.15, 1.1, 2.0, "invalid above bull high"),
    ("P56", "Bearish Harami", -1, "bull_big,doji_inside", 0.30, 1.0, 1.8, "entry only on break of harami low"),
    ("P57", "Tweezer Top", -1, "bull,doji,bear_same_high", 0.20, 1.0, 2.0, "SL above both highs"),
    ("P58", "Bearish Kicker", -1, "bull,gap_bear_big", 0.10, 1.3, 2.4, "SL above kicker open (the gap)"),
    ("P59", "Bearish Marubozu", -1, "bull_small,bear_marubozu", 0.30, 1.5, 2.0, "entry at 38% retrace"),
    ("P60", "Doji Indecision", 0, "bull,doji,bear_small", 0.00, 0.0, 0.0, "picture only: shows the indecision bar, no trade"),
    ("P61", "Rising Three Methods", 1, "bull_big,bear,bear,bear,bull_big", 0.20, 1.2, 2.2, "SL below lowest middle bear"),
    ("P62", "Falling Three Methods", -1, "bear_big,bull,bull,bull,bear_big", 0.20, 1.2, 2.2, "SL above highest middle bull"),
    ("P63", "Abandoned Baby", 1, "bear,gap_doji_gap,bull", 0.15, 1.2, 3.0, "SL below the isolated doji"),
    ("P64", "Upside Tasuki Gap", 1, "bull,gap_bull,bear_partial", 0.20, 1.1, 2.0, "SL below gap origin"),

    # ---------------- SMC ----------------
    ("P02", "Liquidity Sweep", 0, "bull_small,spike_high,close_inside", 0.20, 1.2, 2.5, "SL above the swept high"),
    ("P04", "BOS / MSS", 0, "range,range,break_out", 0.20, 1.3, 2.6, "SL back inside broken structure"),
    ("P05", "Fair Value Gap", 0, "big_gap_up,fill_bar", 0.35, 1.2, 2.4, "entry at gap mid, SL below gap low"),
    ("P17", "CHoCH", 0, "hh_hl,lh_break", 0.20, 1.3, 2.6, "SL beyond the last valid swing"),
    ("P18", "Order Block", 0, "last_opp_candle,displacement,retest", 0.30, 1.2, 2.5, "entry at OB retest, SL beyond OB far edge"),
    ("P26", "Premium / Discount", 0, "range_premium_discount", 0.00, 0.0, 0.0, "picture only: shows the 50% equilibrium line"),
    ("P34", "Liquidity Void", 0, "flat,vertical_jump", 0.00, 0.0, 0.0, "picture only: void is a caution zone"),
    ("P35", "Wick Rejection", 0, "approach,rejection_wick", 0.15, 1.0, 2.0, "SL beyond the rejection wick tip"),
    ("P39", "Range Compression", 0, "shrinking_bars", 0.00, 0.0, 0.0, "picture only: compression, wait for the break"),

    # ---------------- chart ----------------
    ("P06", "Double Top", -1, "peak,trough,peak,neckline_break", 0.25, 1.6, 3.0, "SL above second peak"),
    ("P07", "Double Bottom", 1, "trough,peak,trough,neckline_break", 0.25, 1.6, 3.0, "SL below second trough"),
    ("P08", "Head & Shoulders", -1, "lsh,head,rsh,neckline_break", 0.30, 1.8, 3.5, "SL above right shoulder"),
    ("P09", "Inverse Head & Shoulders", 1, "lsr,head_low,rsr,neckline_break", 0.30, 1.8, 3.5, "SL below right shoulder low"),
    ("P10", "Rising Wedge", 0, "converge_up,break_down", 0.25, 1.6, 3.0, "SL above last wedge high"),
    ("P11", "Falling Wedge", 0, "converge_down,break_up", 0.25, 1.6, 3.0, "SL below last wedge low"),
    ("P12", "Triple Top", -1, "peak,peak,peak,neckline_break", 0.30, 1.8, 3.5, "SL above third peak"),
    ("P13", "Triple Bottom", 1, "trough,trough,trough,neckline_break", 0.30, 1.8, 3.5, "SL below third trough"),
    ("P68", "Ascending Triangle", 1, "flat_res,rising_sup,break_up", 0.25, 1.5, 3.0, "SL below last swing low"),
    ("P69", "Descending Triangle", -1, "falling_res,flat_sup,break_down", 0.25, 1.5, 3.0, "SL above last swing high"),
    ("P70", "Bullish Flag", 1, "pole,flag_bull,break_up", 0.20, 1.2, 2.4, "SL below flag low; entry on flag break"),
    ("P70b", "Bearish Flag", -1, "pole,flag_bear,break_down", 0.20, 1.2, 2.4, "SL above flag high; entry on flag break"),
    ("P71", "Cup & Handle", 1, "cup,handle,break_out", 0.30, 1.6, 3.2, "SL below handle low; target = cup height"),
    ("P72", "Rectangle", 0, "flat_band,break", 0.25, 1.4, 2.8, "SL beyond the range edge; direction = break"),
    ("P73", "Rounding Bottom", 1, "u_curve,break_out", 0.30, 1.6, 3.0, "SL below curve low; exit on measured move"),
    ("P74", "Diamond Top", -1, "diamond,break_down", 0.30, 1.6, 3.2, "SL above diamond high; measured move target"),
    ("P75", "Broadening Wedge", 0, "expanding_band,break", 0.30, 1.6, 3.0, "SL beyond the last outer swing; volatility expansion"),
    ("P65", "Symmetrical Triangle", 0, "converging_band,break", 0.25, 1.5, 3.0, "SL beyond the last inner swing; break direction"),
    ("P66", "Head & Shoulders v2", 0, "lsh,head,rsh,neckline", 0.30, 1.8, 3.5, "same geometry as P08/P09; listed for the source image"),
    ("P76", "Channel", 0, "rising_channel_touch", 0.30, 1.5, 2.5, "SL beyond the opposite channel line"),
]


@dataclass(frozen=True)
class Picture:
    spider_id: str
    pattern: str
    direction: int
    shape: str
    entry_atr: float
    stop_atr: float
    target_atr: float
    exit_note: str

    @property
    def tradable(self) -> bool:
        return self.stop_atr > 0 and self.target_atr > 0


def load_pictures() -> dict[str, Picture]:
    return {
        pid: Picture(pid, pattern, direction, shape, entry, sl, tp, note)
        for (pid, pattern, direction, shape, entry, sl, tp, note) in PICTURES
    }
