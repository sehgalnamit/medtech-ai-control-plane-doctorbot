"""Regulatory knowledge-graph seed (ILLUSTRATIVE checklists/classifications - not legal or regulatory advice)."""
from __future__ import annotations

from datetime import date
from typing import Any

from knowledge_graph.base import GraphStore
from knowledge_graph.schema import (
    GLOBAL_REGULATORY, Edge, EdgeLabel, Vertex, VertexType, edge_id,
)
from ontology.semantic_resolver import SemanticResolver

EFF = date(2021, 5, 26)

JURISDICTIONS = {"US_FDA": "United States (FDA)", "EU_MDR": "European Union (MDR 2017/745)", "SG_HSA": "Singapore (HSA)"}

# doc id -> (title, aliases)
DOCS: dict[str, tuple[str, list[str]]] = {
    "cover_sheet": ("CDRH Premarket Review Submission Cover Sheet (Form FDA 3514)", ["cover sheet", "form fda 3514", "cover letter"]),
    "indications_for_use": ("Indications for Use Statement (Form FDA 3881)", ["indications for use", "form fda 3881"]),
    "summary_510k": ("510(k) Summary or Statement", ["510(k) summary", "510k summary", "510(k) statement"]),
    "substantial_equivalence": ("Substantial equivalence comparison to predicate", ["substantial equivalence", "predicate comparison"]),
    "device_description": ("Device description", ["device description"]),
    "performance_testing": ("Performance testing (bench / electrical safety)", ["performance testing", "bench testing", "iec 60601-1"]),
    "biocompatibility": ("Biocompatibility evaluation (ISO 10993-1)", ["biocompatibility", "iso 10993"]),
    "labeling": ("Proposed labeling / instructions for use", ["labeling", "labelling", "ifu", "instructions for use"]),
    "software_documentation": ("Software lifecycle documentation (IEC 62304)", ["software documentation", "iec 62304", "software lifecycle"]),
    "risk_management": ("Risk management file (ISO 14971)", ["risk management", "iso 14971", "risk management file"]),
    "usability": ("Usability engineering file (IEC 62366-1)", ["usability", "iec 62366", "human factors"]),
    "qms_us_qsr": ("Quality System documentation (21 CFR Part 820 QSR)", ["qsr", "quality system regulation"]),
    "qms_us_qmsr": ("Quality Management System documentation (21 CFR Part 820 QMSR, ISO 13485-aligned)", ["qmsr", "quality management system regulation"]),
    "establishment_registration": ("Establishment registration and device listing", ["establishment registration", "device listing"]),
    "technical_documentation": ("Technical documentation (Annex II / III)", ["technical documentation", "technical file", "annex ii"]),
    "gspr_checklist": ("General Safety and Performance Requirements checklist (Annex I)", ["gspr", "gspr checklist", "annex i"]),
    "declaration_of_conformity": ("EU Declaration of Conformity (Annex IV)", ["declaration of conformity", "eu declaration of conformity", "annex iv"]),
    "udi_registration": ("UDI assignment and EUDAMED registration", ["udi", "eudamed", "udi registration"]),
    "clinical_evaluation_report": ("Clinical evaluation report (Annex XIV)", ["clinical evaluation report", "cer"]),
    "pms_plan": ("Post-market surveillance plan (Annex III)", ["pms plan", "post-market surveillance", "post market surveillance plan"]),
    "qms_iso13485_cert": ("ISO 13485 quality management system certificate", ["iso 13485", "iso 13485 certificate", "qms certificate"]),
    "nb_certificate": ("Notified Body conformity certificate", ["notified body certificate", "nb certificate", "ce certificate"]),
    "sg_csdt": ("Common Submission Dataset Template (CSDT)", ["csdt", "common submission dataset template"]),
    "sg_reference_agency_approval": ("Evidence of approval from a reference regulatory agency", ["reference agency approval", "reference regulator approval"]),
    "sg_dealer_licence": ("Dealer's licence (Medical Device Regulations)", ["dealer licence", "dealer license"]),
    "sg_labeling": ("Singapore labelling requirements compliance", ["sg labelling", "sg labeling"]),
}

# rule id -> (jurisdiction, pathway, class label, headline clause, [(doc, clause, applies_to)])
ALL = ["*"]
RULES: dict[str, tuple[str, str, str, str, list[tuple[str, str, list[str]]]]] = {
    "US_FDA:510k_class_ii": ("US_FDA", "510(k) Premarket Notification", "Class II", "21 CFR 807.87", [
        ("cover_sheet", "21 CFR 807.87(a)", ALL), ("indications_for_use", "21 CFR 807.87(e)", ALL), ("summary_510k", "21 CFR 807.92 / 807.93", ALL),
        ("substantial_equivalence", "21 CFR 807.87(f)", ALL), ("device_description", "21 CFR 807.87(e)", ALL),
        ("performance_testing", "21 CFR 807.87(f)", ALL), ("labeling", "21 CFR 807.87(e)", ALL), ("risk_management", "ISO 14971", ALL),
        ("software_documentation", "IEC 62304", ["cds_software"]), ("usability", "IEC 62366-1", ["infusion_pump", "cds_software"]),
    ]),
    "US_FDA:class_i": ("US_FDA", "Registration and listing (general controls)", "Class I", "21 CFR Part 807", [
        ("establishment_registration", "21 CFR 807.20", ALL), ("device_description", "21 CFR 807.25", ALL), ("labeling", "21 CFR Part 801", ALL),
    ]),
    "US_FDA:pma_class_iii": ("US_FDA", "Premarket Approval (PMA)", "Class III", "21 CFR 814.20", [
        ("device_description", "21 CFR 814.20(b)(3)", ALL), ("performance_testing", "21 CFR 814.20(b)(6)", ALL), ("labeling", "21 CFR 814.20(b)(10)", ALL),
        ("risk_management", "ISO 14971", ALL), ("clinical_evaluation_report", "21 CFR 814.20(b)(6)(ii) clinical investigations", ALL),
    ]),
    "EU_MDR:class_i": ("EU_MDR", "Self-declaration of conformity", "Class I", "Regulation (EU) 2017/745 Art. 52(7)", [
        ("technical_documentation", "Annex II", ALL), ("gspr_checklist", "Annex I", ALL), ("declaration_of_conformity", "Annex IV", ALL),
        ("udi_registration", "Art. 27", ALL), ("risk_management", "Annex I Ch. I", ALL), ("labeling", "Annex I Ch. III", ALL),
    ]),
    "EU_MDR:class_iia": ("EU_MDR", "Notified Body conformity assessment", "Class IIa", "Regulation (EU) 2017/745 Art. 52", [
        ("technical_documentation", "Annex II", ALL), ("gspr_checklist", "Annex I", ALL), ("declaration_of_conformity", "Annex IV", ALL),
        ("udi_registration", "Art. 27", ALL), ("clinical_evaluation_report", "Annex XIV", ALL), ("pms_plan", "Annex III", ALL),
        ("qms_iso13485_cert", "Annex IX", ALL), ("nb_certificate", "Art. 56", ALL), ("risk_management", "Annex I Ch. I", ALL),
        ("software_documentation", "Annex I 17.2", ["cds_software"]),
    ]),
    "EU_MDR:class_iib": ("EU_MDR", "Notified Body conformity assessment", "Class IIb", "Regulation (EU) 2017/745 Art. 52", [
        ("technical_documentation", "Annex II", ALL), ("gspr_checklist", "Annex I", ALL), ("declaration_of_conformity", "Annex IV", ALL),
        ("udi_registration", "Art. 27", ALL), ("clinical_evaluation_report", "Annex XIV", ALL), ("pms_plan", "Annex III", ALL),
        ("qms_iso13485_cert", "Annex IX", ALL), ("nb_certificate", "Art. 56", ALL), ("risk_management", "Annex I Ch. I", ALL),
        ("usability", "Annex I 5(a)", ["infusion_pump"]),
    ]),
    "SG_HSA:class_a": ("SG_HSA", "Class A (product registration exempt; dealer licensing)", "Class A", "Health Products (Medical Devices) Regulations 2010", [
        ("sg_dealer_licence", "HPMDR 2010", ALL), ("sg_labeling", "HPMDR 2010", ALL), ("device_description", "HSA GN-01", ALL),
    ]),
    "SG_HSA:class_b": ("SG_HSA", "Class B product registration (abridged/reference-agency route)", "Class B", "Health Products (Medical Devices) Regulations 2010", [
        ("sg_csdt", "HSA GN-15", ALL), ("sg_reference_agency_approval", "HSA GN-15", ALL), ("risk_management", "ISO 14971", ALL),
        ("sg_labeling", "HPMDR 2010", ALL), ("qms_iso13485_cert", "ISO 13485", ALL),
    ]),
    "SG_HSA:class_c": ("SG_HSA", "Class C product registration", "Class C", "Health Products (Medical Devices) Regulations 2010", [
        ("sg_csdt", "HSA GN-15", ALL), ("sg_reference_agency_approval", "HSA GN-15", ALL), ("risk_management", "ISO 14971", ALL),
        ("sg_labeling", "HPMDR 2010", ALL), ("qms_iso13485_cert", "ISO 13485", ALL), ("clinical_evaluation_report", "HSA GN-17", ALL),
    ]),
}

# device slug -> {jurisdiction: rule key}
CLASSIFICATION: dict[str, dict[str, str]] = {
    "pulse_oximeter": {"US_FDA": "US_FDA:510k_class_ii", "EU_MDR": "EU_MDR:class_iib", "SG_HSA": "SG_HSA:class_b"},
    "infusion_pump": {"US_FDA": "US_FDA:510k_class_ii", "EU_MDR": "EU_MDR:class_iib", "SG_HSA": "SG_HSA:class_c"},
    "n95_respirator": {"US_FDA": "US_FDA:510k_class_ii", "EU_MDR": "EU_MDR:class_i", "SG_HSA": "SG_HSA:class_b"},
    "nitrile_gloves": {"US_FDA": "US_FDA:class_i", "EU_MDR": "EU_MDR:class_i", "SG_HSA": "SG_HSA:class_a"},
    "cds_software": {"US_FDA": "US_FDA:510k_class_ii", "EU_MDR": "EU_MDR:class_iia", "SG_HSA": "SG_HSA:class_b"},
    # glucose_monitor intentionally has US only -> EU/SG requests demonstrate the fail-closed "missing graph path" behaviour (IVD rules not modelled)
    "glucose_monitor": {"US_FDA": "US_FDA:510k_class_ii"},
}


def _vid(kind: str, key: str) -> str:
    return f"{kind}:{key}"


def seed_regulatory(graph: GraphStore, resolver: SemanticResolver | None = None, device_concepts: list[dict[str, Any]] | None = None) -> dict[str, int]:
    """`device_concepts` (live mode): FDA-ingested device concepts replace the synthetic device list; US class comes from FDA data."""
    resolver = resolver or SemanticResolver()
    pk = GLOBAL_REGULATORY
    n = {"rules": 0, "docs": 0, "devices": 0}

    for code, name in JURISDICTIONS.items():
        graph.upsert_vertex(Vertex(id=f"jur:{code}", vtype=VertexType.JURISDICTION, name=name, partition_key=pk, effective_date=date(2010, 1, 1)))

    docs = dict(DOCS)
    for did, (title, aliases) in docs.items():
        eff: date | None = date(2010, 1, 1)
        exp: date | None = None
        if did == "qms_us_qsr":
            exp = date(2026, 2, 1)
        if did == "qms_us_qmsr":
            eff = date(2026, 2, 2)
        graph.upsert_vertex(Vertex(
            id=f"doc:{did}", vtype=VertexType.SUBMISSION_DOCUMENT, name=title, partition_key=pk, effective_date=eff, expiry_date=exp,
            properties={"aliases": aliases, "doc_key": did},
        ))
        n["docs"] += 1
    graph.upsert_edge(Edge(
        id=edge_id(EdgeLabel.SUPERSEDED_BY, "doc:qms_us_qsr", "doc:qms_us_qmsr"), label=EdgeLabel.SUPERSEDED_BY,
        source_id="doc:qms_us_qsr", target_id="doc:qms_us_qmsr", partition_key=pk, effective_date=date(2026, 2, 2),
        source_url="https://www.ecfr.gov/current/title-21/part-820",
    ))

    for key, (jur, pathway, cls, clause, doc_rows) in RULES.items():
        rid = _vid("rule", key)
        graph.upsert_vertex(Vertex(
            id=rid, vtype=VertexType.REGULATORY_RULE, name=f"{JURISDICTIONS[jur]} - {cls} - {pathway}", partition_key=pk,
            effective_date=EFF if jur == "EU_MDR" else date(2015, 1, 1),
            source_url="https://eur-lex.europa.eu/eli/reg/2017/745/oj" if jur == "EU_MDR" else (
                "https://www.ecfr.gov/current/title-21/chapter-I/subchapter-H" if jur == "US_FDA" else "https://www.hsa.gov.sg/medical-devices"),
            properties={"jurisdiction": jur, "pathway": pathway, "risk_class": cls, "clause": clause,
                        "text": f"{jur} {cls} {pathway} {clause}"},
        ))
        graph.upsert_edge(Edge(id=edge_id(EdgeLabel.SATISFIES_JURISDICTION, rid, f"jur:{jur}"), label=EdgeLabel.SATISFIES_JURISDICTION,
                               source_id=rid, target_id=f"jur:{jur}", partition_key=pk, effective_date=date(2010, 1, 1)))
        docs_for_rule = list(doc_rows)
        if jur == "US_FDA":
            docs_for_rule += [("qms_us_qsr", "21 CFR Part 820 (QSR)", ALL), ("qms_us_qmsr", "21 CFR Part 820 (QMSR)", ALL)]
        for did, doc_clause, applies in docs_for_rule:
            dv = graph.get_vertex(f"doc:{did}", "__system__")
            graph.upsert_edge(Edge(
                id=edge_id(EdgeLabel.REQUIRES_DOCUMENT, rid, f"doc:{did}"), label=EdgeLabel.REQUIRES_DOCUMENT, source_id=rid, target_id=f"doc:{did}",
                partition_key=pk, effective_date=dv.effective_date if dv else None, expiry_date=dv.expiry_date if dv else None,
                source_url="https://www.ecfr.gov/current/title-21/part-820" if did.startswith("qms_us") else None,
                properties={"mandatory": True, "clause": doc_clause, "applies_to": applies},
            ))
        n["rules"] += 1

    # Historical rule that must never surface after MDR date of application (temporal + SUPERSEDED_BY demo).
    old = "rule:EU_MDD:class_iib"
    graph.upsert_vertex(Vertex(
        id=old, vtype=VertexType.REGULATORY_RULE, name="European Union (MDD 93/42/EEC) - Class IIb - conformity assessment", partition_key=pk,
        effective_date=date(1998, 6, 14), expiry_date=date(2021, 5, 25),
        properties={"jurisdiction": "EU_MDR", "pathway": "MDD conformity assessment", "risk_class": "Class IIb", "clause": "Directive 93/42/EEC Annex II",
                    "text": "SUPERSEDED Directive 93/42/EEC Class IIb"},
    ))
    graph.upsert_edge(Edge(id=edge_id(EdgeLabel.SUPERSEDED_BY, old, "rule:EU_MDR:class_iib"), label=EdgeLabel.SUPERSEDED_BY,
                           source_id=old, target_id="rule:EU_MDR:class_iib", partition_key=pk, effective_date=EFF))

    live_devices = {c["slug"]: c for c in (device_concepts or [])}
    work = {s: CLASSIFICATION.get(s, {}) for s in live_devices} if device_concepts is not None else dict(CLASSIFICATION)
    for slug, mapping in work.items():
        mapping = dict(mapping)
        fda = live_devices.get(slug)
        if fda is not None:
            rule_for_class = {"1": "US_FDA:class_i", "2": "US_FDA:510k_class_ii", "3": "US_FDA:pma_class_iii"}.get(fda.get("fda_device_class", ""))
            mapping.pop("US_FDA", None)
            if rule_for_class:
                mapping["US_FDA"] = rule_for_class
            graph.upsert_vertex(Vertex(
                id=f"dev:{slug}", vtype=VertexType.DEVICE, name=fda["name"], partition_key=pk, effective_date=date(2010, 1, 1),
                codes={"FDA-product-code": fda["fda_product_code"], "IMDRF": fda.get("imdrf_category", "")}, source_url=fda.get("regulation_url"),
                properties={"slug": slug, "synonyms": fda["synonyms"], "fda_product_code": fda["fda_product_code"], "fda_device_class": fda.get("fda_device_class"),
                            "fda_regulation_number": fda.get("fda_regulation_number"), "k510_total": fda.get("k510_total")},
            ))
        else:
            c = resolver.lookup_code("IMDRF/GMDN", next(d for d in _gmdn() if d["slug"] == slug)["gmdn_code"])
            graph.upsert_vertex(Vertex(
                id=f"dev:{slug}", vtype=VertexType.DEVICE, name=c.name if c else slug, partition_key=pk, effective_date=date(2010, 1, 1),
                codes={"GMDN-illustrative": c.code if c else "", "IMDRF": (c.extra.get("imdrf_category", "") if c else "")},
                properties={"slug": slug, "synonyms": _synonyms(slug)},
            ))
        n["devices"] += 1
        for jur, rkey in mapping.items():
            rid = f"rule:{rkey}"
            rv = graph.get_vertex(rid, "__system__")
            props: dict[str, Any] = {"jurisdiction": jur}
            url = rv.source_url if rv else None
            if fda is not None and jur == "US_FDA":
                props.update(product_code=fda["fda_product_code"], regulation_number=fda.get("fda_regulation_number"), origin="openFDA device classification")
                url = fda.get("regulation_url") or url
            graph.upsert_edge(Edge(
                id=edge_id(EdgeLabel.CLASSIFIED_AS, f"dev:{slug}", rid), label=EdgeLabel.CLASSIFIED_AS, source_id=f"dev:{slug}", target_id=rid,
                partition_key=pk, effective_date=rv.effective_date if rv else None, properties=props, source_url=url,
            ))
        if mapping.get("EU_MDR") == "EU_MDR:class_iib":  # historical MDD classification for as_of dates before MDR application
            graph.upsert_edge(Edge(
                id=edge_id(EdgeLabel.CLASSIFIED_AS, f"dev:{slug}", old), label=EdgeLabel.CLASSIFIED_AS, source_id=f"dev:{slug}", target_id=old,
                partition_key=pk, effective_date=date(1998, 6, 14), expiry_date=date(2021, 5, 25), properties={"jurisdiction": "EU_MDR"},
            ))
    return n


def _gmdn() -> list[dict[str, Any]]:
    import json

    from ontology.semantic_resolver import VOCAB_DIR
    return json.loads((VOCAB_DIR / "imdrf_gmdn.json").read_text(encoding="utf-8"))["concepts"]


def _synonyms(slug: str) -> list[str]:
    return next(d["synonyms"] for d in _gmdn() if d["slug"] == slug)
