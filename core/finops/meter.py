"""Real-time FinOps: per-request / per-use-case / per-tenant unit economics."""
from __future__ import annotations

import threading
from collections import defaultdict
from typing import Any

from pydantic import BaseModel, Field

from core.models import Disposition, new_id, utcnow
from datetime import datetime


class FinOpsPricing(BaseModel):
    """Per-domain commercial assumptions (illustrative defaults live in each domain.yaml)."""

    revenue_per_request_usd: float = 0.0
    infra_cost_per_request_usd: float = 0.0
    baseline_manual_minutes: float = 0.0
    escalate_saving_fraction: float = 0.5
    labor_cost_per_hour_usd: float = 0.0

    def minutes_saved(self, disposition: Disposition) -> float:
        if disposition == Disposition.AUTO_EXECUTE:
            return self.baseline_manual_minutes
        if disposition == Disposition.ESCALATE:
            return self.baseline_manual_minutes * self.escalate_saving_fraction
        return 0.0

    def revenue(self, disposition: Disposition) -> float:
        return 0.0 if disposition == Disposition.DENY else self.revenue_per_request_usd


class RequestRecord(BaseModel):
    request_id: str = Field(default_factory=lambda: new_id("req"))
    tenant_id: str
    use_case: str
    action: str
    disposition: Disposition
    system2_used: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    inference_cost_usd: float = 0.0
    reference_cost_usd: float = 0.0
    infra_cost_usd: float = 0.0
    revenue_usd: float = 0.0
    minutes_saved: float = 0.0
    labor_value_usd: float = 0.0
    steps: int = 0
    latency_ms: float = 0.0
    ts: datetime = Field(default_factory=utcnow)

    @property
    def cogs_usd(self) -> float:
        return self.inference_cost_usd + self.infra_cost_usd


def _agg(records: list[RequestRecord]) -> dict[str, Any]:
    n = len(records)
    rev = sum(r.revenue_usd for r in records)
    cogs = sum(r.cogs_usd for r in records)
    inf = sum(r.inference_cost_usd for r in records)
    gp = rev - cogs
    mins = sum(r.minutes_saved for r in records)
    labor = sum(r.labor_value_usd for r in records)
    by_disp: dict[str, int] = defaultdict(int)
    for r in records:
        by_disp[r.disposition.value] += 1
    return {
        "requests": n,
        "dispositions": dict(by_disp),
        "system2_calls": sum(1 for r in records if r.system2_used),
        "tokens": sum(r.prompt_tokens + r.completion_tokens for r in records),
        "inference_cost_usd": round(inf, 6),
        "infra_cost_usd": round(sum(r.infra_cost_usd for r in records), 6),
        "cogs_usd": round(cogs, 6),
        "revenue_usd": round(rev, 4),
        "gross_profit_usd": round(gp, 4),
        "gross_margin_pct": round(100 * gp / rev, 2) if rev > 0 else None,
        "avg_cost_per_request_usd": round(cogs / n, 6) if n else 0.0,
        "hours_saved": round(mins / 60, 3),
        "labor_value_saved_usd": round(labor, 2),
        "net_value_usd": round(labor + gp, 2),
        "avg_latency_ms": round(sum(r.latency_ms for r in records) / n, 2) if n else 0.0,
    }


class FinOpsMeter:
    def __init__(self) -> None:
        self._records: list[RequestRecord] = []
        self._lock = threading.Lock()

    def record(self, rec: RequestRecord) -> RequestRecord:
        with self._lock:
            self._records.append(rec)
        return rec

    def records(self) -> list[RequestRecord]:
        with self._lock:
            return list(self._records)

    def totals(self) -> dict[str, Any]:
        return _agg(self.records())

    def by_use_case(self) -> dict[str, dict[str, Any]]:
        groups: dict[str, list[RequestRecord]] = defaultdict(list)
        for r in self.records():
            groups[r.use_case].append(r)
        return {k: _agg(v) for k, v in groups.items()}

    def by_tenant(self) -> dict[str, dict[str, Any]]:
        groups: dict[str, list[RequestRecord]] = defaultdict(list)
        for r in self.records():
            groups[r.tenant_id].append(r)
        return {k: _agg(v) for k, v in groups.items()}

    def summary(self) -> dict[str, Any]:
        return {"totals": self.totals(), "by_use_case": self.by_use_case(), "by_tenant": self.by_tenant()}
