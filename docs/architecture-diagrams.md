# Architecture diagrams

All diagrams are Mermaid `flowchart`s (GitHub renders them natively).

## 1. Control plane, dual-brain routing and the independent critic

```mermaid
flowchart LR
    C["Clinician / RA analyst / buyer<br/>API or /demo UI"]:::actor --> PRE
    subgraph GOV["Pillar 4 - GovOps sidecar"]
        PRE["Pre-check<br/>tenant, action allow-list,<br/>prompt-injection guard"]:::gov
        POL["Policy gateway<br/>signal -> AUTO_EXECUTE / ESCALATE / DENY<br/>strictest wins"]:::gov
    end
    PRE -->|DENY| OUT_DENY
    PRE --> S1
    subgraph BRAIN1["System 1 - deterministic (no LLM)"]
        S1["Ontology resolver<br/>RxNorm, ATC, ICD-10/11, LOINC,<br/>SNOMED CT, IMDRF/GMDN"]:::s1 --> KG["Knowledge-graph traversal<br/>temporal + tenant filters"]:::s1
        KG --> CALC["Calculators and rule engines<br/>eGFR, CrCl, dosing, DDI severity,<br/>checklists, landed cost"]:::s1
    end
    CALC --> POL
    POL -->|DENY| OUT_DENY["DENY<br/>no LLM spend"]:::deny
    POL --> ROUTE{"Dual-brain router"}:::router
    ROUTE -->|deterministic-only| REND["System 1 rendering"]:::s1
    ROUTE -->|synthesis| S2
    subgraph BRAIN2["System 2 - bounded LLM"]
        S2["LLM gateway<br/>mock / ollama / free_cloud /<br/>openai_compatible / azure_openai"]:::s2
    end
    S2 --> CRIT
    REND --> CRIT
    CRIT{"Citation / provenance critic<br/>deterministic, fails closed"}:::critic
    CRIT -->|ungrounded| OUT_DENY
    CRIT -->|grounded and policy ESCALATE| Q["HITL queue<br/>four-eyes, min dwell,<br/>anti-rubber-stamp audit"]:::hitl
    CRIT -->|grounded and AUTO_EXECUTE| BIND["Action binding<br/>H(A) = SHA-256 of payload,<br/>HMAC-signed"]:::bind
    Q -->|genuine approval| BIND
    BIND --> EXEC["Execution<br/>re-hash payload: H(A) == H(B)"]:::bind
    FIN["Pillar 6 - FinOps<br/>step / retry / token / cost / wall-clock breakers<br/>per-request, use-case, tenant economics"]:::fin -.-> S1
    FIN -.-> S2
    AUD["OpenTelemetry-style spans<br/>+ hash-chained audit log"]:::aud -.-> GOV
    classDef actor fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef gov fill:#ede9fe,stroke:#7c3aed,color:#3b0764
    classDef s1 fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef s2 fill:#fef9c3,stroke:#ca8a04,color:#713f12
    classDef router fill:#ffedd5,stroke:#ea580c,color:#7c2d12
    classDef critic fill:#fee2e2,stroke:#dc2626,color:#7f1d1d
    classDef deny fill:#fecaca,stroke:#b91c1c,color:#7f1d1d
    classDef hitl fill:#fde68a,stroke:#d97706,color:#78350f
    classDef bind fill:#cffafe,stroke:#0891b2,color:#164e63
    classDef fin fill:#fce7f3,stroke:#db2777,color:#831843
    classDef aud fill:#e2e8f0,stroke:#475569,color:#0f172a
```

## 2. Cosmos DB knowledge graph + semantic layer

```mermaid
flowchart TB
    Q["Raw query<br/>'Coumadin + Bayer Aspirin, eGFR 28'"]:::raw --> SR["Semantic resolver<br/>(before any LLM call)"]:::sem
    subgraph VOC["ontology/vocabularies - crosswalks"]
        RX["RxNorm<br/>RxCUI, brand->ingredient"]:::voc
        ATC["WHO ATC<br/>hierarchy roll-up"]:::voc
        ICD["ICD-10 / ICD-11<br/>conditions"]:::voc
        LN["LOINC<br/>labs / biomarkers"]:::voc
        SN["SNOMED CT subset<br/>findings"]:::voc
        IM["IMDRF / GMDN<br/>devices"]:::voc
    end
    VOC --> SR
    PDR["PDR.net-structured connector<br/>monograph_id, effective_date, source_url"]:::src --> G
    SR -->|canonical node ids| G
    subgraph G["Graph engine (GraphStore protocol)"]
        direction LR
        L["LocalGraphEngine<br/>offline JSON + BM25/vector + RRF"]:::local
        CS["CosmosGraphEngine<br/>NoSQL vector + full-text RRF,<br/>Gremlin builder, etag OCC"]:::cosmos
    end
    G --> PK["Partition key /partition_key<br/>global_clinical_kb | global_regulatory_kb |<br/>global_supplier_registry | tenant_ID_private"]:::pk
    G --> V["Vertices<br/>Drug, Ingredient, PharmacologicClass, Condition,<br/>LabBiomarker, MonographSection, RegulatoryRule,<br/>SupplierCert (+ Device, Jurisdiction,<br/>SubmissionDocument, Supplier, Product)"]:::vert
    G --> E["Edges<br/>HAS_INGREDIENT, BELONGS_TO_CLASS, CONTRAINDICATED_FOR,<br/>INTERACTS_WITH{severity, mechanism},<br/>REQUIRES_BIOMARKER_THRESHOLD, SUPERSEDED_BY,<br/>SATISFIES_JURISDICTION (+ HAS_SECTION, CLASSIFIED_AS ...)"]:::edge
    E --> CIT["Citations = node -> edge -> node paths"]:::cite
    CIT --> CR{"Critic re-verifies every hop"}:::critic
    CR -->|edge missing, stale or<br/>vector-only| REF["Refuse: DENY / ESCALATE<br/>never fabricate an edge"]:::deny
    CR -->|valid| ANS["Grounded answer"]:::ok
    classDef raw fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef sem fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef voc fill:#f0fdf4,stroke:#22c55e,color:#14532d
    classDef src fill:#fef9c3,stroke:#ca8a04,color:#713f12
    classDef local fill:#e2e8f0,stroke:#475569,color:#0f172a
    classDef cosmos fill:#cffafe,stroke:#0891b2,color:#164e63
    classDef pk fill:#ede9fe,stroke:#7c3aed,color:#3b0764
    classDef vert fill:#fce7f3,stroke:#db2777,color:#831843
    classDef edge fill:#ffedd5,stroke:#ea580c,color:#7c2d12
    classDef cite fill:#fef3c7,stroke:#d97706,color:#78350f
    classDef critic fill:#fee2e2,stroke:#dc2626,color:#7f1d1d
    classDef deny fill:#fecaca,stroke:#b91c1c,color:#7f1d1d
    classDef ok fill:#bbf7d0,stroke:#15803d,color:#14532d
```

## 3. Memory tiers, OCC and action binding

```mermaid
flowchart LR
    subgraph STM["Short-term memory (memory/short_term_memory.py)"]
        T["Turn buffer<br/>bounded, TTL"]:::stm
        SP["Scratchpad<br/>bounded chars"]:::stm
        WS["Working state<br/>working_state_version"]:::stm
        PR["Prune stale tool output<br/>pruned_tool_refs"]:::stm
    end
    subgraph LTM["Long-term memory (memory/long_term_memory.py)"]
        EP["episodic_audit"]:::ltm
        VF["verified_fact<br/>source_url, effective_date"]:::ltm
        TP["tenant_policy"]:::ltm
    end
    HF["Hard filters BEFORE ranking<br/>tenant, effective/expiry date, jurisdiction"]:::filter
    LTM --> HF --> PB["Prompt builder<br/>static prefix -> tenant -> session -> facts -> question"]:::prompt
    STM --> PB
    OCC["Pillar 3 - VersionedStateStore<br/>compare-and-swap on version"]:::occ
    OCC --- STM
    OCC --- LTM
    OCC --- GV["Graph vertices<br/>expected_version / etag"]:::occ
    A1["Agent A write v1->v2"]:::agent --> OCC
    A2["Agent B stale write (expects v1)"]:::agent --> OCC
    OCC -->|accepted| OK["committed"]:::ok
    OCC -->|StaleWriteError| REJ["rejected, re-read and retry"]:::deny
    APP["Approved payload A"]:::bind -->|"H(A) = SHA-256(canonical JSON)<br/>+ HMAC signature"| BND["ActionBinding"]:::bind
    EX["Payload B presented at execution"]:::bind --> CMP{"H(A) == H(B)?<br/>signature, expiry, single-use"}:::router
    BND --> CMP
    CMP -->|yes| RUN["execute"]:::ok
    CMP -->|no| TAMP["rejected: tamper / drift"]:::deny
    classDef stm fill:#dbeafe,stroke:#2563eb,color:#1e3a8a
    classDef ltm fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef filter fill:#fef9c3,stroke:#ca8a04,color:#713f12
    classDef prompt fill:#ede9fe,stroke:#7c3aed,color:#3b0764
    classDef occ fill:#cffafe,stroke:#0891b2,color:#164e63
    classDef agent fill:#ffedd5,stroke:#ea580c,color:#7c2d12
    classDef bind fill:#fce7f3,stroke:#db2777,color:#831843
    classDef router fill:#fef3c7,stroke:#d97706,color:#78350f
    classDef ok fill:#bbf7d0,stroke:#15803d,color:#14532d
    classDef deny fill:#fecaca,stroke:#b91c1c,color:#7f1d1d
```

## 4. Well-Architected topology (Azure reference + Google Cloud mapping)

```mermaid
flowchart TB
    U["Users / EHR / partner systems"]:::actor --> FD["Edge: Front Door + WAF<br/>(GCP: Cloud Armor + HTTPS LB)"]:::edge
    FD --> ACA
    subgraph VNET["VNet (GCP: VPC)"]
        ACA["Azure Container Apps<br/>control plane API, autoscale 1..5<br/>(GCP: Cloud Run)"]:::compute
        subgraph PE["Private endpoints (GCP: Private Service Connect)"]
            COS["Cosmos DB for NoSQL<br/>vector + full-text, /partition_key<br/>(GCP: Firestore / AlloyDB + pgvector)"]:::data
            KV["Key Vault<br/>binding secret<br/>(GCP: Secret Manager)"]:::sec
            AOAI["Azure OpenAI / Foundry<br/>Entra ID only, ZDR posture<br/>(GCP: Vertex AI)"]:::ai
        end
    end
    ACA -->|managed identity| COS
    ACA -->|managed identity| KV
    ACA -->|managed identity| AOAI
    ACA --> OBS["Log Analytics + App Insights<br/>OpenTelemetry spans, audit chain<br/>(GCP: Cloud Logging / Trace)"]:::obs
    subgraph WAF["Design-principle alignment"]
        REL["Reliability<br/>fail-closed, breakers, replicas, continuous backup"]:::p1
        SEC["Security<br/>Entra ID, RBAC, private link, no keys, PHI guard"]:::p2
        COST["Cost optimisation<br/>System 1 first, deterministic-only routes, per-request budgets"]:::p3
        OPS["Operational excellence<br/>IaC, CI, golden evals, readiness gates"]:::p4
        PERF["Performance<br/>static-first prompts, bounded context, hybrid retrieval"]:::p5
    end
    classDef actor fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef edge fill:#ede9fe,stroke:#7c3aed,color:#3b0764
    classDef compute fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef data fill:#cffafe,stroke:#0891b2,color:#164e63
    classDef sec fill:#fee2e2,stroke:#dc2626,color:#7f1d1d
    classDef ai fill:#fef9c3,stroke:#ca8a04,color:#713f12
    classDef obs fill:#e2e8f0,stroke:#475569,color:#0f172a
    classDef p1 fill:#dbeafe,stroke:#2563eb,color:#1e3a8a
    classDef p2 fill:#fecaca,stroke:#b91c1c,color:#7f1d1d
    classDef p3 fill:#fce7f3,stroke:#db2777,color:#831843
    classDef p4 fill:#ffedd5,stroke:#ea580c,color:#7c2d12
    classDef p5 fill:#bbf7d0,stroke:#15803d,color:#14532d
```
