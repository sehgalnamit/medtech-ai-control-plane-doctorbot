"""Clinical ingestion: RxNorm / RxClass (NLM) + openFDA drug labels (SPL) -> graph + ontology vocabulary file.

* RxNorm / RxClass: ingredient RxCUI, brand names, ATC class (levels 1-4), dose forms. Free, no key.
* openFDA drug/label: current SPL label text for boxed warning, contraindications, dosage, interactions;
  effective date and a DailyMed source URL. Public domain. (Label text is truncated for prompts; the full text is kept.)
Severity-tiered interactions are NOT in these sources - see ingest/ddi.py.
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from ingest.http import HttpClient, SourceUnavailable
from knowledge_graph.base import GraphStore
from knowledge_graph.schema import GLOBAL_CLINICAL, Edge, EdgeLabel, Vertex, VertexType, edge_id
from ontology.semantic_resolver import VOCAB_DIR

RXNAV = "https://rxnav.nlm.nih.gov/REST"
OPENFDA_LABEL = "https://api.fda.gov/drug/label.json"
DAILYMED = "https://dailymed.nlm.nih.gov/dailymed/lookup.cfm?setid="
CURATED_RULES = Path(__file__).resolve().parent.parent / "connectors" / "data" / "curated_clinical_rules.yaml"

DEFAULT_DRUGS = [
    "warfarin", "aspirin", "metformin", "lisinopril", "spironolactone", "ibuprofen", "amoxicillin", "simvastatin", "clarithromycin",
    "acetaminophen", "apixaban", "methotrexate", "atorvastatin", "amlodipine", "metoprolol", "losartan", "omeprazole", "levothyroxine",
    "gabapentin", "sertraline", "furosemide", "hydrochlorothiazide", "prednisone", "clopidogrel", "rivaroxaban", "digoxin", "amiodarone",
    "azithromycin", "ciprofloxacin", "fluconazole", "naproxen", "diclofenac", "tramadol", "carbamazepine", "phenytoin", "lithium",
    "allopurinol", "colchicine", "insulin glargine", "glipizide", "sitagliptin", "empagliflozin", "potassium chloride", "trimethoprim",
    "sulfamethoxazole", "doxycycline", "cyclosporine", "tacrolimus", "verapamil", "diltiazem",
]

# (openFDA field(s) in priority order) per section type; OTC labels use different headings.
SECTION_FIELDS = {
    "boxed_warning": (["boxed_warning"], "Boxed Warning"),
    "contraindications": (["contraindications", "do_not_use"], "Contraindications"),
    "dosage": (["dosage_and_administration", "directions"], "Dosage and Administration"),
}
TEXT_LIMITS = {"boxed_warning": 700, "contraindications": 900, "dosage": 700}


def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def clean_text(parts: list[str] | str, limit: int) -> tuple[str, int]:
    text = " ".join(parts) if isinstance(parts, list) else parts
    text = re.sub(r"\s+", " ", text).strip()
    full = len(text)
    if full > limit:
        cut = text[:limit].rsplit(" ", 1)[0]
        text = cut + " ... [truncated; see source label]"
    return text, full


def parse_label_date(s: str) -> date | None:
    try:
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except (ValueError, TypeError):
        return None


# ----------------------------------------------------------------------------- RxNorm
def resolve_rxnorm(client: HttpClient, name: str) -> dict[str, Any] | None:
    """Ingredient (tty IN) for `name`. Exact search first, then normalised; salt forms (PIN) map to their base ingredient."""
    cands: list[str] = []
    for mode in (0, 1):
        cands += (client.get_json(f"{RXNAV}/rxcui.json", {"name": name, "search": mode}) or {}).get("idGroup", {}).get("rxnormId") or []
        if cands:
            break
    if not cands:
        found = ((client.get_json(f"{RXNAV}/approximateTerm.json", {"term": name, "maxEntries": 3}) or {}).get("approximateGroup", {}).get("candidate")) or []
        cands = [c["rxcui"] for c in found if c.get("source") in ("RXNORM", "GS")][:1]
    rxcui, props = None, {}
    for cid in dict.fromkeys(cands):
        p = (client.get_json(f"{RXNAV}/rxcui/{cid}/properties.json") or {}).get("properties") or {}
        if p.get("tty") == "IN":
            rxcui, props = cid, p
            break
        if p.get("tty") == "PIN":
            groups = (client.get_json(f"{RXNAV}/rxcui/{cid}/related.json", {"tty": "IN"}) or {}).get("relatedGroup", {}).get("conceptGroup") or []
            ins = [x for g in groups for x in g.get("conceptProperties", [])]
            if len(ins) == 1:
                rxcui, props = ins[0]["rxcui"], ins[0]
                break
    if rxcui is None:
        return None
    def related(tty: str) -> list[str]:
        groups = (client.get_json(f"{RXNAV}/rxcui/{rxcui}/related.json", {"tty": tty}) or {}).get("relatedGroup", {}).get("conceptGroup") or []
        return [p["name"] for g in groups for p in g.get("conceptProperties", [])]
    classes = (client.get_json(f"{RXNAV}/rxclass/class/byRxcui.json", {"rxcui": rxcui, "relaSource": "ATC"}) or {}).get("rxclassDrugInfoList", {}).get("rxclassDrugInfo") or []
    atc = next((c["rxclassMinConceptItem"] for c in classes if c["rxclassMinConceptItem"].get("classType") in ("ATC1-4", "ATC4")), None)
    return {
        "rxcui": rxcui, "name": props["name"].lower(), "brands": sorted(set(related("BN")))[:8], "dose_forms": sorted(set(related("DF")))[:8],
        "atc": {"id": atc["classId"], "name": atc["className"]} if atc else None,
    }


# ----------------------------------------------------------------------------- openFDA label
def fetch_label(client: HttpClient, name: str, api_key: str = "") -> dict[str, Any] | None:
    """Latest single-ingredient label for `name` that has the sections we need."""
    base: dict[str, Any] = {"limit": 40, "sort": "effective_time:desc"}
    if api_key:
        base["api_key"] = api_key
    results: list[dict[str, Any]] = []
    for query in (f'openfda.generic_name.exact:"{name.upper()}"', f'openfda.generic_name:"{name}"'):
        data = client.get_json(OPENFDA_LABEL, {"search": query, **base})
        results = (data or {}).get("results", [])
        if results:
            break
    best: tuple[int, dict[str, Any]] | None = None
    for r in results:
        o = r.get("openfda", {})
        subs = [s.lower() for s in o.get("substance_name", [])]
        if len(subs) != 1 or name.split()[0].lower() not in subs[0]:
            continue
        rx = "PRESCRIPTION" in " ".join(o.get("product_type", [])).upper()
        has = sum(1 for _, (fields, _) in SECTION_FIELDS.items() if any(r.get(f) for f in fields))
        if has < 2:
            continue
        score = (2 if rx else 0) * 10 + has  # prefer prescription labels, then completeness; list is already newest-first
        if best is None or score > best[0]:
            best = (score, r)
    return best[1] if best else None


def label_sections(label: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for stype, (fields, title) in SECTION_FIELDS.items():
        raw = next((label[f] for f in fields if label.get(f)), None)
        if raw:
            text, full = clean_text(raw, TEXT_LIMITS[stype])
            out[stype] = {"title": title, "text": text, "full_chars": full}
    inter = label.get("drug_interactions")
    if inter:
        text, full = clean_text(inter, 700)
        out["drug_interactions"] = {"title": "Drug Interactions", "text": text, "full_chars": full}
    return out


# ----------------------------------------------------------------------------- ingestion
def ingest_clinical(graph: GraphStore, client: HttpClient, drugs: list[str], *, api_key: str = "", log=print) -> dict[str, Any]:
    concepts: list[dict[str, Any]] = []
    classes: dict[str, str] = {}
    skipped: list[dict[str, str]] = []
    n_sections = 0
    for name in drugs:
        try:
            rx = resolve_rxnorm(client, name)
            if rx is None:
                skipped.append({"drug": name, "reason": "no RxNorm ingredient (IN) match"})
                continue
            label = fetch_label(client, rx["name"], api_key)
        except SourceUnavailable as exc:
            skipped.append({"drug": name, "reason": f"source unavailable: {exc}"})
            continue
        if label is None:
            skipped.append({"drug": name, "reason": "no usable openFDA label"})
            continue
        slug = slugify(rx["name"])
        o = label.get("openfda", {})
        eff = parse_label_date(label.get("effective_time", ""))
        set_id, version = label.get("set_id", ""), int(label.get("version", "1") or 1)
        url = DAILYMED + set_id
        sections = label_sections(label)
        boxed = "boxed_warning" in sections
        monograph_id = f"SPL-{set_id}-v{version}"
        classes_id = rx["atc"]["id"] if rx["atc"] else None
        if classes_id:
            classes[classes_id] = rx["atc"]["name"]
            graph.upsert_vertex(Vertex(id=f"class:{classes_id}", vtype=VertexType.PHARMACOLOGIC_CLASS, name=rx["atc"]["name"], partition_key=GLOBAL_CLINICAL,
                                       codes={"ATC4": classes_id}, source_url="https://rxnav.nlm.nih.gov/RxClassIntro.html", effective_date=date(2020, 1, 1)))
        routes = [r.lower() for r in o.get("route", [])]
        graph.upsert_vertex(Vertex(id=f"ing:{slug}", vtype=VertexType.INGREDIENT, name=rx["name"], partition_key=GLOBAL_CLINICAL,
                                   codes={"RxCUI": rx["rxcui"], **({"ATC": classes_id} if classes_id else {})},
                                   properties={"synonyms": [], "hazardous": False, "monograph_ids": [monograph_id], "label_set_id": set_id},
                                   source_url=url, effective_date=date(2020, 1, 1)))
        graph.upsert_vertex(Vertex(id=f"drug:{slug}", vtype=VertexType.DRUG, name=rx["name"], partition_key=GLOBAL_CLINICAL, codes={"RxCUI": rx["rxcui"]},
                                   properties={"routes": routes, "dose_forms": rx["dose_forms"], "strengths": [], "boxed_warning": boxed, "hazardous": False,
                                               "brands": rx["brands"], "kind": "generic"}, source_url=url, effective_date=date(2020, 1, 1)))
        graph.upsert_edge(Edge(id=edge_id(EdgeLabel.HAS_INGREDIENT, f"drug:{slug}", f"ing:{slug}"), label=EdgeLabel.HAS_INGREDIENT,
                               source_id=f"drug:{slug}", target_id=f"ing:{slug}", partition_key=GLOBAL_CLINICAL, source_url=url, effective_date=date(2020, 1, 1)))
        if classes_id:
            graph.upsert_edge(Edge(id=edge_id(EdgeLabel.BELONGS_TO_CLASS, f"ing:{slug}", f"class:{classes_id}"), label=EdgeLabel.BELONGS_TO_CLASS,
                                   source_id=f"ing:{slug}", target_id=f"class:{classes_id}", partition_key=GLOBAL_CLINICAL,
                                   source_url="https://rxnav.nlm.nih.gov/RxClassIntro.html", effective_date=date(2020, 1, 1)))
        for brand in rx["brands"]:
            bid = f"drug:{slugify(brand)}"
            graph.upsert_vertex(Vertex(id=bid, vtype=VertexType.DRUG, name=brand, partition_key=GLOBAL_CLINICAL, codes={"RxCUI": rx["rxcui"]},
                                       properties={"routes": routes, "dose_forms": rx["dose_forms"], "kind": "brand", "generic": rx["name"]},
                                       source_url=url, effective_date=date(2020, 1, 1)))
            graph.upsert_edge(Edge(id=edge_id(EdgeLabel.HAS_INGREDIENT, bid, f"ing:{slug}"), label=EdgeLabel.HAS_INGREDIENT, source_id=bid,
                                   target_id=f"ing:{slug}", partition_key=GLOBAL_CLINICAL, source_url=url, effective_date=date(2020, 1, 1)))
        for stype, sec in sections.items():
            vid = f"mono:{slug}:{stype}:v{version}"
            graph.upsert_vertex(Vertex(
                id=vid, vtype=VertexType.MONOGRAPH_SECTION, name=f"{rx['name']} - {sec['title']} (SPL v{version})", partition_key=GLOBAL_CLINICAL,
                source_url=url, effective_date=eff, properties={"text": sec["text"], "section_type": stype, "title": sec["title"], "monograph_id": monograph_id,
                                                               "version": version, "rule": None, "drug": slug, "full_chars": sec["full_chars"], "origin": "openFDA SPL"}))
            graph.upsert_edge(Edge(id=edge_id(EdgeLabel.HAS_SECTION, f"ing:{slug}", vid), label=EdgeLabel.HAS_SECTION, source_id=f"ing:{slug}",
                                   target_id=vid, partition_key=GLOBAL_CLINICAL, source_url=url, effective_date=eff))
            n_sections += 1
        concepts.append({
            "rxcui": rx["rxcui"], "name": rx["name"], "slug": slug, "synonyms": [], "brands": rx["brands"], "atc": classes_id or "",
            "class": classes_id or "", "routes": routes, "dose_forms": rx["dose_forms"], "strengths": [], "boxed_warning": boxed, "hazardous": False,
        })
        log(f"  {name:<22} RxCUI {rx['rxcui']:<8} label {eff} {set_id[:8]}  sections={','.join(sections)}")
    return {"concepts": concepts, "classes": [{"slug": k, "name": v, "atc4": k} for k, v in classes.items()], "skipped": skipped, "sections": n_sections}


def write_rxnorm_vocab(path: Path, result: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "vocabulary": "RxNorm (ingested)", "publisher": "US National Library of Medicine", "source": "https://rxnav.nlm.nih.gov/",
        "classes": result["classes"], "concepts": result["concepts"],
    }, indent=1), encoding="utf-8")


# ----------------------------------------------------------------------------- vocab + curated rules
def seed_reference_vocab(graph: GraphStore) -> dict[str, int]:
    """ICD-10/SNOMED conditions and LOINC labs from the bundled (real-code) vocabulary subsets."""
    icd = json.loads((VOCAB_DIR / "icd10.json").read_text(encoding="utf-8"))
    loinc = json.loads((VOCAB_DIR / "loinc.json").read_text(encoding="utf-8"))
    eff = date(2020, 1, 1)
    for d in icd["concepts"]:
        codes = {"ICD-10": d["code"], "SNOMED CT": d["snomed"], **({"ICD-11": d["icd11"]} if d.get("icd11") else {})}
        graph.upsert_vertex(Vertex(id=f"cond:{d['code']}", vtype=VertexType.CONDITION, name=d["name"], partition_key=GLOBAL_CLINICAL, codes=codes,
                                   properties={"synonyms": d["synonyms"]}, source_url="https://icd.who.int/", effective_date=eff))
    for d in loinc["concepts"]:
        graph.upsert_vertex(Vertex(id=f"lab:{d['code']}", vtype=VertexType.LAB_BIOMARKER, name=d["short"], partition_key=GLOBAL_CLINICAL, codes={"LOINC": d["code"]},
                                   properties={"unit": d["unit"], "long_name": d["name"], "synonyms": d["synonyms"]}, source_url="https://loinc.org/", effective_date=eff))
    return {"conditions": len(icd["concepts"]), "labs": len(loinc["concepts"])}


def apply_curated_rules(graph: GraphStore, rules_path: Path = CURATED_RULES) -> dict[str, int]:
    cfg = yaml.safe_load(rules_path.read_text(encoding="utf-8"))
    n = {"dosing_rules": 0, "contraindications": 0, "thresholds": 0}
    for slug, spec in cfg.get("dosing_rules", {}).items():
        for v in [x for x in graph.vertices() if x.properties.get("drug") == slug and x.properties.get("section_type") == "dosage"]:
            graph.upsert_vertex(v.model_copy(update={"properties": {**v.properties, "rule": spec["rule"], "rule_source": spec["source"], "rule_origin": "curated"}}))
            n["dosing_rules"] += 1
    for c in cfg.get("contraindications", []):
        src, dst = f"ing:{c['drug']}", f"cond:{c['condition']}"
        ing = graph.get_vertex(src, "__system__")
        if ing is None or graph.get_vertex(dst, "__system__") is None:
            continue
        graph.upsert_edge(Edge(id=edge_id(EdgeLabel.CONTRAINDICATED_FOR, src, dst), label=EdgeLabel.CONTRAINDICATED_FOR, source_id=src, target_id=dst,
                               partition_key=GLOBAL_CLINICAL, source_url=ing.source_url, effective_date=date(2020, 1, 1),
                               properties={"note": c["note"], "origin": "curated"}))
        n["contraindications"] += 1
    for t in cfg.get("biomarker_thresholds", []):
        src, dst = f"ing:{t['drug']}", f"lab:{t['loinc']}"
        ing = graph.get_vertex(src, "__system__")
        if ing is None or graph.get_vertex(dst, "__system__") is None:
            continue
        graph.upsert_edge(Edge(id=edge_id(EdgeLabel.REQUIRES_BIOMARKER_THRESHOLD, src, dst), label=EdgeLabel.REQUIRES_BIOMARKER_THRESHOLD,
                               source_id=src, target_id=dst, partition_key=GLOBAL_CLINICAL, source_url=ing.source_url, effective_date=date(2020, 1, 1),
                               properties={**{k: t[k] for k in ("comparator", "threshold", "unit", "action", "required_for_dosing")}, "origin": "curated"}))
        n["thresholds"] += 1
    return n
