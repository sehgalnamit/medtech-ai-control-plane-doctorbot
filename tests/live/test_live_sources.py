"""Opt-in tests against the REAL public APIs.  RUN_LIVE=1 python -m pytest -m live tests/live"""
from __future__ import annotations

import os

import pytest

from ingest.clinical import fetch_label, ingest_clinical, label_sections, resolve_rxnorm
from ingest.devices import ingest_devices, verify_510k
from ingest.http import HttpClient
from knowledge_graph.local_graph_engine import LocalGraphEngine

pytestmark = [pytest.mark.live, pytest.mark.skipif(os.environ.get("RUN_LIVE") != "1", reason="set RUN_LIVE=1 to call the real public APIs")]


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    c = HttpClient(tmp_path_factory.mktemp("cache"))
    yield c
    c.close()


def test_real_rxnorm_and_openfda_for_warfarin(client):
    rx = resolve_rxnorm(client, "warfarin")
    assert rx["rxcui"] == "11289" and "Coumadin" in rx["brands"]
    label = fetch_label(client, "warfarin")
    secs = label_sections(label)
    assert "bleeding" in secs["boxed_warning"]["text"].lower() and secs["contraindications"]["text"]


def test_real_clinical_ingestion_builds_graph_with_label_provenance(client):
    g = LocalGraphEngine()
    res = ingest_clinical(g, client, ["metformin", "ibuprofen"], log=lambda m: None)
    assert {c["slug"] for c in res["concepts"]} == {"metformin", "ibuprofen"} and not res["skipped"]
    v = next(x for x in g.vertices() if x.id.startswith("mono:metformin:dosage"))
    assert v.source_url.startswith("https://dailymed.nlm.nih.gov") and v.effective_date is not None


def test_real_fda_device_classification_and_510k_verification(client):
    res = ingest_devices(client, [("pulse_oximeter", "Oximeter", "Pulse oximeter", ["pulse oximeter"])], log=lambda m: None)
    d = res["concepts"][0]
    assert d["fda_product_code"] == "DQA" and d["fda_device_class"] == "2" and d["fda_regulation_number"] == "870.2700"
    assert verify_510k(client, "K262876", "Soterix Medical, Inc.", "DQA")["status"] == "verified"
    assert verify_510k(client, "K262876", "Unrelated Company Ltd", "DQA")["status"] == "mismatch"
