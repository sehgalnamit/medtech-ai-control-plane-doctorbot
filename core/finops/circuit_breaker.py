"""Hard loop / retry / token / cost / wall-clock circuit breakers (per request)."""
from __future__ import annotations

import time
from typing import Callable

from pydantic import BaseModel


class CircuitBreakerTripped(Exception):
    def __init__(self, kind: str, detail: str):
        super().__init__(f"circuit breaker tripped [{kind}]: {detail}")
        self.kind, self.detail = kind, detail


class BreakerLimits(BaseModel):
    max_steps: int = 30
    max_retries: int = 2
    max_total_tokens: int = 12_000
    max_cost_usd: float = 0.25
    max_wall_seconds: float = 30.0


class RequestBreaker:
    def __init__(self, limits: BreakerLimits | None = None, clock: Callable[[], float] = time.monotonic):
        self.limits = limits or BreakerLimits()
        self._clock = clock
        self._t0 = clock()
        self.steps = 0
        self.retries = 0
        self.tokens = 0
        self.cost_usd = 0.0

    @property
    def elapsed(self) -> float:
        return self._clock() - self._t0

    def check_wall(self) -> None:
        if self.elapsed > self.limits.max_wall_seconds:
            raise CircuitBreakerTripped("WALL_CLOCK", f"{self.elapsed:.2f}s > {self.limits.max_wall_seconds}s")

    def step(self, name: str = "") -> None:
        self.steps += 1
        if self.steps > self.limits.max_steps:
            raise CircuitBreakerTripped("STEP_LIMIT", f"{self.steps} > {self.limits.max_steps} (last: {name})")
        self.check_wall()

    def retry(self, name: str = "") -> None:
        self.retries += 1
        if self.retries > self.limits.max_retries:
            raise CircuitBreakerTripped("RETRY_LIMIT", f"{self.retries} > {self.limits.max_retries} (last: {name})")

    def add_usage(self, tokens: int, cost_usd: float) -> None:
        self.tokens += tokens
        self.cost_usd += cost_usd
        if self.tokens > self.limits.max_total_tokens:
            raise CircuitBreakerTripped("TOKEN_BUDGET", f"{self.tokens} > {self.limits.max_total_tokens}")
        if self.cost_usd > self.limits.max_cost_usd:
            raise CircuitBreakerTripped("COST_BUDGET", f"${self.cost_usd:.4f} > ${self.limits.max_cost_usd:.4f}")
