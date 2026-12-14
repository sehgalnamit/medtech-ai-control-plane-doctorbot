# MedTech AI Control Plane - DoctorBot

A runnable reference implementation of a **deterministic AI control plane for regulated MedTech**. One engine, three
business use cases (declarative YAML domain packs):

| Domain pack | What it does |
|---|---|
| **DoctorBot** (`domains/doctorbot`) | Clinical and drug-reference decision support grounded in PDR-structured monographs, RxNorm / ATC / ICD-10 / LOINC and a knowledge graph: renal and weight dosing, DDI severity gating, contraindications, stale-label denial |
| **Regulatory & CRO copilot** (`domains/regulatory_copilot`) | Resolves device codes and jurisdictions, traverses regulatory rules, validates mandatory submission checklists and cites exact clauses |
| **B2B healthcare sourcing** (`domains/b2b_healthcare_sourcing`) | Matches device specs to supplier catalogues, validates certificate expiry, MOQ, Incoterms landed cost, and hash-binds quotes |

> **Two data modes.** `demo` (default) uses **synthetic** data and fictional suppliers. `live` uses **real public data** (openFDA labels, RxNorm,
> DDInter, FDA device data) plus your own supplier uploads; the DDInter interaction data is **non-commercial only**. Neither mode is
> clinically validated, and nothing here is medical, regulatory or legal advice. See
> [docs/clinical-safety-and-intended-use.md](docs/clinical-safety-and-intended-use.md).

## Why a CEO, CTO, CFO and CMO/RA should care

| Role | The control plane gives you |
|---|---|
| **CEO** | A way to say *yes* to AI in regulated workflows: every output has a disposition (`AUTO_EXECUTE` / `ESCALATE` / `DENY`), a citation trail and a kill switch. Three revenue/efficiency lines on one platform |
| **CTO** | Deterministic System 1 first, bounded LLM second, independent critic third; model-agnostic gateway; offline-first graph with a Cosmos DB adapter; OCC, tenant isolation, OpenTelemetry-style spans, tamper-evident audit |
| **CFO** | Live unit economics per request / use case / tenant, hard cost and loop breakers, and an ROI model with every assumption exposed (illustrative) |
| **CMO / RA** | Major interactions, contraindications, lab breaches, stale labels and checklist gaps are *policy*, not model judgement; clauses are cited; humans decide on escalations with anti-rubber-stamp controls |

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate        # Windows: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"
pytest                                                    # all tests, a few seconds, offline
python -m demo.c_suite_showcase                           # the 3-minute C-suite walkthrough
uvicorn api.main:app --reload                             # API + web demo at http://127.0.0.1:8000/demo
```

Docker: `docker compose up --build`. No API key, cloud account or network is required: the default `mock` LLM provider is a
deterministic, citation-grounded synthesizer.

### Use a real model (free options)

```bash
cp .env.example .env     # set LLM_PROVIDER=ollama | free_cloud | openai_compatible | azure_openai | vertex_ai
python -m demo.check_llm # verifies the endpoint and that the model obeys the citation contract
```

See **[docs/free-llm-endpoints.md](docs/free-llm-endpoints.md)** for $0 options (Ollama, GitHub Models, Groq, OpenRouter, Gemini).
Use synthetic data only with free/third-party endpoints.

## Real mode: real public data and working workflows

`DATA_MODE=demo` (default) uses bundled **synthetic** data. `DATA_MODE=live` uses **real public data** persisted in SQLite:

```bash
export DATA_MODE=live                      # PowerShell: $env:DATA_MODE='live'
python -m ingest.run                       # ~5 min: openFDA labels + RxNorm + DDInter + FDA device data -> data/graph.sqlite
uvicorn api.main:app                       # open http://127.0.0.1:8000/  (workspace UI)
```

| Area | Real source | Notes |
|---|---|---|
| Drug names, brands, ingredients, ATC class | RxNorm / RxClass (NLM) | ~50 common drugs by default (`--drugs a,b,c` to change) |
| Boxed warning, contraindications, dosage text, effective date | openFDA drug labels (SPL / DailyMed) | current label per drug; text truncated for prompts, full length recorded |
| Interaction severity (Major / Moderate / Mild) | **DDInter** by default, or **your licensed feed** (`--interaction-csv`) | DDInter is **CC BY-NC-SA: non-commercial only**. See [docs/clinical-validation.md](docs/clinical-validation.md) |
| Renal / weight dosing bands, contraindication-to-diagnosis, lab thresholds | Curated in `connectors/data/curated_clinical_rules.yaml` | hand-curated from labels; clinician must verify |
| Device class, CFR number, product code, 510(k) history | openFDA device classification + 510(k) | US only; EU/SG classification exists only for a few curated devices, otherwise the request is denied |
| Supplier certificates | Your upload; FDA 510(k) numbers are **verified live against openFDA** | other certificates start `self_declared`; compliance verifies them (OCC-protected) |
| Import duty | Your verified rates (`POST /v1/duties/import`) or a USITC HTS export (`--hts-file`) | unverified or missing rates force `ESCALATE`, never assumed |

**Workflows (UI at `/`):** DoctorBot questions with cited sources; regulatory pathway/checklist; **B2B**: upload `products.csv` + `certificates.csv`
(see [`examples/catalog/`](examples/catalog)) -> verify certificates -> request an **RFQ** -> auto-quote or four-eyes approval -> **issue** the quote
(`H(A) == H(B)` is re-checked on the stored payload). Escalations and RFQs survive restarts. Details: [docs/real-data-and-workflows.md](docs/real-data-and-workflows.md).

Opt-in live tests: `RUN_LIVE=1 pytest -m live tests/live/test_live_sources.py` (real public APIs) and
`RUN_LIVE_LLM=1 pytest -m live_llm tests/live/test_live_llm.py -s` (real LLM; needs `LLM_PROVIDER` credentials).

## Endpoint variables: Azure and Google

Set these in `.env` (local), Container Apps / Cloud Run env vars, or your secret store.

**Microsoft Azure** (`LLM_PROVIDER=azure_openai`; Azure OpenAI / Microsoft Foundry v1 API)

| Variable | Example | Purpose |
|---|---|---|
| `LLM_PROVIDER` | `azure_openai` | selects the Azure gateway |
| `AZURE_OPENAI_ENDPOINT` | `https://<resource>.openai.azure.com` | resource endpoint; the gateway calls `<endpoint>/openai/v1/chat/completions` |
| `AZURE_OPENAI_DEPLOYMENT` | `gpt-4o-mini` | **deployment name** (used as the model) |
| `AZURE_OPENAI_API_KEY` | `<key>` | leave **empty** to use Entra ID (`DefaultAzureCredential`, managed identity) |
| `GRAPH_BACKEND` / `COSMOS_ENDPOINT` / `COSMOS_DATABASE` / `COSMOS_CONTAINER` | `cosmos` / `https://<acct>.documents.azure.com:443/` / `medtech_cp` / `graph` | optional Cosmos DB graph (`pip install ".[azure]"`; see `infra/azure/main.bicep`) |
| `AZURE_CLIENT_ID` | `<uami client id>` | user-assigned managed identity on Container Apps |

**Google Cloud** (`LLM_PROVIDER=vertex_ai`, or the free Gemini API via `free_cloud`)

| Variable | Example | Purpose |
|---|---|---|
| `LLM_PROVIDER` | `vertex_ai` | Vertex AI Gemini through its OpenAI-compatible endpoint (`pip install ".[gcp]"`) |
| `VERTEX_PROJECT` | `my-gcp-project` | GCP project id (falls back to `GOOGLE_CLOUD_PROJECT`) |
| `VERTEX_LOCATION` | `us-central1` | Vertex AI region |
| `LLM_MODEL_NAME` | `google/gemini-2.0-flash` | model id (`google/` prefix for the OpenAI-compatible endpoint) |
| *(auth)* | `gcloud auth application-default login` or the Cloud Run service account | no API key is used |
| `FREE_LLM_BASE_URL` / `FREE_LLM_API_KEY` | `https://generativelanguage.googleapis.com/v1beta/openai/` / `<AI Studio key>` | **free Gemini API** with `LLM_PROVIDER=free_cloud`, `LLM_MODEL_NAME=gemini-2.0-flash` |

Infrastructure as code: [`infra/azure/main.bicep`](infra/azure/main.bicep) and [`infra/gcp/`](infra/gcp) (Terraform; see [docs/deployment-gcp.md](docs/deployment-gcp.md)).
Neither template has been applied to a real subscription/project by the author: review before use.

## How it works

```mermaid
flowchart LR
    Q["Intent"]:::a --> G["GovOps pre-check<br/>tenant, allow-list, injection"]:::b
    G --> S1["System 1 - deterministic<br/>ontology + graph + calculators"]:::c
    S1 --> P["Policy gateway<br/>AUTO_EXECUTE | ESCALATE | DENY"]:::b
    P -->|DENY| X["Refuse<br/>no LLM spend"]:::d
    P --> S2["System 2 - bounded LLM<br/>cited facts only"]:::e
    S2 --> CR{"Independent critic<br/>fails closed"}:::f
    CR -->|ungrounded| X
    CR -->|ESCALATE| H["Human review<br/>anti-rubber-stamp"]:::g
    CR -->|AUTO_EXECUTE| B["Action binding H(A)"]:::h
    H --> B --> E["Execute only if H(A) == H(B)"]:::h
    classDef a fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef b fill:#ede9fe,stroke:#7c3aed,color:#3b0764
    classDef c fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef d fill:#fecaca,stroke:#b91c1c,color:#7f1d1d
    classDef e fill:#fef9c3,stroke:#ca8a04,color:#713f12
    classDef f fill:#fee2e2,stroke:#dc2626,color:#7f1d1d
    classDef g fill:#fde68a,stroke:#d97706,color:#78350f
    classDef h fill:#cffafe,stroke:#0891b2,color:#164e63
```

### The seven pillars (`core/`)

| # | Pillar | Code |
|---|---|---|
| 1 | Asymmetric producer-critic and dual-brain routing | [`core/routing/dual_brain.py`](core/routing/dual_brain.py), [`core/critic/citation_critic.py`](core/critic/citation_critic.py), [`core/control_plane.py`](core/control_plane.py) |
| 2 | Multi-tier memory and context hygiene | [`memory/`](memory) |
| 3 | Optimistic concurrency control | [`core/occ.py`](core/occ.py) (+ graph `expected_version` / Cosmos etag) |
| 4 | GovOps sidecar and disposition envelopes | [`core/govops/`](core/govops), [`domains/*/domain.yaml`](domains) |
| 5 | Intent intelligence and action binding `H(A) == H(B)` | [`core/binding.py`](core/binding.py) |
| 6 | Real-time FinOps and loop circuit breakers | [`core/finops/`](core/finops) |
| 7 | Human-AI complementarity and 5-Gate readiness | [`core/hitl/`](core/hitl) |

### Knowledge graph, ontologies and LLM gateway

* **Anti-hallucination graph**: [`knowledge_graph/`](knowledge_graph) - offline engine + Azure Cosmos DB adapter (vector + full-text RRF, Gremlin builders, etag OCC), partition keys `global_*` / `tenant_<id>_private`.
* **Semantic layer**: [`ontology/`](ontology) - RxNorm, WHO ATC, ICD-10/11, LOINC, SNOMED CT subset, IMDRF/GMDN crosswalks; [`connectors/pdr_reference_connector.py`](connectors/pdr_reference_connector.py).
* **LLM gateway**: [`core/routing/llm_gateway.py`](core/routing/llm_gateway.py) - `mock` (default), `ollama`, `free_cloud`, `openai_compatible`, `azure_openai`, controlled by `LLM_PROVIDER`.

## Repository map

```
core/               control-plane pillars (routing, critic, govops, finops, hitl, binding, occ, safety, evaluation)
ontology/           semantic resolver + vocabulary crosswalks
memory/             short-term / long-term memory, prompt builder
knowledge_graph/    schema, offline + Cosmos engines, hybrid search, seeds
domains/            doctorbot, regulatory_copilot, b2b_healthcare_sourcing (domain.yaml + System 1 handler), golden cases
connectors/         PDR-structured sample (synthetic), curated clinical rules, duty tables
ingest/             real-data ingestion: openFDA, RxNorm/RxClass, DDInter, FDA devices, provenance (python -m ingest.run)
workflow/           supplier catalogue upload + certificate verification, RFQ-to-quote workflow
api/                FastAPI app, workspace UI (/) and scripted demo (/demo)
demo/               c_suite_showcase.py, check_llm.py
examples/catalog/   sample supplier CSVs (fictional)
infra/azure/        Bicep reference deployment
infra/gcp/          Terraform reference deployment (Cloud Run, Secret Manager, Vertex AI)
docs/               guides, diagrams, ROI, article draft
tests/              unit, scenario, API, ingestion and golden-set tests (+ opt-in live tests in tests/live)
```

## Documentation

| Doc | For |
|---|---|
| [real-data-and-workflows.md](docs/real-data-and-workflows.md) | Real mode: sources and licences, ingestion, catalogue/RFQ workflow, what is and is not real |
| [clinical-validation.md](docs/clinical-validation.md) | Licensed interaction feed plug-in and the clinician validation workbench (review, adjudication, sign-off) |
| [deployment-gcp.md](docs/deployment-gcp.md) | Google Cloud Terraform deployment and Well-Architected mapping |
| [c-suite-demo-guide.md](docs/c-suite-demo-guide.md) | The 3-minute live script, talking points, Q&A |
| [architecture-diagrams.md](docs/architecture-diagrams.md) | Colour flowcharts: control plane, graph + semantic layer, memory + OCC + binding, Well-Architected topology |
| [ontology-and-data-foundation.md](docs/ontology-and-data-foundation.md) | Why vector-only RAG hallucinates; Cosmos graph schema; ontologies; memory + OCC |
| [business-case-and-roi.md](docs/business-case-and-roi.md) | Unit economics and the illustrative ROI model (`core/finops/roi_model.py`) |
| [deployment-local-and-azure.md](docs/deployment-local-and-azure.md) | Local, Docker, Azure Bicep, Azure + Google Cloud Well-Architected alignment |
| [free-llm-endpoints.md](docs/free-llm-endpoints.md) | $0 LLM options and configuration |
| [clinical-safety-and-intended-use.md](docs/clinical-safety-and-intended-use.md) | Hazard controls, limitations, pre-production checklist |
| [prompt-improvements.md](docs/prompt-improvements.md) | What was added beyond the original brief, and how to strengthen it |
| [article-draft.md](docs/article-draft.md) | Companion article draft for articles.namitsehgal.com |

## Status and limitations

* **Verified:** the offline test suite (156 tests, including ingestion replayed from captured real API responses, the RFQ workflow and the clinical validation workbench), the
  opt-in live tests against openFDA / RxNorm, and a manual browser run of the live workflows. The live golden set passes 9/9 on the real database.
* **Not verified:** a real LLM endpoint (no key was available when this was built; `tests/live/test_live_llm.py` is ready to run), the Cosmos DB
  adapter against a live account, and both infrastructure templates against a real Azure subscription / GCP project.
* **Not production-ready, by design:** DDInter is non-commercial; dosing bands and EU/SG classifications are hand-curated; duty rates need a verified
  source; SQLite is single-process (use Cosmos DB / Postgres for multi-instance); the readiness report says **not release-ready** until
  production auth, licensed data, clinical validation and change control exist.
