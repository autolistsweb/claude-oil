"""Spider swarm connector — an MCP server that uses only the Python standard
library, so it works even when pip has nothing to install.

Transport: MCP over stdio (JSON-RPC 2.0).
Registers with Claude Code as:   claude mcp add spider-swarm -- python connector.py

Tools exposed:
  swarm_status        live state of every chart, spider count, learned weights
  spider_report       per-spider track record (signals/trades/hit rate/net ATR)
  session_report      what the clock spider learned about each trading window
  spider_pictures     the entry/SL/TP diagram spec for every spider
  last_decision       the decision most recently written to each chart
  outcome_history     realised trades reported back by the EA
  run_walkforward     train/out-of-sample run over the harvested bar data
  harvest_bars        compile + instructions for pulling bars out of MT4
  reset_weights       wipe learned weights back to priors
  set_config          change symbols/timeframes/risk thresholds
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

CONFIG_PATH = HERE.parent / "swarm_config.json"


# ------------------------------------------------------------------ config
def load_config() -> dict:
    from bridge import DEFAULT_CONFIG  # noqa: PLC0415

    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            pass
    return cfg


# ------------------------------------------------------------------ tools
def tool_swarm_status(args: dict) -> dict:
    from bridge import Bridge  # noqa: PLC0415

    cfg = load_config()
    bridge = Bridge(cfg)
    charts = []
    for key, buf in bridge.buffers.items():
        bars = buf.bars
        charts.append(
            {
                "chart": key,
                "bars_loaded": 0 if bars is None else len(bars),
                "last_bar": None if bars is None else int(bars.time[-1]),
                "decision_pending": key in bridge.pending,
            }
        )
    swarm = next(iter(bridge.swarms.values()), None)
    return {
        "symbols": cfg["symbols"],
        "timeframes": cfg["timeframes"],
        "timezone_offset_hours": cfg["timezone_offset_hours"],
        "min_net_score": cfg["min_net_score"],
        "learning_rate": cfg["learning_rate"],
        "spiders_per_chart": 0 if swarm is None else len(swarm),
        "mt4_files_dir": cfg["mt4_files_dir"],
        "mt4_files_dir_exists": bool(bridge.files_dir and bridge.files_dir.exists()),
        "charts": charts,
    }


def tool_spider_report(args: dict) -> dict:
    from bridge import Bridge  # noqa: PLC0415

    cfg = load_config()
    bridge = Bridge(cfg)
    key = args.get("chart") or next(iter(bridge.swarms), "")
    swarm = bridge.swarms.get(key)
    if swarm is None:
        return {"error": f"unknown chart {key!r}", "available": list(bridge.swarms)}
    rows = swarm.summary_rows()
    limit = int(args.get("limit", 45))
    family = args.get("family")
    if family:
        rows = [r for r in rows if r["family"].lower() == family.lower()]
    return {
        "chart": key,
        "spiders": rows[:limit],
        "features": [
            {"name": n, "weight_prior": float(w)}
            for n, w in zip(_feature_names(), _prior_weights())
        ],
    }


def tool_session_report(args: dict) -> dict:
    from bridge import Bridge  # noqa: PLC0415

    bridge = Bridge(load_config())
    rows = bridge.clock.report_rows()
    chart = args.get("chart")
    if chart:
        symbol, _, tf = chart.partition("_")
        rows = [r for r in rows if r["symbol"] == symbol and r["tf"] == tf]
    window = args.get("window")
    if window:
        rows = [r for r in rows if window.lower() in r["bucket"].lower()]
    return {
        "offset_hours": bridge.clock.offset_hours,
        "session_gate": bridge.session_gate if hasattr(bridge, "session_gate") else None,
        "windows": rows[: int(args.get("limit", 60))],
    }


def tool_spider_pictures(args: dict) -> dict:
    from spiders import ROSTER  # noqa: PLC0415

    out = []
    for d in ROSTER:
        p = d.picture
        out.append(
            {
                "spider_id": d.spider_id,
                "pattern": d.pattern,
                "family": d.family,
                "direction": "buy" if d.direction == 1 else ("sell" if d.direction == -1 else "either"),
                "candle_shape": p.shape,
                "entry_atr_offset": p.entry_atr,
                "stop_atr": p.stop_atr,
                "take_profit_atr": p.target_atr,
                "risk_reward": round(p.target_atr / p.stop_atr, 2) if p.stop_atr else None,
                "exit_rule": p.exit_note,
                "tradable": p.tradable,
            }
        )
    if args.get("spider_id"):
        wanted = args["spider_id"].upper()
        out = [o for o in out if o["spider_id"] == wanted]
    return {"count": len(out), "pictures": out}


def tool_last_decision(args: dict) -> dict:
    cfg = load_config()
    files_dir = Path(cfg["mt4_files_dir"]) if cfg["mt4_files_dir"] else None
    if files_dir is None or not files_dir.exists():
        return {"error": "mt4_files_dir not set in swarm_config.json"}

    results = []
    for symbol in cfg["symbols"]:
        for tf in cfg["timeframes"]:
            path = files_dir / f"swarm_{symbol}_{tf}_decision.csv"
            if not path.exists():
                continue
            text = path.read_text(encoding="utf-8", errors="replace").strip()
            if not text:
                continue
            parts = text.split(",")
            if len(parts) < 11:
                continue
            results.append(
                {
                    "chart": f"{symbol}_{tf}",
                    "seq": parts[0],
                    "direction": "buy" if parts[3] == "1" else "sell",
                    "entry": parts[4],
                    "stop": parts[5],
                    "target": parts[6],
                    "spider": parts[7],
                    "pattern": parts[8],
                    "score": parts[9],
                    "sessions": parts[10],
                }
            )
    return {"decisions": results}


def tool_outcome_history(args: dict) -> dict:
    cfg = load_config()
    files_dir = Path(cfg["mt4_files_dir"]) if cfg["mt4_files_dir"] else None
    if files_dir is None or not files_dir.exists():
        return {"error": "mt4_files_dir not set in swarm_config.json"}

    rows = []
    for symbol in cfg["symbols"]:
        for tf in cfg["timeframes"]:
            path = files_dir / f"swarm_{symbol}_{tf}_outcomes.csv"
            if not path.exists():
                continue
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[-100:]:
                parts = line.split(",")
                if len(parts) < 10:
                    continue
                rows.append(
                    {
                        "chart": f"{symbol}_{tf}",
                        "ticket": parts[0],
                        "closed_at": parts[1],
                        "spider": parts[2],
                        "pattern": parts[3],
                        "sessions": parts[4],
                        "profit": parts[6],
                        "lots": parts[7],
                    }
                )
    limit = int(args.get("limit", 40))
    by_spider: dict[str, dict] = {}
    for r in rows:
        bucket = by_spider.setdefault(r["spider"], {"trades": 0, "profit": 0.0})
        bucket["trades"] += 1
        try:
            bucket["profit"] += float(r["profit"])
        except ValueError:
            pass
    return {"total_outcomes": len(rows), "recent": rows[-limit:], "by_spider": by_spider}


def tool_run_walkforward(args: dict) -> dict:
    import subprocess  # noqa: PLC0415

    cmd = [sys.executable, str(HERE / "run_swarm.py")]
    if args.get("symbol") and args.get("tf"):
        cmd += ["--symbol", args["symbol"], "--tf", args["tf"]]
    if args.get("reset"):
        cmd += ["--reset"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800, cwd=str(HERE))
    report = HERE.parent / "docs" / "SWARM_REPORT.md"
    return {
        "returncode": proc.returncode,
        "stdout": proc.stdout[-8000:],
        "stderr": proc.stderr[-4000:],
        "report_file": str(report) if report.exists() else None,
    }


def tool_harvest_bars(args: dict) -> dict:
    cfg = load_config()
    files_dir = Path(cfg["mt4_files_dir"]) if cfg["mt4_files_dir"] else Path("<MQL4\\Files>")
    found = sorted(p.name for p in files_dir.glob("bars_*.csv")) if files_dir.exists() else []
    return {
        "harvest_script": "SpiderHarvest.mq4",
        "compiled": "SpiderHarvest.ex4",
        "already_exported": found,
        "how_to_run": [
            "MT4: Navigator -> Scripts -> SpiderHarvest",
            "Set InSymbols to the exact Market Watch names for your gold and oil",
            "Set InTimeframes to 1,5,15,30,60",
            "The script writes bars_<SYMBOL>_<TF>.csv into MQL4\\Files",
            "Then run: python -I run_swarm.py",
        ],
    }


def tool_reset_weights(args: dict) -> dict:
    state_dir = HERE / "state"
    removed = []
    if state_dir.exists():
        for path in state_dir.glob("swarm_*.json"):
            path.unlink()
            removed.append(path.name)
    weights = HERE / "spider_weights.json"
    if weights.exists():
        weights.unlink()
        removed.append(weights.name)
    return {"removed": removed, "note": "all spiders back to prior weights"}


def tool_set_config(args: dict) -> dict:
    cfg = load_config()
    allowed = {
        "symbols", "timeframes", "timezone_offset_hours", "min_net_score",
        "learning_rate", "poll_seconds", "mt4_files_dir", "trade_mode",
    }
    changed = {}
    for key, value in args.items():
        if key not in allowed:
            continue
        if key in ("min_net_score", "learning_rate", "timezone_offset_hours", "poll_seconds"):
            value = float(value)
        cfg[key] = value
        changed[key] = value
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return {"changed": changed, "config": cfg}


TOOL_SPECS: list[dict] = [
    {
        "name": "swarm_status",
        "description": "Live state of the spider swarm: charts, bars loaded, spiders per chart, current thresholds.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "spider_report",
        "description": "Per-spider track record: signals, trades, hit rate, net ATR, learned weight. One spider = one candlestick pattern.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "chart": {"type": "string", "description": "e.g. XAUUSD_M15"},
                "family": {"type": "string", "enum": ["Candlestick", "SMC", "Chart"]},
                "limit": {"type": "integer"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "session_report",
        "description": "What the clock spider learned about trading windows: Sydney/Tokyo/London/New York, overlaps, hours, weekdays.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "chart": {"type": "string"},
                "window": {"type": "string", "description": "substring, e.g. london or overlap"},
                "limit": {"type": "integer"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "spider_pictures",
        "description": "Each spider's dedicated diagram: candle shape, entry offset, stop-loss, take-profit and exit rule.",
        "inputSchema": {
            "type": "object",
            "properties": {"spider_id": {"type": "string", "description": "e.g. P42"}},
            "additionalProperties": False,
        },
    },
    {
        "name": "last_decision",
        "description": "The decision the swarm most recently wrote to each chart, including which spider it came from.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "outcome_history",
        "description": "Realised trades reported back by the EA, grouped per spider.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer"}},
            "additionalProperties": False,
        },
    },
    {
        "name": "run_walkforward",
        "description": "Train on the first 60% of harvested bars and report out-of-sample results for the last 40%.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "tf": {"type": "string", "enum": ["M1", "M5", "M15", "M30", "H1"]},
                "reset": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "harvest_bars",
        "description": "Show which bar datasets exist and how to export more from MT4.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "reset_weights",
        "description": "Wipe all learned spider weights back to priors.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "set_config",
        "description": "Change swarm symbols, timeframes, risk thresholds or the MT4 Files directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbols": {"type": "array", "items": {"type": "string"}},
                "timeframes": {"type": "array", "items": {"type": "string"}},
                "timezone_offset_hours": {"type": "number"},
                "min_net_score": {"type": "number"},
                "learning_rate": {"type": "number"},
                "mt4_files_dir": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
]

TOOL_IMPL = {
    "swarm_status": tool_swarm_status,
    "spider_report": tool_spider_report,
    "session_report": tool_session_report,
    "spider_pictures": tool_spider_pictures,
    "last_decision": tool_last_decision,
    "outcome_history": tool_outcome_history,
    "run_walkforward": tool_run_walkforward,
    "harvest_bars": tool_harvest_bars,
    "reset_weights": tool_reset_weights,
    "set_config": tool_set_config,
}


def _feature_names():
    from swarm import FEATURE_NAMES  # noqa: PLC0415

    return FEATURE_NAMES


def _prior_weights():
    from swarm import PRIOR_WEIGHTS  # noqa: PLC0415

    return PRIOR_WEIGHTS


# ------------------------------------------------------------------ MCP over stdio
PROTOCOL_VERSION = "2024-11-05"


def _send(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def _result(req_id, result: dict) -> None:
    _send({"jsonrpc": "2.0", "id": req_id, "result": result})


def _error(req_id, code: int, message: str) -> None:
    _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})


def main() -> int:
    while True:
        line = sys.stdin.readline()
        if not line:
            return 0
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue

        method = msg.get("method")
        req_id = msg.get("id")

        if method == "initialize":
            _result(
                req_id,
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "spider-swarm", "version": "1.0.0"},
                },
            )
        elif method in ("notifications/initialized", "notifications/cancelled"):
            continue
        elif method == "ping":
            _result(req_id, {})
        elif method == "tools/list":
            _result(req_id, {"tools": TOOL_SPECS})
        elif method == "tools/call":
            params = msg.get("params") or {}
            name = params.get("name")
            args = params.get("arguments") or {}
            impl = TOOL_IMPL.get(name)
            if impl is None:
                _error(req_id, -32602, f"unknown tool {name!r}")
                continue
            try:
                data = impl(args)
                text = json.dumps(data, indent=2, default=str)
                _result(req_id, {"content": [{"type": "text", "text": text}], "isError": False})
            except Exception as exc:  # report to the caller rather than die
                _result(
                    req_id,
                    {"content": [{"type": "text", "text": f"tool {name} failed: {exc}"}], "isError": True},
                )
        elif method in ("resources/list", "prompts/list"):
            _result(req_id, {method.split("/")[0]: []})
        elif req_id is not None:
            _error(req_id, -32601, f"method not found: {method}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
