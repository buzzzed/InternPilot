"""Desktop notifications (macOS) with a silent fallback elsewhere."""
from __future__ import annotations

import platform
import subprocess


def notify(title: str, message: str) -> None:
    if platform.system() != "Darwin":
        return
    safe_t = title.replace('"', "'")[:80]
    safe_m = message.replace('"', "'")[:200]
    try:
        subprocess.run(["osascript", "-e", f'display notification "{safe_m}" with title "{safe_t}"'],
                       timeout=5, check=False, capture_output=True)
    except Exception:  # noqa: BLE001
        pass
