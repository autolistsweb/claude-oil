"""Spider Swarm GUI — the simple display.

The EA is the box in the middle; the spiders are the chips around it. Every
second the brain reads the EA's data files and pushes a signal line from each
firing spider into the EA box, the way the live swarm talks to it. A top strip
shows the running balance, floating P&L, daily loss guard and an accumulation
meter; a side list shows live positions and closed trades.

    python gui.py            (plain tkinter, zero extra dependencies)

The GUI is read-only: it only watches the files the brain and EA exchange.
"""
from __future__ import annotations

import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path
from tkinter import Canvas, Tk, Label, Frame, Button

BRAIN = Path(__file__).resolve().parent

try:
    import tkinter.font as tkfont
except Exception:  # pragma: no cover
    tkfont = None

# tkinter is often not installed for system python on Windows; degrade loudly
try:
    import tkinter
except ImportError:
    print("tkinter not available on this Python. The GUI needs tkinter (pip install tk).")
    sys.exit(1)


class SwarmGUI:
    def __init__(self, root: Tk) -> None:
        self.root = root
        root.title("Spider Swarm  -  Gold & Oil")
        root.configure(bg="#0d1117")
        try:
            root.state("zoomed")
        except Exception:
            pass

        self.files_dir = self._locate_files_dir()
        self.decision_cache: dict[str, int] = {}

        # ---- top strip -------------------------------------------------
        top = Frame(root, bg="#0d1117")
        top.pack(fill="x", padx=10, pady=(8, 4))
        self.balance_lbl = self._lbl(top, "funds: -", "#e6edf3", size=15)
        self.pnl_lbl = self._lbl(top, "running P&L: -", "#e6edf3", size=15)
        self.day_lbl = self._lbl(top, "daily: -", "#e6edf3", size=15)
        self.spiders_lbl = self._lbl(top, "spiders: 54", "#7ee787", size=13)
        self.feed_btn = Button(top, text="start", command=self.toggle_feed, bg="#1f6feb", fg="white", relief="flat")
        self.feed_btn.pack(side="right", padx=4)
        self.status_lbl = self._lbl(top, "watching " + str(self.files_dir), "#8b949e", size=10)

        # ---- spider ring ----------------------------------------------
        ring = Frame(root, bg="#0d1117")
        ring.pack(fill="both", expand=True, padx=10, pady=4)
        self.canvas = Canvas(ring, bg="#0d1117", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)

        # ---- positions + clock side list -------------------------------
        side = Frame(root, bg="#0d1117")
        side.pack(side="right", fill="y", padx=8, pady=6)
        self.clock_lbl = self._lbl(side, "London time: --:--:--", "#7ee787", size=14)
        self.positions_txt = self._lbl(side, "positions\n  none", "#e6edf3", size=11)
        self.trades_txt = self._lbl(side, "closed trades\n  none", "#e6edf3", size=11)

        self.positions_cache: list[dict] = []
        self.trades_cache: list[dict] = []
        self.feed_on = False
        self.signal_points: list[tuple[float, float, str, str]] = []
        self.signal_age: list[float] = []

        root.after(100, self.tick)
        root.after(1000, self.clock_tick)

    # ---- helpers -------------------------------------------------------
    def _lbl(self, parent, text, color, size=12):
        L = Label(parent, text=text, bg="#0d1117", fg=color, font=("Segoe UI", size, "bold"))
        L.pack(side="left", padx=8)
        return L

    def _locate_files_dir(self):
        # swarm_config.json lives one level up from brain/
        self.symbols = ["XAUUSD", "USOil"]
        cfg_path = BRAIN.parent / "swarm_config.json"
        if cfg_path.exists():
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                d = cfg.get("mt4_files_dir")
                if cfg.get("symbols"):
                    self.symbols = cfg["symbols"]
                if d and Path(d).exists():
                    return Path(d)
            except Exception:
                pass
        # fall back to the first MT4 Files folder we find
        ap = Path.home() / "AppData" / "Roaming" / "MetaQuotes" / "Terminal"
        if ap.exists():
            for term in sorted(ap.iterdir()):
                f = term / "MQL4" / "Files"
                if f.exists():
                    return f
        return None

    def _read(self, name):
        if not self.files_dir:
            return None
        p = self.files_dir / name
        if not p.exists():
            return None
        try:
            return p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    # ---- rendering -----------------------------------------------------
    def _draw_static(self):
        c = self.canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 60 or h < 60:
            return
        cx, cy = w / 2, h / 2

        # the EA in the middle
        box_w, box_h = 170, 86
        c.create_rectangle(cx - box_w / 2, cy - box_h / 2, cx + box_w / 2, cy + box_h / 2,
                           fill="#161b22", outline="#1f6feb", width=3)
        c.create_text(cx, cy - 8, text="EA  ·  MT4", fill="#58a6ff", font=("Segoe UI", 13, "bold"))
        c.create_text(cx, cy + 14, text="2 charts · gold / oil", fill="#8b949e", font=("Segoe UI", 9))

        # spiders around the box, one per chip
        self.spiders = self._load_spider_names()
        n = len(self.spiders)
        if n == 0:
            return
        r = min(w, h) * 0.40
        self.chip_pos: dict[str, tuple[float, float]] = {}
        for idx, name in enumerate(self.spiders):
            ang = -math.pi / 2 + 2 * math.pi * idx / n
            x = cx + r * math.cos(ang)
            y = cy + r * math.sin(ang)
            self.chip_pos[name] = (x, y)
            c.create_oval(x - 15, y - 15, x + 15, y + 15, fill="#21262d", outline="#30363d", width=2)
            c.create_text(x, y, text=name, fill="#7ee787", font=("Segoe UI", 8, "bold"))

    def _load_spider_names(self):
        try:
            sys.path.insert(0, str(BRAIN))
            from spiders import ROSTER
            return [d.spider_id for d in ROSTER]
        except Exception:
            return [f"P{n}" for n in range(1, 55)]

    # ---- live update ---------------------------------------------------
    def tick(self):
        self._draw_static()
        if self.feed_on:
            self._animate_signals()
            self._update_positions()
            self._update_balance()
        self.root.after(1000, self.tick)

    def clock_tick(self):
        # show London (Europe/London) wall time so the clock spider's windows make sense
        try:
            from datetime import timezone, timedelta
            now = datetime.now(timezone.utc) + timedelta(hours=0)
            # London is GMT/BST; we only have a second precision tick, use UTC as the anchor
            self.clock_lbl.config(text=f"UTC clock: {now:%H:%M:%S}   (sessions map off this)")
        except Exception:
            pass
        self.root.after(1000, self.clock_tick)

    def toggle_feed(self):
        self.feed_on = not self.feed_on
        self.feed_btn.config(text="stop" if self.feed_on else "start")

    def _animate_signals(self):
        c = self.canvas
        # pull fresh decisions per chart
        fresh = []
        for sym in self.symbols:
            for tf in ("M1", "M5", "M15", "M30", "H1"):
                key = f"swarm_{sym}_{tf}_decision.csv"
                text = self._read(key)
                if not text:
                    continue
                seq = text.split(",")[0] if "," in text else ""
                if self.decision_cache.get(key) != seq and seq:
                    self.decision_cache[key] = seq
                    parts = text.split(",")
                    if len(parts) >= 11:
                        fresh.append((sym, tf, parts[7], parts[8], parts[3], parts[4], parts[5], parts[6]))

        # age out old lines
        self.signal_age = [a + 1 for a in self.signal_age]
        keep = [i for i, a in enumerate(self.signal_age) if a < 6]
        self.signal_points = [self.signal_points[i] for i in keep]
        self.signal_age = [self.signal_age[i] for i in keep]

        # draw a line for each fresh signal, then fade all
        for item in fresh:
            sym, tf, spider, pattern, direction, entry, sl, tp = item
            if spider not in getattr(self, "chip_pos", {}):
                continue
            x0, y0 = self.chip_pos[spider]
            cx, cy = self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2
            self.signal_points.append((x0, y0, spider, pattern))
            self.signal_age.append(0)
            color = "#3fb950" if direction == "1" else "#f85149"
            self.canvas.create_line(x0, y0, cx, cy, fill=color, width=2, dash=(3, 2))
            self.canvas.create_text((x0 + cx) / 2, (y0 + cy) / 2, text=pattern,
                                    fill=color, font=("Segoe UI", 8))

        for (x0, y0, spider, pattern), age in zip(self.signal_points, self.signal_age):
            # fade the trailing lines
            self.canvas.create_line(x0, y0, x0 + age * 4, y0 - age * 2, fill="#6e7681", width=1)

    def _update_positions(self):
        rows = self._read_outcomes("outcomes")
        if rows is None:
            return
        # build a simple list of the most recent closes
        recent = rows[-6:][::-1]
        if not recent:
            self.positions_txt.config(text="positions\n  none")
            return
        lines = ["positions"]
        for r in recent:
            lines.append(f"  {r['spider']} {r['pattern'][:12]}  {r['profit']}")

        self.positions_txt.config(text="\n".join(lines))

    def _update_balance(self):
        # the EA publishes equity + account_mode per chart in bars.csv; read one
        for sym in self.symbols:
            text = self._read(f"swarm_{sym}_M15_bars.csv")
            if not text:
                continue
            lines = text.strip().splitlines()
            if len(lines) < 2:
                continue
            last = lines[-1].split(",")
            if len(last) >= 8:
                equity = last[7]
                mode = last[8]
                self.balance_lbl.config(text=f"funds: {equity}  ({mode})")
                # rough P&L: compare to first equity line
                first = lines[1].split(",")
                if len(first) >= 8 and first[7].replace(".", "").isdigit():
                    try:
                        base = float(first[7])
                        cur = float(equity)
                        self.pnl_lbl.config(text=f"running P&L: {cur - base:+.2f}")
                    except ValueError:
                        pass
                break

    def _read_outcomes(self, kind):
        rows = []
        for sym in self.symbols:
            for tf in ("M1", "M5", "M15", "M30", "H1"):
                text = self._read(f"swarm_{sym}_{tf}_outcomes.csv")
                if not text:
                    continue
                for line in text.strip().splitlines():
                    parts = line.split(",")
                    if len(parts) >= 7 and parts[0] != "ticket":
                        rows.append({
                            "spider": parts[2],
                            "pattern": parts[3],
                            "sessions": parts[4],
                            "profit": parts[6],
                        })
        return rows


def main() -> int:
    root = Tk()
    SwarmGUI(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
