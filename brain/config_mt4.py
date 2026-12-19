"""Point swarm_config.json at a MetaTrader Files folder. Used by setup.bat.

    python config_mt4.py "C:\\...\\MQL4\\Files" "C:\\...\\swarm_config.json"
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: config_mt4.py <mt4-files-dir> <config-path>")
        return 1
    files_dir = sys.argv[1].rstrip("\\/")
    config_path = Path(sys.argv[2])

    cfg: dict = {}
    if config_path.exists():
        try:
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass

    cfg["mt4_files_dir"] = files_dir
    config_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    print(f"mt4_files_dir -> {files_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
