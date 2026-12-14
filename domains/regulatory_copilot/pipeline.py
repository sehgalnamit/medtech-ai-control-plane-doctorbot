"""Regulatory & CRO dossier copilot System 1: device/jurisdiction resolution, rule traversal, deterministic checklist validation."""
from __future__ import annotations

from typing import Any

from core.binding import hash_payload
from core.grounding import CitationBook, FactBook
from core.models import Intent, Signal, System1Result
from domains.base import BaseDomain, Services
from knowledge_graph.schema import EdgeLabel

JUR_NAMES = {"US_FDA": "United States (FDA)", "EU_MDR": "European Union (MDR 2017/745)", "SG_HSA": "Singapore (HSA)"}


def _norm(s: str) -> str:
    return " ".join(s.lower().replace("_", " ").split())


class RegulatoryCopilotDomain(BaseDomain):
    def system1(self, intent: Intent, svc: Services) -> System1Result:
        cb, fb, signals = CitationBook(), FactBook(), []
        text = " ".join([intent.query, str(intent.params.get("device", "")), *map(str, intent.params.get("jurisdictions", [])), intent.jurisdiction or ""])
        res = svc.tools.call("resolve_entities", svc.resolver.resolve, text)
        devices = res.by_kind("device")
        jurs = [c.code for c in res.by_kind("jurisdiction")]
        nodes = set(res.node_ids())
        if not devices:
            signals.append(Signal(code="NO_ENTITIES", message="no medical device could be resolved to an IMDRF/GMDN concept"))
            return System1Result(signals=signals, resolved_node_ids=nodes)
        if not jurs:
            signals.append(Signal(code="INSUFFICIENT_INPUT", message="no target jurisdiction (US_FDA, EU_MDR, SG_HSA) was specified"))
            return System1Result(signals=signals, resolved_node_ids=nodes)
        submitted = [_norm(str(x)) for x in intent.params.get("submitted_documents", [])]
        validate = intent.action == "validate_submission_checklist"
        if validate and not submitted:
            signals.append(Signal(code="INSUFFICIENT_INPUT", message="validate_submission_checklist requires params.submitted_documents"))
            return System1Result(signals=signals, resolved_node_ids=nodes)

        report: dict[str, Any] = {}
        for d in devices:
            dv = svc.graph.get_vertex(d.node_id or "", svc.tenant_id, svc.as_of)
            if dv is None:
                signals.append(Signal(code="MISSING_GRAPH_PATH", message=f"device '{d.name}' is not in the regulatory graph on {svc.as_of}"))
                continue
            for j in dict.fromkeys(jurs):
                svc.tools.call("graph_lookup", self._jurisdiction, dv, j, svc, cb, fb, signals, report, submitted, validate)
        digest = hash_payload([[f.fact_id, f.text] for f in fb.items])
        payload = {"tenant_id": svc.tenant_id, "as_of": svc.as_of.isoformat(), "devices": [d.node_id for d in devices], "report": report, "fact_digest": digest}
        return System1Result(facts=fb.items, citations=cb.items, signals=signals, structured={"report": report},
                             action_payload=payload, resolved_node_ids=nodes)

    def execute(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {"status": "checklist_report_filed", "report_id": "RPT-" + hash_payload(payload)[:10].upper()}

    def _jurisdiction(self, dv, j: str, svc: Services, cb: CitationBook, fb: FactBook, signals: list[Signal],
                      report: dict[str, Any], submitted: list[str], validate: bool) -> None:
        g, t, a = svc.graph, svc.tenant_id, svc.as_of
        slug = dv.properties["slug"]
        hops = [h for h in g.neighbors(dv.id, t, a, labels=[EdgeLabel.CLASSIFIED_AS], direction="out")
                if h.edge.properties.get("jurisdiction") == j and not g.is_superseded(h.vertex.id, t, a)]
        if not hops:
            signals.append(Signal(code="MISSING_GRAPH_PATH", message=f"no in-force classification rule for {dv.name} in {JUR_NAMES.get(j, j)} on {a} (graph coverage gap)"))
            return
        rule = hops[0]
        rp = rule.vertex.properties
        ep = rule.edge.properties
        cid = cb.add(edges=[rule.edge], anchor=rule.vertex, snippet=rule.vertex.name, source_url=rule.edge.source_url or rule.vertex.source_url,
                     effective_date=rule.vertex.effective_date)
        extra = ""
        if ep.get("regulation_number"):
            extra = f" FDA product code {ep.get('product_code')}, regulation 21 CFR {ep['regulation_number']}."
        fb.add(f"{dv.name} in {JUR_NAMES.get(j, j)}: {rp['risk_class']} via {rp['pathway']} ({rp['clause']}).{extra}", [cid])

        required = []
        for h in g.neighbors(rule.vertex.id, t, a, labels=[EdgeLabel.REQUIRES_DOCUMENT], direction="out"):
            ap = h.edge.properties.get("applies_to", ["*"])
            if "*" in ap or slug in ap:
                required.append(h)
        if not required:
            signals.append(Signal(code="MISSING_GRAPH_PATH", message=f"rule '{rule.vertex.name}' has no checklist data in the graph on {a}"))
            return

        def matches(doc_vertex) -> bool:
            keys = {_norm(doc_vertex.properties["doc_key"]), _norm(doc_vertex.name), *(_norm(x) for x in doc_vertex.properties.get("aliases", []))}
            return any(s in keys for s in submitted)

        missing, provided = [], []
        for h in required:
            (provided if matches(h.vertex) else missing).append(h)
        report[j] = {"rule_id": rule.vertex.id, "risk_class": rp["risk_class"], "pathway": rp["pathway"], "required": [h.vertex.id for h in required],
                     "provided": [h.vertex.id for h in provided], "missing": [h.vertex.id for h in missing]}
        if validate:
            for h in missing:
                c = cb.add(edges=[rule.edge, h.edge], anchor=h.vertex, snippet=h.vertex.name, source_url=h.edge.source_url or rule.vertex.source_url)
                fb.add(f"{JUR_NAMES.get(j, j)}: MISSING mandatory document - {h.vertex.name} ({h.edge.properties['clause']}).", [c])
            sc = cb.add(edges=[rule.edge], anchor=rule.vertex, snippet="checklist summary")
            fb.add(f"{JUR_NAMES.get(j, j)}: {len(provided)} of {len(required)} mandatory documents provided; {len(missing)} missing.", [sc])
            if missing:
                signals.append(Signal(code="CHECKLIST_INCOMPLETE", message=f"{JUR_NAMES.get(j, j)}: {len(missing)} mandatory document(s) missing",
                                      detail={"jurisdiction": j, "missing": [h.vertex.id for h in missing]}))
        else:
            for h in required:
                c = cb.add(edges=[rule.edge, h.edge], anchor=h.vertex, snippet=h.vertex.name, source_url=h.edge.source_url or rule.vertex.source_url)
                fb.add(f"{JUR_NAMES.get(j, j)} requires: {h.vertex.name} ({h.edge.properties['clause']}).", [c])
