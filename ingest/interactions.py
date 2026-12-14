"""Pluggable drug-interaction sources. DDInter (non-commercial) is one adapter; a licensed feed (Medi-Span, Lexicomp, PDR, ...) plugs in as a CSV.

Licensed CSV columns (header names are case-insensitive):
  required: drug_a, drug_b, severity            (Major|Severe|Contraindicated -> Major, Moderate, Minor|Mild -> Mild)
  optional: mechanism, management, confidence (0-1), evidence_url

The edges carry `origin` and `licence`, and the provenance register records `commercial_use_ok`, so a build that still depends on a
non-commercial source is visible in the UI and in /v1/data/status. You are responsible for holding the licence for any feed you load.
"""
from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any, Iterable, Protocol

from pydantic import BaseModel

from knowledge_graph.base import GraphStore
from knowledge_graph.schema import GLOBAL_CLINICAL, Edge, EdgeLabel, edge_id

SEVERITY_ALIASES = {"major": "Major", "severe": "Major", "contraindicated": "Major", "moderate": "Moderate", "minor": "Mild", "mild": "Mild"}
RANK = {"Major": 3, "Moderate": 2, "Mild": 1}
DEFAULT_MECHANISM = "Interaction documented by the source (no mechanism text provided)"
DEFAULT_MANAGEMENT = "Review the current product labels and a licensed interaction reference before acting"


def norm_name(s: str) -> str:
    return " ".join(s.lower().replace("-", " ").split())


class InteractionRecord(BaseModel):
    drug_a: str
    drug_b: str
    severity: str
    mechanism: str = ""
    management: str = ""
    confidence: float = 0.8
    evidence_url: str | None = None


class InteractionSource(Protocol):
    name: str
    licence: str
    url: str
    commercial_use_ok: bool | None

    def records(self) -> Iterable[InteractionRecord]: ...


class CsvInteractionSource:
    def __init__(self, text: str, *, name: str, licence: str, url: str = "", commercial_use_ok: bool | None = None):
        self.name, self.licence, self.url, self.commercial_use_ok = name, licence, url, commercial_use_ok
        self.errors: list[str] = []
        self._records = self._parse(text)

    @classmethod
    def from_file(cls, path: Path | str, **kw: Any) -> "CsvInteractionSource":
        return cls(Path(path).read_text(encoding="utf-8-sig"), **kw)

    def _parse(self, text: str) -> list[InteractionRecord]:
        reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
        cols = {c.strip().lower(): c for c in (reader.fieldnames or [])}
        missing = [c for c in ("drug_a", "drug_b", "severity") if c not in cols]
        if missing:
            self.errors.append(f"missing column(s): {', '.join(missing)}")
            return []
        out: list[InteractionRecord] = []
        for i, row in enumerate(reader, start=2):
            get = lambda k: (row.get(cols[k]) or "").strip() if k in cols else ""  # noqa: E731
            sev = SEVERITY_ALIASES.get(get("severity").lower())
            if not get("drug_a") or not get("drug_b") or sev is None:
                self.errors.append(f"line {i}: need drug_a, drug_b and a known severity (got {get('severity')!r})")
                continue
            try:
                conf = float(get("confidence")) if get("confidence") else 0.9
            except ValueError:
                self.errors.append(f"line {i}: confidence must be a number")
                continue
            out.append(InteractionRecord(drug_a=get("drug_a"), drug_b=get("drug_b"), severity=sev, mechanism=get("mechanism"),
                                         management=get("management"), confidence=min(max(conf, 0.0), 1.0), evidence_url=get("evidence_url") or None))
        return out

    def records(self) -> Iterable[InteractionRecord]:
        return self._records


def ingest_interactions(graph: GraphStore, records: Iterable[InteractionRecord], name_index: dict[str, str], *, origin: str, licence: str,
                        source_url: str | None) -> dict[str, int]:
    """Store the highest-severity record per ingredient pair. Pairs whose drugs are not both in the graph are counted as `unmatched`."""
    best: dict[tuple[str, str], InteractionRecord] = {}
    unmatched = 0
    for r in records:
        ia, ib = name_index.get(norm_name(r.drug_a)), name_index.get(norm_name(r.drug_b))
        if not ia or not ib or ia == ib:
            unmatched += 1
            continue
        key = tuple(sorted((ia, ib)))
        if key not in best or RANK[r.severity] > RANK[best[key].severity]:
            best[key] = r
    for (ia, ib), r in best.items():
        graph.upsert_edge(Edge(
            id=edge_id(EdgeLabel.INTERACTS_WITH, ia, ib), label=EdgeLabel.INTERACTS_WITH, source_id=ia, target_id=ib, partition_key=GLOBAL_CLINICAL,
            confidence=r.confidence, source_url=r.evidence_url or source_url,
            properties={"severity": r.severity, "mechanism": r.mechanism or DEFAULT_MECHANISM, "management": r.management or DEFAULT_MANAGEMENT,
                        "level": "ingredient", "origin": origin, "licence": licence}))
    counts = {"Major": 0, "Moderate": 0, "Mild": 0}
    for r in best.values():
        counts[r.severity] += 1
    return {"pairs": len(best), "unmatched": unmatched, **counts}
