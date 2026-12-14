# Real data and working workflows

`DATA_MODE=live` turns the demo into a working system on **real public data** with persisted workflows. This page says exactly what is real,
what is curated, and what you must still supply.

## What is real, curated, or yours

```mermaid
flowchart LR
    subgraph REAL["Real public sources (python -m ingest.run)"]
        RX["RxNorm / RxClass<br/>ingredients, brands, ATC"]:::real
        FDA["openFDA drug labels (SPL)<br/>boxed warning, contraindications,<br/>dosage, effective date, DailyMed link"]:::real
        DDI["DDInter<br/>Major / Moderate / Mild<br/>NON-COMMERCIAL licence"]:::warn
        DEV["openFDA device classification + 510(k)<br/>class, 21 CFR number, product code"]:::real
    end
    subgraph CUR["Curated in this repo (clinician / RA must verify)"]
        RULES["Dosing bands, contraindication to ICD-10,<br/>lab thresholds"]:::cur
        REG["EU MDR / SG HSA / FDA checklists<br/>(summaries of public regulations)"]:::cur
        DUTY["Duty rates (UNVERIFIED by default)"]:::cur
    end
    subgraph YOURS["Supplied by you"]
        CAT["Supplier catalogue CSVs"]:::you
        CERT["Certificates (510(k) checked live vs FDA;<br/>others verified by your compliance team)"]:::you
        HTS["Verified duty rates / USITC HTS export"]:::you
    end
    REAL --> G["SQLite graph<br/>(persistent)"]:::graph
    CUR --> G
    YOURS --> G
    G --> CP["Control plane<br/>System 1 -> policy -> LLM -> critic"]:::cp
    classDef real fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef warn fill:#fee2e2,stroke:#dc2626,color:#7f1d1d
    classDef cur fill:#fef9c3,stroke:#ca8a04,color:#713f12
    classDef you fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef graph fill:#ede9fe,stroke:#7c3aed,color:#3b0764
    classDef cp fill:#cffafe,stroke:#0891b2,color:#164e63
```

## Build the real dataset

```bash
export DATA_MODE=live                                 # Windows PowerShell: $env:DATA_MODE='live'
python -m ingest.run                                  # defaults: ~50 drugs, 9 device types, DDInter downloaded
python -m ingest.run --drugs warfarin,apixaban        # a custom drug list
python -m ingest.run --ddinter-dir ./ddinter          # use DDInter CSVs you downloaded yourself (the host can be slow)
python -m ingest.run --hts-file hts_export.json       # load verified US duty rates from a USITC HTS JSON export
python -m ingest.run --skip-ddi                       # no interaction severity (interaction checks then fail closed)
```

Outputs under `DATA_DIR` (default `./data`, git-ignored): `graph.sqlite`, `ontology/*.json`, `provenance.json`, `cache/` (HTTP responses; re-runs are fast).
The run is idempotent. The Status tab of the UI shows every source with its **licence, record count, retrieval date** and a warning for non-commercial data.

Things that can legitimately be skipped and are reported, not hidden: drugs without a usable openFDA label (for example `sulfamethoxazole`), devices
without an FDA classification match, DDInter files that cannot be downloaded.

### Behaviour you should expect (fail-closed)

* A drug that was not ingested -> `DENY` (`UNRESOLVED_ENTITY` / no monograph). Add it with `--drugs`.
* A drug pair DDInter does not rate -> `DENY` (`MISSING_GRAPH_PATH`): no edge is **not** evidence of safety.
* An `as_of` date earlier than the current label's effective date -> `DENY` (`STALE_LABEL`): only the current label is stored, never guessed history.
* A device without an EU/SG mapping asked for those jurisdictions -> `DENY`. US answers use FDA data directly.
* The static first line of a label is shown verbatim (truncated, with a pointer to the DailyMed source). The model never paraphrases beyond cited facts.

## Supplier catalogue, certificates and RFQ (B2B)

1. **Upload** (`POST /v1/catalog/upload` or the Sourcing tab). Two CSVs, validated all-or-nothing with row-level errors:
   * `products.csv`: `supplier_id, supplier_name, product_id, product_name, device, unit_price_usd, moq, lead_time_days, hs_code, freight_per_unit_usd`
   * `certificates.csv`: `supplier_id, cert_type, cert_number, valid_until, jurisdictions, scope, evidence_url`
   The catalogue lives in your private graph partition `tenant_<id>_private`; other tenants cannot read it.
2. **Certificate verification.** `FDA 510(k)` numbers are checked against openFDA (exists, "Substantially Equivalent", applicant matches the supplier,
   product code matches). Anything else is `self_declared` until your compliance reviewer verifies it (`POST /v1/catalog/certs/{id}/verify`, evidence note required,
   optimistic concurrency so two reviewers cannot silently overwrite each other).
3. **RFQ** (`POST /v1/rfq`). The control plane resolves the product, excludes suppliers with expired/missing certificates or unmet MOQ, computes **Incoterms landed cost**
   with exact decimals, and picks the cheapest eligible supplier.
   * `AUTO_EXECUTE` -> status `QUOTED`.
   * `ESCALATE` (unverified certificate, unverified or missing duty, value above threshold, MOQ uplift, price above ceiling) -> `PENDING_APPROVAL`: four-eyes review with minimum
     review time, rationale and evidence checkbox; the requester cannot approve their own RFQ.
   * `DENY` (no compliant supplier, missing inputs) -> `REJECTED`.
4. **Issue** (`POST /v1/rfq/{id}/issue`) re-hashes the **stored** payload against the HMAC-signed binding. Any edit after approval is rejected (`H(A) != H(B)`); a quote can be issued once.

Import-duty rates: `POST /v1/duties/import` with `hs_code,destination,rate_pct,verified,source[,note]`. `verified=true` is **your attestation** and is audit-logged.
Without a verified rate the quote escalates with an explicit `DUTY_UNVERIFIED` / `DUTY_UNKNOWN` fact.

## Persistence and what survives a restart

| Data | Where | Survives restart |
|---|---|---|
| Graph (reference data + tenant catalogues) | `graph.sqlite` | yes |
| Pending / decided escalations, RFQs | `state.json`, `rfq.json` | yes |
| Audit log (hash-chained) | `audit.jsonl` | yes |
| Long-term memory | `long_term_memory.json` | yes |
| Binding replay set (consumed bindings) | memory | no; RFQ `ISSUED` status prevents re-issue |
| Short-term session memory, FinOps meter | memory | no |

SQLite is single-process. For several API instances use the Cosmos DB adapter or add a Postgres `GraphStore`.

## Admin and authentication

* Without `API_KEYS` the API is open (local use only). With `API_KEYS=key:tenant,...` the tenant is taken from the key, never from the request body.
* `POST /v1/admin/ingest` and `POST /v1/duties/import` need `X-Admin-Key` when `ADMIN_KEY` is set; if `API_KEYS` is set but `ADMIN_KEY` is not, they are disabled.

## Testing against reality

| Test | Command | Needs |
|---|---|---|
| Offline suite (ingestion replayed from captured real responses, workflows, API) | `pytest` | nothing |
| Real public APIs | `RUN_LIVE=1 pytest -m live tests/live/test_live_sources.py` | internet |
| Real LLM contract | `RUN_LIVE_LLM=1 pytest -m live_llm tests/live/test_live_llm.py -s` | `LLM_PROVIDER` + credentials |
| Live golden set on the real database | `GET /v1/readiness` (or Operations tab) | `DATA_MODE=live` + ingested data |

The live LLM test does not require a smart model. It requires that **nothing ungrounded escapes**: every released answer passes the critic, and a model that
breaks the citation format is denied. `LIVE_LLM_MIN_PASS` (default 0.5) sets how many answer-expected cases the model must complete in-contract.

## Known gaps (explicit)

* DDInter is non-commercial and has no mechanism text; load a licensed feed with `--interaction-csv` (see [clinical-validation.md](clinical-validation.md)) before any commercial use.
* Dosing bands and contraindication/lab rules cover a handful of drugs and are hand-curated; there is no automatic extraction from label prose.
* Only the current label is stored (no label version history).
* EU MDR / Singapore HSA classification is curated for a few devices; FDA data cannot derive it.
* `hts.usitc.gov` blocks scripted access, so US duties require you to supply an export (or verified rows).
* Not clinically validated; not a medical device; PHI should not be sent to third-party LLMs.
