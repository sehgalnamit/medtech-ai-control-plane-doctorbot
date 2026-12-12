# Deployment: local and Azure (with Google Cloud mapping)

## Local

### Option A - Python

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"
pytest                                            # 116 tests, ~3 s
python -m demo.c_suite_showcase                   # terminal walkthrough
uvicorn api.main:app --reload                     # API + http://127.0.0.1:8000/demo
```

### Option B - Docker

```bash
cp .env.example .env
docker compose up --build                         # API on :8000, audit + long-term memory in a named volume
docker compose --profile ollama up --build        # plus a local Ollama server for $0 inference
```

Settings come from `.env` (see `.env.example`); nothing is required for the default `mock` provider and offline graph.

### API quick reference

| Endpoint | Purpose |
|---|---|
| `POST /v1/query` | Run an intent -> disposition envelope, citations, FinOps, optional binding / escalation id |
| `POST /v1/execute` | Execute a bound action (rejects tampered payloads with HTTP 409) |
| `GET /v1/escalations`, `POST /v1/escalations/{id}/open`, `POST /v1/escalations/{id}/decision` | Governed human review |
| `GET /v1/finops/summary` | Per-request / use-case / tenant economics |
| `GET /v1/readiness` | 5-Gate readiness (runs the golden evaluation) |
| `GET /v1/audit/verify`, `GET /v1/audit/tail`, `GET /v1/traces/{trace_id}` | Hash-chain verification, audit tail, OTLP-shaped spans |
| `GET /v1/graph/vertex/{id}?tenant_id=` | Tenant-scoped graph inspection |
| `GET /v1/roi`, `GET /health`, `GET /demo` | Illustrative ROI, health, web demo |

Set `API_KEYS=key-a:tenant_a,key-b:tenant_b` to require `X-API-Key`; the tenant is then taken from the key, never from the request body.

## Azure reference deployment (`infra/azure/main.bicep`)

> The template is a **reference**. It has not been deployed or compiled in CI; review SKUs, quotas, API versions, regions and
> your landing-zone policies before use.

```bash
az group create -n rg-medtech-cp -l eastus2
az acr build -r <acr> -t medtech-cp:0.1.0 .                        # build the image
az deployment group create -g rg-medtech-cp -f infra/azure/main.bicep \
   -p containerImage=<acr>.azurecr.io/medtech-cp:0.1.0 enablePrivateEndpoints=true deployAzureOpenAI=true
python - <<'PY'                                                    # one-time: seed the reference graph into Cosmos DB
from core.settings import load_settings
from knowledge_graph.cosmos_graph_engine import CosmosGraphEngine
from knowledge_graph.seed import seed_into
s = load_settings(); g = CosmosGraphEngine(endpoint=s.cosmos_endpoint, database=s.cosmos_database, container=s.cosmos_container)
g.ensure_container(); print(seed_into(g))
PY
```

```mermaid
flowchart LR
    DEV["Developer / CI"]:::dev -->|az acr build + bicep| RG
    subgraph RG["Resource group"]
        ACA["Container Apps<br/>control plane API"]:::compute --> COS["Cosmos DB for NoSQL<br/>vector + full-text, /partition_key"]:::data
        ACA --> KV["Key Vault<br/>binding secret"]:::sec
        ACA --> AOAI["Azure OpenAI / Foundry<br/>deployment, Entra ID only"]:::ai
        ACA --> OBS["Log Analytics + App Insights"]:::obs
        UAMI["User-assigned managed identity<br/>Cosmos Data Contributor,<br/>KV Secrets User, OpenAI User"]:::sec --> ACA
    end
    classDef dev fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef compute fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef data fill:#cffafe,stroke:#0891b2,color:#164e63
    classDef sec fill:#fee2e2,stroke:#dc2626,color:#7f1d1d
    classDef ai fill:#fef9c3,stroke:#ca8a04,color:#713f12
    classDef obs fill:#e2e8f0,stroke:#475569,color:#0f172a
```

What the template provisions: Log Analytics + Application Insights, VNet with Container Apps and private-endpoint subnets,
Cosmos DB for NoSQL (vector search + full-text search capabilities, Entra-only auth, continuous backup, hybrid-search container policy,
optional separate Gremlin account), Key Vault (RBAC, purge protection), Azure OpenAI with a model deployment (local auth disabled),
private endpoints + private DNS zones for Cosmos/Key Vault/OpenAI, a user-assigned managed identity with least-privilege roles,
and a Container App wired to all of it through environment variables (no keys).

### Production checklist beyond the template

* Put Front Door + WAF in front of the app; restrict ingress; add rate limiting.
* Replace the demo `API_KEYS` model with Entra ID / OIDC and map tenants to token claims.
* Move the audit log to immutable storage (append-only blob / Cosmos change feed) and ship spans to your OpenTelemetry collector.
* Configure Azure OpenAI abuse-monitoring/data-retention settings per your agreement for a Zero-Data-Retention posture.
* Add Cosmos autoscale throughput and multi-region failover; test restore from continuous backup.
* Replace synthetic reference data with licensed, versioned feeds and record provenance (Gate 5).

## Well-Architected alignment

### Azure Well-Architected Framework

| Pillar | How the design addresses it |
|---|---|
| **Reliability** | Fail-closed dispositions; step/retry/token/cost/wall-clock breakers; liveness probe; replicas 1-5; Cosmos continuous backup; LLM fallback path; idempotent single-use bindings |
| **Security** | Entra ID only (no keys), RBAC least privilege, private endpoints, Key Vault for the binding secret, tenant partition isolation, PHI redaction, prompt-injection guard, HMAC-bound actions, hash-chained audit |
| **Cost optimisation** | System 1 first; DENY and deterministic-only routes spend zero tokens; per-request budgets; static-first prompts for prefix caching; right-sized `gpt-4o-mini` class default; per-tenant unit economics |
| **Operational excellence** | IaC, CI (pytest + demo smoke test), golden evaluation set, OpenTelemetry-style spans, readiness gates, declarative YAML domain packs |
| **Performance efficiency** | Bounded context and pruning, hybrid retrieval in-database, deterministic calculators instead of model calls, autoscale rule on concurrent requests |

### Google Cloud Well-Architected Framework

| Pillar | Design choice / GCP equivalent |
|---|---|
| **Operational excellence** | Same IaC + CI approach (Terraform / Cloud Build); Cloud Logging / Trace as the OpenTelemetry sink |
| **Security, privacy and compliance** | Cloud Run + Secret Manager + Workload Identity; VPC Service Controls / Private Service Connect; Cloud Armor; Vertex AI with data-governance settings |
| **Reliability** | Cloud Run min instances + health checks; Firestore or AlloyDB (pgvector) replication; the same fail-closed application logic |
| **Cost optimisation** | Identical application-level levers (System 1 first, budgets, prefix caching) - they are cloud-agnostic |
| **Performance optimisation** | Vertex AI Vector Search or AlloyDB pgvector for the retrieval tier behind the `GraphStore` protocol |

Porting to GCP means implementing the `GraphStore` protocol (`knowledge_graph/base.py`) for your chosen store and adding a
provider to `core/routing/llm_gateway.py`; the control plane, critic, policies and domain packs are unchanged.
