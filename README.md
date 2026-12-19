# Spider Swarm - US Oil

Single-instrument scalper. Focuses ONLY on USOil. 54 pattern spiders, one
per candlestick diagram, each continuously learning. Clock spider reads the
time-zone windows. The MT4 EA trades USOil using the swarm's decisions and
reports every outcome back so the spiders improve.

## Install (setup.bat)
1. Download this repo, or just the top-level `setup.bat`.
2. Double-click `setup.bat`. It checks Python/Git/MT4, installs dependencies,
   drops SpiderSwarm into your MT4 Experts folder, points the config at your
   MT4 Files folder, and creates the "Spider Swarm" desktop icon.

## Run
1. In MT4, drag SpiderSwarm onto your USOil chart. Enable AutoTrading.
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
