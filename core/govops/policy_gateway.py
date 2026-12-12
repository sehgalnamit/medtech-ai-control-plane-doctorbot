"""GovOps sidecar: runtime policy gateway mapping every intent / tool call / signal to a disposition."""
from __future__ import annotations

from pydantic import BaseModel, Field

from core.finops.circuit_breaker import RequestBreaker
from core.govops.telemetry import Tracer
from core.models import Disposition, Intent, Signal, strictest
from core.safety.guards import detect_prompt_injection
from domains.loader import DomainConfig


class PolicyDecision(BaseModel):
    disposition: Disposition = Disposition.AUTO_EXECUTE
    reasons: list[str] = Field(default_factory=list)
    policies: list[str] = Field(default_factory=list)


class ToolDenied(Exception):
    pass


class PolicyGateway:
    def __init__(self, cfg: DomainConfig):
        self.cfg = cfg
        self._by_signal = {p.when_signal: p for p in cfg.policies}

    def precheck(self, intent: Intent) -> PolicyDecision:
        d = PolicyDecision()
        if not intent.tenant_id.strip():
            return PolicyDecision(disposition=Disposition.DENY, reasons=["TENANT_MISSING: tenant_id is required"], policies=["GOV-TENANT"])
        if intent.action not in self.cfg.allowed_actions:
            return PolicyDecision(disposition=Disposition.DENY, policies=["GOV-ACTION-ALLOWLIST"],
                                  reasons=[f"ACTION_NOT_ALLOWED: '{intent.action}' is not permitted in domain '{self.cfg.name}'"])
        injected = detect_prompt_injection(intent.query)
        if injected:
            return PolicyDecision(disposition=Disposition.DENY, policies=["GOV-PROMPT-INJECTION"],
                                  reasons=["PROMPT_INJECTION_SUSPECTED: instruction-override pattern detected in the request"])
        return d

    def evaluate(self, signals: list[Signal]) -> PolicyDecision:
        out = PolicyDecision()
        dispositions: list[Disposition] = []
        for s in signals:
            rule = self._by_signal.get(s.code)
            if rule is None:
                continue
            dispositions.append(rule.disposition)
            out.policies.append(rule.id)
            out.reasons.append(f"[{s.code}] {s.message} -> {rule.disposition.value} ({rule.id}: {rule.reason})")
        out.disposition = strictest(*dispositions)
        return out


class ToolRunner:
    """Every System 1 tool call is allow-listed, step-counted by the circuit breaker, and traced."""

    def __init__(self, allowed: list[str], breaker: RequestBreaker, tracer: Tracer, trace_id: str, parent_span_id: str | None):
        self.allowed = set(allowed)
        self.breaker, self.tracer, self.trace_id, self.parent = breaker, tracer, trace_id, parent_span_id
        self.calls: list[str] = []

    def call(self, name: str, fn, *args, **kwargs):
        if name not in self.allowed:
            raise ToolDenied(f"tool '{name}' is not allow-listed for this domain")
        self.breaker.step(name)
        self.calls.append(name)
        with self.tracer.span(f"tool.{name}", self.trace_id, self.parent):
            return fn(*args, **kwargs)
