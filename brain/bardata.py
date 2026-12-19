"""Load MT4 bar CSVs exported by SpiderHarvest.mq4 into numpy arrays."""
from __future__ import annotations

import csv
import datetime as dt
from dataclasses import dataclass
from pathlib import Path

import numpy as np

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
TF_MINUTES = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60}


@dataclass
class Bars:
    symbol: str
    tf: str
    time: np.ndarray      # int64 unix seconds
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    spread: np.ndarray

    def __len__(self) -> int:
        return self.time.shape[0]

    def window(self, i: int, n: int) -> slice:
        return slice(max(0, i - n + 1), i + 1)


def bars_path(symbol: str, tf: str) -> Path:
    return DATA_DIR / f"bars_{symbol}_{tf}.csv"


def load_bars(symbol: str, tf: str) -> Bars | None:
    path = bars_path(symbol, tf)
    if not path.exists():
        return None

    t, o, h, l, c, v, s = [], [], [], [], [], [], []
    with path.open(newline="", encoding="utf-8", errors="replace") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if header is None:
            return None
        for row in reader:
            if len(row) < 6:
                continue
            stamp = row[0].strip()
            for fmt in ("%Y.%m.%d %H:%M", "%Y.%m.%d %H:%M:%S", "%Y.%m.%d:%H:%M"):
                try:
                    parsed = dt.datetime.strptime(stamp, fmt)
                    break
                except ValueError:
                    parsed = None
            if parsed is None:
                continue
            t.append(int(parsed.timestamp()))
            o.append(float(row[1]))
            h.append(float(row[2]))
            l.append(float(row[3]))
            c.append(float(row[4]))
            v.append(float(row[5]) if len(row) > 5 and row[5].strip() else 0.0)
            s.append(float(row[6]) if len(row) > 6 and row[6].strip() else 0.0)

    if not t:
        return None

    time = np.asarray(t, dtype=np.int64)
    order = np.argsort(time, kind="stable")
    take = lambda a: np.asarray(a, dtype=np.float64)[order]  # noqa: E731

    return Bars(
        symbol=symbol,
        tf=tf,
        time=time[order],
        open=take(o),
        high=take(h),
        low=take(l),
        close=take(c),
        volume=take(v),
        spread=take(s),
    )


def available_datasets() -> list[tuple[str, str, int]]:
    out = []
    for path in sorted(DATA_DIR.glob("bars_*.csv")):
        stem = path.name[len("bars_"):-len(".csv")]
        symbol, _, tf = stem.rpartition("_")
        if tf in TF_MINUTES and path.stat().st_size > 64:
            rows = sum(1 for _ in path.open(encoding="utf-8", errors="replace")) - 1
            out.append((symbol, tf, rows))
    return out
