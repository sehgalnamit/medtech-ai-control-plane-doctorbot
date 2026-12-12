"""Asymmetric dual-brain routing: System 1 (deterministic) first, System 2 (bounded LLM) second."""
from __future__ import annotations

from pydantic import BaseModel

from core.models import Disposition, Fact, Intent, System1Result
from domains.loader import DomainConfig


class RouteDecision(BaseModel):
    use_system2: bool
    reason: str


class DualBrainRouter:
    def __init__(self, cfg: DomainConfig):
        self.cfg = cfg

    def decide(self, intent: Intent, s1: System1Result, disposition: Disposition) -> RouteDecision:
        if disposition == Disposition.DENY:
            return RouteDecision(use_system2=False, reason="DENY decided by System 1/policy - no LLM spend")
        if not s1.facts:
            return RouteDecision(use_system2=False, reason="no grounded facts - nothing to synthesise")
        if intent.action in self.cfg.routing.deterministic_only_actions:
            return RouteDecision(use_system2=False, reason="deterministic-only action: System 1 rendering, zero LLM cost")
        return RouteDecision(use_system2=True, reason="bounded System 2 synthesis over cited facts")

    @staticmethod
    def render_deterministic(facts: list[Fact]) -> str:
        return "\n".join(f"- {f.text} " + "".join(f"[{c}]" for c in f.citation_ids) for f in facts)
