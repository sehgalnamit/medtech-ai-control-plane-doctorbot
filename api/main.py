"""FastAPI surface for the control plane + the /demo web UI.

Run:  uvicorn api.main:app --reload
"""
from __future__ import annotations

import threading
import time
from datetime import date
from pathlib import Path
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
from domains.golden_cases_live import live_golden_cases
from ingest.http import HttpClient
from workflow.catalog import CatalogError, CatalogService
from workflow.rfq import RFQRequest, RFQService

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
    return {"status": "ok", "domains": cp.registry.names(), "llm_provider": cp.gateway.provider.name, "data_mode": cp.settings.data_mode,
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
    probe = cp.isolated_probe()
    cases = live_golden_cases() if cp.settings.live else default_golden_cases()
    if cp.validation is not None and cp.validation.is_signed_off():
        cases = cases + cp.validation.golden_cases()  # clinician-validated cases become regression tests
    golden = run_golden(probe, cases)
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


# ------------------------------------------------------------------------------------------------ live data + workflows
_services: dict[str, Any] = {}
_job: dict[str, Any] = {"state": "idle", "log": [], "report": None}
_job_lock = threading.Lock()


def get_rfq(cp: ControlPlane = Depends(get_cp)) -> RFQService:
    if "rfq" not in _services or _services.get("cp") is not cp:
        _services.update(cp=cp, rfq=RFQService(cp), catalog=CatalogService(
            cp.graph, cp.resolver, HttpClient(cp.settings.data_path("cache")), cp.settings.openfda_api_key))
    return _services["rfq"]


def get_catalog(cp: ControlPlane = Depends(get_cp), _: RFQService = Depends(get_rfq)) -> CatalogService:
    svc: CatalogService = _services["catalog"]
    svc.resolver = cp.resolver
    return svc


def admin_ok(x_admin_key: str | None = Header(default=None), cp: ControlPlane = Depends(get_cp)) -> None:
    if cp.settings.admin_key:
        if x_admin_key != cp.settings.admin_key:
            raise HTTPException(status_code=403, detail="admin key required (X-Admin-Key)")
    elif cp.settings.api_keys.strip():
        raise HTTPException(status_code=403, detail="admin endpoints are disabled: set ADMIN_KEY")


def _tenant(requested: str, bound: str | None) -> str:
    return bound or requested


def _rfq_or_404(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown RFQ") from None
    except (ValueError, CatalogError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except BindingError as exc:
        raise HTTPException(status_code=409, detail={"rejected": type(exc).__name__, "reason": str(exc)}) from exc
    except Exception as exc:  # RubberStampError etc.
        if type(exc).__name__ == "RubberStampError":
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        raise


class IngestRequest(BaseModel):
    drugs: list[str] | None = None
    skip_ddi: bool = False
    ddinter_dir: str | None = None
    refresh: bool = False


class UploadRequest(BaseModel):
    tenant_id: str = "tenant_demo"
    products_csv: str
    certificates_csv: str | None = None
    replace: bool = True


class VerifyCertRequest(BaseModel):
    tenant_id: str = "tenant_demo"
    reviewer_id: str
    note: str


class RFQSubmit(BaseModel):
    tenant_id: str = "tenant_demo"
    buyer: str = "buyer"
    product: str
    quantity: int
    incoterm: str
    destination: str
    price_ceiling_usd: float | None = None
    allow_moq_uplift: bool = False


class DutyImport(BaseModel):
    csv: str


@app.get("/v1/data/status")
def data_status(cp: ControlPlane = Depends(get_cp)) -> dict[str, Any]:
    with _job_lock:
        job = {"state": _job["state"], "log_tail": _job["log"][-15:], "report": _job["report"]}
    return {**cp.data_status(), "llm_provider": cp.gateway.provider.name, "ingest_job": job}


@app.post("/v1/admin/ingest", status_code=202)
def start_ingest(req: IngestRequest, cp: ControlPlane = Depends(get_cp), _: None = Depends(admin_ok)) -> dict[str, Any]:
    if not cp.settings.live:
        raise HTTPException(status_code=409, detail="ingestion requires DATA_MODE=live")
    with _job_lock:
        if _job["state"] == "running":
            raise HTTPException(status_code=409, detail="an ingestion job is already running")
        _job.update(state="running", log=[], report=None)

    def work() -> None:
        try:
            from ingest.run import run_ingestion

            rep = run_ingestion(cp.settings, drugs=req.drugs, skip_ddi=req.skip_ddi, refresh=req.refresh, graph=cp.graph,  # type: ignore[arg-type]
                                ddinter_dir=Path(req.ddinter_dir) if req.ddinter_dir else None, log=lambda m: _job["log"].append(m))
            cp.reload_reference_data()
            cp.audit.append("ingestion", {"graph": rep.get("graph"), "non_commercial_sources": rep.get("non_commercial_sources")})
            with _job_lock:
                _job.update(state="done", report={k: rep[k] for k in ("graph", "http", "non_commercial_sources")})
        except Exception as exc:  # noqa: BLE001
            with _job_lock:
                _job.update(state="failed", report={"error": f"{type(exc).__name__}: {exc}"})

    threading.Thread(target=work, daemon=True).start()
    return {"started": True}


@app.post("/v1/duties/import")
def import_duties(req: DutyImport, cp: ControlPlane = Depends(get_cp), _: None = Depends(admin_ok)) -> dict[str, Any]:
    """Merge duty rows (hs_code,destination,rate_pct,verified,source,note). `verified=true` is YOUR attestation (audit-logged)."""
    import csv
    import io

    rows = list(csv.DictReader(io.StringIO(req.csv)))
    need = {"hs_code", "destination", "rate_pct", "verified", "source"}
    if not rows or not need <= set(rows[0].keys()):
        raise HTTPException(status_code=422, detail=f"csv needs columns {sorted(need)}")
    try:
        for r in rows:
            float(r["rate_pct"])
            if r["destination"] not in ("US_FDA", "EU_MDR", "SG_HSA"):
                raise ValueError(f"unknown destination {r['destination']}")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    path = cp.settings.data_path("duties.csv")
    existing = list(csv.DictReader(path.open(encoding="utf-8"))) if path.exists() else []
    keep = [e for e in existing if (e["hs_code"], e["destination"]) not in {(r["hs_code"], r["destination"]) for r in rows}]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["hs_code", "destination", "rate_pct", "verified", "source", "note"])
        w.writeheader()
        w.writerows([{k: e.get(k, "") for k in w.fieldnames} for e in keep] + [{k: r.get(k, "") for k in w.fieldnames} for r in rows])
    cp.reload_reference_data()
    cp.audit.append("duties_imported", {"rows": len(rows), "verified_rows": sum(str(r["verified"]).lower() in ("true", "1", "yes") for r in rows)})
    return {"imported": len(rows)}


@app.post("/v1/catalog/upload")
def upload_catalog(req: UploadRequest, cat: CatalogService = Depends(get_catalog), tenant: str | None = Depends(auth_tenant),
                   cp: ControlPlane = Depends(get_cp)) -> dict[str, Any]:
    t = _tenant(req.tenant_id, tenant)
    try:
        rep = cat.import_csv(t, req.products_csv, req.certificates_csv, replace=req.replace)
    except CatalogError as exc:
        raise HTTPException(status_code=422, detail={"errors": exc.errors}) from exc
    cp.audit.append("catalog_uploaded", {"tenant_id": t, **{k: v for k, v in rep.items() if k != "certs"}})
    return rep


@app.get("/v1/catalog/summary")
def catalog_summary(tenant_id: str = "tenant_demo", cat: CatalogService = Depends(get_catalog), tenant: str | None = Depends(auth_tenant)) -> dict[str, Any]:
    t = _tenant(tenant_id, tenant)
    return {**cat.summary(t), "certs": cat.list_certs(t)}


@app.post("/v1/catalog/certs/{cert_id:path}/verify")
def verify_cert(cert_id: str, req: VerifyCertRequest, cat: CatalogService = Depends(get_catalog), tenant: str | None = Depends(auth_tenant),
                cp: ControlPlane = Depends(get_cp)) -> dict[str, Any]:
    t = _tenant(req.tenant_id, tenant)
    try:
        out = cat.verify_cert(t, cert_id, req.reviewer_id, req.note)
    except CatalogError as exc:
        raise HTTPException(status_code=422, detail={"errors": exc.errors}) from exc
    cp.audit.append("cert_verified", {"tenant_id": t, "cert_id": cert_id, "reviewer": req.reviewer_id, "note": req.note})
    return out


@app.post("/v1/rfq")
def submit_rfq(req: RFQSubmit, rfq: RFQService = Depends(get_rfq), tenant: str | None = Depends(auth_tenant)) -> dict[str, Any]:
    data = req.model_dump()
    data["tenant_id"] = _tenant(req.tenant_id, tenant)
    return rfq.submit(RFQRequest(**data)).model_dump(mode="json")


@app.get("/v1/rfq")
def list_rfqs(tenant_id: str = "tenant_demo", rfq: RFQService = Depends(get_rfq), tenant: str | None = Depends(auth_tenant)) -> list[dict[str, Any]]:
    return [r.model_dump(mode="json") for r in rfq.list_for(_tenant(tenant_id, tenant))]


@app.get("/v1/rfq/{rfq_id}")
def get_rfq_record(rfq_id: str, tenant_id: str = "tenant_demo", rfq: RFQService = Depends(get_rfq), tenant: str | None = Depends(auth_tenant)) -> dict[str, Any]:
    return _rfq_or_404(lambda: rfq.get(rfq_id, _tenant(tenant_id, tenant)).model_dump(mode="json"))


@app.post("/v1/rfq/{rfq_id}/open")
def open_rfq_review(rfq_id: str, req: OpenReview, tenant_id: str = "tenant_demo", rfq: RFQService = Depends(get_rfq),
                    tenant: str | None = Depends(auth_tenant)) -> dict[str, Any]:
    return _rfq_or_404(lambda: rfq.open_review(rfq_id, _tenant(tenant_id, tenant), req.reviewer_id).model_dump(mode="json"))


@app.post("/v1/rfq/{rfq_id}/decision")
def decide_rfq(rfq_id: str, req: DecisionRequest, tenant_id: str = "tenant_demo", rfq: RFQService = Depends(get_rfq),
               tenant: str | None = Depends(auth_tenant)) -> dict[str, Any]:
    return _rfq_or_404(lambda: rfq.decide(rfq_id, _tenant(tenant_id, tenant), req.reviewer_id, req.approve, req.rationale, req.evidence_viewed).model_dump(mode="json"))


@app.post("/v1/rfq/{rfq_id}/issue")
def issue_rfq(rfq_id: str, tenant_id: str = "tenant_demo", rfq: RFQService = Depends(get_rfq), tenant: str | None = Depends(auth_tenant)) -> dict[str, Any]:
    return _rfq_or_404(lambda: rfq.issue(rfq_id, _tenant(tenant_id, tenant)).model_dump(mode="json"))


@app.get("/v1/examples/{name}")
def example_file(name: str) -> Any:
    from fastapi.responses import PlainTextResponse

    if name not in ("products.csv", "certificates.csv"):
        raise HTTPException(status_code=404, detail="unknown example")
    p = Path(__file__).resolve().parent.parent / "examples" / "catalog" / name
    if not p.exists():
        raise HTTPException(status_code=404, detail="example files are not packaged in this deployment")
    return PlainTextResponse(p.read_text(encoding="utf-8"))


class GenerateCases(BaseModel):
    n: int = 40
    created_by: str = "system"


class ImportCases(BaseModel):
    csv: str
    created_by: str = "clinician"


class OpenCase(BaseModel):
    reviewer_id: str


class CaseReview(BaseModel):
    reviewer_id: str
    credential: str
    verdict: str
    comment: str = ""


class CaseAdjudication(BaseModel):
    adjudicator_id: str
    credential: str
    verdict: str
    note: str


class SignOff(BaseModel):
    signer_id: str
    credential: str
    statement: str


def _val(cp: ControlPlane) -> Any:
    return cp.validation


def _validation_call(fn, *a, **kw):
    from workflow.clinical_validation import ValidationError

    try:
        return fn(*a, **kw)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown case") from None
    except ValidationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/v1/validation/summary")
def validation_summary(cp: ControlPlane = Depends(get_cp)) -> dict[str, Any]:
    return _val(cp).summary()


@app.post("/v1/validation/cases/generate")
def validation_generate(req: GenerateCases, cp: ControlPlane = Depends(get_cp), _: None = Depends(admin_ok)) -> dict[str, Any]:
    ids = _val(cp).add_suggested(req.n, req.created_by)
    cp.audit.append("validation_cases_generated", {"added": len(ids)})
    return {"added": len(ids), "case_ids": ids}


@app.post("/v1/validation/cases/import")
def validation_import(req: ImportCases, cp: ControlPlane = Depends(get_cp), _: None = Depends(admin_ok)) -> dict[str, Any]:
    out = _validation_call(_val(cp).import_csv, req.csv, req.created_by)
    cp.audit.append("validation_cases_imported", {"imported": out["imported"]})
    return out


@app.get("/v1/validation/cases")
def validation_cases(reviewer_id: str = "", cp: ControlPlane = Depends(get_cp), _: str | None = Depends(auth_tenant)) -> list[dict[str, Any]]:
    v = _val(cp)
    cases = v.next_for(reviewer_id) if reviewer_id else sorted(v.cases(), key=lambda c: c["created_at"])
    return [{**c, "final_verdict": v.final_verdict(c), "needs_adjudication": v.needs_adjudication(c)} for c in cases]


@app.post("/v1/validation/cases/{case_id}/open")
def validation_open(case_id: str, req: OpenCase, cp: ControlPlane = Depends(get_cp), _: str | None = Depends(auth_tenant)) -> dict[str, Any]:
    return _validation_call(_val(cp).open_case, case_id, req.reviewer_id)


@app.post("/v1/validation/cases/{case_id}/review")
def validation_review(case_id: str, req: CaseReview, cp: ControlPlane = Depends(get_cp), _: str | None = Depends(auth_tenant)) -> dict[str, Any]:
    out = _validation_call(_val(cp).review, case_id, req.reviewer_id, req.credential, req.verdict, req.comment)
    cp.audit.append("validation_review", {"case_id": case_id, "reviewer": req.reviewer_id, "verdict": req.verdict})
    return out


@app.post("/v1/validation/cases/{case_id}/adjudicate")
def validation_adjudicate(case_id: str, req: CaseAdjudication, cp: ControlPlane = Depends(get_cp), _: str | None = Depends(auth_tenant)) -> dict[str, Any]:
    out = _validation_call(_val(cp).adjudicate, case_id, req.adjudicator_id, req.credential, req.verdict, req.note)
    cp.audit.append("validation_adjudication", {"case_id": case_id, "by": req.adjudicator_id, "verdict": req.verdict})
    return out


@app.post("/v1/validation/signoff")
def validation_signoff(req: SignOff, cp: ControlPlane = Depends(get_cp), _: str | None = Depends(auth_tenant)) -> dict[str, Any]:
    out = _validation_call(_val(cp).sign_off, req.signer_id, req.credential, req.statement)
    cp.audit.append("clinical_validation_signoff", {"signer": req.signer_id, "credential": req.credential, "data_version": out["data_version"], "cases": out["cases"]})
    return out


@app.get("/v1/validation/golden")
def validation_golden(cp: ControlPlane = Depends(get_cp)) -> list[dict[str, Any]]:
    return [c.model_dump(mode="json") for c in _val(cp).golden_cases()]


@app.get("/", response_class=HTMLResponse)
@app.get("/app", response_class=HTMLResponse)
def workspace() -> str:
    return (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8")


@app.get("/demo", response_class=HTMLResponse)
def demo() -> str:
    return DEMO_HTML.replace("__STARTED__", time.strftime("%Y-%m-%d %H:%M:%S"))
