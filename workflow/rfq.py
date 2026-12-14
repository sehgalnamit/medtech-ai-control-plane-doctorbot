"""RFQ-to-quote workflow on top of the control plane. Persisted (VersionedStateStore, OCC) so it survives restarts.

RECEIVED -> QUOTED (AUTO_EXECUTE) | PENDING_APPROVAL (ESCALATE) | REJECTED (DENY)
PENDING_APPROVAL -> APPROVED (human review passed) | REJECTED (human declined)
QUOTED | APPROVED -> ISSUED (bound execution, H(A) == H(B)) ; ISSUED is terminal and single-use.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from core.control_plane import ControlPlane
from core.models import ActionBinding, Disposition, Intent, new_id, utcnow
from core.occ import VersionedStateStore


class RFQStatus(str, Enum):
    QUOTED = "QUOTED"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    ISSUED = "ISSUED"


class RFQRequest(BaseModel):
    tenant_id: str
    buyer: str = "buyer"
    product: str
    quantity: int = Field(gt=0)
    incoterm: str
    destination: str
    price_ceiling_usd: float | None = None
    allow_moq_uplift: bool = False


class RFQRecord(BaseModel):
    rfq_id: str = Field(default_factory=lambda: new_id("rfq"))
    request: RFQRequest
    status: RFQStatus
    disposition: Disposition
    reasons: list[str] = Field(default_factory=list)
    answer: str | None = None
    selected: dict[str, Any] = Field(default_factory=dict)
    excluded: list[dict[str, Any]] = Field(default_factory=list)
    citations: list[dict[str, Any]] = Field(default_factory=list)
    payload: dict[str, Any] | None = None
    binding: ActionBinding | None = None
    escalation_id: str | None = None
    trace_id: str = ""
    issued: dict[str, Any] | None = None
    history: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utcnow)


class RFQService:
    def __init__(self, cp: ControlPlane, store: VersionedStateStore | None = None):
        self.cp = cp
        self.store = store or VersionedStateStore(cp.settings.data_path("rfq.json") if cp.settings.live else None)

    # ------------------------------------------------------------------ helpers
    def _save(self, rec: RFQRecord, event: str, **extra: Any) -> RFQRecord:
        rec.history.append({"at": utcnow().isoformat(timespec="seconds"), "event": event, **extra})
        key = f"rfq:{rec.rfq_id}"
        cur = self.store.get(key)
        doc = rec.model_dump(mode="json")
        self.store.put(key, doc, cur.version) if cur else self.store.create(key, doc)
        return rec

    def get(self, rfq_id: str, tenant_id: str | None = None) -> RFQRecord:
        r = self.store.get(f"rfq:{rfq_id}")
        if r is None:
            raise KeyError(rfq_id)
        rec = RFQRecord.model_validate(r.value)
        if tenant_id is not None and rec.request.tenant_id != tenant_id:
            raise KeyError(rfq_id)  # do not reveal other tenants' RFQs
        return rec

    def list_for(self, tenant_id: str) -> list[RFQRecord]:
        out = [RFQRecord.model_validate(self.store.get(k).value) for k in self.store.keys() if k.startswith("rfq:")]
        return sorted([r for r in out if r.request.tenant_id == tenant_id], key=lambda r: r.created_at, reverse=True)

    # ------------------------------------------------------------------ transitions
    def submit(self, req: RFQRequest) -> RFQRecord:
        res = self.cp.handle(Intent(
            tenant_id=req.tenant_id, domain="b2b_healthcare_sourcing", action="generate_quote", query=req.product, actor=req.buyer,
            jurisdiction=req.destination, params={"quantity": req.quantity, "incoterm": req.incoterm, "destination": req.destination,
                                                  **({"price_ceiling_usd": req.price_ceiling_usd} if req.price_ceiling_usd is not None else {}),
                                                  "allow_moq_uplift": req.allow_moq_uplift}))
        status = {Disposition.AUTO_EXECUTE: RFQStatus.QUOTED, Disposition.ESCALATE: RFQStatus.PENDING_APPROVAL, Disposition.DENY: RFQStatus.REJECTED}[res.disposition]
        rec = RFQRecord(
            request=req, status=status, disposition=res.disposition, reasons=res.envelope.reasons, answer=res.answer,
            selected=res.structured.get("selected", {}), excluded=res.structured.get("excluded", []),
            citations=[c.model_dump(mode="json") for c in res.citations], payload=res.action_payload, binding=res.binding,
            escalation_id=res.escalation_id, trace_id=res.envelope.trace_id)
        return self._save(rec, "submitted", disposition=res.disposition.value)

    def decide(self, rfq_id: str, tenant_id: str, reviewer_id: str, approve: bool, rationale: str, evidence_viewed: bool) -> RFQRecord:
        rec = self.get(rfq_id, tenant_id)
        if rec.status != RFQStatus.PENDING_APPROVAL or not rec.escalation_id:
            raise ValueError(f"RFQ is {rec.status.value}, not awaiting approval")
        out = self.cp.resolve_escalation(rec.escalation_id, reviewer_id, approve, rationale, evidence_viewed)
        if approve:
            rec.status, rec.binding = RFQStatus.APPROVED, out["binding"]
        else:
            rec.status = RFQStatus.REJECTED
        return self._save(rec, "approved" if approve else "declined", reviewer=reviewer_id)

    def open_review(self, rfq_id: str, tenant_id: str, reviewer_id: str) -> RFQRecord:
        rec = self.get(rfq_id, tenant_id)
        if not rec.escalation_id:
            raise ValueError("RFQ has no pending review")
        self.cp.queue.open_review(rec.escalation_id, reviewer_id)
        return rec

    def issue(self, rfq_id: str, tenant_id: str) -> RFQRecord:
        """Execute the approved quote. The stored payload is re-hashed against the binding (H(A) == H(B)) before anything is issued."""
        rec = self.get(rfq_id, tenant_id)
        if rec.status not in (RFQStatus.QUOTED, RFQStatus.APPROVED) or rec.binding is None or rec.payload is None:
            raise ValueError(f"RFQ is {rec.status.value}; only QUOTED or APPROVED quotes can be issued")
        rec.issued = self.cp.execute_bound(rec.binding, rec.payload)
        rec.status = RFQStatus.ISSUED
        return self._save(rec, "issued", quote_id=rec.issued.get("quote_id"))
