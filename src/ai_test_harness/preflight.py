"""Check that the target answers before running any scenario.

When the target is down, every scenario would run until it times out and report the same
outage many times. One cheap probe turns that into a single, clear "target unreachable".
"""

from __future__ import annotations

import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

ATTEMPTS = 3
DELAY_S = 10.0
TIMEOUT_S = 10.0


@dataclass(frozen=True)
class PreflightResult:
    url: str
    ok: bool
    detail: str
    attempts: int


def _probe(url: str, timeout_s: float) -> tuple[bool, str]:
    request = urllib.request.Request(
        url, headers={"User-Agent": "ai-test-harness preflight"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return True, f"HTTP {response.status}"
    except urllib.error.HTTPError as exc:
        # urlopen raises on every 4xx/5xx. Any answer below 500 means the server is up;
        # whether a 4xx is right is for the scenarios to judge.
        return exc.code < 500, f"HTTP {exc.code}"
    except (urllib.error.URLError, OSError) as exc:  # DNS, refused, reset, timeout
        reason = getattr(exc, "reason", exc)
        return False, f"{type(exc).__name__}: {reason}"


def check_target(
    url: str,
    *,
    attempts: int = ATTEMPTS,
    delay_s: float = DELAY_S,
    timeout_s: float = TIMEOUT_S,
    sleep: Callable[[float], None] = time.sleep,
) -> PreflightResult:
    """Probe the URL up to `attempts` times, waiting `delay_s` between failed attempts."""
    detail = ""
    for attempt in range(1, attempts + 1):
        ok, detail = _probe(url, timeout_s)
        if ok:
            return PreflightResult(url, True, detail, attempt)
        if attempt < attempts:
            sleep(delay_s)
    return PreflightResult(url, False, detail, attempts)
