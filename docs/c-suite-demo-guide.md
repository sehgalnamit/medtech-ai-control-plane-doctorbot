# C-suite demo guide - the 3-minute live walkthrough

**Run it:** `python -m demo.c_suite_showcase` (terminal, ~3 minutes, fully offline) or
`uvicorn api.main:app --reload` then open <http://127.0.0.1:8000/demo> (click-through UI with the same scenarios).

Pre-flight (30 seconds, once): `pip install -e ".[dev]"`, `pytest` (should be green), optional `.env` for a real/free LLM
(see [free-llm-endpoints.md](free-llm-endpoints.md)). The default `mock` provider needs no key and no network.
All data is synthetic and illustrative.

> Tip: use `--no-color` when projecting to a low-contrast screen or recording output.

## Timeline

| Time | Step (as printed by the script) | Audience | What you say |
|---|---|---|---|
| 0:00 | **Banner**: provider, graph size, domains | CEO | "One control plane, three businesses: clinical reference SaaS, regulatory copilot, B2B sourcing. Same engine, three YAML packs." |
| 0:15 | **STEP 1** DoctorBot renal dosing -> `AUTO_EXECUTE` | CMO / CEO | "The doses and eGFR are computed by code, not guessed. The model only rephrases cited facts. Note the citations are graph paths." |
| 0:45 | **STEP 2** Coumadin + Bayer Aspirin -> `ESCALATE`; rubber-stamp attempt rejected; genuine review approved | CMO / Compliance | "A Major interaction never auto-executes. The pharmacist sees a pre-assembled evidence pack. An instant 'ok' is rejected: minimum dwell time, rationale, evidence-viewed and four-eyes." |
| 1:15 | **STEP 3** ranitidine -> `DENY` (stale), metformin+amoxicillin -> `DENY` (no graph path), hallucinating model blocked, injection blocked | CTO / Risk | "When the graph has no path, we refuse. Absence of an edge is not evidence of safety. Even a misbehaving LLM cannot get an ungrounded claim out." |
| 1:35 | **STEP 4** tenant isolation | CTO / CISO | "Hospital A sees its private protocol, Hospital B never does. Isolation is a Cosmos partition key, not a query convention." |
| 1:45 | **STEP 5** memory tiers, temporal hygiene, OCC | CTO | "Short-term memory stays lean; long-term memory can't surface expired facts; two agents writing the same record - the stale one is rejected." |
| 2:05 | **STEP 6** B2B quote: expired CE cert excluded, Incoterms landed cost, **tamper rejected**, large quote -> `ESCALATE` | CFO / COO | "The quote is hash-bound: change the unit price from 24.90 to 1.00 after approval and execution is refused - H(A) does not equal H(B)." |
| 2:30 | **STEP 7** regulatory checklist | CMO-RA | "Class, pathway, missing mandatory documents - each with the exact clause." |
| 2:45 | **STEP 8** FinOps unit economics + 5-Gate readiness | CFO / CEO | "Live cost per request, margin, hours saved. And the system itself says it is **not** release-ready: AND-logic over five gates, and clinical validation can't be self-certified." |

## Expected output highlights (mock provider)

```
[AUTO_EXECUTE]  doctorbot/clinical_query ...  Metformin dosing for this patient - At eGFR 34.5 mL/min/1.73m2: Initiation not recommended ... maximum 1000 mg/day. [C3]
[ESCALATE]      doctorbot/clinical_query ...  Warfarin + Aspirin: Major interaction (ingredient-level) ...
    rubber-stamp attempt REJECTED: approval too fast (0.0s < 5s minimum review time)
    genuine review APPROVED after 42s; action binding issued H(A)=...
[DENY]  ... STALE_LABEL ...      [DENY] ... MISSING_GRAPH_PATH ...
[DENY]  simulated hallucinating LLM added an uncited 'naproxen 500 mg' claim -> critic blocked it
hospital_a sees its private protocol HA-17: True | hospital_b sees it: False
    agent B stale write REJECTED: stale write rejected for 'stm:demo-session:working_state': ...
    quote TAMPER (unit price 24.90 -> 1.00) REJECTED: H(A) != H(B): approved=... presented=...
  TOTAL requests=11 ... margin=96.8% ...
  Gate 1 PASS  Gate 2 FAIL (API authentication)  Gate 3 PASS  Gate 4 PASS  Gate 5 FAIL (clinical validation, licensed data, change control)
  3/5 gates green - NOT release-ready
  audit hash-chain: 14 entries verified -> VALID
```

(Exact trace ids, hashes and timings differ per run. Gate 2 turns green when `API_KEYS` is configured and `BINDING_SECRET` is changed from the default - the CLI demo generates a random secret per run, so only the API-auth check stays open there.)

## Role-specific talking points

* **CEO** - "We can say yes to AI in regulated workflows because every output has a disposition, a citation trail and a kill switch. Three revenue lines, one platform."
* **CTO** - Dual-brain (deterministic first, bounded LLM second), model-agnostic gateway (swap Azure OpenAI / OpenAI-compatible / Ollama / free tier by env var), offline-first graph with a Cosmos DB adapter, OCC, OpenTelemetry-style spans and a hash-chained audit log, 145 automated tests including a golden evaluation set.
* **CFO** - Per-request, per-use-case, per-tenant economics are measured, not assumed. Breakers cap runaway spend. See [business-case-and-roi.md](business-case-and-roi.md) (illustrative).
* **CMO / Regulatory** - Major interactions, contraindications, lab-threshold breaches, stale labels and checklist gaps are policy-mapped, not left to model judgement; clauses are cited; humans decide on `ESCALATE` with anti-rubber-stamp controls. See [clinical-safety-and-intended-use.md](clinical-safety-and-intended-use.md).

## Q&A cheat-sheet

| Question | Answer |
|---|---|
| "Is this real PDR data?" | No. It is synthetic data that mirrors PDR's monograph *structure*. Real content needs a licensed feed via the connector. |
| "What stops the model hallucinating?" | Three layers: System 1 supplies the only facts; the prompt forbids anything else; an independent deterministic critic verifies citations, graph hops, numbers and entities and fails closed. |
| "What if the graph is incomplete?" | The request is refused (`DENY`) or escalated; the control plane never fabricates an edge. Coverage gaps are visible and countable. |
| "Can we use a free LLM?" | Yes for demos with synthetic data - see [free-llm-endpoints.md](free-llm-endpoints.md). Never send PHI to a free tier. |
| "Is it production ready?" | The readiness report says no, deliberately. Gates 2 and 5 need production auth, clinical validation, licensing and change control. |
| "Who is liable for a wrong answer?" | Decision support only; a qualified clinician remains responsible. Intended-use and regulatory classification must be settled per jurisdiction. |

## Troubleshooting

* Unicode box characters look wrong on Windows: the script forces UTF-8; use Windows Terminal or `--no-color`.
* A configured provider is unreachable: the gateway falls back to the mock synthesizer (and reports `fallback_used`) unless `LLM_FALLBACK_TO_MOCK=false`.
* Port 8000 busy: `uvicorn api.main:app --port 8001`.
