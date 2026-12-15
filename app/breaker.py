"""Circuit breaker: CLOSED -> OPEN after N consecutive failures -> HALF_OPEN after a cool-down -> CLOSED on success."""
from __future__ import annotations

import time
from enum import Enum
from typing import Callable


class State(str, Enum):
    CLOSED = "closed"
    HALF_OPEN = "half_open"
    OPEN = "open"


STATE_GAUGE = {State.CLOSED: 0, State.HALF_OPEN: 1, State.OPEN: 2}


class CircuitBreaker:
    def __init__(
        self,
        name: str,
        failure_threshold: int = 5,
        recovery_timeout_s: float = 30.0,
        half_open_max_calls: int = 1,
        clock: Callable[[], float] = time.monotonic,
        on_transition: Callable[[State, State, str], None] | None = None,
    ):
        self.name = name
        self.failure_threshold = failure_threshold
        self.recovery_timeout_s = recovery_timeout_s
        self.half_open_max_calls = half_open_max_calls
        self._clock = clock
        self._on_transition = on_transition
        self._state = State.CLOSED
        self._failures = 0
        self._opened_at = 0.0
        self._probes_in_flight = 0

    # -- state -----------------------------------------------------------------------
    @property
    def state(self) -> State:
        if self._state is State.OPEN and self._clock() - self._opened_at >= self.recovery_timeout_s:
            self._transition(State.HALF_OPEN, "recovery timeout elapsed")
        return self._state

    def _transition(self, new: State, reason: str) -> None:
        old, self._state = self._state, new
        if new is State.OPEN:
            self._opened_at = self._clock()
        if new in (State.CLOSED, State.OPEN):
            self._probes_in_flight = 0
        if new is State.CLOSED:
            self._failures = 0
        if new is State.HALF_OPEN:
            self._probes_in_flight = 0
        if self._on_transition and old is not new:
            self._on_transition(old, new, reason)

    # -- API used by the router -------------------------------------------------------
    def allow_request(self) -> bool:
        state = self.state
        if state is State.CLOSED:
            return True
        if state is State.OPEN:
            return False
        if self._probes_in_flight < self.half_open_max_calls:  # HALF_OPEN: limited probes
            self._probes_in_flight += 1
            return True
        return False

    def record_success(self) -> None:
        if self._state is State.HALF_OPEN:
            self._transition(State.CLOSED, "probe succeeded")
        else:
            self._failures = 0

    def record_failure(self, reason: str = "failure") -> None:
        if self._state is State.HALF_OPEN:
            self._transition(State.OPEN, f"probe failed: {reason}")
        elif self._state is State.CLOSED:
            self._failures += 1
            if self._failures >= self.failure_threshold:
                self._transition(State.OPEN, f"{self._failures} consecutive failures: {reason}")

    def release(self) -> None:
        """Outcome that says nothing about provider health (e.g. a client 400): free a half-open probe slot."""
        if self._state is State.HALF_OPEN and self._probes_in_flight > 0:
            self._probes_in_flight -= 1

    def reset(self) -> None:
        self._failures = 0
        if self._state is not State.CLOSED:
            self._transition(State.CLOSED, "manual reset")

    def snapshot(self) -> dict:
        state = self.state
        retry_in = max(0.0, self.recovery_timeout_s - (self._clock() - self._opened_at)) if state is State.OPEN else 0.0
        return {
            "state": state.value,
            "consecutive_failures": self._failures,
            "failure_threshold": self.failure_threshold,
            "retry_in_s": round(retry_in, 2),
        }
