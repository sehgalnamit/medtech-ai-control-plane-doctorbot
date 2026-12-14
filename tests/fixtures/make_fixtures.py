"""Regenerate tests/fixtures/real_samples.json from the ingestion HTTP cache (run `python -m ingest.run` first).

Keeps a few REAL public API responses (warfarin, aspirin, metformin, pulse-oximeter device data), trimmed for size, so ingestion tests run
offline against real response shapes.   python tests/fixtures/make_fixtures.py
"""
from __future__ import annotations

import json
from pathlib import Path

CACHE = Path("data/cache")
OUT = Path(__file__).parent / "real_samples.json"
KEEP_RX = {"11289", "1191", "6809"}
KEEP_NAMES = {"warfarin", "aspirin", "metformin"}


def trim(obj, limit=1200):
    if isinstance(obj, str):
        return obj[:limit]
    if isinstance(obj, list):
        return [trim(x, limit) for x in obj][:12]
    if isinstance(obj, dict):
        return {k: trim(v, limit) for k, v in obj.items()}
    return obj


LABEL_KEYS = {"boxed_warning", "contraindications", "dosage_and_administration", "do_not_use", "directions", "drug_interactions", "set_id", "version", "effective_time", "id", "openfda"}


def slim_label(r: dict) -> dict:
    return {k: v for k, v in r.items() if k in LABEL_KEYS}


def main() -> None:
    entries = []
    for f in CACHE.glob("*.json"):
        e = json.loads(f.read_text(encoding="utf-8"))
        url, params, body = e["url"], e.get("params") or {}, e["body"]
        blob = (url + json.dumps(params)).lower()
        keep = False
        if "rxnav" in url:
            keep = any(f"/rxcui/{r}/" in url for r in KEEP_RX) or str(params.get("rxcui")) in KEEP_RX or str(params.get("name", "")).lower() in KEEP_NAMES
        elif "api.fda.gov/drug/label" in url:
            keep = any(n.upper() in json.dumps(params) for n in KEEP_NAMES)
        elif "api.fda.gov/device" in url:
            keep = ("Oximeter" in json.dumps(params) or "DQA" in json.dumps(params) or "K262876" in json.dumps(params))
        if keep and body:
            data = json.loads(body)
            if "results" in data:
                data["results"] = data["results"][:1 if "api.fda.gov/drug" in url else 12]
                if "api.fda.gov/drug" in url:
                    data["results"] = [slim_label(r) for r in data["results"]]
            entries.append({"url": url, "params": params, "body": trim(data)})
        _ = blob
    OUT.write_text(json.dumps(entries, indent=1), encoding="utf-8")
    print(f"{len(entries)} fixtures -> {OUT} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
