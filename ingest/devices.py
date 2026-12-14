"""Device ingestion from FDA public data: openFDA device classification + 510(k) clearances.

Gives each device a real FDA product code, device class (I/II/III), CFR regulation number and 510(k) activity.
EU MDR and Singapore HSA classification are NOT derivable from FDA data: those jurisdictions only resolve for devices with a curated
mapping (knowledge_graph/seed/regulatory.py) and otherwise fail closed (MISSING_GRAPH_PATH).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ingest.clinical import slugify
from ingest.http import HttpClient, SourceUnavailable

CLASSIFICATION = "https://api.fda.gov/device/classification.json"
K510 = "https://api.fda.gov/device/510k.json"
CFR_URL = "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfcfr/CFRSearch.cfm?fr="

# (slug, openFDA device_name search phrase, display name, synonyms)
DEFAULT_DEVICES: list[tuple[str, str, str, list[str]]] = [
    ("pulse_oximeter", "Oximeter", "Pulse oximeter", ["pulse oximeter", "pulse oximetry", "spo2 monitor", "finger pulse oximeter"]),
    ("infusion_pump", "Pump, Infusion", "Infusion pump", ["infusion pump", "volumetric infusion pump", "iv pump"]),
    ("n95_respirator", "Respirator, Surgical", "Surgical respirator (N95)", ["n95", "n95 respirator", "surgical respirator", "filtering facepiece respirator"]),
    ("nitrile_gloves", "Polymer Patient Examination Glove", "Nitrile examination gloves", ["nitrile gloves", "examination gloves", "exam gloves", "nitrile examination gloves"]),
    ("glucose_monitor", "System, Test, Blood Glucose, Over The Counter", "Blood glucose monitoring system", ["blood glucose monitor", "glucometer", "glucose meter", "glucose monitor", "glucose monitoring system"]),
    ("blood_pressure_monitor", "System, Measurement, Blood-Pressure, Non-Invasive", "Blood pressure monitor", ["blood pressure monitor", "bp monitor", "sphygmomanometer"]),
    ("clinical_thermometer", "Thermometer, Electronic, Clinical", "Clinical thermometer", ["thermometer", "clinical thermometer", "digital thermometer"]),
    ("hypodermic_syringe", "Syringe, Piston", "Piston syringe", ["syringe", "piston syringe", "hypodermic syringe"]),
    ("surgical_mask", "Mask, Surgical", "Surgical face mask", ["surgical mask", "face mask", "medical mask"]),
]


def pick_classification(rows: list[dict[str, Any]], phrase: str) -> dict[str, Any] | None:
    ph = phrase.lower()
    valid = [r for r in rows if r.get("regulation_number") not in (None, "", "N/A", "0")]
    exact = [r for r in valid if r.get("device_name", "").lower() == ph]
    if exact:
        return exact[0]
    pool = [r for r in valid if ph in r.get("device_name", "").lower()] or valid
    # shortest matching name is the least qualified ("Oximeter" over "Oximeter, Reprocessed")
    return min(pool, key=lambda r: (len(r.get("device_name", "")), r.get("product_code", ""))) if pool else None


def ingest_devices(client: HttpClient, devices=DEFAULT_DEVICES, *, api_key: str = "", log=print) -> dict[str, Any]:
    concepts: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for slug, phrase, display, synonyms in devices:
        try:
            params: dict[str, Any] = {"search": f'device_name:"{phrase}"', "limit": 50}
            if api_key:
                params["api_key"] = api_key
            data = client.get_json(CLASSIFICATION, params)
            row = pick_classification((data or {}).get("results", []), phrase)
            if row is None:
                skipped.append({"device": slug, "reason": "no FDA classification match"})
                continue
            kparams: dict[str, Any] = {"search": f'product_code:"{row["product_code"]}"', "limit": 1, "sort": "decision_date:desc"}
            if api_key:
                kparams["api_key"] = api_key
            k = client.get_json(K510, kparams) or {}
            total = (k.get("meta", {}).get("results", {}) or {}).get("total", 0)
            latest = (k.get("results") or [{}])[0]
        except SourceUnavailable as exc:
            skipped.append({"device": slug, "reason": f"source unavailable: {exc}"})
            continue
        concepts.append({
            "slug": slug, "gmdn_code": f"FDA-{row['product_code']}", "name": display, "synonyms": synonyms,
            "imdrf_category": row.get("medical_specialty_description", ""), "device_kind": "device",
            "fda_product_code": row["product_code"], "fda_device_class": str(row.get("device_class", "")), "fda_regulation_number": row.get("regulation_number", ""),
            "fda_device_name": row.get("device_name", ""), "k510_total": total, "k510_latest": latest.get("k_number"),
            "regulation_url": CFR_URL + str(row.get("regulation_number", "")),
        })
        log(f"  {slug:<24} product code {row['product_code']}  class {row.get('device_class')}  21 CFR {row.get('regulation_number')}  510(k)s: {total}")
    return {"concepts": concepts, "skipped": skipped}


def write_devices_vocab(path: Path, result: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"vocabulary": "FDA device classification (ingested)", "publisher": "US FDA / openFDA",
                                "source": "https://open.fda.gov/apis/device/", "concepts": result["concepts"]}, indent=1), encoding="utf-8")


def verify_510k(client: HttpClient, k_number: str, supplier_name: str, product_code: str | None, *, api_key: str = "") -> dict[str, Any]:
    """Check a claimed 510(k) clearance against the FDA database."""
    import difflib
    import re

    kn = k_number.strip().upper()
    if not re.fullmatch(r"K\d{6}", kn):
        return {"status": "invalid_format", "detail": f"'{k_number}' is not a 510(k) number (expected K######)"}
    params: dict[str, Any] = {"search": f'k_number:"{kn}"', "limit": 1}
    if api_key:
        params["api_key"] = api_key
    try:
        data = client.get_json(K510, params)
    except SourceUnavailable as exc:
        return {"status": "unavailable", "detail": f"openFDA unreachable: {exc}"}
    if not data or not data.get("results"):
        return {"status": "not_found", "detail": f"{kn} not found in the FDA 510(k) database"}
    r = data["results"][0]
    norm = lambda s: re.sub(r"[^a-z0-9 ]", "", s.lower()).replace(" inc", "").replace(" ltd", "").replace(" co", "").strip()  # noqa: E731
    ratio = difflib.SequenceMatcher(None, norm(supplier_name), norm(r.get("applicant", ""))).ratio()
    problems = []
    if not str(r.get("decision_description", "")).lower().startswith("substantially equivalent"):
        problems.append(f"decision is '{r.get('decision_description')}'")
    if ratio < 0.6:
        problems.append(f"applicant '{r.get('applicant')}' does not match supplier '{supplier_name}'")
    if product_code and r.get("product_code") != product_code:
        problems.append(f"product code {r.get('product_code')} != expected {product_code}")
    return {"status": "mismatch" if problems else "verified", "detail": "; ".join(problems) or f"{kn}: {r.get('applicant')} - {r.get('device_name')} ({r.get('decision_date')})",
            "applicant": r.get("applicant"), "decision_date": r.get("decision_date"), "product_code": r.get("product_code"), "source": f"{K510}?search=k_number:{kn}"}
