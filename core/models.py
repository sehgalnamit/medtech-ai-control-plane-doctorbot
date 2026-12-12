"""Shared control-plane data models (Pydantic v2)."""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class Disposition(str, Enum):
    AUTO_EXECUTE = "AUTO_EXECUTE"
    ESCALATE = "ESCALATE"
    DENY = "DENY"

    @property
    def rank(self) -> int:
        return {"AUTO_EXECUTE": 0, "ESCALATE": 1, "DENY": 2}[self.value]


def strictest(*items: Disposition) -> Disposition:
    """Fail-closed merge: DENY > ESCALATE > AUTO_EXECUTE."""
    return max(items, key=lambda d: d.rank) if items else Disposition.AUTO_EXECUTE


class Intent(BaseModel):
    intent_id: str = Field(default_factory=lambda: new_id("int"))
    tenant_id: str
    domain: str
    action: str
    query: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    actor: str = "user"
    session_id: str | None = None
    jurisdiction: str | None = None
    as_of: date | None = None


class PathHop(BaseModel):
    edge_id: str
    source_id: str
    label: str
    target_id: str


class Citation(BaseModel):
    """Grounding record: an explicit graph path (node -> edge -> node) plus its source."""

    citation_id: str
    kind: Literal["graph_path", "record", "vector"] = "graph_path"
    hops: list[PathHop] = Field(default_factory=list)
    anchor_vertex_id: str | None = None
    source_url: str | None = None
    effective_date: date | None = None
    monograph_id: str | None = None
    snippet: str = ""

    def node_ids(self) -> set[str]:
        ids = {h.source_id for h in self.hops} | {h.target_id for h in self.hops}
        if self.anchor_vertex_id:
            ids.add(self.anchor_vertex_id)
        return ids


class Fact(BaseModel):
    fact_id: str
    text: str
    citation_ids: list[str]
    data: dict[str, Any] = Field(default_factory=dict)


class Signal(BaseModel):
    """Deterministic System 1 observation that the policy gateway maps to a disposition."""

    code: str
    message: str
    detail: dict[str, Any] = Field(default_factory=dict)


class System1Result(BaseModel):
    facts: list[Fact] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    signals: list[Signal] = Field(default_factory=list)
    structured: dict[str, Any] = Field(default_factory=dict)
    action_payload: dict[str, Any] | None = None
    resolved_node_ids: set[str] = Field(default_factory=set)

    def citation_map(self) -> dict[str, Citation]:
        return {c.citation_id: c for c in self.citations}

    def allowed_node_ids(self) -> set[str]:
        ids = set(self.resolved_node_ids)
        for c in self.citations:
            ids |= c.node_ids()
        return ids


class CriticReport(BaseModel):
    passed: bool
    issues: list[str] = Field(default_factory=list)
    claims_checked: int = 0
    grounded_claims: int = 0

    @property
    def grounded_ratio(self) -> float:
        return self.grounded_claims / self.claims_checked if self.claims_checked else 0.0


class DispositionEnvelope(BaseModel):
    envelope_id: str = Field(default_factory=lambda: new_id("env"))
    trace_id: str
    tenant_id: str
    domain: str
    action: str
    disposition: Disposition
    reasons: list[str] = Field(default_factory=list)
    matched_policies: list[str] = Field(default_factory=list)
    intent_hash: str
    created_at: datetime = Field(default_factory=utcnow)


class ActionBinding(BaseModel):
    binding_id: str
    tenant_id: str
    domain: str
    action: str
    payload_hash: str
    issued_at: datetime
    expires_at: datetime
    signature: str


class ControlPlaneResult(BaseModel):
    envelope: DispositionEnvelope
    answer: str | None = None
    facts: list[Fact] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    signals: list[Signal] = Field(default_factory=list)
    structured: dict[str, Any] = Field(default_factory=dict)
    critic: CriticReport | None = None
    escalation_id: str | None = None
    binding: ActionBinding | None = None
    action_payload: dict[str, Any] | None = None
    finops: dict[str, Any] = Field(default_factory=dict)
    llm: dict[str, Any] = Field(default_factory=dict)
    route: dict[str, Any] = Field(default_factory=dict)

    @property
    def disposition(self) -> Disposition:
        return self.envelope.disposition
