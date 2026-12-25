"""Quota circuit breaker with reset-time parsing, capped cooldown (<= 30 min), and auto-probe recovery."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Callable

DEFAULT_COOLDOWN_SECONDS = 300.0
DEFAULT_MAX_COOLDOWN_SECONDS = 1800.0  # 30 minutes cap

_QUOTA_SIGNAL_RE = re.compile(
    r"(?:quota\s*(?:exceeded|exhausted|limit)|rate\s*limit|too\s*many\s*requests|429|"
    r"usage\s*limit\s*reached|insufficient_quota|out\s*of\s*quota|额度已用完|配额不足|达到上限)",
    re.IGNORECASE,
)

# Matches e.g. "1h 20m", "2 hours 15 minutes", "12m 30s", "45 seconds", "retry after 120s"
_HMS_RE = re.compile(
    r"(?:(?P<hours>\d+)\s*(?:h|hr|hrs|hour|hours|小时))?\s*"
    r"(?:(?P<mins>\d+)\s*(?:m|min|mins|minute|minutes|分钟))?\s*"
    r"(?:(?P<secs>\d+)\s*(?:s|sec|secs|second|seconds|秒))?",
    re.IGNORECASE,
)
_RETRY_NUM_RE = re.compile(r"retry[-_\s]*after\s*[:=]?\s*(\d+(?:\.\d+)?)\b", re.IGNORECASE)
_ISO_TS_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))\b")


def is_quota_error_text(text: str) -> bool:
    """Return True if an error message indicates quota exhaustion or rate limiting."""
    return bool(_QUOTA_SIGNAL_RE.search(text or ""))


def parse_retry_after_seconds(
    text: str,
    now_epoch: float | None = None,
    default_seconds: float = DEFAULT_COOLDOWN_SECONDS,
    max_cooldown_seconds: float = DEFAULT_MAX_COOLDOWN_SECONDS,
) -> float:
    """Parse reset wait duration from an error message and clamp to [1, max_cooldown_seconds]."""
    raw = text or ""
    now = time.time() if now_epoch is None else now_epoch

    # 1. Explicit ISO reset timestamp
    iso_m = _ISO_TS_RE.search(raw)
    if iso_m:
        try:
            reset_dt = datetime.fromisoformat(iso_m.group(1).replace("Z", "+00:00"))
            delta = reset_dt.timestamp() - now
            if delta > 0:
                return max(1.0, min(delta, max_cooldown_seconds))
        except ValueError:
            pass

    # 2. Numeric Retry-After header / field (seconds)
    num_m = _RETRY_NUM_RE.search(raw)
    if num_m:
        secs = float(num_m.group(1))
        if secs > 0:
            return max(1.0, min(secs, max_cooldown_seconds))

    # 3. Human-readable duration (e.g. "in 12m", "1h 15m", "90s", "10 分钟后恢复")
    for m in _HMS_RE.finditer(raw):
        h = int(m.group("hours") or 0)
        mi = int(m.group("mins") or 0)
        s = int(m.group("secs") or 0)
        total = h * 3600 + mi * 60 + s
        if total > 0:
            return max(1.0, min(float(total), max_cooldown_seconds))

    return max(1.0, min(default_seconds, max_cooldown_seconds))


@dataclass(slots=True)
class BucketState:
    cooldown_until: float = 0.0
    last_reason: str = ""
    trips: int = 0
    probing: bool = False


class QuotaCircuitBreaker:
    """Per-bucket circuit breaker that skips exhausted pools and auto-probes after cooldown."""

    def __init__(
        self,
        max_cooldown_seconds: float = DEFAULT_MAX_COOLDOWN_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.max_cooldown_seconds = max_cooldown_seconds
        self._clock = clock
        self._wall_clock = wall_clock
        self._buckets: dict[str, BucketState] = {}

    def _state(self, bucket: str) -> BucketState:
        st = self._buckets.get(bucket)
        if st is None:
            st = BucketState()
            self._buckets[bucket] = st
        return st

    def is_in_cooldown(self, bucket: str) -> bool:
        """Return True if bucket is actively cooling down; once expired, transitions to auto-probe."""
        st = self._buckets.get(bucket)
        if st is None or st.cooldown_until <= 0.0:
            return False
        now = self._clock()
        if now < st.cooldown_until:
            return True
        # Cooldown elapsed -> allow automatic probe call
        st.probing = True
        return False

    def remaining_seconds(self, bucket: str) -> float:
        st = self._buckets.get(bucket)
        if st is None:
            return 0.0
        return max(0.0, st.cooldown_until - self._clock())

    def record_quota_exceeded(
        self,
        bucket: str,
        error_text: str,
        retry_after_seconds: float | None = None,
        bucket_max_cooldown: float | None = None,
    ) -> float:
        """Open cooldown circuit for a bucket; returns applied cooldown duration in seconds."""
        cap = min(
            self.max_cooldown_seconds,
            bucket_max_cooldown if bucket_max_cooldown is not None else self.max_cooldown_seconds,
        )
        if retry_after_seconds is not None and retry_after_seconds > 0:
            duration = max(1.0, min(float(retry_after_seconds), cap))
        else:
            duration = parse_retry_after_seconds(
                error_text,
                now_epoch=self._wall_clock(),
                max_cooldown_seconds=cap,
            )
        st = self._state(bucket)
        st.cooldown_until = self._clock() + duration
        st.last_reason = error_text[:200]
        st.trips += 1
        st.probing = False
        return duration

    def record_success(self, bucket: str) -> None:
        """Close the circuit on a successful (or successful probe) request."""
        st = self._buckets.get(bucket)
        if st is not None:
            st.cooldown_until = 0.0
            st.probing = False

    def snapshot(self) -> dict[str, dict[str, object]]:
        """Diagnostic view of all tracked quota buckets."""
        now = self._clock()
        return {
            name: {
                "in_cooldown": now < st.cooldown_until,
                "remaining_seconds": round(max(0.0, st.cooldown_until - now), 1),
                "probing": st.probing,
                "trips": st.trips,
                "last_reason": st.last_reason,
                "checked_at": datetime.now(UTC).isoformat(),
            }
            for name, st in self._buckets.items()
        }
