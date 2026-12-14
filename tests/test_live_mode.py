"""Live-mode behaviour on ingested (real-shaped) data: DoctorBot, regulatory, catalogue upload, RFQ workflow and HTTP API."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api.main as m
from core.binding import BindingMismatchError
from core.control_plane import ControlPlane
from core.hitl.escalation_queue import RubberStampError
from core.models import Disposition as D
from core.models import Intent
from core.occ import StaleWriteError
from tests.fakes import fake_client
from workflow.catalog import CatalogError, CatalogService
from workflow.rfq import RFQRequest, RFQService, RFQStatus

EX = Path(__file__).resolve().parent.parent / "examples" / "catalog"


def pulse_products() -> str:
    """The example catalogue restricted to the one device present in the offline fixtures (pulse oximeter)."""
    lines = (EX / "products.csv").read_text().splitlines()
    return "\n".join([lines[0], *[ln for ln in lines[1:] if "pulse_oximeter" in ln]]) + "\n"


def pulse_certs() -> str:
    lines = (EX / "certificates.csv").read_text().splitlines()
    return "\n".join([lines[0], *[ln for ln in lines[1:] if ln.startswith("S-100")]]) + "\n"


def ask(cp, q, action="clinical_query", domain="doctorbot", **kw):
    return cp.handle(Intent(tenant_id="t_live", domain=domain, action=action, query=q, **kw))


def test_live_doctorbot_uses_ingested_labels_and_ddinter_severity(live_cp):
    r = ask(live_cp, "Can I give Coumadin together with aspirin?")
    assert r.disposition == D.ESCALATE and "Major" in r.answer and "DDInter" in r.answer and r.critic.passed
    assert "illustrative" not in r.answer and "public sources" in r.answer                    # live disclaimer, not the demo one
    assert any(c.source_url and "dailymed" not in c.source_url or c.source_url for c in r.citations)
    lookup = ask(live_cp, "warfarin", action="drug_lookup")
    assert lookup.disposition == D.AUTO_EXECUTE and "boxed warning" in lookup.answer.lower() and "bleeding" in lookup.answer.lower()


def test_live_dosing_applies_curated_rule_to_real_label_text(live_cp):
    r = ask(live_cp, "70-year-old 68 kg female, serum creatinine 1.6. Metformin dose?")
    assert r.disposition == D.AUTO_EXECUTE and "eGFR 34.5" in r.answer and "1000 mg/day" in r.answer
    severe = ask(live_cp, "80-year-old 55 kg female, serum creatinine 2.8, metformin dose?")
    assert severe.disposition == D.ESCALATE and "Contraindicated" in severe.answer


def test_live_graph_does_not_contain_synthetic_drugs_and_fails_closed(live_cp):
    assert live_cp.graph.get_vertex("ing:ranitidine", "t") is None
    assert ask(live_cp, "tell me about lisinopril", action="drug_lookup").disposition == D.DENY     # not ingested in this fixture
    assert ask(live_cp, "warfarin and metformin", action="interaction_check").disposition == D.DENY  # DDInter has no rated pair (Unknown dropped)
    assert ask(live_cp, "is zorvexamab safe with warfarin").disposition == D.DENY


def test_live_regulatory_uses_fda_product_code_and_cfr_number(live_cp):
    r = ask(live_cp, "pulse oximeter US FDA", action="pathway_lookup", domain="regulatory_copilot")
    assert r.disposition == D.AUTO_EXECUTE and "DQA" in r.answer and "21 CFR 870.2700" in r.answer
    assert any(c.source_url and "CFRSearch" in c.source_url for c in r.citations)
    assert "not legal or regulatory advice" in r.answer.lower()


def test_live_readiness_probe_is_isolated_from_live_state(live_cp):
    from core.evaluation import run_golden
    from domains.golden_cases_live import live_golden_cases

    before = len(live_cp.audit.entries())
    pending_before = len(live_cp.queue.pending())
    probe = live_cp.isolated_probe()
    rep = run_golden(probe, [c for c in live_golden_cases() if c.domain == "regulatory_copilot" and "FDA" in c.name])
    assert rep.pass_rate == 1.0
    assert len(live_cp.audit.entries()) == before and len(live_cp.queue.pending()) == pending_before


# ------------------------------------------------------------------ catalogue
@pytest.fixture
def catalog(live_cp):
    return CatalogService(live_cp.graph, live_cp.resolver, fake_client())


def test_catalog_upload_is_all_or_nothing_with_row_level_errors(catalog, live_cp):
    bad = "supplier_id,supplier_name,product_id,product_name,device,unit_price_usd,moq,lead_time_days,hs_code,freight_per_unit_usd\n" \
          "S1,Acme,P1,Thing,teleporter,-5,10,3,xx,0.1\nS1,Acme,P2,Other,pulse_oximeter,5,10,3,901819,0.1\n"
    with pytest.raises(CatalogError) as ei:
        catalog.import_csv("acme_bad", bad)
    assert any("line 2" in e and "teleporter" in e for e in ei.value.errors) and any("invalid number" in e for e in ei.value.errors)
    assert catalog.summary("acme_bad") == {"suppliers": 0, "products": 0, "certificates": 0}
    with pytest.raises(CatalogError, match="missing column"):
        catalog.import_csv("acme_bad", "a,b\n1,2\n")
    with pytest.raises(CatalogError, match="tenant_id"):
        catalog.import_csv("bad tenant!", bad)


def test_catalog_is_tenant_private_and_verifies_510k_with_fda(catalog, live_cp):
    products = ("supplier_id,supplier_name,product_id,product_name,device,unit_price_usd,moq,lead_time_days,hs_code,freight_per_unit_usd\n"
                "S1,Soterix Medical Inc,P1,Oxi-1,pulse_oximeter,20,100,10,901819,0.3\n")
    certs = ("supplier_id,cert_type,cert_number,valid_until,jurisdictions,scope\n"
             "S1,FDA 510(k) clearance,K262876,2099-12-31,US_FDA,pulse_oximeter\nS1,ISO 13485:2016,ISO-1,2099-01-01,US_FDA,*\n")
    rep = catalog.import_csv("tenant_a", products, certs)
    assert rep["verified_online"] == 1 and {c["verification"] for c in rep["certs"]} == {"verified", "self_declared"}
    assert catalog.summary("tenant_a")["products"] == 1 and catalog.summary("tenant_b")["products"] == 0
    assert live_cp.graph.get_vertex("prod:tenant_a:p1", "tenant_b") is None


def test_manual_cert_verification_needs_evidence_and_uses_occ(catalog):
    catalog.import_csv("tenant_v", pulse_products(), pulse_certs(), verify_online=False)
    cid = next(c["cert_id"] for c in catalog.list_certs("tenant_v") if "13485" in c["name"] and "s_100" in c["cert_id"])
    with pytest.raises(CatalogError, match="note"):
        catalog.verify_cert("tenant_v", cid, "rev", "ok")
    out = catalog.verify_cert("tenant_v", cid, "rev", "Checked the certificate scan and the registry entry.")
    assert out["verification"]["status"] == "verified_manual" and out["version"] == 2
    with pytest.raises(StaleWriteError):
        catalog.verify_cert("tenant_v", cid, "rev2", "Checked the certificate scan and the registry entry.", expected_version=1)
    with pytest.raises(CatalogError, match="unknown certificate"):
        catalog.verify_cert("other_tenant", cid, "rev", "Checked the certificate scan and the registry entry.")


# ------------------------------------------------------------------ RFQ workflow
@pytest.fixture
def rfq_env(live_cp, catalog, live_env):
    t = f"rfq_{id(live_cp)}"
    catalog.import_csv(t, pulse_products(), pulse_certs(), verify_online=False)
    return t, RFQService(live_cp, __import__("core.occ", fromlist=["VersionedStateStore"]).VersionedStateStore()), catalog


def req(t, **kw):
    base = dict(tenant_id=t, buyer="buyer_1", product="pulse oximeters", quantity=500, incoterm="CIF", destination="US_FDA")
    return RFQRequest(**{**base, **kw})


def test_unverified_certs_and_unknown_duty_force_human_review(live_cp, rfq_env):
    t, rfq, _ = rfq_env
    r = rfq.submit(req(t))
    assert r.status == RFQStatus.PENDING_APPROVAL and r.disposition == D.ESCALATE and r.binding is None
    codes = " ".join(r.reasons)
    assert "CERT_UNVERIFIED" in codes and "DUTY_UNKNOWN" in codes and "NOT independently verified" in r.answer


def test_four_eyes_review_then_bound_issue_and_single_use(live_cp, rfq_env):
    t, rfq, _ = rfq_env
    r = rfq.submit(req(t))
    with pytest.raises(RubberStampError, match="four-eyes"):
        rfq.open_review(r.rfq_id, t, "buyer_1")
    rfq.open_review(r.rfq_id, t, "compliance_2")
    with pytest.raises(RubberStampError, match="rationale"):
        rfq.decide(r.rfq_id, t, "compliance_2", True, "ok", True)
    rec = rfq.decide(r.rfq_id, t, "compliance_2", True, "Verified certificates and confirmed the duty with the broker.", True)
    assert rec.status == RFQStatus.APPROVED and rec.binding is not None
    issued = rfq.issue(r.rfq_id, t)
    assert issued.status == RFQStatus.ISSUED and issued.issued["quote_id"].startswith("Q-")
    with pytest.raises(ValueError, match="ISSUED"):
        rfq.issue(r.rfq_id, t)


def test_verified_certs_and_duty_allow_auto_quote_and_tamper_is_rejected(live_cp, rfq_env, live_env):
    t, rfq, catalog = rfq_env
    for c in catalog.list_certs(t):
        if "s_100" in c["cert_id"] and "nb_0123" not in c["cert_id"]:
            catalog.verify_cert(t, c["cert_id"], "compliance_2", "Checked the registry entry and the scan on file.")
    live_env["settings"].data_path("duties.csv").write_text(
        "hs_code,destination,rate_pct,verified,source,note\n901819,US_FDA,0,true,broker confirmation,HTS 9018.19\n", encoding="utf-8")
    live_cp.reload_reference_data()
    r = rfq.submit(req(t))
    assert r.status == RFQStatus.QUOTED and r.disposition == D.AUTO_EXECUTE and r.selected["supplier"].endswith("s_100")
    key = f"rfq:{r.rfq_id}"
    rec = rfq.store.get(key)
    tampered = dict(rec.value)
    tampered["payload"] = {**tampered["payload"], "unit_price": "1.00"}
    rfq.store.put(key, tampered, rec.version)
    with pytest.raises(BindingMismatchError):
        rfq.issue(r.rfq_id, t)
    assert rfq.get(r.rfq_id, t).status == RFQStatus.QUOTED  # nothing was issued


def test_rfq_isolation_between_tenants_and_denials(live_cp, rfq_env):
    t, rfq, _ = rfq_env
    r = rfq.submit(req(t))
    with pytest.raises(KeyError):
        rfq.get(r.rfq_id, "someone_else")
    assert rfq.list_for("someone_else") == []
    none = rfq.submit(req("tenant_without_catalogue"))
    assert none.status == RFQStatus.REJECTED and "NO_COMPLIANT_SUPPLIER" in " ".join(none.reasons)
    with pytest.raises(ValueError, match="only QUOTED or APPROVED"):
        rfq.issue(none.rfq_id, "tenant_without_catalogue")


# ------------------------------------------------------------------ HTTP API
@pytest.fixture
def client(live_cp):
    m._cp = live_cp
    m._services.clear()
    yield TestClient(m.app)
    m._cp = None
    m._services.clear()


def test_api_live_status_and_workspace(client):
    d = client.get("/v1/data/status").json()
    assert d["mode"] == "live" and d["reference_data_loaded"] and d["non_commercial_sources"] == ["ddinter"]
    page = client.get("/")
    assert page.status_code == 200 and "Ingest real data" in page.text and "LIVE" in page.text


def test_api_catalog_rfq_and_review_flow(client):
    prod, cert = pulse_products(), pulse_certs()
    bad = client.post("/v1/catalog/upload", json={"tenant_id": "api_t", "products_csv": "x,y\n1,2"})
    assert bad.status_code == 422 and "missing column" in str(bad.json())
    up = client.post("/v1/catalog/upload", json={"tenant_id": "api_t", "products_csv": prod, "certificates_csv": cert})
    assert up.status_code == 200 and up.json()["products"] == 2
    rfq = client.post("/v1/rfq", json={"tenant_id": "api_t", "buyer": "buyer_1", "product": "pulse oximeters", "quantity": 500, "incoterm": "CIF", "destination": "US_FDA"}).json()
    assert rfq["status"] == "PENDING_APPROVAL"
    q = "?tenant_id=api_t"
    assert client.get(f"/v1/rfq/{rfq['rfq_id']}?tenant_id=other").status_code == 404
    assert client.post(f"/v1/rfq/{rfq['rfq_id']}/open{q}", json={"reviewer_id": "buyer_1"}).status_code == 409   # four-eyes
    assert client.post(f"/v1/rfq/{rfq['rfq_id']}/open{q}", json={"reviewer_id": "comp_2"}).status_code == 200
    ok = client.post(f"/v1/rfq/{rfq['rfq_id']}/decision{q}", json={"reviewer_id": "comp_2", "approve": True, "rationale": "Evidence checked against registry and broker.", "evidence_viewed": True})
    assert ok.status_code == 200 and ok.json()["status"] == "APPROVED"
    issued = client.post(f"/v1/rfq/{rfq['rfq_id']}/issue{q}")
    assert issued.status_code == 200 and issued.json()["status"] == "ISSUED"
    assert client.post(f"/v1/rfq/{rfq['rfq_id']}/issue{q}").status_code == 409
    assert client.get("/v1/examples/products.csv").status_code == 200 and client.get("/v1/examples/secrets.txt").status_code == 404


def test_api_duties_import_validation_and_admin_gating(client, live_cp):
    assert client.post("/v1/duties/import", json={"csv": "a,b\n1,2"}).status_code == 422
    assert client.post("/v1/duties/import", json={"csv": "hs_code,destination,rate_pct,verified,source\n901819,MARS,0,true,x"}).status_code == 422
    ok = client.post("/v1/duties/import", json={"csv": "hs_code,destination,rate_pct,verified,source\n902000,US_FDA,0,true,broker"})
    assert ok.status_code == 200 and live_cp.duties.lookup("902000", "US_FDA")["verified"] is True
    live_cp.settings = live_cp.settings.model_copy(update={"admin_key": "s3cret"})
    assert client.post("/v1/duties/import", json={"csv": "hs_code,destination,rate_pct,verified,source\n1,US_FDA,0,true,x"}).status_code == 403
    assert client.post("/v1/admin/ingest", json={}, headers={"X-Admin-Key": "wrong"}).status_code == 403


def test_api_keys_without_admin_key_disable_admin_endpoints(client, live_cp):
    live_cp.settings = live_cp.settings.model_copy(update={"api_keys": "k1:tenant_a"})
    assert client.post("/v1/admin/ingest", json={}).status_code == 403


def test_demo_mode_cannot_run_ingestion():
    from core.settings import Settings

    m._cp = ControlPlane.build(Settings())
    try:
        assert TestClient(m.app).post("/v1/admin/ingest", json={}).status_code == 409
    finally:
        m._cp = None
