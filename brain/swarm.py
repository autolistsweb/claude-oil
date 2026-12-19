"""The swarm: every spider runs on the same bar, each with its own online
weights (requirement 3), and the net combines them into one decision.

Learning is online logistic regression per spider, plus a net-level weight for
each spider, updated from the realised outcome of trades the spider actually
contributed to (requirement 6's feedback loop).
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from bardata import Bars, TF_MINUTES
from features import atr, candle, structure_dir, vol_rank
from session_spider import SessionSpider, session_labels, utc_hour
from spiders import BULL, BEAR, NEUTRAL, CONTEXT_IDS, ROSTER, SpiderDef, Vote

WEIGHTS_PATH = Path(__file__).resolve().parent / "spider_weights.json"

FEATURE_NAMES = (
    "conf",          # detector confidence
    "age",           # bars since this spider last fired (normalised)
    "body",          # signal bar body / ATR
    "vol",           # signal bar volume / average volume
    "htf",           # higher-timeframe structure agrees with direction
    "spread",        # spread / ATR (cost of trading now)
    "bias",          # swarm bias at this bar, -1..1
    "session",       # clock spider: how tradeable this time window is, 0..1
    "tzlean",        # clock spider: does this window pay for longs or shorts
)
N_FEATURES = len(FEATURE_NAMES)

AGE_SCALE = 60.0

# Priors, not a claim of edge. Without them every weight is 0, every score is 0,
# and nothing can ever trade — so nothing can ever be learned from.
PRIOR_WEIGHTS = np.array(
    [
        0.85,   # conf   — trust the detector that actually matched
        0.15,   # age    — a spider that just fired is repeating itself
        0.20,   # body   — a meaty signal bar is a better signal bar
        0.10,   # vol    — participation
        0.30,   # htf    — higher-timeframe structure agreeing
        0.10,   # spread — cheap to trade right now
        0.25,   # bias   — other spiders agreeing
        0.45,   # session— this time window is historically tradeable
        0.30,   # tzlean — this window historically pays for this direction
    ],
    dtype=np.float64,
)
PRIOR_BIAS = 0.15


def sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


@dataclass
class SpiderState:
    """One spider instance: own weights, own age, own track record."""
    def_ : SpiderDef
    weights: np.ndarray = field(default=None, repr=False)   # type: ignore[assignment]
    bias: float = 0.0
    last_fired: int = -10_000
    age: int = 0
    signals: int = 0
    wins: int = 0
    trades: int = 0
    pnl_atr: float = 0.0
    last_trade_id: int = -1

    def __post_init__(self) -> None:
        if self.weights is None:
            self.weights = PRIOR_WEIGHTS.copy()
            self.bias = PRIOR_BIAS

    @property
    def spider_id(self) -> str:
        return self.def_.spider_id

    def on_bar(self, i: int) -> None:
        self.age = i - self.last_fired

    def score(self, feats: np.ndarray) -> float:
        return float(np.dot(self.weights, feats) + self.bias)

    def update(self, feats: np.ndarray, label: float, lr: float = 0.05) -> None:
        """label = +1 trade won, -1 trade lost, 0 no trade."""
        grad = label - sigmoid(float(np.dot(self.weights, feats) + self.bias))
        self.weights += lr * grad * feats
        self.bias += lr * grad
        cap = 6.0
        np.clip(self.weights, -cap, cap, out=self.weights)
        self.bias = max(-cap, min(cap, self.bias))


def spider_features(
    state: SpiderState,
    b: Bars,
    i: int,
    vote: Vote,
    bias: float,
    session_q: float = 0.5,
    tz_lean: float = 0.0,
) -> np.ndarray:
    a = max(atr(b, i, 14), 1e-9)
    c = candle(b, i)
    want = vote.direction if vote.direction != 0 else state.def_.direction
    htf = 0.0
    if want:
        d1 = structure_dir(b, i, 60)
        htf = 1.0 if d1 == want else (-1.0 if d1 == -want else 0.0)
    spread_ratio = float(b.spread[i]) * _point_cost(b) / a if a > 0 else 0.0
    # does the window's own lean agree with this trade's direction?
    tz_agree = tz_lean * want if want else 0.0
    feats = np.array(
        [
            vote.conf,
            1.0 - min(1.0, state.age / AGE_SCALE),
            min(3.0, c.body / a) / 3.0,
            min(3.0, vol_rank(b, i, 20)) / 3.0,
            htf,
            1.0 - min(1.0, spread_ratio * 4.0),
            float(np.clip(bias, -1.0, 1.0)),
            float(np.clip(session_q, 0.0, 1.0)),
            float(np.clip(tz_agree, -1.0, 1.0)),
        ],
        dtype=np.float64,
    )
    return feats


def _point_cost(b: Bars) -> float:
    """Spread is stored in points; convert to price units."""
    peak = float(np.abs(b.close[max(0, len(b) - 200) :]).max()) if len(b) else 1.0
    return 0.01 if peak > 10 else 0.0001


@dataclass
class Decision:
    direction: int
    entry: float
    stop: float
    target: float
    spider_id: str
    pattern: str
    net_score: float
    voters: list[str]
    votes: list[Vote]
    feats: dict[str, np.ndarray] = field(default_factory=dict)
    session_quality: float = 0.5
    bar_index: int = 0
    session_labels: list[str] = field(default_factory=list)


class Swarm:
    def __init__(self, weights: dict[str, dict] | None = None, target_cap_atr: float | None = None) -> None:
        self.spiders: dict[str, SpiderState] = {d.spider_id: SpiderState(d) for d in ROSTER}
        self.clock = SessionSpider()          # the time-zone spider
        self.session_gate = 0.30              # refuse trades below this window quality
        self.target_cap_atr = target_cap_atr  # scalper: bank before the full target
        if weights:
            self.load(weights)

    # ---- roster -------------------------------------------------------
    def __len__(self) -> int:
        return len(self.spiders)

    # ---- one bar ------------------------------------------------------
    def votes_on(self, b: Bars, i: int) -> list[Vote]:
        out: list[Vote] = []
        a = max(atr(b, i, 14), 1e-9)
        if i < 5 or a <= 0:
            return out
        self.clock.observe_bar(b, i, a)

        for state in self.spiders.values():
            state.on_bar(i)
            ok, conf = state.def_.detect(b, i, a)
            if not ok:
                continue
            direction = state.def_.direction
            if direction == NEUTRAL:
                # SMC pattern detectors that can go either way read the bias here
                direction = _neutral_direction(b, i, a, state.def_.spider_id)
            if direction == 0:
                continue
            vote = self._playbook_vote(state, b, i, a, direction, conf)
            if vote is not None:
                state.signals += 1
                state.last_fired = i
                out.append(vote)
        return out

    def _playbook_vote(self, state: SpiderState, b: Bars, i: int, a: float, direction: int, conf: float) -> Vote | None:
        pb = state.def_.playbook
        if pb.stop_atr <= 0:
            return None  # context-only pattern
        close = float(b.close[i])
        offset = pb.entry_atr * a * direction
        entry = close + offset
        stop = entry - pb.stop_atr * a * direction
        # scalper mode caps the take-profit so small wins bank fast and turn over
        target_atr = pb.target_atr
        if self.target_cap_atr and self.target_cap_atr > 0:
            target_atr = min(target_atr, self.target_cap_atr)
        target = entry + target_atr * a * direction
        if stop <= 0 or target <= 0 or stop == target:
            return None
        return Vote(
            spider_id=state.spider_id,
            pattern=state.def_.pattern,
            family=state.def_.family,
            direction=direction,
            conf=conf,
            entry=entry,
            stop=stop,
            target=target,
            reason=f"{state.def_.pattern} @ bar {i} ATR={a:.5f}",
        )

    # ---- combine ------------------------------------------------------
    def decide(self, b: Bars, i: int, votes: list[Vote] | None = None) -> Decision | None:
        votes = votes if votes is not None else self.votes_on(b, i)
        if not votes:
            return None

        session_q = self.clock.quality(b, i)
        if session_q < self.session_gate or self.clock.is_news_quiet(b, i):
            return None
        tz_lean = self.clock.direction_lean(b, i)

        bias = _swarm_bias(votes)
        scored: list[tuple[float, Vote, np.ndarray]] = []
        for vote in votes:
            state = self.spiders[vote.spider_id]
            feats = spider_features(state, b, i, vote, bias, session_q, tz_lean)
            score = state.score(feats) * vote.conf
            if vote.spider_id in CONTEXT_IDS:
                score *= 0.35
            scored.append((score, vote, feats))

        scored.sort(key=lambda t: t[0], reverse=True)
        lead = scored[0]
        if lead[0] <= 0.0:
            return None

        voters = [vote.spider_id for score, vote, _feats in scored if score > 0][:5]
        net = float(sum(score for score, _vote, _feats in scored if score > 0))
        return Decision(
            direction=lead[1].direction,
            entry=lead[1].entry,
            stop=lead[1].stop,
            target=lead[1].target,
            spider_id=lead[1].spider_id,
            pattern=lead[1].pattern,
            net_score=net,
            voters=voters,
            votes=votes,
            feats={vote.spider_id: feats for _score, vote, feats in scored},
            session_quality=session_q,
            bar_index=i,
            session_labels=session_labels(utc_hour(int(b.time[i]), self.clock.offset_hours)),
        )

    # ---- learn from a realised trade ----------------------------------
    def learn(self, decision: Decision, feats_by_spider: dict[str, np.ndarray], result: float, lr: float = 0.05) -> None:
        """result = +1 won, -1 lost, in either direction relative to the trade."""
        for spider_id in decision.voters:
            state = self.spiders.get(spider_id)
            feats = feats_by_spider.get(spider_id)
            if state is None or feats is None:
                continue
            state.update(feats, result, lr)
        state = self.spiders[decision.spider_id]
        state.trades += 1
        # the lead spider gets the strongest credit/blame
        state.update(feats_by_spider.get(decision.spider_id, np.ones(N_FEATURES)), result, lr * 2.0)

    def record_outcome(self, spider_id: str, pnl_atr: float) -> None:
        state = self.spiders.get(spider_id)
        if state is None:
            return
        state.pnl_atr += pnl_atr
        if pnl_atr > 0:
            state.wins += 1

    # ---- persist ------------------------------------------------------
    def to_dict(self) -> dict:
        out: dict[str, dict] = {}
        for sid, st in self.spiders.items():
            out[sid] = {
                "pattern": st.def_.pattern,
                "family": st.def_.family,
                "direction": st.def_.direction,
                "weights": [round(float(w), 6) for w in st.weights],
                "bias": round(float(st.bias), 6),
                "signals": st.signals,
                "trades": st.trades,
                "wins": st.wins,
                "pnl_atr": round(st.pnl_atr, 4),
                "playbook": [st.def_.playbook.entry_atr, st.def_.playbook.stop_atr, st.def_.playbook.target_atr],
            }
        return {
            "features": list(FEATURE_NAMES),
            "spiders": out,
            "session": self.clock.to_dict(),
            "session_gate": self.session_gate,
        }

    def save(self, path: Path = WEIGHTS_PATH) -> None:
        path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")

    def load(self, weights: dict, path: Path | None = None) -> None:
        if "session" in weights:
            self.clock = SessionSpider.from_dict(weights["session"])
            self.session_gate = float(weights.get("session_gate", self.session_gate))
        blob = weights.get("spiders", weights)
        for sid, data in blob.items():
            state = self.spiders.get(sid)
            if state is None:
                continue
            w = data.get("weights")
            if isinstance(w, list) and len(w) == N_FEATURES:
                state.weights = np.asarray(w, dtype=np.float64)
            state.bias = float(data.get("bias", 0.0))
            state.signals = int(data.get("signals", 0))
            state.trades = int(data.get("trades", 0))
            state.wins = int(data.get("wins", 0))
            state.pnl_atr = float(data.get("pnl_atr", 0.0))

    @classmethod
    def load_from_disk(cls, path: Path = WEIGHTS_PATH) -> "Swarm":
        swarm = cls()
        if path.exists():
            try:
                swarm.load(json.loads(path.read_text(encoding="utf-8")))
            except (json.JSONDecodeError, OSError):
                pass
        return swarm

    def summary_rows(self) -> list[dict]:
        rows = []
        for sid, st in self.spiders.items():
            rows.append(
                {
                    "spider_id": sid,
                    "pattern": st.def_.pattern,
                    "family": st.def_.family,
                    "signals": st.signals,
                    "trades": st.trades,
                    "wins": st.wins,
                    "hit_rate": round(st.wins / st.trades, 4) if st.trades else 0.0,
                    "pnl_atr": round(st.pnl_atr, 3),
                    "bias_weight": round(float(st.bias), 4),
                }
            )
        rows.sort(key=lambda r: (-r["pnl_atr"], r["spider_id"]))
        return rows


# ==========================================================================
# helpers
# ==========================================================================

def _swarm_bias(votes: list[Vote]) -> float:
    if not votes:
        return 0.0
    total = sum(v.direction * v.conf for v in votes)
    scale = sum(v.conf for v in votes) or 1.0
    return float(np.clip(total / scale, -1.0, 1.0))


def _neutral_direction(b: Bars, i: int, a: float, spider_id: str) -> int:
    """For sweep/BOS/FVG/OB/wedge patterns the direction comes from price action."""
    c = candle(b, i)
    if spider_id == "P02":
        # a reclaimed sweep trades against the extreme that was taken out
        prior_hi = float(b.high[max(0, i - 20) : i].max())
        prior_lo = float(b.low[max(0, i - 20) : i].min())
        if c.high > prior_hi and c.close < prior_hi:
            return BEAR
        if c.low < prior_lo and c.close > prior_lo:
            return BULL
        return 0
    if spider_id == "P35":
        if c.upper_wick > 0.6 * c.range:
            return BEAR
        if c.lower_wick > 0.6 * c.range:
            return BULL
        return 0
    if spider_id == "P05":
        gap_up = b.high[i] > b.low[i - 2] and b.low[i] > b.high[i - 2]
        return BULL if gap_up else BEAR
    if spider_id == "P18":
        ob = _ob_dir(b, i)
        return ob
    if spider_id in ("P04", "P17", "P10", "P11", "P76"):
        return BULL if c.close > c.open else BEAR
    return 0


def _ob_dir(b: Bars, i: int) -> int:
    for k in range(i - 1, max(0, i - 60), -1):
        cur = candle(b, k + 1)
        prev = candle(b, k)
        if abs(cur.close - cur.open) <= 1.2 * max(atr(b, i, 14), 1e-9):
            continue
        if prev.bear and cur.close > prev.high:
            return BULL
        if prev.bull and cur.close < prev.low:
            return BEAR
    return 0
