"""Pull real gold and oil history and write it as MT4-format bar CSVs.

Uses Yahoo's chart endpoint (COMEX gold GC=F, WTI crude CL=F) in 1-hour bars,
chunked because Yahoo caps 1h data at 730 days. Output filenames match what
bardata.py and the bridge expect, so the backtest and the live swarm read the
same shape of file.

Important: 1-hour bars are the finest Yahoo offers. M1/M5/M15 history must come
from MT4 itself via SpiderHarvest.mq4. This script gives you a real, honest
H1 dataset to validate the swarm on now.

    python fetch_history.py               # gold + oil, 2 years of H1
    python fetch_history.py --days 730
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"

# your broker's names -> Yahoo symbols
SOURCES = {
    "XAUUSD": {"yahoo": "GC=F", "spread_points": 35, "digits": 2},
    "USOil": {"yahoo": "CL=F", "spread_points": 30, "digits": 2},
}

RANGES = ["3mo", "3mo", "3mo", "3mo"]     # four 3-month pulls = ~1 year
CHUNK_LIMIT_DAYS = 170


def fetch_chunk(yahoo_symbol: str, interval: str, span: str, crumb_hint: str = "") -> dict | None:
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(yahoo_symbol)}"
        f"?interval={interval}&range={span}&includePrePost=false"
    )
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as exc:
        print(f"  fetch failed ({span}): {exc}")
        return None


def bars_from_payload(payload: dict) -> list[dict]:
    try:
        result = payload["chart"]["result"][0]
        stamps = result["timestamp"]
        quote = result["indicators"]["quote"][0]
    except (KeyError, IndexError, TypeError):
        return []

    out = []
    for i, stamp in enumerate(stamps):
        try:
            o, h, l, c = quote["open"][i], quote["high"][i], quote["low"][i], quote["close"][i]
        except (KeyError, TypeError, IndexError):
            continue
        if None in (o, h, l, c) or h < l or h <= 0:
            continue
        vol = quote.get("volume") or []
        v = vol[i] if i < len(vol) and vol[i] is not None else 0
        out.append({"time": int(stamp), "open": o, "high": h, "low": l, "close": c, "volume": int(v)})
    return out


def fetch_history(yahoo_symbol: str, interval: str, days: int) -> list[dict]:
    """Walk backwards in chunks so we stay inside Yahoo's 1h window limits."""
    collected: dict[int, dict] = {}
    spans = ["1mo", "3mo", "6mo", "1y"] if days <= 365 else ["1mo", "3mo", "6mo", "1y", "1y"]

    # Yahoo also supports period1/period2 which lets us page further back
    now = int(time.time())
    window = 86_400 * min(days, CHUNK_LIMIT_DAYS)
    start = now - window * 8
    for k in range(8):
        p1 = start + k * window
        p2 = min(p1 + window, now)
        if p1 >= now:
            break
        url = (
            f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(yahoo_symbol)}"
            f"?interval={interval}&period1={p1}&period2={p2}&includePrePost=false"
        )
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            print(f"  chunk {k + 1}/8 failed: {exc}")
            time.sleep(1.5)
            continue
        rows = bars_from_payload(payload)
        for r in rows:
            collected[r["time"]] = r
        print(f"  chunk {k + 1}/8: {len(rows)} bars  "
              f"{datetime.fromtimestamp(p1, tz=timezone.utc):%Y-%m-%d} -> {datetime.fromtimestamp(p2, tz=timezone.utc):%Y-%m-%d}")
        time.sleep(0.6)

    _ = spans  # spans kept only as a fallback reference
    return [collected[t] for t in sorted(collected)]


def write_mt4_csv(symbol: str, tf: str, bars: list[dict], spread_points: int, digits: int) -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = DATA_DIR / f"bars_{symbol}_{tf}.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["time", "open", "high", "low", "close", "tick_volume", "spread", "source"])
        for b in bars:
            stamp = datetime.fromtimestamp(b["time"], tz=timezone.utc).strftime("%Y.%m.%d %H:%M")
            writer.writerow(
                [stamp, f"{b['open']:.{digits}f}", f"{b['high']:.{digits}f}",
                 f"{b['low']:.{digits}f}", f"{b['close']:.{digits}f}", b["volume"], spread_points, "yahoo"]
            )
    return path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=730, help="history depth in days (max ~730 for 1h bars)")
    ap.add_argument("--tf", default="H1", help="written timeframe label (data is 1-hour)")
    args = ap.parse_args()

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    results = []
    for symbol, meta in SOURCES.items():
        print(f"\n{symbol}  <-  {meta['yahoo']}")
        bars = fetch_history(meta["yahoo"], "1h", args.days)
        if not bars:
            print("  no bars returned")
            continue
        path = write_mt4_csv(symbol, args.tf, bars, meta["spread_points"], meta["digits"])
        first = datetime.fromtimestamp(bars[0]["time"], tz=timezone.utc)
        last = datetime.fromtimestamp(bars[-1]["time"], tz=timezone.utc)
        print(f"  wrote {path.name}: {len(bars)} bars  {first:%Y-%m-%d} -> {last:%Y-%m-%d}")
        results.append((symbol, args.tf, len(bars), str(first.date()), str(last.date())))

    print("\nsummary")
    for symbol, tf, n, a, b in results:
        print(f"  {symbol:8s} {tf:3s} {n:6d} bars  {a} -> {b}")
    if not results:
        print("  nothing downloaded - check internet access")
        return 1
    print("\nNext: python -I run_swarm.py")
    print("For M1/M5/M15 history, run SpiderHarvest in MT4 (Yahoo does not offer sub-hour bars).")
    return 0


if __name__ == "__main__":
    import urllib.parse  # noqa: PLC0415

    sys.exit(main())
