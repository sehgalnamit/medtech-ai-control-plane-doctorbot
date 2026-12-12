"""PDR.net-structured drug reference connector.

Models the monograph *shape* of https://www.pdr.net/ (boxed warning, contraindications, dosage,
severity-tiered DDIs, effective dates, source URL) and ingests it into the knowledge graph.

The bundled sample (`connectors/data/pdr_sample.json`) is SYNTHETIC. PDR content is licensed:
to use real monographs, point `PDRReferenceConnector(sample_path=...)` at a licensed export that
follows the same JSON shape (or subclass `load()` to call your licensed feed).
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from knowledge_graph.base import GraphStore
from knowledge_graph.schema import (
    GLOBAL_CLINICAL, Edge, EdgeLabel, Vertex, VertexType, edge_id,
)

PDR_SOURCE_URL = "https://www.pdr.net/"
DEFAULT_SAMPLE = Path(__file__).parent / "data" / "pdr_sample.json"


class PDRSection(BaseModel):
    type: str
    title: str
    text: str
    rule: dict[str, Any] | None = None


class PDRMonograph(BaseModel):
    monograph_id: str
    drug: str
    version: int
    effective_date: date
    expiry_date: date | None = None
    supersedes: str | None = None
    sections: list[PDRSection]


class PDRDataset(BaseModel):
    source_name: str
    source_url: str = PDR_SOURCE_URL
    disclaimer: str = ""
    monographs: list[PDRMonograph] = Field(default_factory=list)
    contraindications: list[dict[str, Any]] = Field(default_factory=list)
    interactions: list[dict[str, Any]] = Field(default_factory=list)
    class_interactions: list[dict[str, Any]] = Field(default_factory=list)
    biomarker_thresholds: list[dict[str, Any]] = Field(default_factory=list)


class PDRReferenceConnector:
    def __init__(self, sample_path: str | Path | None = None):
        self.path = Path(sample_path) if sample_path else DEFAULT_SAMPLE

    def load(self) -> PDRDataset:
        return PDRDataset.model_validate(json.loads(self.path.read_text(encoding="utf-8")))

    @staticmethod
    def section_vertex_id(drug: str, stype: str, version: int) -> str:
        return f"mono:{drug}:{stype}:v{version}"

    def ingest(self, graph: GraphStore) -> dict[str, int]:
        """Create MonographSection vertices and typed clinical edges. Ingredient/Condition/Lab/Class vertices must exist."""
        ds = self.load()
        url = ds.source_url
        by_id = {m.monograph_id: m for m in ds.monographs}
        counts = {"sections": 0, "supersessions": 0, "contraindications": 0, "ddi": 0, "thresholds": 0}
        latest: dict[str, date] = {}

        for m in ds.monographs:
            ing = f"ing:{m.drug}"
            latest[m.drug] = max(latest.get(m.drug, m.effective_date), m.effective_date)
            for s in m.sections:
                vid = self.section_vertex_id(m.drug, s.type, m.version)
                graph.upsert_vertex(Vertex(
                    id=vid, vtype=VertexType.MONOGRAPH_SECTION, name=f"{m.drug} - {s.title} (v{m.version})",
                    partition_key=GLOBAL_CLINICAL, source_url=url, effective_date=m.effective_date, expiry_date=m.expiry_date,
                    properties={"text": s.text, "section_type": s.type, "title": s.title, "monograph_id": m.monograph_id,
                                "version": m.version, "rule": s.rule, "drug": m.drug},
                ))
                graph.upsert_edge(Edge(
                    id=edge_id(EdgeLabel.HAS_SECTION, ing, vid), label=EdgeLabel.HAS_SECTION, source_id=ing, target_id=vid,
                    partition_key=GLOBAL_CLINICAL, source_url=url, effective_date=m.effective_date, expiry_date=m.expiry_date,
                ))
                counts["sections"] += 1
            if m.supersedes and m.supersedes in by_id:
                old = by_id[m.supersedes]
                for s in m.sections:
                    if any(o.type == s.type for o in old.sections):
                        src = self.section_vertex_id(old.drug, s.type, old.version)
                        dst = self.section_vertex_id(m.drug, s.type, m.version)
                        graph.upsert_edge(Edge(
                            id=edge_id(EdgeLabel.SUPERSEDED_BY, src, dst), label=EdgeLabel.SUPERSEDED_BY, source_id=src, target_id=dst,
                            partition_key=GLOBAL_CLINICAL, source_url=url, effective_date=m.effective_date,
                        ))
                        counts["supersessions"] += 1

        for c in ds.contraindications:
            src, dst = f"ing:{c['drug']}", f"cond:{c['condition']}"
            graph.upsert_edge(Edge(
                id=edge_id(EdgeLabel.CONTRAINDICATED_FOR, src, dst), label=EdgeLabel.CONTRAINDICATED_FOR, source_id=src, target_id=dst,
                partition_key=GLOBAL_CLINICAL, source_url=url, effective_date=latest.get(c["drug"]), properties={"note": c["note"]},
            ))
            counts["contraindications"] += 1

        for kind, rows in (("ingredient", ds.interactions), ("class", ds.class_interactions)):
            prefix = "ing:" if kind == "ingredient" else "class:"
            for d in rows:
                src, dst = f"{prefix}{d['a']}", f"{prefix}{d['b']}"
                eff = max(latest.get(d["a"], date(2020, 1, 1)), latest.get(d["b"], date(2020, 1, 1)))
                graph.upsert_edge(Edge(
                    id=edge_id(EdgeLabel.INTERACTS_WITH, src, dst), label=EdgeLabel.INTERACTS_WITH, source_id=src, target_id=dst,
                    partition_key=GLOBAL_CLINICAL, confidence=d["confidence"], source_url=url, effective_date=eff,
                    properties={"severity": d["severity"], "mechanism": d["mechanism"], "management": d["management"], "level": kind},
                ))
                counts["ddi"] += 1

        for t in ds.biomarker_thresholds:
            src, dst = f"ing:{t['drug']}", f"lab:{t['loinc']}"
            graph.upsert_edge(Edge(
                id=edge_id(EdgeLabel.REQUIRES_BIOMARKER_THRESHOLD, src, dst), label=EdgeLabel.REQUIRES_BIOMARKER_THRESHOLD,
                source_id=src, target_id=dst, partition_key=GLOBAL_CLINICAL, source_url=url, effective_date=latest.get(t["drug"]),
                properties={k: t[k] for k in ("comparator", "threshold", "unit", "action", "required_for_dosing")},
            ))
            counts["thresholds"] += 1

        # Record which ingredients have a monograph at all, so "label exists but none is current" is detectable.
        ids_by_drug: dict[str, list[str]] = {}
        for m in ds.monographs:
            ids_by_drug.setdefault(m.drug, []).append(m.monograph_id)
        for drug, ids in ids_by_drug.items():
            v = graph.get_vertex(f"ing:{drug}", tenant_id="__system__")
            if v is not None:
                graph.upsert_vertex(v.model_copy(update={"properties": {**v.properties, "monograph_ids": sorted(ids)}}))
        return counts

    @staticmethod
    def day_before(d: date) -> date:
        return d - timedelta(days=1)
