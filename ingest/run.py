"""One-command real-data build:  python -m ingest.run [--drugs a,b] [--ddinter-dir DIR] [--hts-file FILE] [--skip-ddi] [--refresh]

Populates the SQLite graph (GRAPH_DB_PATH, default <DATA_DIR>/graph.sqlite) and writes ontology vocabularies to <DATA_DIR>/ontology/.
Safe to re-run (idempotent upserts; HTTP responses are cached under <DATA_DIR>/cache).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable

from connectors.duties import import_hts_file
from ingest.clinical import DEFAULT_DRUGS, apply_curated_rules, ingest_clinical, seed_reference_vocab, write_rxnorm_vocab
from ingest.ddi import LICENCE as DDI_LICENCE
from ingest.ddi import SOURCE_URL as DDI_URL
from ingest.ddi import build_name_index, ingest_ddi, load_rows
from ingest.interactions import CsvInteractionSource, ingest_interactions
from ingest.devices import DEFAULT_DEVICES, ingest_devices, write_devices_vocab
from ingest.http import HttpClient
from ingest.provenance import Provenance
from knowledge_graph.seed.regulatory import seed_regulatory
from knowledge_graph.sqlite_graph_engine import SQLiteGraphEngine
from core.settings import Settings, load_settings
from ontology.semantic_resolver import SemanticResolver


def ontology_paths(settings: Settings) -> tuple[Path, Path]:
    return settings.ontology_paths()


def graph_db_path(settings: Settings) -> Path:
    return settings.graph_path()


def run_ingestion(settings: Settings, *, drugs: list[str] | None = None, ddinter_dir: Path | None = None, hts_file: Path | None = None,
                  skip_ddi: bool = False, refresh: bool = False, client: HttpClient | None = None, graph: SQLiteGraphEngine | None = None,
                  interaction_csv: Path | None = None, interaction_name: str = "Licensed interaction feed", interaction_licence: str = "",
                  interaction_commercial_ok: bool | None = None, with_ddinter: bool = False,
                  log: Callable[[str], None] = print) -> dict[str, Any]:
    drugs = drugs or DEFAULT_DRUGS
    client = client or HttpClient(settings.data_path("cache"), refresh=refresh)
    prov = Provenance(settings.data_path("provenance.json"))
    graph = graph or SQLiteGraphEngine(graph_db_path(settings))
    report: dict[str, Any] = {"db": str(graph.path)}

    log(f"[1/5] Clinical: RxNorm/RxClass + openFDA labels for {len(drugs)} drugs")
    clin = ingest_clinical(graph, client, drugs, api_key=settings.openfda_api_key, log=log)
    rx_path, dev_path = ontology_paths(settings)
    write_rxnorm_vocab(rx_path, clin)
    vocab = seed_reference_vocab(graph)
    prov.record("rxnorm", name="RxNorm / RxClass (NLM)", url="https://rxnav.nlm.nih.gov/", licence="Free; UMLS/RxNorm terms of service (attribution)",
                records=len(clin["concepts"]), commercial_use_ok=True, notes="Ingredient RxCUIs, brands, ATC level 1-4 classes")
    prov.record("openfda_labels", name="openFDA drug labels (SPL)", url="https://open.fda.gov/apis/drug/label/", licence="Public domain (CC0); not for clinical decisions per openFDA disclaimer",
                records=clin["sections"], commercial_use_ok=True, notes="Text truncated for prompts; full length recorded on each section")
    report["clinical"] = {"drugs_ingested": len(clin["concepts"]), "sections": clin["sections"], "skipped": clin["skipped"], **vocab}

    log("[2/5] Curated structured rules (dosing bands, contraindications, lab thresholds) on ingested drugs")
    report["curated_rules"] = apply_curated_rules(graph)
    prov.record("curated_rules", name="Curated clinical rules (this repo)", url="connectors/data/curated_clinical_rules.yaml",
                licence="Project-authored, derived from cited label sections", records=sum(report["curated_rules"].values()), commercial_use_ok=None,
                notes="Must be verified by a clinician against the current label")

    log("[3/5] Interactions: " + ("licensed feed" + (" + DDInter" if with_ddinter else "") if interaction_csv else "DDInter (severity-tiered, NON-COMMERCIAL licence)"))
    name_index = build_name_index(graph, clin["concepts"])
    use_ddinter = not skip_ddi and (interaction_csv is None or with_ddinter)
    if not use_ddinter:
        report["ddi"] = {"skipped": True}
        prov.record("ddinter", name="DDInter", url=DDI_URL, licence=DDI_LICENCE, records=0, commercial_use_ok=False, status="skipped",
                    notes=("Replaced by the licensed interaction feed" if interaction_csv else "Skipped: no interaction severity available; interaction checks will return no graph path"))
    else:
        ddi_client = None if ddinter_dir is not None else HttpClient(settings.data_path("cache"), timeout=300, refresh=refresh)  # the DDInter host is slow
        rows, errors = load_rows(ddi_client, ddinter_dir, log=log)
        if rows:
            res = ingest_ddi(graph, rows, name_index)
            report["ddi"] = {**res, "source_rows": len(rows), "errors": errors}
            prov.record("ddinter", name="DDInter", url=DDI_URL, licence=DDI_LICENCE, records=res["pairs"], commercial_use_ok=False,
                        notes="Non-commercial only. Open export has severity but no mechanism text.")
        else:
            report["ddi"] = {"pairs": 0, "errors": errors or ["no DDInter rows loaded (use --ddinter-dir with files downloaded in a browser/curl)"]}
            prov.record("ddinter", name="DDInter", url=DDI_URL, licence=DDI_LICENCE, records=0, commercial_use_ok=False, status="unavailable", notes="; ".join(errors)[:300])
        log(f"  DDInter interaction pairs stored: {report['ddi'].get('pairs', 0)}")
    if interaction_csv is not None:
        src = CsvInteractionSource.from_file(interaction_csv, name=interaction_name, licence=interaction_licence or "Licensed (user-supplied)",
                                             commercial_use_ok=interaction_commercial_ok)
        res = ingest_interactions(graph, src.records(), name_index, origin=src.name, licence=src.licence, source_url=src.url or None)
        report["licensed_interactions"] = {**res, "name": src.name, "row_errors": src.errors[:20]}
        prov.record("interactions_licensed", name=src.name, url=src.url or "user-supplied file", licence=src.licence, records=res["pairs"],
                    commercial_use_ok=src.commercial_use_ok, notes=f"{len(src.errors)} row error(s); {res['unmatched']} pair(s) not matched to ingested drugs")
        log(f"  licensed feed '{src.name}': {res['pairs']} pairs stored, {res['unmatched']} unmatched, {len(src.errors)} row errors")

    log("[4/5] Devices: FDA classification + 510(k) (openFDA) and curated regulatory rules")
    dev = ingest_devices(client, DEFAULT_DEVICES, api_key=settings.openfda_api_key, log=log)
    write_devices_vocab(dev_path, dev)
    reg = seed_regulatory(graph, SemanticResolver(rxnorm_path=rx_path, devices_path=dev_path), device_concepts=dev["concepts"])
    prov.record("openfda_devices", name="openFDA device classification + 510(k)", url="https://open.fda.gov/apis/device/", licence="Public domain (CC0)",
                records=len(dev["concepts"]), commercial_use_ok=True, notes="US class/regulation/product code only")
    prov.record("curated_regulatory", name="Curated EU MDR / SG HSA / FDA checklists (this repo)", url="knowledge_graph/seed/regulatory.py",
                licence="Project-authored summaries of public regulations", records=reg["rules"], commercial_use_ok=None,
                notes="Simplified; EU/SG classification exists only for a handful of devices; verify against current regulation text")
    report["devices"] = {"ingested": len(dev["concepts"]), "skipped": dev["skipped"], **reg}

    log("[5/5] Duties")
    duties_csv = settings.data_path("duties.csv")
    if hts_file:
        n = import_hts_file(hts_file, duties_csv)
        report["duties"] = {"hts_rows": n}
        prov.record("usitc_hts", name="USITC Harmonized Tariff Schedule", url="https://hts.usitc.gov/", licence="US government work (public domain)",
                    records=n, commercial_use_ok=True, notes="User-supplied export (the site blocks scripted access)")
    else:
        report["duties"] = {"note": "No HTS file supplied: using curated, UNVERIFIED rates (quotes needing them will ESCALATE). Download an HTS JSON export and pass --hts-file."}
        prov.record("usitc_hts", name="USITC Harmonized Tariff Schedule", url="https://hts.usitc.gov/", licence="US government work", records=0,
                    commercial_use_ok=True, status="not_loaded", notes="hts.usitc.gov blocks scripted access; supply --hts-file")

    graph.set_meta("last_ingest", {"report": report})
    graph.set_meta("stats", graph.stats())
    report["graph"] = graph.stats()
    report["http"] = {"requests": client.requests_made, "cache_hits": client.cache_hits}
    report["non_commercial_sources"] = prov.non_commercial_sources()
    log("Done. " + json.dumps({k: report[k] for k in ("graph", "http", "non_commercial_sources")}))
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--drugs", help="comma-separated ingredient names (default: built-in list of ~50)")
    ap.add_argument("--drugs-file", type=Path)
    ap.add_argument("--ddinter-dir", type=Path, help="directory with ddinter_downloads_code_*.csv (otherwise downloaded)")
    ap.add_argument("--hts-file", type=Path, help="USITC HTS JSON export")
    ap.add_argument("--skip-ddi", action="store_true")
    ap.add_argument("--interaction-csv", type=Path, help="licensed interaction feed (CSV: drug_a,drug_b,severity[,mechanism,management,confidence,evidence_url])")
    ap.add_argument("--interaction-name", default="Licensed interaction feed")
    ap.add_argument("--interaction-licence", default="", help="licence text recorded in provenance")
    ap.add_argument("--interaction-commercial-ok", action="store_true", help="YOUR attestation that the feed licence permits commercial use")
    ap.add_argument("--with-ddinter", action="store_true", help="also load DDInter when a licensed feed is given (licensed rows win on conflicts)")
    ap.add_argument("--refresh", action="store_true", help="ignore the HTTP cache")
    args = ap.parse_args(argv)
    s = load_settings()
    drugs = [d.strip() for d in args.drugs.split(",")] if args.drugs else (
        [ln.strip() for ln in args.drugs_file.read_text().splitlines() if ln.strip()] if args.drugs_file else None)
    run_ingestion(s, drugs=drugs, ddinter_dir=args.ddinter_dir, hts_file=args.hts_file, skip_ddi=args.skip_ddi, refresh=args.refresh,
                  interaction_csv=args.interaction_csv, interaction_name=args.interaction_name, interaction_licence=args.interaction_licence,
                  interaction_commercial_ok=True if args.interaction_commercial_ok else None, with_ddinter=args.with_ddinter)
    return 0


if __name__ == "__main__":
    sys.exit(main())
