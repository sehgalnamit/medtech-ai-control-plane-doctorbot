# Prompt review: what was added, and how to make the prompt stronger

The original build prompt was already unusually precise. These are the gaps I found, what I implemented to close them, and what
I'd add next to the prompt itself.

## Added during implementation (beyond the literal prompt)

| Gap in the prompt | What was built |
|---|---|
| "Grounded in pdr.net" - but PDR content is licensed and cannot be scraped or redistributed | A PDR-*structured* connector with a **synthetic** sample and a clear licensed-feed seam; every data file is labelled illustrative; GMDN codes are placeholders |
| No PHI/PII handling for third-party / free LLMs | `core/safety/guards.py`: redaction before any external call, into session memory and into long-term audit memory (regression-tested) |
| No prompt-injection posture | Pre-check deny + "inputs are data" system rules + critic as the last line of defence |
| "Independent critic" left open | Deterministic critic (not an LLM): citation presence, id validity, **graph-hop re-verification**, **vector-only hop rejection**, **numeric grounding**, **entity grounding**, stale-edge check, tenant-scoped re-reads |
| Audit trail only "OpenTelemetry-compatible" | Plus a **hash-chained** audit log (tamper-evident, verified in the readiness gate) |
| "5-Gate readiness" not defined | Concrete gates with live checks (golden eval, PHI/tenant probe, audit chain, breakers/margin, attestations). Gate 5 evidence defaults to **false** so the demo cannot falsely certify itself |
| Hallucination defences untested | **Golden evaluation set** (19 cases across 3 domains) + a **critic-bypass probe** that runs a deliberately hallucinating/uncited model; both feed Gate 1 |
| Free-model economics would show $0 | Billed cost **and** reference cost; `FINOPS_COST_BASIS=reference|actual` |
| Human-in-loop was a queue | Four-eyes, minimum dwell time, rationale length, evidence-viewed, reviewer-pattern audit (approval rate, dwell, thin rationales), SLA breach detection |
| Multi-tenant claim | Structural isolation (partition keys), tenant-bound sessions and bindings, API keys that override body-supplied tenant ids, isolation probe in the readiness gate |
| "Stale label" only as a demo idea | Temporal validity + `SUPERSEDED_BY` on sections, rules **and documents** (e.g. QSR -> QMSR on its effective date; MDD -> MDR) |
| No fail-closed guarantee for unexpected errors | Any exception -> `DENY` with an audit record; tool allow-list; step budget on every tool call |
| LLM provider failure behaviour | Explicit fallback-to-mock or fail-closed, selectable |
| Hard to know if a free model "works" | `python -m demo.check_llm` runs the real critic over the model's reply |
| Reproducibility | Offline-first graph, fixed-date golden cases, CI workflow, Docker, package data |

## Suggested additions to the prompt itself

1. **Intended use and regulatory classification.** State whether DoctorBot is for licensed professionals only, whether it can
   drive a decision, and the target jurisdictions' software-as-a-medical-device stance. This decides disclaimers, UX and evidence needs.
2. **Data licensing and provenance rules.** "May not scrape; use licensed feed or synthetic sample; record licence + version per source."
3. **Measurable acceptance criteria.** For example: grounded-claim ratio >= 98%, 0 critic bypasses on a red-team set, p95 latency, max
   escalation rate, cost per resolved request, minimum graph coverage for a launch formulary.
4. **Scenario table for the demo.** Pre-agree the exact inputs and expected dispositions (the golden set is a good template) so the
   demo never depends on a lucky model response.
5. **Security requirements.** Authentication/authorisation model (Entra ID / OIDC), secrets management, SBOM and dependency scanning,
   threat model (prompt injection, data exfiltration via tools, confused-deputy), penetration-test scope.
6. **Data governance.** Retention periods, right-to-erasure (GDPR) for memory and audit stores, residency, immutable audit storage.
7. **Ontology lifecycle.** Update cadence and versioning (RxNorm monthly, ICD/SNOMED releases), regression re-run of the golden set on every update, change control for graph edits (who may add an edge, with what evidence).
8. **Model risk management.** Model/prompt versioning, model cards, shadow-mode evaluation before switching providers, rollback.
9. **Interoperability.** FHIR R4 (MedicationRequest, Observation) and HL7 connectors, SMART-on-FHIR launch, CDS Hooks for EHR embedding.
10. **Human factors.** Alert-fatigue targets (maximum escalations per clinician per shift), explanation UX, accessibility and multilingual needs.
11. **SLOs and runbooks.** Availability/latency targets, breaker-trip alerting, incident response for a wrong-answer report.
12. **Naming scope.** The prompt says "zero reference to any specific company name" yet requires PDR.net and Azure by name. Clarify: *named data sources and cloud services are allowed; supplier/customer names must be fictional* (the implementation follows this).

## Improved prompt skeleton (copy and adapt)

```text
Build <repo> in Python implementing <one-sentence outcome>.

Context & constraints
- Intended use / users / jurisdictions: ...
- Data: licensed sources allowed: ...; synthetic otherwise; never scrape; record provenance + licence.
- Named services allowed (non-fictional): <PDR.net, Azure, ...>; all customers/suppliers fictional.

Architecture requirements: <the 7 pillars> + <graph/ontology/memory requirements>

Acceptance criteria (tests must prove these)
- Fail-closed: <list of DENY / ESCALATE scenarios with exact inputs>
- Grounding: critic rejects uncited, vector-only, numeric-drift and entity-drift answers (0 bypasses on red-team set)
- Isolation: tenant A cannot read tenant B (test)
- Concurrency: stale write rejected (test)
- Tamper: H(A) != H(B) rejected (test)
- Economics: per-request cost and margin reported; breakers trip at <limits>

Non-functional: security (authN/Z, secrets), privacy (PHI redaction), observability (spans + tamper-evident audit), IaC, CI.
Deliverables & verification commands: pytest, demo script, docs with Mermaid flowcharts.
```
