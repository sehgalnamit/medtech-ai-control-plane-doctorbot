# MedTech AI Control Plane - DoctorBot

A runnable reference implementation of a **deterministic AI control plane for regulated MedTech**. One engine, three
business use cases (declarative YAML domain packs):

| Domain pack | What it does |
|---|---|
| **DoctorBot** (`domains/doctorbot`) | Clinical and drug-reference decision support grounded in PDR-structured monographs, RxNorm / ATC / ICD-10 / LOINC and a knowledge graph: renal and weight dosing, DDI severity gating, contraindications, stale-label denial |
| **Regulatory & CRO copilot** (`domains/regulatory_copilot`) | Resolves device codes and jurisdictions, traverses regulatory rules, validates mandatory submission checklists and cites exact clauses |
| **B2B healthcare sourcing** (`domains/b2b_healthcare_sourcing`) | Matches device specs to supplier catalogues, validates certificate expiry, MOQ, Incoterms landed cost, and hash-binds quotes |

> **Reference data is synthetic.** The PDR-*structured* sample is not PDR content, suppliers are fictional, and nothing here is
> medical, regulatory or legal advice. See [docs/clinical-safety-and-intended-use.md](docs/clinical-safety-and-intended-use.md).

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
cp .env.example .env     # set LLM_PROVIDER=ollama | free_cloud | openai_compatible | azure_openai
python -m demo.check_llm # verifies the endpoint and that the model obeys the citation contract
```

See **[docs/free-llm-endpoints.md](docs/free-llm-endpoints.md)** for $0 options (Ollama, GitHub Models, Groq, OpenRouter, Gemini).
Use synthetic data only with free/third-party endpoints.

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
connectors/         PDR-structured reference connector (+ synthetic sample)
api/                FastAPI app and /demo web UI
demo/               c_suite_showcase.py, check_llm.py
infra/azure/        Bicep reference deployment
docs/               guides, diagrams, ROI, article draft
tests/              unit, scenario, API and golden-set tests
```

## Documentation

| Doc | For |
|---|---|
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

Reference implementation: tests and the demo run offline; the Cosmos DB adapter and Azure Bicep template are exercised against
test doubles / not yet against a live subscription. The release-readiness report intentionally says **not release-ready** for this
demo - production auth, licensed data, clinical validation and change control are outside what code can attest.
