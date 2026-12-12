"""Pydantic v2 data models for short-term and long-term memory (Cosmos-document friendly)."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from core.models import new_id, utcnow


class ConversationTurn(BaseModel):
    role: Literal["user", "assistant", "tool", "system"]
    content: str
    tool_ref: str | None = None
    turn_index: int = 0
    ts: datetime = Field(default_factory=utcnow)


class ShortTermSessionState(BaseModel):
    session_id: str
    tenant_id: str
    turns: list[ConversationTurn] = Field(default_factory=list)
    working_state: dict[str, Any] = Field(default_factory=dict)
    working_state_version: int = 0
    scratchpad: str = ""
    pruned_tool_refs: list[str] = Field(default_factory=list)
    ttl_seconds: int = 1800
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class LongTermMemoryRecord(BaseModel):
    record_id: str = Field(default_factory=lambda: new_id("ltm"))
    tenant_id: str
    memory_type: Literal["episodic_audit", "verified_fact", "tenant_policy"]
    content: str
    structured: dict[str, Any] = Field(default_factory=dict)
    graph_path_ids: list[str] = Field(default_factory=list)
    source_url: str | None = None
    effective_date: date | None = None
    expiry_date: date | None = None
    jurisdiction: str | None = None
    tags: list[str] = Field(default_factory=list)
    occ_version: int = 1
    created_at: datetime = Field(default_factory=utcnow)
