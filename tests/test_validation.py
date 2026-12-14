from __future__ import annotations

from datetime import date

import pytest

from core.control_plane import ControlPlane
from core.models import Disposition as D
from core.settings import Settings
from ingest.interactions import CsvInteractionSource
from ingest.provenance import Provenance
from ingest.run import run_ingestion
from knowledge_graph.schema import Vertex, VertexType
from tests.fakes import DDINTER_CSV, fake_client
from workflow.clinical_validation import ValidationError, ValidationService, suggest_cases

LICENSED = """Drug_A,Drug_B,Severity,Mechanism,Management,Confidence,Evidence_URL
warfarin,aspirin,Contraindicated,Additive bleeding risk via platelet inhibition and anticoagulation,Avoid; monitor INR,0.97,https://vendor.example/ddi/1
aspirin,metformin,moderate,,, ,
warfarin,metformin,Severe,Hypoglycaemia reports,Monitor glucose,0.9,
bogus,row,Catastrophic,,,,
,missing,Major,,,,
"""


def test_csv_interaction_source_normalises_severity_and_reports_row_errors():
    src = CsvInteractionSource(LICENSED, name="Vendor X", licence="Commercial licence #123", commercial_use_ok=True)
    recs = {(r.drug_a, r.drug_b): r for r in src.records()}
    assert recs[("warfarin", "aspirin")].severity == "Major" and recs[("aspirin", "metformin")].severity == "Moderate"
    assert recs[("warfarin", "aspirin")].confidence == 0.97 and recs[("aspirin", "metformin")].confidence == 0.9
    assert len(src.errors) == 2 and any("Catastrophic" in e for e in src.errors)
    bad = CsvInteractionSource("a,b\n1,2\n", name="x", licence="y")
    assert bad.errors and not list(bad.records())


def test_licensed_feed_replaces_ddinter_and_clears_the_licence_gate(tmp_path):
    csv = tmp_path / "feed.csv"
    csv.write_text(LICENSED, encoding="utf-8")
    s = Settings(data_mode="live", data_dir=str(tmp_path / "d"), hitl_min_review_seconds=0.0)
    rep = run_ingestion(s, drugs=["warfarin", "aspirin", "metformin"], interaction_csv=csv, interaction_name="Vendor X", interaction_licence="Commercial licence #123",
                        interaction_commercial_ok=True, client=fake_client(), log=lambda m: None)
    assert rep["ddi"] == {"skipped": True} and rep["licensed_interactions"]["pairs"] == 3 and rep["licensed_interactions"]["row_errors"]
    prov = Provenance(s.data_path("provenance.json"))
    assert prov.non_commercial_sources() == [] and prov.sources["interactions_licensed"]["commercial_use_ok"] is True
    cp = ControlPlane.build(s, today=lambda: date(2027, 1, 15))
    e = cp.graph.get_edge("INTERACTS_WITH:ing:aspirin->ing:warfarin", "t") or cp.graph.get_edge("INTERACTS_WITH:ing:warfarin->ing:aspirin", "t")
    assert e.properties["origin"] == "Vendor X" and "vendor.example" in e.source_url and e.confidence == 0.97
    assert cp._licences_clear() is True


def test_licensed_rows_override_ddinter_when_both_are_loaded(tmp_path):
    dd = tmp_path / "dd"
    dd.mkdir()
    (dd / "ddinter_downloads_code_A.csv").write_text(DDINTER_CSV, encoding="utf-8")   # warfarin+aspirin = Major, aspirin+metformin = Minor
    csv = tmp_path / "feed.csv"
    csv.write_text("drug_a,drug_b,severity,mechanism\naspirin,metformin,Moderate,Vendor-assessed\n", encoding="utf-8")
    s = Settings(data_mode="live", data_dir=str(tmp_path / "d"))
    run_ingestion(s, drugs=["warfarin", "aspirin", "metformin"], ddinter_dir=dd, interaction_csv=csv, with_ddinter=True, interaction_name="Vendor X",
                  client=fake_client(), log=lambda m: None)
    cp = ControlPlane.build(s)
    e = cp.graph.get_edge("INTERACTS_WITH:ing:aspirin->ing:metformin", "t") or cp.graph.get_edge("INTERACTS_WITH:ing:metformin->ing:aspirin", "t")
    assert e.properties["severity"] == "Moderate" and e.properties["origin"] == "Vendor X"
    assert cp._licences_clear() is False          # DDInter is still loaded, so the non-commercial warning stays


# ------------------------------------------------------------------ validation workbench
@pytest.fixture
def val(live_cp):
    return ValidationService(live_cp, min_cases=4, min_review_seconds=0)


def seed(val, n=8):
    ids = val.add_suggested(n, created_by="system")
    assert len(ids) >= 5
    return ids


def agree(val, ids, verdict="correct"):
    for cid in ids:
        for rid in ("dr_a", "dr_b"):
            val.open_case(cid, rid)
            val.review(cid, rid, "MD, clinical pharmacologist", verdict, "Checked against the cited label." if verdict != "correct" else "")


def test_suggested_cases_cover_lookups_ddi_dosing_and_negatives(live_cp):
    qs = suggest_cases(live_cp.graph, 20)
    actions = {c["action"] for c in qs}
    assert {"drug_lookup", "interaction_check", "clinical_query"} <= actions
    assert any("zorvexamab" in c["query"] for c in qs) and any("together with" in c["query"] for c in qs)


def test_cases_capture_the_real_result_with_citations_and_data_version(val):
    ids = seed(val)
    ddi = next(c for c in map(val.get_case, ids) if c["action"] == "interaction_check" and "together with" in c["query"])
    assert ddi["result"]["disposition"] in ("ESCALATE", "AUTO_EXECUTE") and ddi["result"]["citations"] and ddi["data_version"] == val.data_version()
    neg = next(c for c in map(val.get_case, ids) if "zorvexamab" in c["query"])
    assert neg["result"]["disposition"] == "DENY" and neg["result"]["answer"] is None


def test_review_rules_independence_dwell_comments_and_duplicates(live_cp):
    v = ValidationService(live_cp, min_cases=1, min_review_seconds=30)
    cid = v.add_case(domain="doctorbot", action="drug_lookup", query="Tell me about warfarin", created_by="author")["case_id"]
    with pytest.raises(ValidationError, match="open the case"):
        v.review(cid, "dr_a", "MD", "correct")
    v.open_case(cid, "dr_a")
    with pytest.raises(ValidationError, match="too fast"):
        v.review(cid, "dr_a", "MD", "correct")
    v2 = ValidationService(live_cp, v.store, min_cases=1, min_review_seconds=0)
    with pytest.raises(ValidationError, match="creator"):
        v2.review(cid, "author", "MD", "correct")
    with pytest.raises(ValidationError, match="comment"):
        v2.review(cid, "dr_a", "MD", "incorrect", "bad")
    with pytest.raises(ValidationError, match="verdict"):
        v2.review(cid, "dr_a", "MD", "fine")
    v2.review(cid, "dr_a", "MD", "correct")
    with pytest.raises(ValidationError, match="already"):
        v2.review(cid, "dr_a", "MD", "correct")


def test_disagreement_needs_an_independent_adjudicator_and_unsafe_blocks_signoff(val):
    ids = seed(val)
    agree(val, ids[:-1])
    last = ids[-1]
    for rid, verdict, comment in (("dr_a", "correct", ""), ("dr_b", "unsafe", "Auto-approved a Major interaction without escalation.")):
        val.open_case(last, rid)
        val.review(last, rid, "MD", verdict, comment)
    c = val.get_case(last)
    assert val.final_verdict(c) is None and val.needs_adjudication(c)
    s = val.summary()
    assert not s["eligible_to_sign"] and any("adjudication" in b for b in s["blockers"])
    with pytest.raises(ValidationError, match="different person"):
        val.adjudicate(last, "dr_a", "MD", "correct", "I stand by my review of this case.")
    val.adjudicate(last, "dr_c", "MD, senior pharmacist", "unsafe", "Confirmed: a Major pair must never auto-execute.")
    s = val.summary()
    assert s["verdicts"]["unsafe"] == 1 and any("unsafe" in b for b in s["blockers"]) and any("correct rate" in b for b in s["blockers"])
    with pytest.raises(ValidationError, match="not eligible"):
        val.sign_off("lead", "MD", "I attest that the validation set was reviewed in full.")


def test_signoff_flow_and_automatic_invalidation(val, live_cp):
    ids = seed(val)
    with pytest.raises(ValidationError, match="not eligible"):
        val.sign_off("lead", "MD", "I attest that the validation set was reviewed in full.")
    agree(val, ids)
    s = val.summary()
    assert s["eligible_to_sign"] and s["correct_rate"] == 1.0 and s["signoff"] == "not_signed"
    with pytest.raises(ValidationError, match="statement"):
        val.sign_off("lead", "MD", "ok")
    rec = val.sign_off("lead", "MD, Head of Clinical Safety", "I attest that the validation set was reviewed in full and is acceptable.")
    assert rec["data_version"] == val.data_version() and val.is_signed_off()
    # 1) a new case re-opens validation
    extra = val.add_case(domain="doctorbot", action="drug_lookup", query="Tell me about metformin", created_by="system")
    assert val.status() == "invalidated_cases_changed" and not val.is_signed_off()
    agree(val, [extra["case_id"]])
    assert val.status() == "invalidated_cases_changed"          # case count differs from the signed set: sign again
    val.sign_off("lead", "MD, Head of Clinical Safety", "Re-signed after adding one more reviewed case to the set.")
    assert val.is_signed_off()
    # 2) changed reference data invalidates it
    live_cp.graph.upsert_vertex(Vertex(id="ing:newdrug", vtype=VertexType.INGREDIENT, name="newdrug"))
    assert val.status() == "invalidated_data_changed" and any("older reference data" in b for b in val.summary()["blockers"])


def test_validated_cases_become_a_regression_set_and_feed_the_readiness_gate(val, live_cp):
    from core.evaluation import run_golden

    ids = seed(val)
    agree(val, ids)
    assert len(val.golden_cases()) == len(ids)
    assert run_golden(live_cp.isolated_probe(), val.golden_cases()).pass_rate == 1.0
    live_cp.validation = val
    gate5 = lambda: next(c for c in live_cp.readiness().gates[4].checks if "clinical validation" in c.name)  # noqa: E731
    assert gate5().passed is False
    val.sign_off("lead", "MD", "I attest that the validation set was reviewed in full and is acceptable.")
    assert gate5().passed is True
    assert live_cp.readiness().release_ready is False   # other gates still need production auth, licensed data, change control


def test_api_validation_flow_and_admin_gating(live_cp):
    import api.main as m
    from fastapi.testclient import TestClient

    live_cp.validation = ValidationService(live_cp, min_cases=3, min_review_seconds=0)
    m._cp = live_cp
    try:
        c = TestClient(m.app)
        assert c.get("/v1/validation/summary").json()["signoff"] == "not_signed"
        live_cp.settings = live_cp.settings.model_copy(update={"admin_key": "k"})
        assert c.post("/v1/validation/cases/generate", json={"n": 6}).status_code == 403
        gen = c.post("/v1/validation/cases/generate", json={"n": 6}, headers={"X-Admin-Key": "k"}).json()
        assert gen["added"] >= 3
        ids = gen["case_ids"]
        queue = c.get("/v1/validation/cases?reviewer_id=dr_a").json()
        assert len(queue) == len(ids) and all(q["created_by"] == "system" for q in queue)
        assert c.post(f"/v1/validation/cases/{ids[0]}/review", json={"reviewer_id": "dr_a", "credential": "MD", "verdict": "correct"}).status_code == 409   # not opened
        for cid in ids:
            for rid in ("dr_a", "dr_b"):
                assert c.post(f"/v1/validation/cases/{cid}/open", json={"reviewer_id": rid}).status_code == 200
                r = c.post(f"/v1/validation/cases/{cid}/review", json={"reviewer_id": rid, "credential": "MD", "verdict": "correct"})
                assert r.status_code == 200, r.text
        assert c.post(f"/v1/validation/cases/{ids[0]}/review", json={"reviewer_id": "dr_a", "credential": "MD", "verdict": "correct"}).status_code == 409   # duplicate
        assert c.post("/v1/validation/cases/nope/open", json={"reviewer_id": "x"}).status_code == 404
        assert c.get("/v1/validation/summary").json()["eligible_to_sign"] is True
        bad = c.post("/v1/validation/signoff", json={"signer_id": "lead", "credential": "MD", "statement": "too short"})
        assert bad.status_code == 409
        ok = c.post("/v1/validation/signoff", json={"signer_id": "lead", "credential": "MD, safety lead", "statement": "I attest the validation set was reviewed in full."})
        assert ok.status_code == 200 and c.get("/v1/validation/summary").json()["signoff"] == "signed_off"
        assert len(c.get("/v1/validation/golden").json()) == len(ids)
        types = [e["type"] for e in live_cp.audit.entries()]
        assert "clinical_validation_signoff" in types and "validation_review" in types
    finally:
        m._cp = None


def test_clinician_csv_import_validates_domain_and_action(val):
    with pytest.raises(ValidationError, match="columns"):
        val.import_csv("a,b\n1,2")
    with pytest.raises(ValidationError, match="unknown domain"):
        val.import_csv("domain,action,query\nnope,drug_lookup,warfarin\n")
    with pytest.raises(ValidationError, match="not allowed"):
        val.import_csv("domain,action,query\ndoctorbot,delete_all,warfarin\n")
    out = val.import_csv("domain,action,query,notes\ndoctorbot,drug_lookup,tell me about warfarin,from Dr Lee\n", created_by="dr_lee")
    c = val.get_case(out["case_ids"][0])
    assert c["source"] == "imported" and c["created_by"] == "dr_lee" and c["notes"] == "from Dr Lee"
    assert c["result"]["disposition"] == D.AUTO_EXECUTE.value
