"""Governed human-in-the-loop queue with anti-rubber-stamping controls."""
from __future__ import annotations

import statistics
import threading
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Callable

from pydantic import BaseModel, Field

from core.models import new_id, utcnow


class ReviewStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class RubberStampError(Exception):
    """Decision rejected because it does not look like genuine review."""


class EscalationItem(BaseModel):
    item_id: str = Field(default_factory=lambda: new_id("esc"))
    tenant_id: str
    domain: str
    action: str
    reviewer_role: str
    reasons: list[str]
    draft_answer: str | None = None
    payload: dict[str, Any] | None = None
    intent_hash: str = ""
    requested_by: str = "user"
    status: ReviewStatus = ReviewStatus.PENDING
    created_at: datetime = Field(default_factory=utcnow)
    sla_deadline: datetime | None = None
    opened_by: str | None = None
    opened_at: datetime | None = None
    decided_at: datetime | None = None
    reviewer_id: str | None = None
    rationale: str = ""
    evidence_viewed: bool = False
    dwell_seconds: float | None = None


class EscalationQueue:
    def __init__(self, *, min_review_seconds: float = 5.0, min_rationale_chars: int = 15, clock: Callable[[], datetime] = utcnow,
                 store: Any = None):
        self.min_review_seconds = min_review_seconds
        self.min_rationale_chars = min_rationale_chars
        self._clock = clock
        self._items: dict[str, EscalationItem] = {}
        self._lock = threading.Lock()
        self._store = store  # optional VersionedStateStore for durability across restarts
        if store is not None:
            for key in store.keys():
                if key.startswith("esc:"):
                    item = EscalationItem.model_validate(store.get(key).value)
                    self._items[item.item_id] = item

    def _save(self, item: EscalationItem) -> None:
        if self._store is None:
            return
        key, doc = f"esc:{item.item_id}", item.model_dump(mode="json")
        cur = self._store.get(key)
        self._store.put(key, doc, cur.version) if cur else self._store.create(key, doc)

    def enqueue(self, **kw: Any) -> EscalationItem:
        sla = kw.pop("sla_minutes", 60)
        item = EscalationItem(sla_deadline=self._clock() + timedelta(minutes=sla), created_at=self._clock(), **kw)
        with self._lock:
            self._items[item.item_id] = item
            self._save(item)
        return item

    def get(self, item_id: str) -> EscalationItem:
        return self._items[item_id]

    def pending(self, tenant_id: str | None = None) -> list[EscalationItem]:
        return [i for i in self._items.values() if i.status == ReviewStatus.PENDING and (tenant_id is None or i.tenant_id == tenant_id)]

    def all(self) -> list[EscalationItem]:
        return list(self._items.values())

    def open_review(self, item_id: str, reviewer_id: str) -> EscalationItem:
        with self._lock:
            item = self._items[item_id]
            if item.requested_by == reviewer_id:
                raise RubberStampError("four-eyes principle: requester cannot review their own escalation")
            item.opened_by, item.opened_at = reviewer_id, self._clock()
            self._save(item)
            return item

    def decide(self, item_id: str, reviewer_id: str, approve: bool, rationale: str, evidence_viewed: bool) -> EscalationItem:
        with self._lock:
            item = self._items[item_id]
            if item.status != ReviewStatus.PENDING:
                raise RubberStampError(f"item already {item.status.value}")
            if item.opened_by != reviewer_id or item.opened_at is None:
                raise RubberStampError("review was never opened by this reviewer (open_review first)")
            now = self._clock()
            dwell = (now - item.opened_at).total_seconds()
            if approve:
                if not evidence_viewed:
                    raise RubberStampError("approval requires confirming the cited evidence was viewed")
                if dwell < self.min_review_seconds:
                    raise RubberStampError(f"approval too fast ({dwell:.1f}s < {self.min_review_seconds}s minimum review time)")
                if len(rationale.strip()) < self.min_rationale_chars:
                    raise RubberStampError(f"approval requires a rationale of at least {self.min_rationale_chars} characters")
            item.status = ReviewStatus.APPROVED if approve else ReviewStatus.REJECTED
            item.decided_at, item.reviewer_id = now, reviewer_id
            item.rationale, item.evidence_viewed, item.dwell_seconds = rationale, evidence_viewed, dwell
            self._save(item)
            return item

    # ---- audits -------------------------------------------------------------
    def sla_breaches(self) -> list[EscalationItem]:
        now = self._clock()
        return [i for i in self._items.values() if i.sla_deadline and (
            (i.status == ReviewStatus.PENDING and now > i.sla_deadline) or (i.decided_at and i.decided_at > i.sla_deadline))]

    def anti_rubber_stamp_audit(self, *, min_sample: int = 5, max_approval_rate: float = 0.95) -> list[dict[str, Any]]:
        """Flag reviewers whose pattern suggests automation bias rather than genuine review."""
        by: dict[str, list[EscalationItem]] = {}
        for i in self._items.values():
            if i.reviewer_id and i.status != ReviewStatus.PENDING:
                by.setdefault(i.reviewer_id, []).append(i)
        flags: list[dict[str, Any]] = []
        for rid, items in by.items():
            if len(items) < min_sample:
                continue
            approvals = [i for i in items if i.status == ReviewStatus.APPROVED]
            rate = len(approvals) / len(items)
            med = statistics.median(i.dwell_seconds or 0.0 for i in items)
            thin = sum(1 for i in approvals if len(i.rationale.strip()) < 2 * self.min_rationale_chars) / max(1, len(approvals))
            if rate >= max_approval_rate:
                flags.append({"reviewer": rid, "flag": "HIGH_APPROVAL_RATE", "value": round(rate, 3), "n": len(items)})
            if med < 2 * self.min_review_seconds:
                flags.append({"reviewer": rid, "flag": "FAST_MEDIAN_DWELL", "value": round(med, 1), "n": len(items)})
            if thin > 0.5:
                flags.append({"reviewer": rid, "flag": "THIN_RATIONALES", "value": round(thin, 3), "n": len(items)})
        return flags
