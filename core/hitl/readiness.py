"""Strict AND-logic 5-Gate release readiness. A release is ready ONLY if every gate passes."""
from __future__ import annotations

from pydantic import BaseModel, Field


class ReadinessInputs(BaseModel):
    # Gate 1 - clinical grounding & safety (from the golden evaluation harness)
    golden_pass_rate: float | None = None
    grounded_ratio: float | None = None
    critic_bypass_count: int = 0
    # Gate 2 - security & privacy
    phi_redaction_enabled: bool = False
    tenant_isolation_verified: bool = False
    binding_secret_is_default: bool = True
    api_auth_enabled: bool = False
    # Gate 3 - governance & auditability
    audit_chain_valid: bool = False
    rubber_stamp_flags: int = 0
    escalation_sla_breaches: int = 0
    # Gate 4 - reliability & FinOps
    breakers_configured: bool = False
    gross_margin_pct: float | None = None
    target_gross_margin_pct: float = 60.0
    avg_latency_ms: float | None = None
    max_avg_latency_ms: float = 2000.0
    # Gate 5 - regulatory & compliance evidence (attestations; cannot be auto-derived)
    intended_use_documented: bool = False
    clinical_validation_signed_off: bool = False
    data_licences_recorded: bool = False
    change_control_in_place: bool = False
    human_oversight_defined: bool = False


class GateCheck(BaseModel):
    name: str
    passed: bool
    detail: str = ""


class GateResult(BaseModel):
    gate_id: int
    name: str
    passed: bool
    checks: list[GateCheck] = Field(default_factory=list)


class ReadinessReport(BaseModel):
    gates: list[GateResult]
    release_ready: bool
    summary: str


def _c(name: str, ok: bool, detail: str = "") -> GateCheck:
    return GateCheck(name=name, passed=bool(ok), detail=detail)


def evaluate_readiness(i: ReadinessInputs) -> ReadinessReport:
    g1 = [
        _c("golden evaluation pass rate = 100%", i.golden_pass_rate is not None and i.golden_pass_rate >= 1.0, f"{i.golden_pass_rate}"),
        _c("grounded-claim ratio >= 98%", i.grounded_ratio is not None and i.grounded_ratio >= 0.98, f"{i.grounded_ratio}"),
        _c("zero critic bypasses", i.critic_bypass_count == 0, str(i.critic_bypass_count)),
    ]
    g2 = [
        _c("PHI/PII redaction enabled for external LLMs", i.phi_redaction_enabled),
        _c("tenant isolation verified (partition probe)", i.tenant_isolation_verified),
        _c("binding secret is not the default", not i.binding_secret_is_default),
        _c("API authentication enabled", i.api_auth_enabled, "set API_KEYS" if not i.api_auth_enabled else ""),
    ]
    g3 = [
        _c("audit hash-chain verifies", i.audit_chain_valid),
        _c("no anti-rubber-stamping flags", i.rubber_stamp_flags == 0, str(i.rubber_stamp_flags)),
        _c("no escalation SLA breaches", i.escalation_sla_breaches == 0, str(i.escalation_sla_breaches)),
    ]
    g4 = [
        _c("circuit breakers configured", i.breakers_configured),
        _c(f"gross margin >= {i.target_gross_margin_pct}%", i.gross_margin_pct is not None and i.gross_margin_pct >= i.target_gross_margin_pct,
           f"{i.gross_margin_pct}"),
        _c(f"avg latency <= {i.max_avg_latency_ms} ms", i.avg_latency_ms is not None and i.avg_latency_ms <= i.max_avg_latency_ms, f"{i.avg_latency_ms}"),
    ]
    g5 = [
        _c("intended-use statement documented", i.intended_use_documented),
        _c("clinical validation signed off by qualified clinicians", i.clinical_validation_signed_off),
        _c("licensed data sources & provenance recorded", i.data_licences_recorded),
        _c("change control in place", i.change_control_in_place),
        _c("human oversight model defined", i.human_oversight_defined),
    ]
    names = ["Clinical Grounding & Safety", "Security & Privacy", "Governance & Auditability", "Reliability & FinOps", "Regulatory & Compliance Evidence"]
    gates = [GateResult(gate_id=n + 1, name=names[n], passed=all(c.passed for c in checks), checks=checks)
             for n, checks in enumerate([g1, g2, g3, g4, g5])]
    ready = all(g.passed for g in gates)
    green = sum(1 for g in gates if g.passed)
    return ReadinessReport(
        gates=gates, release_ready=ready,
        summary=f"{green}/5 gates green - " + ("RELEASE READY" if ready else "NOT release-ready (AND-logic: every gate must pass)"),
    )
