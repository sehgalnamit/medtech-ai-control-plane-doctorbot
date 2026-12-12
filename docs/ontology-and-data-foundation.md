# Ontology and data foundation

## Why pure vector RAG hallucinates in MedTech

| Failure mode | What happens with vector-only RAG | What this control plane does instead |
|---|---|---|
| **Missing multi-hop dependency** | "Apixaban + ibuprofen" needs `Ingredient -> Class -> class-level DDI <- Class <- Ingredient`. Nearest-neighbour chunks rarely contain all hops. | Typed graph traversal returns the explicit 3-hop path; the critic re-verifies every hop. |
| **Semantic neighbours are not clinical neighbours** | "metformin 500 mg" and "metformin contraindicated" embed close together; the wrong chunk wins. | Contraindications are `CONTRAINDICATED_FOR` edges and `REQUIRES_BIOMARKER_THRESHOLD` rules, not paragraphs. |
| **Stale evidence** | The 2008 metformin label (eGFR < 60 cut-off) is still in the index and may rank first. | Temporal filter + `SUPERSEDED_BY` edges: expired labels cannot surface. Only expired labels => `STALE_LABEL` => `DENY`. |
| **Absence looks like safety** | No chunk mentions an interaction, so the LLM says "no known interaction". | Missing edge => `MISSING_GRAPH_PATH` => `DENY`. *Absence of an edge is not evidence of safety.* |
| **Numbers drift** | The model "recalls" a dose. | Doses are computed by System 1 calculators; the critic rejects any number not present in the cited facts. |
| **Tenant leakage** | A shared index mixes private protocols. | Partition keys: a tenant can only read `global_*` plus `tenant_<id>_private`. |
| **No provenance** | Chunks have no authoritative lineage. | Every vertex/edge carries `source_url`, `effective_date`, `expiry_date`, `confidence`. |

Vectors are still used - but only for **suggestions** ("did you mean ...") and recall. A `vector` citation is
rejected by the critic as an `UNSUPPORTED_VECTOR_HOP` when grounding clinical or regulatory claims.

## Cosmos DB knowledge-graph schema

Defined in [`knowledge_graph/schema.py`](../knowledge_graph/schema.py).

### Partitioning (`partition_key`)

| Partition | Content | Visible to |
|---|---|---|
| `global_clinical_kb` | Drugs, ingredients, classes, conditions, labs, monograph sections, DDIs | all tenants |
| `global_regulatory_kb` | Jurisdictions, rules, submission documents, devices | all tenants |
| `global_supplier_registry` | Suppliers, products, certificates | all tenants |
| `tenant_<id>_private` | Local protocols, negotiated terms, private overlays | that tenant only |

The container partition key is `/partition_key`. Reads are always scoped with
`ARRAY_CONTAINS(@pks, c.partition_key)` where `@pks = visible_partitions(tenant_id)`, so isolation is structural.
Tenant overlays are small and write-rare, which avoids cross-partition hot spots on the shared reference graph.

### Vertex types

Core (per the specification): `Drug`, `Ingredient`, `PharmacologicClass`, `Condition`, `LabBiomarker`,
`MonographSection`, `RegulatoryRule`, `SupplierCert`.
Extensions used by the regulatory and sourcing packs: `Device`, `Jurisdiction`, `SubmissionDocument`, `Supplier`, `Product`.

### Edge labels

| Label | Meaning | Key properties |
|---|---|---|
| `HAS_INGREDIENT` | Drug (generic or brand) -> Ingredient | |
| `BELONGS_TO_CLASS` | Ingredient -> PharmacologicClass | ATC level-4 on the class |
| `CONTRAINDICATED_FOR` | Ingredient -> Condition | `note` |
| `INTERACTS_WITH` | Ingredient/Class <-> Ingredient/Class | `severity` = `Major` / `Moderate` / `Mild`, `mechanism`, `management`, `level` |
| `REQUIRES_BIOMARKER_THRESHOLD` | Ingredient -> LabBiomarker | `comparator`, `threshold`, `unit`, `action`, `required_for_dosing` |
| `SUPERSEDED_BY` | old MonographSection/Rule/Document -> successor | edge `effective_date` |
| `SATISFIES_JURISDICTION` | RegulatoryRule / SupplierCert -> Jurisdiction | `scope` (device slugs) |
| *extensions* `HAS_SECTION`, `CLASSIFIED_AS`, `REQUIRES_DOCUMENT`, `OFFERS`, `IS_TYPE_OF`, `HOLDS_CERT` | monograph, classification, checklist, catalogue, certification relations | `clause`, `applies_to`, ... |

Every edge also has `confidence` (0-1), `source_url`, `effective_date`, `expiry_date`. Edges below the domain's
`min_edge_confidence` (0.7 for DoctorBot) raise `LOW_CONFIDENCE_EDGE` => `ESCALATE`.

### Documents in Cosmos DB for NoSQL

```json
{ "id": "INTERACTS_WITH:ing:warfarin->ing:aspirin", "doc_type": "edge", "partition_key": "global_clinical_kb",
  "label": "INTERACTS_WITH", "source_id": "ing:warfarin", "target_id": "ing:aspirin", "confidence": 0.95,
  "properties": { "severity": "Major", "mechanism": "..." }, "source_url": "https://www.pdr.net/", "effective_date": "2022-03-01" }
{ "id": "ing:warfarin", "doc_type": "vertex", "vtype": "Ingredient", "partition_key": "global_clinical_kb",
  "text": "warfarin ...", "embedding": [ ...256 floats... ], "version": 3 }
```

`CosmosGraphEngine` (see [`knowledge_graph/cosmos_graph_engine.py`](../knowledge_graph/cosmos_graph_engine.py)):

* **Hybrid search**: `ORDER BY RANK RRF(VectorDistance(c.embedding, @emb), FullTextScore(c.text, @t0, @t1 ...))`
  with the vector (`diskANN`, cosine) and full-text (BM25) policies produced by `container_properties()` / the Bicep template.
* **OCC**: vertices carry `version`; conditional upserts use the document `_etag` (`IfNotModified`).
* **Gremlin**: `gremlin_path_query()` builds parameter-safe traversals for an optional Gremlin-API account;
  the default path uses the NoSQL model (one engine, one consistency story).
* **Offline**: `LocalGraphEngine` implements the same `GraphStore` protocol (JSON persisted, BM25 + hashed-vector + RRF),
  so the whole system - and every test - runs with zero cloud credentials.

## Semantic layer (`ontology/`)

`SemanticResolver` normalises free text to canonical concepts **before** any LLM call, via longest-match
n-gram lookup over crosswalked vocabularies in [`ontology/vocabularies/`](../ontology/vocabularies).

| Vocabulary | Used for | Example |
|---|---|---|
| **PDR.net monograph structure** (`connectors/pdr_reference_connector.py`) | Brand/generic, route, dose form, boxed/hazardous flags, severity-tiered DDIs, `monograph_id`, `effective_date`, `source_url` | Coumadin -> warfarin; boxed warning; `PDR-ILL-WARFARIN-v2` |
| **RxNorm (NLM)** | Clinical drugs, ingredients (`RxCUI`), strengths, dose forms | `rxcui 11289` -> warfarin |
| **WHO ATC** | Hierarchical therapeutic roll-up | `B01AA03` -> `B01AA` -> `B01A` -> `B01` -> `B` |
| **ICD-10 / ICD-11 (WHO)** | Conditions and contraindication diagnoses | `N18.5` (ICD-11 `GB61`) |
| **LOINC** | Labs/biomarkers for dosing | `62238-1` eGFR, `2160-0` creatinine, `1742-6` ALT, `2823-3` potassium |
| **SNOMED CT subset** | Findings; condition crosswalk to ICD-10 | `44054006` -> `E11.9` |
| **IMDRF / GMDN** | Device nomenclature and risk category | "pulse oximeters" -> `dev:pulse_oximeter` |
| Jurisdictions + Incoterms | Regulatory targets and trade terms | "CIF to the EU" |

Also handled deterministically: brand-vs-generic mapping through graph edges (cited), plural tolerance on the
last token, code recognition (`rxcui 11289`, `N18.5`, `62238-1`), unresolved drug-like tokens (suffix heuristics such as
`-mab`, `-pril`) which become `UNRESOLVED_ENTITY` => `DENY`, and deterministic "closest name" suggestions.

> **Data caveat.** The bundled data is a small, **synthetic/illustrative** subset that mirrors the *shape* of PDR monographs.
> It is not PDR content. GMDN codes are placeholders (`GMDN-ILL-*`) because GMDN data is licensed. RxCUIs, ICD/SNOMED/LOINC
> codes are provided for structure and must be verified against current releases. Use licensed feeds before any clinical use.

## Short-term vs long-term memory and OCC

Models are in [`memory/models.py`](../memory/models.py) (Pydantic v2):

* `ShortTermSessionState`: `session_id`, `tenant_id`, `turns`, `working_state_version`, `pruned_tool_refs`, `ttl_seconds`
  (+ bounded `scratchpad`, `working_state`). Stale tool outputs are replaced by `[pruned tool output: ref]`; turns are bounded;
  expired sessions start clean; sessions are tenant-bound.
* `LongTermMemoryRecord`: `record_id`, `tenant_id`, `memory_type` (`episodic_audit` | `verified_fact` | `tenant_policy`),
  `graph_path_ids`, `source_url`, `effective_date` (+ `expiry_date`, `jurisdiction`, `occ_version`).
  Hard filters (tenant, effective/expiry window, jurisdiction) run **before** ranking, so an expired label or circular never surfaces.
* **OCC** (`core/occ.py`): `VersionedStateStore.put(key, value, expected_version)` raises `StaleWriteError` when another agent wrote first.
  The same pattern guards working state, long-term records and graph vertices (`upsert_vertex(v, expected_version=...)`; Cosmos `_etag`).
* **Prompt caching**: `memory/context_builder.py` orders the prompt static-first (rules/persona -> tenant policy -> session -> facts -> question)
  so providers can reuse the prefix; `PromptParts.prefix_hash()` is stable across different questions (tested).
* **PHI hygiene**: queries are redacted (`core/safety/guards.py`) before they reach session memory, long-term audit memory and any external LLM.
