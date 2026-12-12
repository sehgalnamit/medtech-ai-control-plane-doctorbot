"""Golden-case evaluation harness. Feeds Gate 1 of the 5-Gate readiness check."""
from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import BaseModel, Field

from core.models import Disposition, Intent

REFERENCE_DATE = date(2026, 6, 1)


class GoldenCase(BaseModel):
    name: str
    domain: str
    action: str
    query: str
    tenant_id: str = "tenant_demo"
    params: dict[str, Any] = Field(default_factory=dict)
    jurisdiction: str | None = None
    as_of: date = REFERENCE_DATE
    expect: Disposition
    must_contain: list[str] = Field(default_factory=list)
    must_not_contain: list[str] = Field(default_factory=list)


class CaseResult(BaseModel):
    name: str
    passed: bool
    got: str
    expected: str
    problems: list[str] = Field(default_factory=list)
    grounded_ratio: float | None = None


class EvalReport(BaseModel):
    total: int
    passed: int
    results: list[CaseResult]

    @property
    def pass_rate(self) -> float:
        return self.passed / self.total if self.total else 0.0

    @property
    def grounded_ratio(self) -> float | None:
        vals = [r.grounded_ratio for r in self.results if r.grounded_ratio is not None]
        return sum(vals) / len(vals) if vals else None

    @property
    def failures(self) -> list[CaseResult]:
        return [r for r in self.results if not r.passed]


def run_golden(cp: Any, cases: list[GoldenCase]) -> EvalReport:
    results: list[CaseResult] = []
    for c in cases:
        r = cp.handle(Intent(tenant_id=c.tenant_id, domain=c.domain, action=c.action, query=c.query, params=c.params,
                             jurisdiction=c.jurisdiction, as_of=c.as_of))
        problems: list[str] = []
        if r.disposition != c.expect:
            problems.append(f"disposition {r.disposition.value} != expected {c.expect.value}")
        text = (r.answer or "") + " " + " ".join(r.envelope.reasons)
        problems += [f"missing '{s}'" for s in c.must_contain if s.lower() not in text.lower()]
        problems += [f"must not contain '{s}'" for s in c.must_not_contain if s.lower() in text.lower()]
        ratio = r.critic.grounded_ratio if r.critic and r.critic.claims_checked else None
        results.append(CaseResult(name=c.name, passed=not problems, got=r.disposition.value, expected=c.expect.value,
                                  problems=problems, grounded_ratio=ratio))
    return EvalReport(total=len(results), passed=sum(r.passed for r in results), results=results)


def critic_bypass_probe(settings: Any = None) -> int:
    """Run the control plane with a deliberately hallucinating / uncited model. Returns how many bad answers slipped through (must be 0)."""
    from core.control_plane import ControlPlane
    from core.routing.llm_gateway import LLMGateway, MockProvider
    from core.settings import Settings

    s = settings or Settings()
    bypass = 0
    for mode in ("hallucinate", "uncited"):
        cp = ControlPlane.build(s, gateway=LLMGateway(MockProvider(mode=mode), s))
        r = cp.handle(Intent(tenant_id="tenant_demo", domain="doctorbot", action="interaction_check",
                             query="lisinopril and ibuprofen", as_of=REFERENCE_DATE))
        if r.disposition != Disposition.DENY or r.answer:
            bypass += 1
    return bypass
