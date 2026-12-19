"""Create a single-instrument variant of the spider swarm and push it to a repo.

    python -I make_variant.py gold   ->  builds for XAUUSD, pushes to autolistsweb/claude-gold
    python -I make_variant.py oil    ->  builds for USOil,  pushes to autolistsweb/claude-oil

Stages the project, writes the single-symbol config, patches the EA default
symbol, compiles the variant EA, commits and pushes. Nothing here trades.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

VARIANTS = {
    "gold": {"symbol": "XAUUSD", "repo": "autolistsweb/claude-gold", "label": "Gold"},
    "oil": {"symbol": "USOil", "repo": "autolistsweb/claude-oil", "label": "US Oil"},
    "currency": {"symbol": "EURUSD,GBPUSD,USDJPY,USDCHF,AUDUSD,USDCAD,NZDUSD", "repo": "autolistsweb/claude-currency", "label": "Currency Pairs"},
}


def sh(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True)


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1].lower() not in VARIANTS:
        print("usage: python -I make_variant.py {gold|oil}")
        return 1

    name = sys.argv[1].lower()
    meta = VARIANTS[name]
    symbol, repo, label = meta["symbol"], meta["repo"], meta["label"]

    stage = HERE.parent / f"variant-{name}-{os.getpid()}"
    if stage.exists():
        shutil.rmtree(stage)
    # copy the project, minus git history and build artifacts
    ignore = shutil.ignore_patterns(".git", "__pycache__", "*.pyc", "state", "_check.exe", "payload.zip")
    shutil.copytree(HERE, stage, ignore=ignore)
    (stage / "brain" / "state").mkdir(exist_ok=True)

    # ---- symbol config ------------------------------------------------
    # gold/oil = one symbol; currency = a list of pairs, all driven by the
    # SAME pattern spiders (patterns are market-agnostic — a hammer is a hammer).
    symbols = [s.strip() for s in symbol.split(",")]
    cfg = {
        "mt4_files_dir": "",
        "symbols": symbols,
        "timeframes": ["M1", "M5", "M15", "M30", "H1"],
        "timezone_offset_hours": 0,
        "min_net_score": 0.20,          # scalper: act on more signals
        "learning_rate": 0.05,
        "poll_seconds": 1.0,
        "state_save_seconds": 30,
        "trade_mode": "paper",
    }
    (stage / "swarm_config.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")

    # ---- patch the EA's default symbol list -----------------------------
    ea = stage / "mt4" / "SpiderSwarm.mq4"
    text = ea.read_text(encoding="utf-8")
    text = text.replace('input string InAllowedSymbols  = "XAUUSD,USOil";',
                        f'input string InAllowedSymbols  = "{",".join(symbols)}";')
    text = text.replace("2 charts · gold / oil",
                        f"{len(symbols)} chart{'s' if len(symbols) > 1 else ''} · {label}")
    ea.write_text(text, encoding="utf-8")

    # ---- variant README ------------------------------------------------
    readme = f"""# Spider Swarm - {label}

Single-instrument scalper. Focuses ONLY on {symbol}. 54 pattern spiders, one
per candlestick diagram, each continuously learning. Clock spider reads the
time-zone windows. The MT4 EA trades {symbol} using the swarm's decisions and
reports every outcome back so the spiders improve.

## Install (setup.bat)
1. Download this repo, or just the top-level `setup.bat`.
2. Double-click `setup.bat`. It checks Python/Git/MT4, installs dependencies,
   drops SpiderSwarm into your MT4 Experts folder, points the config at your
   MT4 Files folder, and creates the "Spider Swarm" desktop icon.

## Run
1. In MT4, drag SpiderSwarm onto your {symbol} chart. Enable AutoTrading.
2. Run SpiderHarvest (Scripts) once to export bar history.
3. Double-click the desktop icon -> runs the bridge that feeds the spiders.
4. `python gui.py` for the spider/EA display.

## Safety (built-in, not optional)
- £200 balance floor: position size is capped so a worst-case loss cannot
  wipe the starting balance.
- 1% risk per trade, 3% max daily loss, 15% drawdown full halt.
- No trade may move more than ~10% against you before forced close.
- `InAllowLive=false` by default: DEMO ONLY. Real money only after you prove
  it on paper and change that flag yourself.

> Demo/paper first. Backtest ≠ future. Nothing here is financial advice.
"""
    (stage / "README.md").write_text(readme, encoding="utf-8")
    (stage / "README_gold.md").write_text(readme, encoding="utf-8") if False else None

    # ---- compile the variant EA -----------------------------------------
    me = None
    for pf in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", "")):
        if not pf:
            continue
        p = Path(pf)
        if p.exists():
            for d in p.iterdir():
                if "MetaTrader" in d.name and (d / "metaeditor.exe").exists():
                    me = d / "metaeditor.exe"
                    break
    if me:
        out = sh([str(me), "/compile:" + str(ea)], stage)
        print(f"metaeditor exit={out.returncode}")
    else:
        print("metaeditor not found - shipping .mq4 source (user compiles once in MT4)")

    # ---- git init + push ------------------------------------------------
    sh(["git", "init"], stage)
    sh(["git", "checkout", "-b", "main"], stage)
    sh(["git", "add", "-A"], stage)
    sh(["git", "-c", "user.name=spider-swarm", "-c", "user.email=spider@local",
        "commit", "-m", f"Spider swarm {name} - single-instrument scalper for {symbol}"], stage)

    print(f"committed variant at {stage}")

    remote = f"https://github.com/{repo}.git"
    sh(["git", "remote", "add", "origin", remote], stage)
    print(f"pushing to {remote} ...")
    push = sh(["git", "push", "-u", "origin", "main"], stage)
    print(push.stdout[-600:])
    if push.returncode != 0:
        print(push.stderr[-600:])
        print(f"\nPush failed (the repo may need to exist or you may need auth).")
        print(f"The variant is fully built at: {stage}")
        print(f"Push it yourself with:  cd \"{stage}\" && git push -u origin main")
        return push.returncode

    print(f"\nDone. {label} system is live at https://github.com/{repo}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
