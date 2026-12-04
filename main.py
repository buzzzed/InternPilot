"""Compatibility entry point: `python main.py --autonomous` etc. still work.

The command line now lives in internpilot/cli.py; prefer `python -m internpilot <command>` or `./run.sh`.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from internpilot.cli import demo_settings, main, serve_dashboard, start_sim_portal  # noqa: E402,F401

if __name__ == "__main__":
    sys.exit(main())
