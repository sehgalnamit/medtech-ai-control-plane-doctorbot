"""Drug-drug interactions from DDInter (open, severity-tiered: Major / Moderate / Minor).

LICENCE: DDInter is CC BY-NC-SA 4.0 - NON-COMMERCIAL use only. Do not ship a commercial product on it; replace with a licensed
interaction source (e.g. Medi-Span, Lexicomp, PDR) behind the same graph edges. The provenance register flags this.
Open exports carry a severity level but no mechanism/management text.
"""
from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any

from ingest.http import HttpClient, SourceUnavailable
from knowledge_graph.base import GraphStore
from knowledge_graph.schema import GLOBAL_CLINICAL, Edge, EdgeLabel, edge_id

BASE = "https://ddinter.scbdd.com/static/media/download/ddinter_downloads_code_{c}.csv"
LETTERS = "ABDHLPRV"
LEVELS = {"major": "Major", "moderate": "Moderate", "minor": "Mild"}  # "Unknown" is dropped
RANK = {"Major": 3, "Moderate": 2, "Mild": 1}
SOURCE_URL = "https://ddinter.scbdd.com/"
LICENCE = "CC BY-NC-SA 4.0 (non-commercial)"


def _norm(s: str) -> str:
    return " ".join(s.lower().replace("-", " ").split())


def parse_ddinter_csv(text: str) -> list[tuple[str, str, str]]:
    rows = []
    for r in csv.DictReader(io.StringIO(text.lstrip("\ufeff"))):
        a, b, lvl = (r.get("Drug_A") or "").strip(), (r.get("Drug_B") or "").strip(), (r.get("Level") or "").strip().lower()
        if a and b and lvl in LEVELS:
            rows.append((a, b, LEVELS[lvl]))
    return rows


def load_rows(client: HttpClient | None, local_dir: Path | None, log=print) -> tuple[list[tuple[str, str, str]], list[str]]:
    rows: list[tuple[str, str, str]] = []
    errors: list[str] = []
    for c in LETTERS:
        text: str | None = None
        if local_dir is not None:
            p = Path(local_dir) / f"ddinter_downloads_code_{c}.csv"
            text = p.read_text(encoding="utf-8", errors="replace") if p.exists() else None
        elif client is not None:
            try:
                text = client.get_text(BASE.format(c=c), ok_404=False)
            except SourceUnavailable as exc:
                errors.append(f"{c}: {exc}")
        if text:
            part = parse_ddinter_csv(text)
            rows += part
            log(f"  DDInter file {c}: {len(part)} severity-rated pairs")
    return rows, errors


def ingest_ddi(graph: GraphStore, rows: list[tuple[str, str, str]], ingredient_names: dict[str, str]) -> dict[str, int]:
    """`ingredient_names` maps normalised drug name/synonym -> ingredient vertex id. Only pairs where BOTH drugs are in the graph are kept."""
    from ingest.interactions import InteractionRecord, ingest_interactions

    recs = (InteractionRecord(drug_a=a, drug_b=b, severity=lvl, confidence=0.8,
                              mechanism="Interaction documented in DDInter (open export; no mechanism text available)") for a, b, lvl in rows)
    return ingest_interactions(graph, recs, ingredient_names, origin="DDInter", licence=LICENCE, source_url=SOURCE_URL)


def build_name_index(graph: Any, concepts: list[dict[str, Any]]) -> dict[str, str]:
    idx: dict[str, str] = {}
    for c in concepts:
        vid = f"ing:{c['slug']}"
        idx[_norm(c["name"])] = vid
        for s in c.get("synonyms", []):
            idx[_norm(s)] = vid
    # common DDInter naming variants
    aliases = {"acetylsalicylic acid": "aspirin", "paracetamol": "acetaminophen", "ciclosporin": "cyclosporine"}
    slugs = {c["slug"] for c in concepts}
    for alias, slug in aliases.items():
        if slug in slugs:
            idx[alias] = f"ing:{slug}"
    return idx
