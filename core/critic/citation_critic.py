"""Independent citation / provenance critic. Deterministic code (not an LLM) - it fails CLOSED.

Rejects an answer when any claim is uncited, cites an unknown id, rests on an invalid / stale / vector-only
graph hop, introduces a number not present in its cited facts, or mentions an ontology entity that is
neither in the cited facts nor in the resolved graph nodes (ungrounded claim).
"""
from __future__ import annotations

import re
from datetime import date

from core.models import CriticReport, Fact, System1Result
from domains.loader import GroundingCfg
from knowledge_graph.base import GraphStore
from ontology.semantic_resolver import SemanticResolver, normalise

_TAG = re.compile(r"\[(C\d+)\]")
_NUM = re.compile(r"(?<![\w.])\d+(?:\.\d+)?")
_EXEMPT = ("note:", "disclaimer:", "#")
_ENTITY_KINDS = {"ingredient", "brand", "condition", "lab", "device"}


def _norm_num(s: str) -> str:
    return s.rstrip("0").rstrip(".") if "." in s else s


def numbers_in(text: str) -> set[str]:
    return {_norm_num(n) for n in _NUM.findall(_TAG.sub("", text))}


class CitationCritic:
    def __init__(self, graph: GraphStore, resolver: SemanticResolver, cfg: GroundingCfg):
        self.graph, self.resolver, self.cfg = graph, resolver, cfg

    def _verify_citation(self, cid: str, s1: System1Result, tenant_id: str, as_of: date) -> list[str]:
        c = s1.citation_map()[cid]
        issues: list[str] = []
        if c.kind == "vector" and not self.cfg.allow_vector_only_citations:
            return [f"{cid}: UNSUPPORTED_VECTOR_HOP - vector/lexical retrieval is not valid grounding for clinical/regulatory claims"]
        for h in c.hops:
            e = self.graph.get_edge(h.edge_id, tenant_id)
            if e is None:
                issues.append(f"{cid}: UNSUPPORTED_GRAPH_HOP - edge '{h.edge_id}' does not exist (or is not visible to this tenant)")
            elif (e.source_id, e.target_id, e.label.value) != (h.source_id, h.target_id, h.label):
                issues.append(f"{cid}: EDGE_MISMATCH - hop does not match stored edge '{h.edge_id}'")
            elif not e.is_active(as_of):
                issues.append(f"{cid}: STALE_EDGE - '{h.edge_id}' is not in force on {as_of}")
        if c.anchor_vertex_id and self.graph.get_vertex(c.anchor_vertex_id, tenant_id, as_of) is None:
            issues.append(f"{cid}: STALE_OR_UNKNOWN_ANCHOR - vertex '{c.anchor_vertex_id}' not current/visible")
        if not c.hops and not c.anchor_vertex_id:
            issues.append(f"{cid}: EMPTY_CITATION - no graph path or anchor record")
        return issues

    def review(self, answer: str, s1: System1Result, tenant_id: str, as_of: date) -> CriticReport:
        issues: list[str] = []
        cmap = s1.citation_map()
        fact_by_cid: dict[str, list[Fact]] = {}
        for f in s1.facts:
            for c in f.citation_ids:
                fact_by_cid.setdefault(c, []).append(f)
        verified: dict[str, list[str]] = {}

        lines = [ln.strip() for ln in answer.splitlines() if ln.strip()]
        if not lines or answer.strip() == "INSUFFICIENT_GROUNDING":
            return CriticReport(passed=False, issues=["NO_GROUNDED_CLAIMS: model reported insufficient grounding or returned nothing"])

        claims = 0
        grounded = 0
        allowed_nodes = s1.allowed_node_ids()
        for raw in lines:
            if raw.lower().startswith(_EXEMPT):
                continue
            text = re.sub(r"^(?:[-*•]|\d+[.)])\s*", "", raw)
            tags = _TAG.findall(text)
            body = _TAG.sub("", text).strip()
            claims += 1
            claim_issues: list[str] = []
            if not tags:
                claim_issues.append(f"UNCITED_CLAIM: '{body[:70]}'")
            for t in tags:
                if t not in cmap:
                    claim_issues.append(f"UNKNOWN_CITATION: {t} is not a System 1 citation")
                    continue
                if t not in verified:
                    verified[t] = self._verify_citation(t, s1, tenant_id, as_of)
                claim_issues += verified[t]
            known = [t for t in tags if t in cmap]
            cited_facts = [f for t in known for f in fact_by_cid.get(t, [])]
            cited_text = " ".join(f.text for f in cited_facts) + " " + " ".join(cmap[t].snippet for t in known)
            if self.cfg.require_numeric_grounding and known:
                extra = numbers_in(body) - numbers_in(cited_text)
                if extra:
                    claim_issues.append(f"NUMERIC_UNGROUNDED: {sorted(extra)} not present in cited facts ('{body[:50]}')")
            if self.cfg.require_entity_grounding and known:
                ok_nodes = set(allowed_nodes)
                for ent in self.resolver.resolve(cited_text).concepts:
                    if ent.node_id:
                        ok_nodes.add(ent.node_id)
                body_res = self.resolver.resolve(body)
                for ent in body_res.concepts:
                    if ent.kind in _ENTITY_KINDS and ent.node_id and ent.node_id not in ok_nodes:
                        claim_issues.append(f"ENTITY_UNGROUNDED: '{ent.matched_text}' ({ent.name}) is not in the cited facts or resolved graph nodes")
                cited_tokens = set(normalise(cited_text))
                for tok in body_res.unresolved_drug_candidates:
                    if tok not in cited_tokens:
                        claim_issues.append(f"ENTITY_UNKNOWN: drug-like term '{tok}' is not in the ontology or the cited facts")
            if claim_issues:
                issues += claim_issues
            else:
                grounded += 1
        if claims == 0:
            issues.append("NO_GROUNDED_CLAIMS: answer contained no claims")
        return CriticReport(passed=not issues, issues=list(dict.fromkeys(issues)), claims_checked=claims, grounded_claims=grounded)
