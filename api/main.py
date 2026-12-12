"""FastAPI surface for the control plane + the /demo web UI.

Run:  uvicorn api.main:app --reload
"""
from __future__ import annotations

import time
from datetime import date
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from api.demo_ui import DEMO_HTML
from core.binding import BindingError
from core.control_plane import ControlPlane
from core.evaluation import critic_bypass_probe, run_golden
from core.finops.roi_model import run_all_illustrative
from core.models import ActionBinding, Intent
from core.occ import StaleWriteError
from core.settings import load_settings
from domains.golden_cases import default_golden_cases

app = FastAPI(title="MedTech AI Control Plane", version="0.1.0",
              description="Deterministic AI control plane: DoctorBot, regulatory copilot, B2B sourcing.")
_cp: ControlPlane | None = None


def get_cp() -> ControlPlane:
    global _cp
    if _cp is None:
        _cp = ControlPlane.build(load_settings())
    return _cp


def _tenant_map(cp: ControlPlane) -> dict[str, str]:
    out = {}
    for pair in cp.settings.api_keys.split(","):
        if ":" in pair:
            k, _, t = pair.strip().partition(":")
            out[k] = t
    return out


def auth_tenant(x_api_key: str | None = Header(default=None), cp: ControlPlane = Depends(get_cp)) -> str | None:
    """Returns the tenant bound to the API key, or None in open demo mode (API_KEYS empty)."""
    keys = _tenant_map(cp)
    if not keys:
        return None
    if not x_api_key or x_api_key not in keys:
        raise HTTPException(status_code=401, detail="invalid or missing X-API-Key")
    return keys[x_api_key]


class QueryRequest(BaseModel):
    tenant_id: str = "tenant_demo"
    domain: str
    action: str
    query: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    session_id: str | None = None
    jurisdiction: str | None = None
    as_of: date | None = None
    actor: str = "api_user"


class ExecuteRequest(BaseModel):
    binding: ActionBinding
    payload: dict[str, Any]


class OpenReview(BaseModel):
    reviewer_id: str


class DecisionRequest(BaseModel):
    reviewer_id: str
    approve: bool
    rationale: str = ""
    evidence_viewed: bool = False


@app.get("/health")
def health(cp: ControlPlane = Depends(get_cp)) -> dict[str, Any]:
    return {"status": "ok", "domains": cp.registry.names(), "llm_provider": cp.gateway.provider.name,
            "hitl_min_review_seconds": cp.queue.min_review_seconds, "graph": getattr(cp.graph, "stats", lambda: {})()}


@app.get("/v1/domains")
def domains(cp: ControlPlane = Depends(get_cp)) -> list[dict[str, Any]]:
    return [{"name": n, "display_name": cp.registry.get(n).config.display_name, "actions": cp.registry.get(n).config.allowed_actions} for n in cp.registry.names()]


@app.post("/v1/query")
def query(req: QueryRequest, cp: ControlPlane = Depends(get_cp), tenant: str | None = Depends(auth_tenant)) -> dict[str, Any]:
    data = req.model_dump()
    if tenant:
        data["tenant_id"] = tenant
    res = cp.handle(Intent(**data))
    return res.model_dump(mode="json")


@app.post("/v1/execute")
def execute(req: ExecuteRequest, cp: ControlPlane = Depends(get_cp), tenant: str | None = Depends(auth_tenant)) -> dict[str, Any]:
    if tenant and req.binding.tenant_id != tenant:
        raise HTTPException(status_code=403, detail="binding belongs to a different tenant")
    try:
        return {"executed": True, "result": cp.execute_bound(req.binding, req.payload)}
    except BindingError as exc:
        raise HTTPException(status_code=409, detail={"executed": False, "rejected": type(exc).__name__, "reason": str(exc)}) from exc


@app.get("/v1/escalations")
def escalations(cp: ControlPlane = Depends(get_cp), tenant: str | None = Depends(auth_tenant)) -> list[dict[str, Any]]:
    return [i.model_dump(mode="json") for i in cp.queue.pending(tenant)]


@app.post("/v1/escalations/{item_id}/open")
def open_review(item_id: str, req: OpenReview, cp: ControlPlane = Depends(get_cp)) -> dict[str, Any]:
    try:
        return cp.queue.open_review(item_id, req.reviewer_id).model_dump(mode="json")
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown escalation") from None
    except Exception as exc:  # RubberStampError (four-eyes)
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/v1/escalations/{item_id}/decision")
def decide(item_id: str, req: DecisionRequest, cp: ControlPlane = Depends(get_cp)) -> dict[str, Any]:
    try:
        out = cp.resolve_escalation(item_id, req.reviewer_id, req.approve, req.rationale, req.evidence_viewed)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown escalation") from None
    except Exception as exc:  # RubberStampError
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"item": out["item"].model_dump(mode="json"), "binding": out["binding"].model_dump(mode="json") if out["binding"] else None}


@app.get("/v1/finops/summary")
def finops(cp: ControlPlane = Depends(get_cp)) -> dict[str, Any]:
    return cp.meter.summary()


@app.get("/v1/roi")
def roi() -> dict[str, Any]:
    return run_all_illustrative()


@app.get("/v1/readiness")
def readiness(cp: ControlPlane = Depends(get_cp)) -> dict[str, Any]:
    """5-Gate readiness. Gate 1 is computed live from the golden evaluation on an isolated control plane."""
    probe = ControlPlane.build(cp.settings)
    golden = run_golden(probe, default_golden_cases())
    cp.critic_bypass_count = critic_bypass_probe(cp.settings)
    report = cp.readiness(golden)
    return {**report.model_dump(mode="json"), "golden": {"passed": golden.passed, "total": golden.total, "grounded_ratio": golden.grounded_ratio}}


@app.get("/v1/audit/verify")
def audit_verify(cp: ControlPlane = Depends(get_cp)) -> dict[str, Any]:
    ok, detail = cp.audit.verify()
    return {"valid": ok, "detail": detail}


@app.get("/v1/audit/tail")
def audit_tail(n: int = 10, cp: ControlPlane = Depends(get_cp)) -> list[dict[str, Any]]:
    return cp.audit.tail(min(max(n, 1), 100))


@app.get("/v1/traces/{trace_id}")
def trace(trace_id: str, cp: ControlPlane = Depends(get_cp)) -> dict[str, Any]:
    return cp.tracer.export_otlp(trace_id)


@app.get("/v1/graph/vertex/{vid:path}")
def vertex(vid: str, tenant_id: str = "tenant_demo", cp: ControlPlane = Depends(get_cp)) -> dict[str, Any]:
    v = cp.graph.get_vertex(vid, tenant_id)
    if v is None:
        raise HTTPException(status_code=404, detail="vertex not found or not visible to this tenant")
    return v.model_dump(mode="json")


@app.exception_handler(StaleWriteError)
def stale(_: Any, exc: StaleWriteError):  # pragma: no cover - thin adapter
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=409, content={"error": "STALE_WRITE", "detail": str(exc)})


@app.get("/demo", response_class=HTMLResponse)
def demo() -> str:
    return DEMO_HTML.replace("__STARTED__", time.strftime("%Y-%m-%d %H:%M:%S"))
