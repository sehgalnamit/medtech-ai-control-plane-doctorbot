from __future__ import annotations

from datetime import date

import httpx
import pytest

from connectors.duties import CURATED, DutyTable, import_hts_file, parse_rate
from core.hitl.escalation_queue import EscalationQueue
from core.occ import VersionedStateStore
from ingest.clinical import clean_text, fetch_label, label_sections, resolve_rxnorm
from ingest.ddi import ingest_ddi, parse_ddinter_csv
from ingest.devices import pick_classification, verify_510k
from ingest.http import HttpClient, SourceUnavailable
from ingest.provenance import Provenance
from knowledge_graph.schema import Edge, EdgeLabel, Vertex, VertexType, tenant_partition
from knowledge_graph.sqlite_graph_engine import SQLiteGraphEngine
from tests.fakes import DDINTER_CSV, fake_client


def test_http_client_retries_then_caches(tmp_path):
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503, request=req) if calls["n"] < 3 else httpx.Response(200, json={"ok": True}, request=req)

    c = HttpClient(tmp_path, delay=0, transport=httpx.MockTransport(handler), sleep=lambda s: None)
    assert c.get_json("https://x.test/a", {"q": 1}) == {"ok": True} and calls["n"] == 3
    assert c.get_json("https://x.test/a", {"q": 1}) == {"ok": True} and calls["n"] == 3 and c.cache_hits == 1


def test_http_client_404_is_none_and_persistent_failure_raises():
    c404 = HttpClient(delay=0, transport=httpx.MockTransport(lambda r: httpx.Response(404, request=r)), sleep=lambda s: None)
    assert c404.get_json("https://x.test/none") is None
    bad = HttpClient(delay=0, retries=1, transport=httpx.MockTransport(lambda r: httpx.Response(500, request=r)), sleep=lambda s: None)
    with pytest.raises(SourceUnavailable):
        bad.get_json("https://x.test/boom")


def test_rxnorm_resolution_on_real_response_shapes():
    rx = resolve_rxnorm(fake_client(), "warfarin")
    assert rx["rxcui"] == "11289" and "Coumadin" in rx["brands"] and rx["atc"]["id"] == "B01AA"
    assert resolve_rxnorm(fake_client(), "notadrugname") is None


def test_label_selection_sections_and_truncation():
    label = fetch_label(fake_client(), "warfarin")
    assert label is not None and label["effective_time"]
    secs = label_sections(label)
    assert {"boxed_warning", "contraindications", "dosage"} <= set(secs)
    limits = {"boxed_warning": 700, "contraindications": 900, "dosage": 700, "drug_interactions": 700}
    assert all(len(s["text"]) <= limits[k] + 40 for k, s in secs.items()) and secs["dosage"]["full_chars"] >= len(secs["dosage"]["text"]) - 40
    text, full = clean_text(["a  b\n c " * 400], 100)
    assert text.endswith("[truncated; see source label]") and full > 100


def test_ddinter_parsing_severity_mapping_and_graph_filter(tmp_path):
    rows = parse_ddinter_csv(DDINTER_CSV)
    assert [(a, b, lvl) for a, b, lvl in rows] == [("Warfarin", "Aspirin", "Major"), ("Aspirin", "Metformin", "Mild"), ("Warfarin", "Totallyunknowndrug", "Major")]
    g = SQLiteGraphEngine(tmp_path / "g.sqlite")
    res = ingest_ddi(g, rows, {"warfarin": "ing:warfarin", "aspirin": "ing:aspirin", "metformin": "ing:metformin"})
    assert res == {"pairs": 2, "unmatched": 1, "Major": 1, "Moderate": 0, "Mild": 1}  # the unknown-drug pair is dropped, "Unknown" level was dropped at parse
    e = g.get_edge("INTERACTS_WITH:ing:aspirin->ing:warfarin", "t")
    assert e.properties["severity"] == "Major" and "non-commercial" in e.properties["licence"]


def test_device_classification_prefers_exact_then_shortest_name():
    rows = [{"device_name": "Oximeter, Reprocessed", "product_code": "NLF", "regulation_number": "870.2700"},
            {"device_name": "Oximeter", "product_code": "DQA", "regulation_number": "870.2700"},
            {"device_name": "Oximeter, Wellness", "product_code": "PGJ", "regulation_number": "N/A"}]
    assert pick_classification(rows, "oximeter")["product_code"] == "DQA"
    assert pick_classification(rows[:1] + rows[2:], "Oximeter")["product_code"] == "NLF"
    assert pick_classification([rows[2]], "x") is None


def test_510k_verification_against_fda_data():
    ok = verify_510k(fake_client(), "K262876", "Soterix Medical, Inc.", "DQA")
    assert ok["status"] == "verified" and ok["applicant"] == "Soterix Medical, Inc."
    assert verify_510k(fake_client(), "K262876", "Meridian Pulse Devices Ltd", "DQA")["status"] == "mismatch"
    assert verify_510k(fake_client(), "K262876", "Soterix Medical", "NLF")["status"] == "mismatch"
    assert verify_510k(fake_client(), "K999999", "x", None)["status"] == "not_found"
    assert verify_510k(fake_client(), "123", "x", None)["status"] == "invalid_format"


def test_provenance_flags_non_commercial_sources(tmp_path):
    p = Provenance(tmp_path / "p.json")
    p.record("a", name="A", url="u", licence="CC0", records=1, commercial_use_ok=True)
    p.record("b", name="B", url="u", licence="NC", records=2, commercial_use_ok=False)
    p.record("c", name="C", url="u", licence="NC", records=0, commercial_use_ok=False, status="skipped")
    assert Provenance(tmp_path / "p.json").non_commercial_sources() == ["b"]


def test_sqlite_graph_persists_enforces_occ_and_deletes_partitions(tmp_path):
    path = tmp_path / "g.sqlite"
    g = SQLiteGraphEngine(path)
    v = g.upsert_vertex(Vertex(id="ing:x", vtype=VertexType.INGREDIENT, name="x"))
    priv = tenant_partition("acme")
    g.upsert_vertex(Vertex(id="sup:acme:1", vtype=VertexType.SUPPLIER, name="S", partition_key=priv))
    g.upsert_edge(Edge(id="e1", label=EdgeLabel.OFFERS, source_id="sup:acme:1", target_id="ing:x", partition_key=priv))
    g.upsert_vertex(v, expected_version=v.version)
    g.close()
    g2 = SQLiteGraphEngine(path)
    assert g2.get_vertex("ing:x", "t").version == 2 and g2.get_vertex("sup:acme:1", "acme") and g2.get_vertex("sup:acme:1", "other") is None
    assert g2.delete_partition(priv) == 2
    g2.close()
    g3 = SQLiteGraphEngine(path)
    assert g3.get_vertex("sup:acme:1", "acme") is None and g3.get_vertex("ing:x", "t") is not None


def test_escalations_survive_a_restart(tmp_path):
    store = VersionedStateStore(tmp_path / "state.json")
    q1 = EscalationQueue(min_review_seconds=0, store=store)
    item = q1.enqueue(tenant_id="t", domain="d", action="a", reviewer_role="r", reasons=["x"], requested_by="u1")
    q1.open_review(item.item_id, "rev")
    q2 = EscalationQueue(min_review_seconds=0, store=VersionedStateStore(tmp_path / "state.json"))
    assert [i.item_id for i in q2.pending("t")] == [item.item_id] and q2.get(item.item_id).opened_by == "rev"
    q2.decide(item.item_id, "rev", True, "Reviewed the evidence thoroughly.", True)
    assert EscalationQueue(min_review_seconds=0, store=VersionedStateStore(tmp_path / "state.json")).pending("t") == []


def test_duty_table_lookup_precision_and_hts_import(tmp_path):
    assert parse_rate("Free") == 0.0 and parse_rate("3.5%") == 3.5 and parse_rate("2.3 cents/kg + 5%") is None
    csv = tmp_path / "duties.csv"
    hts = tmp_path / "hts.json"
    hts.write_text('[{"htsno":"9018.19.10","general":"Free","description":"Pulse oximeters"},{"htsno":"4015.19.05","general":"3%","description":"Gloves"},'
                   '{"htsno":"1234.56","general":"5 cents/kg"}]', encoding="utf-8")
    assert import_hts_file(hts, csv) == 2
    t = DutyTable.load(csv)
    assert t.lookup("901819", "US_FDA") is None  # 6-digit query vs 8-digit stored rows: no silent fuzzy match
    assert t.lookup("90181910", "US_FDA")["rate_pct"] == 0.0 and t.lookup("40151905", "US_FDA")["rate_pct"] == 3.0
    assert DutyTable.load(CURATED).lookup("901819", "EU_MDR")["verified"] is False


def test_run_ingestion_end_to_end_on_real_shapes(live_env):
    rep = live_env["report"]
    assert rep["clinical"]["drugs_ingested"] == 3 and rep["ddi"]["pairs"] == 2
    assert rep["devices"]["ingested"] == 1 and rep["graph"]["v:MonographSection"] >= 6
    prov = Provenance(live_env["settings"].data_path("provenance.json"))
    assert prov.non_commercial_sources() == ["ddinter"] and prov.sources["usitc_hts"]["status"] == "not_loaded"
    assert live_env["settings"].ontology_paths()[0].exists()
