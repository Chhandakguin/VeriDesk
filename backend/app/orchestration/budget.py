"""Conservative application-level Gemini free-tier rate and quota gate (TASK 013)."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

CONFIRMED_FREE_TIER_RPM = 15
CONFIRMED_FREE_TIER_INPUT_TPM = 250_000
CONFIRMED_FREE_TIER_RPD = 500

CONSERVATIVE_APP_RPM = 12
CONSERVATIVE_APP_INPUT_TPM = 200_000
CONSERVATIVE_APP_RPD = 400


class BudgetExhaustedError(RuntimeError):
    """Raised when conservative application RPM, TPM, or RPD ceilings would be exceeded."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class BudgetSnapshot:
    """Current conservative application quota usage."""

    rpm_used: int
    rpm_limit: int
    input_tpm_used: int
    input_tpm_limit: int
    rpd_used: int
    rpd_limit: int


class ApplicationBudgetGate:
    """Thread-safe sliding-window RPM/TPM and daily RPD gate for live Gemini calls."""

    def __init__(
        self,
        *,
        max_rpm: int = CONSERVATIVE_APP_RPM,
        max_input_tpm: int = CONSERVATIVE_APP_INPUT_TPM,
        max_rpd: int = CONSERVATIVE_APP_RPD,
        clock: Callable[[], float] = time.monotonic,
        utc_now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.max_rpm = max_rpm
        self.max_input_tpm = max_input_tpm
        self.max_rpd = max_rpd
        self._clock = clock
        self._utc_now = utc_now
        self._lock = threading.Lock()
        self._minute_events: deque[tuple[float, int, int]] = deque()
        self._day_key: str = self._utc_now().date().isoformat()
        self._daily_requests: int = 0

    def _prune_locked(self, now_mono: float) -> None:
        cutoff = now_mono - 60.0
        while self._minute_events and self._minute_events[0][0] <= cutoff:
            self._minute_events.popleft()
        today = self._utc_now().date().isoformat()
        if today != self._day_key:
            self._day_key = today
            self._daily_requests = 0

    def snapshot(self) -> BudgetSnapshot:
        """Return current sliding-window and daily usage."""
        with self._lock:
            self._prune_locked(self._clock())
            rpm_used = sum(item[1] for item in self._minute_events)
            tpm_used = sum(item[2] for item in self._minute_events)
            return BudgetSnapshot(
                rpm_used=rpm_used,
                rpm_limit=self.max_rpm,
                input_tpm_used=tpm_used,
                input_tpm_limit=self.max_input_tpm,
                rpd_used=self._daily_requests,
                rpd_limit=self.max_rpd,
            )

    def check_and_reserve_run(self, *, planned_calls: int, estimated_input_tokens: int) -> BudgetSnapshot:
        """Verify and reserve capacity for a live committee run; raise BudgetExhaustedError if unsafe."""
        with self._lock:
            now_mono = self._clock()
            self._prune_locked(now_mono)
            rpm_used = sum(item[1] for item in self._minute_events)
            tpm_used = sum(item[2] for item in self._minute_events)

            if self._daily_requests + planned_calls > self.max_rpd:
                raise BudgetExhaustedError(
                    "daily_rpd_exhausted",
                    f"Conservative daily request ceiling ({self.max_rpd} RPD) reached.",
                )
            if rpm_used + planned_calls > self.max_rpm:
                raise BudgetExhaustedError(
                    "rpm_ceiling_exhausted",
                    f"Conservative per-minute request ceiling ({self.max_rpm} RPM) would be exceeded.",
                )
            if tpm_used + estimated_input_tokens > self.max_input_tpm:
                raise BudgetExhaustedError(
                    "tpm_ceiling_exhausted",
                    f"Conservative per-minute input token ceiling ({self.max_input_tpm} TPM) would be exceeded.",
                )

            self._minute_events.append((now_mono, planned_calls, estimated_input_tokens))
            self._daily_requests += planned_calls
            return BudgetSnapshot(
                rpm_used=rpm_used + planned_calls,
                rpm_limit=self.max_rpm,
                input_tpm_used=tpm_used + estimated_input_tokens,
                input_tpm_limit=self.max_input_tpm,
                rpd_used=self._daily_requests,
                rpd_limit=self.max_rpd,
            )
