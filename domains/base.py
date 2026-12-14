"""Domain handler base class and the services handed to System 1."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from typing import Any

from core.govops.policy_gateway import ToolRunner
from core.models import Intent, System1Result
from domains.loader import DomainConfig
from knowledge_graph.base import GraphStore
from memory.long_term_memory import LongTermMemory
from memory.short_term_memory import ShortTermMemory
from ontology.semantic_resolver import SemanticResolver


@dataclass
class Services:
    graph: GraphStore
    resolver: SemanticResolver
    tools: ToolRunner
    config: DomainConfig
    tenant_id: str
    as_of: date
    ltm: LongTermMemory
    stm: ShortTermMemory
    duties: Any = None


class BaseDomain:
    def __init__(self, config: DomainConfig):
        self.config = config

    def system1(self, intent: Intent, svc: Services) -> System1Result:  # pragma: no cover - interface
        raise NotImplementedError

    def execute(self, payload: dict[str, Any]) -> dict[str, Any]:  # pragma: no cover - interface
        raise NotImplementedError
