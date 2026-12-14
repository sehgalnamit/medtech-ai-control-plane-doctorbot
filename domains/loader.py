"""Domain-pack schema (declarative YAML) and registry."""
from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from core.finops.circuit_breaker import BreakerLimits
from core.finops.meter import FinOpsPricing
from core.models import Disposition

DOMAINS_DIR = Path(__file__).parent


class PolicyRuleCfg(BaseModel):
    id: str
    when_signal: str
    disposition: Disposition
    reason: str


class GroundingCfg(BaseModel):
    allow_vector_only_citations: bool = False
    min_edge_confidence: float = 0.7
    require_numeric_grounding: bool = True
    require_entity_grounding: bool = True


class EscalationCfg(BaseModel):
    reviewer_role: str = "reviewer"
    sla_minutes: int = 60


class PromptCfg(BaseModel):
    persona: str
    instructions: list[str] = Field(default_factory=list)
    disclaimer: str = ""
    disclaimer_live: str = ""


class RoutingCfg(BaseModel):
    deterministic_only_actions: list[str] = Field(default_factory=list)


class DomainConfig(BaseModel):
    name: str
    display_name: str
    description: str = ""
    version: str = "0.1.0"
    handler: str
    allowed_actions: list[str]
    allowed_tools: list[str]
    grounding: GroundingCfg = Field(default_factory=GroundingCfg)
    policies: list[PolicyRuleCfg] = Field(default_factory=list)
    escalation: EscalationCfg = Field(default_factory=EscalationCfg)
    finops_limits: BreakerLimits = Field(default_factory=BreakerLimits)
    pricing: FinOpsPricing = Field(default_factory=FinOpsPricing)
    prompt: PromptCfg
    routing: RoutingCfg = Field(default_factory=RoutingCfg)
    params: dict[str, Any] = Field(default_factory=dict)


class LoadedDomain:
    def __init__(self, config: DomainConfig, handler: Any):
        self.config = config
        self.handler = handler


def load_domain(path: Path | str) -> LoadedDomain:
    cfg = DomainConfig.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))
    module_name, _, cls_name = cfg.handler.partition(":")
    cls = getattr(importlib.import_module(module_name), cls_name)
    return LoadedDomain(cfg, cls(cfg))


class DomainRegistry:
    def __init__(self) -> None:
        self._domains: dict[str, LoadedDomain] = {}

    @classmethod
    def load_all(cls, root: Path | str = DOMAINS_DIR) -> "DomainRegistry":
        reg = cls()
        for yml in sorted(Path(root).glob("*/domain.yaml")):
            d = load_domain(yml)
            reg._domains[d.config.name] = d
        return reg

    def get(self, name: str) -> LoadedDomain:
        if name not in self._domains:
            raise KeyError(name)
        return self._domains[name]

    def names(self) -> list[str]:
        return sorted(self._domains)

    def __contains__(self, name: str) -> bool:
        return name in self._domains
