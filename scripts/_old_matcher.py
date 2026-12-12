"""Load the matcher as it was at a git revision, for old-vs-new benchmarks (scripts/benchmark_matching.py)."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OLD_REV = "e147480"   # the last commit before the discipline-neutral matcher
OLD_INTERESTS = ["swe", "hardware", "computer_engineering", "electrical", "embedded", "firmware", "ai_ml",
                 "ai_automation", "robotics", "semiconductor", "computer_architecture", "systems", "backend",
                 "full_stack", "cloud", "infrastructure", "test_validation", "networking", "fpga", "research"]


def load(rev: str = OLD_REV):
    src = subprocess.run(["git", "-C", str(ROOT), "show", f"{rev}:internpilot/agents/matching.py"], check=True,
                         capture_output=True, text=True).stdout
    path = Path(tempfile.mkdtemp()) / "matching_old.py"
    path.write_text(src)
    spec = importlib.util.spec_from_file_location("internpilot.agents.matching_old", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod
