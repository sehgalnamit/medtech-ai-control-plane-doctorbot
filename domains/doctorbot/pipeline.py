"""DoctorBot System 1: deterministic clinical grounding over the knowledge graph (no LLM)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from core.binding import hash_payload
from core.grounding import CitationBook, FactBook
from core.models import Intent, Signal, System1Result
from domains.base import BaseDomain, Services
from domains.doctorbot.calculators import PatientContext, apply_dosing_rule, extract_patient
from knowledge_graph.schema import Edge, EdgeLabel, Vertex

SEVERITY_RANK = {"Major": 3, "Moderate": 2, "Mild": 1}
ACTION_TASKS = {
    "drug_lookup": {"lookup"},
    "interaction_check": {"ddi"},
    "contraindication_check": {"contra"},
    "dosing_adjustment": {"dosing"},
}
SECTIONS_BY_TASK = {
    "lookup": ["boxed_warning", "contraindications", "dosage"],
    "contra": ["boxed_warning", "contraindications"],
    "dosing": ["boxed_warning", "dosage"],
    "ddi": [],
}


@dataclass
class DrugEntry:
    ing: Vertex
    mention: str
    brand: str | None = None
    brand_edge: Edge | None = None

    @property
    def name(self) -> str:
        return self.ing.name.capitalize()


class DoctorBotDomain(BaseDomain):
    # ------------------------------------------------------------------ entry
    def system1(self, intent: Intent, svc: Services) -> System1Result:
        cb, fb, signals = CitationBook(), FactBook(), []
        text = " ".join([intent.query, *map(str, intent.params.get("drugs", [])), *map(str, intent.params.get("conditions", []))])
        res = svc.tools.call("resolve_entities", svc.resolver.resolve, text)
        patient: PatientContext = svc.tools.call("clinical_calculator", extract_patient, intent.query, intent.params)
        resolved_nodes = set(res.node_ids())

        entries = svc.tools.call("graph_lookup", self._link_drugs, intent, res, svc, signals)
        for e in entries:
            resolved_nodes.add(e.ing.id)
        if not entries:
            if not signals:
                signals.append(Signal(code="NO_ENTITIES", message="no drug could be resolved from the request"))
            return System1Result(signals=signals, structured={"patient": patient.model_dump()}, resolved_node_ids=resolved_nodes)

        cond_ids = {c.node_id for c in res.by_kind("condition") if c.node_id}
        tasks = self._tasks(intent, entries, cond_ids, patient, signals)
        min_conf = self.config.grounding.min_edge_confidence
        structured: dict[str, Any] = {"tasks": sorted(tasks), "drugs": [e.ing.id for e in entries],
                                      "patient": patient.model_dump(), "interactions": [], "contraindications": []}

        for e in entries:
            svc.tools.call("graph_lookup", self._drug_facts, e, tasks, patient, svc, cb, fb, signals, structured, cond_ids)
        if "ddi" in tasks:
            svc.tools.call("graph_lookup", self._interactions, entries, svc, cb, fb, signals, structured, min_conf)

        digest = hash_payload([[f.fact_id, f.text] for f in fb.items])
        payload = {"tenant_id": svc.tenant_id, "as_of": svc.as_of.isoformat(), "tasks": sorted(tasks),
                   "drugs": structured["drugs"], "fact_digest": digest}
        return System1Result(facts=fb.items, citations=cb.items, signals=signals, structured=structured,
                             action_payload=payload, resolved_node_ids=resolved_nodes | cond_ids)

    def execute(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {"status": "released_to_clinician", "fact_digest": payload.get("fact_digest")}

    # ----------------------------------------------------------- entity link
    def _link_drugs(self, intent: Intent, res, svc: Services, signals: list[Signal]) -> list[DrugEntry]:
        out: dict[str, DrugEntry] = {}
        unresolved: list[str] = []
        for c in res.by_kind("ingredient", "brand"):
            if c.kind == "ingredient":
                v = svc.graph.get_vertex(c.node_id or "", svc.tenant_id, svc.as_of)
                if v is None:
                    unresolved.append(c.matched_text)
                    continue
                out.setdefault(v.id, DrugEntry(ing=v, mention=c.matched_text))
            else:
                hops = svc.graph.neighbors(c.node_id or "", svc.tenant_id, svc.as_of, labels=[EdgeLabel.HAS_INGREDIENT], direction="out")
                if not hops:
                    unresolved.append(c.matched_text)
                    continue
                v = hops[0].vertex
                if v.id not in out or out[v.id].brand is None:
                    out[v.id] = DrugEntry(ing=v, mention=c.matched_text, brand=c.name, brand_edge=hops[0].edge)
        for name in intent.params.get("drugs", []):
            if not svc.resolver.resolve(str(name)).by_kind("ingredient", "brand"):
                unresolved.append(str(name))
        unresolved += res.unresolved_drug_candidates
        for name in dict.fromkeys(unresolved):
            close = svc.resolver.closest(name)
            hint = f"; closest names (suggestion only, never used as grounding): {', '.join(close)}" if close else ""
            signals.append(Signal(code="UNRESOLVED_ENTITY", message=f"'{name}' could not be mapped to a graph-backed RxNorm concept{hint}"))
        return list(out.values())

    def _tasks(self, intent: Intent, entries: list[DrugEntry], cond_ids: set[str], patient: PatientContext, signals: list[Signal]) -> set[str]:
        if intent.action in ACTION_TASKS:
            tasks = set(ACTION_TASKS[intent.action])
        else:
            tasks = set()
            if len(entries) >= 2:
                tasks.add("ddi")
            if cond_ids or patient.pregnant or any(v is not None for v in patient.labs().values()):
                tasks.add("contra")
            if patient.weight_kg or patient.crcl or patient.egfr:
                tasks.add("dosing")
            if not tasks:
                tasks.add("lookup")
        if "ddi" in tasks and len(entries) < 2:
            signals.append(Signal(code="INSUFFICIENT_INPUT", message="an interaction check needs at least two resolvable drugs"))
        return tasks

    # ------------------------------------------------------------- per drug
    def _drug_facts(self, e: DrugEntry, tasks: set[str], patient: PatientContext, svc: Services, cb: CitationBook, fb: FactBook,
                    signals: list[Signal], structured: dict[str, Any], cond_ids: set[str]) -> None:
        g, t, a = svc.graph, svc.tenant_id, svc.as_of
        name = e.name
        if e.brand_edge is not None:
            cid = cb.add(edges=[e.brand_edge], snippet=f"{e.brand} is a brand of {e.ing.name}", source_url=e.brand_edge.source_url)
            fb.add(f"{e.brand} is a brand of {e.ing.name} (RxCUI {e.ing.codes.get('RxCUI')}).", [cid])
        if "lookup" in tasks:
            cls = g.neighbors(e.ing.id, t, a, labels=[EdgeLabel.BELONGS_TO_CLASS], direction="out")
            if cls:
                h = cls[0]
                cid = cb.add(edges=[h.edge], anchor=h.vertex, snippet=f"{e.ing.name} belongs to {h.vertex.name}")
                fb.add(f"{name} (RxCUI {e.ing.codes.get('RxCUI')}, ATC {e.ing.codes.get('ATC')}) belongs to the class: {h.vertex.name}.", [cid])
            for h in g.neighbors(e.ing.id, t, a, labels=[EdgeLabel.HAS_INGREDIENT], direction="in"):
                if h.vertex.properties.get("kind") == "generic":
                    p = h.vertex.properties
                    cid = cb.add(edges=[h.edge], anchor=h.vertex, snippet=f"{e.ing.name} routes {p['routes']} forms {p['dose_forms']}")
                    flags = (" Boxed warning present." if p.get("boxed_warning") else "") + (" Hazardous drug handling applies." if p.get("hazardous") else "")
                    parts = [f"routes: {', '.join(p['routes'])}" if p.get("routes") else "", f"dose forms: {', '.join(p['dose_forms'])}" if p.get("dose_forms") else "",
                             f"strengths: {', '.join(p['strengths'])}" if p.get("strengths") else ""]
                    fb.add(f"{name} " + "; ".join(x for x in parts if x) + f".{flags}", [cid])

        # ---- monograph sections (temporal filter + supersession) -------------
        hops = [h for h in g.neighbors(e.ing.id, t, a, labels=[EdgeLabel.HAS_SECTION], direction="out")
                if not g.is_superseded(h.vertex.id, t, a)]
        official = [h for h in hops if h.vertex.properties.get("section_type") != "local_protocol"]
        if e.ing.properties.get("monograph_ids") and not official:
            signals.append(Signal(code="STALE_LABEL", message=f"{name} has no current monograph on {a}: every label version is expired or superseded",
                                  detail={"monograph_ids": e.ing.properties.get("monograph_ids")}))
            return
        if not e.ing.properties.get("monograph_ids"):
            signals.append(Signal(code="MISSING_GRAPH_PATH", message=f"{name} has no monograph in the knowledge graph"))
            return
        wanted: list[str] = []
        for tk in tasks:
            wanted += SECTIONS_BY_TASK.get(tk, [])
        for h in hops:
            s = h.vertex
            stype = s.properties.get("section_type")
            if stype == "dosage" and "dosing" in tasks and (s.properties.get("rule") or {}).get("type") not in (None, "static"):
                continue  # computed dosing fact replaces raw monograph text
            if stype != "local_protocol" and stype not in wanted:
                continue
            cid = cb.add(edges=[h.edge], anchor=s, snippet=s.properties["text"], monograph_id=s.properties.get("monograph_id"))
            fb.add(f"{name} {s.properties['title'].lower()}: {s.properties['text']}", [cid])

        # ---- dosing -------------------------------------------------------------
        if "dosing" in tasks:
            dosage = next((h for h in hops if h.vertex.properties.get("section_type") == "dosage"), None)
            if dosage is None:
                signals.append(Signal(code="MISSING_GRAPH_PATH", message=f"{name} has no dosing rule in the knowledge graph"))
            else:
                outcome = apply_dosing_rule(dosage.vertex.properties.get("rule"), patient)
                if outcome is not None:
                    if outcome.missing:
                        signals.append(Signal(code="MISSING_PATIENT_DATA", message=f"{name} dosing needs: {', '.join(outcome.missing)}"))
                    else:
                        cid = cb.add(edges=[dosage.edge], anchor=dosage.vertex, snippet=outcome.text,
                                     monograph_id=dosage.vertex.properties.get("monograph_id"))
                        fb.add(f"{name} dosing for this patient - {outcome.text}.", [cid], **outcome.metrics)
                        if outcome.contraindicated:
                            signals.append(Signal(code="DOSING_CONTRAINDICATED", message=f"{name} is contraindicated at this renal function"))

        # ---- biomarker thresholds -------------------------------------------------
        for h in g.neighbors(e.ing.id, t, a, labels=[EdgeLabel.REQUIRES_BIOMARKER_THRESHOLD], direction="out"):
            p = h.edge.properties
            val = patient.labs().get(h.vertex.codes.get("LOINC", ""))
            if val is None:
                if p.get("required_for_dosing") and "dosing" in tasks:
                    signals.append(Signal(code="MISSING_PATIENT_DATA", message=f"{name} requires {h.vertex.name} before dosing"))
                continue
            breach = val < p["threshold"] if p["comparator"] == "lt" else val > p["threshold"]
            word = ("below" if p["comparator"] == "lt" else "above") if breach else ("at or above" if p["comparator"] == "lt" else "at or below")
            tail = f": {p['action']}" if breach else ""
            cid = cb.add(edges=[h.edge], anchor=h.vertex, snippet=f"{h.vertex.name} threshold {p['threshold']} {p['unit']} for {e.ing.name}")
            fb.add(f"Patient {h.vertex.name} {val:g} {p['unit']} is {word} the {p['threshold']:g} {p['unit']} threshold for {name}{tail}.", [cid])
            if breach:
                signals.append(Signal(code="BIOMARKER_THRESHOLD_BREACH", message=f"{name}: {h.vertex.name} {val:g} breaches the {p['threshold']:g} {p['unit']} threshold"))

        # ---- contraindication hits ---------------------------------------------
        if cond_ids:
            for h in g.neighbors(e.ing.id, t, a, labels=[EdgeLabel.CONTRAINDICATED_FOR], direction="out"):
                if h.vertex.id in cond_ids:
                    cid = cb.add(edges=[h.edge], anchor=h.vertex, snippet=h.edge.properties.get("note", ""))
                    fb.add(f"{name} is contraindicated in {h.vertex.name} ({h.edge.properties.get('note')}).", [cid])
                    structured["contraindications"].append({"drug": e.ing.id, "condition": h.vertex.id})
                    signals.append(Signal(code="CONTRAINDICATION_HIT", message=f"{name} is contraindicated in {h.vertex.name}"))

    # ------------------------------------------------------------------- DDI
    def _interactions(self, entries: list[DrugEntry], svc: Services, cb: CitationBook, fb: FactBook, signals: list[Signal],
                      structured: dict[str, Any], min_conf: float) -> None:
        g, t, a = svc.graph, svc.tenant_id, svc.as_of
        for i in range(len(entries)):
            for j in range(i + 1, len(entries)):
                A, B = entries[i], entries[j]
                cands: list[dict[str, Any]] = []
                for h in g.neighbors(A.ing.id, t, a, labels=[EdgeLabel.INTERACTS_WITH], direction="both"):
                    if h.vertex.id == B.ing.id:
                        cands.append({"edges": [h.edge], "level": "ingredient", "edge": h.edge})
                ca = g.neighbors(A.ing.id, t, a, labels=[EdgeLabel.BELONGS_TO_CLASS], direction="out")
                cbb = g.neighbors(B.ing.id, t, a, labels=[EdgeLabel.BELONGS_TO_CLASS], direction="out")
                for x in ca:
                    for y in cbb:
                        if x.vertex.id == y.vertex.id:
                            continue
                        for h in g.neighbors(x.vertex.id, t, a, labels=[EdgeLabel.INTERACTS_WITH], direction="both"):
                            if h.vertex.id == y.vertex.id:
                                cands.append({"edges": [x.edge, h.edge, y.edge], "level": "class", "edge": h.edge})
                if not cands:
                    signals.append(Signal(code="MISSING_GRAPH_PATH", detail={"pair": [A.ing.id, B.ing.id]},
                                          message=(f"no documented interaction path between {A.ing.name} and {B.ing.name} in the graph; "
                                                   "absence of an edge is NOT evidence of safety")))
                    continue
                best = max(cands, key=lambda c: (SEVERITY_RANK[c["edge"].properties["severity"]], c["level"] == "ingredient"))
                ep = best["edge"].properties
                conf = min(x.confidence for x in best["edges"])
                sev = ep["severity"]
                cid = cb.add(edges=best["edges"], snippet=f"{A.ing.name}+{B.ing.name} {sev}: {ep['mechanism']}")
                low = f" Evidence confidence {conf:g} is below the {min_conf:g} threshold; pharmacist review required." if conf < min_conf else ""
                fb.add(f"{A.name} + {B.name}: {sev} interaction ({best['level']}-level) - {ep['mechanism']}. Management: {ep['management']}.{low}",
                       [cid], severity=sev)
                structured["interactions"].append({"pair": [A.ing.id, B.ing.id], "severity": sev, "level": best["level"], "confidence": conf})
                signals.append(Signal(code=f"DDI_{sev.upper()}", message=f"{A.ing.name} + {B.ing.name}: {sev} interaction",
                                      detail={"pair": [A.ing.id, B.ing.id], "severity": sev}))
                if conf < min_conf:
                    signals.append(Signal(code="LOW_CONFIDENCE_EDGE", message=f"{A.ing.name} + {B.ing.name}: edge confidence {conf:g} < {min_conf:g}"))
