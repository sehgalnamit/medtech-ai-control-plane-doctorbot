"""Clinical knowledge-graph seed: RxNorm/ATC/ICD-10/LOINC vocabularies + PDR-structured monographs."""
from __future__ import annotations

import json
import re
from datetime import date

from connectors.pdr_reference_connector import PDR_SOURCE_URL, PDRReferenceConnector
from knowledge_graph.base import GraphStore
from knowledge_graph.schema import (
    GLOBAL_CLINICAL, Edge, EdgeLabel, Vertex, VertexType, edge_id, tenant_partition,
)
from ontology.semantic_resolver import VOCAB_DIR

DEMO_TENANT_WITH_PROTOCOL = "hospital_a"


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def seed_clinical(graph: GraphStore) -> dict[str, int]:
    rx = json.loads((VOCAB_DIR / "rxnorm.json").read_text(encoding="utf-8"))
    icd = json.loads((VOCAB_DIR / "icd10.json").read_text(encoding="utf-8"))
    loinc = json.loads((VOCAB_DIR / "loinc.json").read_text(encoding="utf-8"))
    eff = date(2020, 1, 1)

    for c in rx["classes"]:
        graph.upsert_vertex(Vertex(
            id=f"class:{c['slug']}", vtype=VertexType.PHARMACOLOGIC_CLASS, name=c["name"], partition_key=GLOBAL_CLINICAL,
            codes={"ATC4": c["atc4"]}, source_url="https://www.who.int/tools/atc-ddd-toolkit", effective_date=eff,
        ))
    for d in icd["concepts"]:
        codes = {"ICD-10": d["code"], "SNOMED CT": d["snomed"], **({"ICD-11": d["icd11"]} if d.get("icd11") else {})}
        graph.upsert_vertex(Vertex(
            id=f"cond:{d['code']}", vtype=VertexType.CONDITION, name=d["name"], partition_key=GLOBAL_CLINICAL,
            codes=codes, properties={"synonyms": d["synonyms"]}, source_url="https://icd.who.int/", effective_date=eff,
        ))
    for d in loinc["concepts"]:
        graph.upsert_vertex(Vertex(
            id=f"lab:{d['code']}", vtype=VertexType.LAB_BIOMARKER, name=d["short"], partition_key=GLOBAL_CLINICAL,
            codes={"LOINC": d["code"]}, properties={"unit": d["unit"], "long_name": d["name"], "synonyms": d["synonyms"]},
            source_url="https://loinc.org/", effective_date=eff,
        ))
    for d in rx["concepts"]:
        slug = d["slug"]
        graph.upsert_vertex(Vertex(
            id=f"ing:{slug}", vtype=VertexType.INGREDIENT, name=d["name"], partition_key=GLOBAL_CLINICAL,
            codes={"RxCUI": d["rxcui"], "ATC": d["atc"]}, properties={"synonyms": d["synonyms"], "hazardous": d["hazardous"]},
            source_url=PDR_SOURCE_URL, effective_date=eff,
        ))
        graph.upsert_vertex(Vertex(
            id=f"drug:{slug}", vtype=VertexType.DRUG, name=d["name"], partition_key=GLOBAL_CLINICAL,
            codes={"RxCUI": d["rxcui"]},
            properties={"routes": d["routes"], "dose_forms": d["dose_forms"], "strengths": d["strengths"],
                        "boxed_warning": d["boxed_warning"], "hazardous": d["hazardous"], "brands": d["brands"], "kind": "generic"},
            source_url=PDR_SOURCE_URL, effective_date=eff,
        ))
        graph.upsert_edge(Edge(id=edge_id(EdgeLabel.HAS_INGREDIENT, f"drug:{slug}", f"ing:{slug}"), label=EdgeLabel.HAS_INGREDIENT,
                               source_id=f"drug:{slug}", target_id=f"ing:{slug}", partition_key=GLOBAL_CLINICAL,
                               source_url=PDR_SOURCE_URL, effective_date=eff))
        graph.upsert_edge(Edge(id=edge_id(EdgeLabel.BELONGS_TO_CLASS, f"ing:{slug}", f"class:{d['class']}"), label=EdgeLabel.BELONGS_TO_CLASS,
                               source_id=f"ing:{slug}", target_id=f"class:{d['class']}", partition_key=GLOBAL_CLINICAL,
                               source_url="https://www.who.int/tools/atc-ddd-toolkit", effective_date=eff))
        for b in d["brands"]:
            bid = f"drug:{_slug(b)}"
            graph.upsert_vertex(Vertex(
                id=bid, vtype=VertexType.DRUG, name=b, partition_key=GLOBAL_CLINICAL, codes={"RxCUI": d["rxcui"]},
                properties={"routes": d["routes"], "dose_forms": d["dose_forms"], "kind": "brand", "generic": d["name"]},
                source_url=PDR_SOURCE_URL, effective_date=eff,
            ))
            graph.upsert_edge(Edge(id=edge_id(EdgeLabel.HAS_INGREDIENT, bid, f"ing:{slug}"), label=EdgeLabel.HAS_INGREDIENT,
                                   source_id=bid, target_id=f"ing:{slug}", partition_key=GLOBAL_CLINICAL,
                                   source_url=PDR_SOURCE_URL, effective_date=eff))

    counts = PDRReferenceConnector().ingest(graph)

    # Tenant-private overlay: a local protocol only `hospital_a` can ever see (partition isolation demo).
    pk = tenant_partition(DEMO_TENANT_WITH_PROTOCOL)
    vid = "local:hospital_a:nsaid_anticoag_protocol"
    graph.upsert_vertex(Vertex(
        id=vid, vtype=VertexType.MONOGRAPH_SECTION, name="Hospital A local protocol HA-17 (NSAIDs)", partition_key=pk,
        effective_date=date(2024, 1, 1), source_url="https://intranet.hospital-a.example/protocols/ha-17",
        properties={"section_type": "local_protocol", "title": "Local protocol HA-17", "monograph_id": "HA-17-v1", "version": 1,
                    "text": "Local protocol HA-17: NSAIDs are avoided in anticoagulated inpatients; contact anticoagulation stewardship before prescribing."},
    ))
    graph.upsert_edge(Edge(id=edge_id(EdgeLabel.HAS_SECTION, "ing:ibuprofen", vid), label=EdgeLabel.HAS_SECTION,
                           source_id="ing:ibuprofen", target_id=vid, partition_key=pk, effective_date=date(2024, 1, 1),
                           source_url="https://intranet.hospital-a.example/protocols/ha-17"))
    return counts
