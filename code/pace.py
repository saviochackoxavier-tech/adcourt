"""Shared client-side pacing for every Gemini call in the process.

The free tier allows 15 requests per minute per model. Planner, auditor and
vision calls all go through this gate, so concurrent workers cannot burst past
the quota.
"""

from __future__ import annotations

import os
import threading
import time

MIN_INTERVAL_S = float(os.environ.get("ADCOURT_MIN_INTERVAL", 60.0 / 13.0))

_lock = threading.Lock()
_next_slot = [0.0]


def wait() -> None:
    """Block until the next request slot is free."""
    with _lock:
        now = time.time()
        delay = _next_slot[0] - now
        if delay > 0:
            time.sleep(delay)
        _next_slot[0] = time.time() + MIN_INTERVAL_S
