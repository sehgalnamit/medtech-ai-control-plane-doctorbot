import pytest
from fastapi.testclient import TestClient

import api.main as m
from core.control_plane import ControlPlane
from core.settings import Settings


@pytest.fixture
def client():
    m._cp = ControlPlane.build(Settings(hitl_min_review_seconds=0.0))
    yield TestClient(m.app)
    m._cp = None


def q(client, domain, action, query, **kw):
    return client.post("/v1/query", json={"tenant_id": "tenant_demo", "domain": domain, "action": action, "query": query, **kw})


def test_health_domains_and_demo_page(client):
    h = client.get("/health").json()
    assert h["status"] == "ok" and h["llm_provider"] == "mock" and h["graph"]["vertices"] > 100
    assert {d["name"] for d in client.get("/v1/domains").json()} == {"doctorbot", "regulatory_copilot", "b2b_healthcare_sourcing"}
    page = client.get("/demo")
    assert page.status_code == 200 and "MedTech AI Control Plane" in page.text


def test_query_returns_disposition_envelope_citations_and_finops(client):
    body = q(client, "doctorbot", "clinical_query", "Can I give a patient on Coumadin some Bayer Aspirin?").json()
    assert body["envelope"]["disposition"] == "ESCALATE" and body["escalation_id"] and body["citations"]
    assert client.get("/v1/finops/summary").json()["totals"]["requests"] == 1
    trace = client.get(f"/v1/traces/{body['envelope']['trace_id']}").json()
    assert trace["resourceSpans"][0]["scopeSpans"][0]["spans"]


def test_http_hitl_flow_and_bound_execution_with_tamper_rejection(client):
    esc = q(client, "b2b_healthcare_sourcing", "generate_quote", "nitrile gloves", params={"quantity": 20000, "incoterm": "DDP"}, jurisdiction="EU_MDR").json()
    assert esc["envelope"]["disposition"] == "ESCALATE"
    eid = esc["escalation_id"]
    assert client.get("/v1/escalations").json()[0]["item_id"] == eid
    assert client.post(f"/v1/escalations/{eid}/decision", json={"reviewer_id": "r1", "approve": True, "rationale": "x" * 30, "evidence_viewed": True}).status_code == 409
    client.post(f"/v1/escalations/{eid}/open", json={"reviewer_id": "r1"})
    dec = client.post(f"/v1/escalations/{eid}/decision", json={"reviewer_id": "r1", "approve": True, "rationale": "Budget owner approval verified.", "evidence_viewed": True}).json()
    ok = client.post("/v1/execute", json={"binding": dec["binding"], "payload": esc["action_payload"]})
    assert ok.status_code == 200 and ok.json()["result"]["status"] == "quote_issued"

    auto = q(client, "b2b_healthcare_sourcing", "generate_quote", "pulse oximeters", params={"quantity": 500, "incoterm": "CIF"}, jurisdiction="EU_MDR").json()
    bad = client.post("/v1/execute", json={"binding": auto["binding"], "payload": {**auto["action_payload"], "unit_price": "1.00"}})
    assert bad.status_code == 409 and bad.json()["detail"]["rejected"] == "BindingMismatchError"


def test_readiness_audit_roi_and_graph_endpoints(client):
    q(client, "doctorbot", "drug_lookup", "warfarin")
    r = client.get("/v1/readiness").json()
    assert r["golden"]["passed"] == r["golden"]["total"] and r["release_ready"] is False and len(r["gates"]) == 5
    assert client.get("/v1/audit/verify").json()["valid"] is True
    assert "doctorbot_saas" in client.get("/v1/roi").json()
    assert client.get("/v1/graph/vertex/ing:warfarin").json()["name"] == "warfarin"
    assert client.get("/v1/graph/vertex/local:hospital_a:nsaid_anticoag_protocol?tenant_id=hospital_b").status_code == 404


def test_api_key_auth_binds_tenant_and_blocks_cross_tenant_execution():
    m._cp = ControlPlane.build(Settings(api_keys="key-a:tenant_a,key-b:tenant_b"))
    try:
        c = TestClient(m.app)
        assert c.post("/v1/query", json={"domain": "doctorbot", "action": "drug_lookup", "query": "warfarin"}).status_code == 401
        res = c.post("/v1/query", headers={"X-API-Key": "key-a"}, json={"tenant_id": "spoofed", "domain": "doctorbot", "action": "drug_lookup", "query": "warfarin"}).json()
        assert res["envelope"]["tenant_id"] == "tenant_a"                      # body tenant is ignored when a key is present
        assert c.post("/v1/execute", headers={"X-API-Key": "key-b"}, json={"binding": res["binding"], "payload": res["action_payload"]}).status_code == 403
    finally:
        m._cp = None
