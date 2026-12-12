# Clinical safety, intended use and regulatory posture

> **This repository is a reference implementation and demo. It is not a medical device, not clinical guidance, and not validated
> for patient care.** Nothing here is medical, regulatory or legal advice.

## Intended use (for the *demo*)

Illustrate how an AI control plane can make clinical-reference, regulatory-checklist and procurement assistants
**grounded, governed and auditable**. All reference data is synthetic or illustrative (PDR-*structured*, not PDR content; fictional
suppliers; illustrative device classifications and checklists).

## Intended use (for a *productised* DoctorBot - to be defined by you)

A real deployment must write an intended-use statement and determine, per jurisdiction, whether the product is regulated
software (for example software as a medical device / clinical decision support). Factors typically include: who the user is
(licensed professional vs patient), whether outputs drive or inform decisions, whether the user can independently review the basis
for a recommendation, and the risk of harm. The control plane supports the transparency side (every claim cites its source path),
but classification, clinical evaluation, quality management (ISO 13485 / IEC 62304 / ISO 14971) and post-market surveillance are
organisational obligations this repo does not discharge.

## Safety controls implemented

| Hazard | Control | Where |
|---|---|---|
| Fabricated clinical claim | Facts only from System 1; critic verifies citations, graph hops, numbers, entities; fail-closed | `core/critic/citation_critic.py` |
| "No interaction found" read as safe | Missing edge -> `DENY` | `domains/doctorbot/pipeline.py`, `P-DB-09` |
| Superseded / withdrawn label | Temporal filter + `SUPERSEDED_BY`; all-expired -> `DENY` | `knowledge_graph/*`, `P-DB-12` |
| Major DDI, contraindication, lab breach, missing patient data | `ESCALATE` to pharmacist with pre-assembled evidence | `domains/doctorbot/domain.yaml` |
| Low-evidence edge | `confidence < 0.7` -> `ESCALATE` | `P-DB-07` |
| Dose arithmetic by an LLM | Deterministic calculators (CKD-EPI 2021, Cockcroft-Gault, weight caps) | `domains/doctorbot/calculators.py` |
| Rubber-stamp review | Min dwell time, rationale, evidence-viewed, four-eyes, reviewer-pattern audit | `core/hitl/escalation_queue.py` |
| Cross-tenant leakage | Partition-key isolation, tenant-scoped reads, tenant-bound sessions | `knowledge_graph/schema.py`, `memory/` |
| PHI to third parties | Redaction before external LLM calls, session memory and audit memory | `core/safety/guards.py` |
| Prompt injection | Pre-check deny; model told to treat inputs as data; critic still verifies output | `core/govops/policy_gateway.py` |
| Tampered / drifted action | `H(A) == H(B)`, HMAC, expiry, single-use | `core/binding.py` |
| Silent failure / runaway cost | Fail-closed on any exception; breakers; hash-chained audit | `core/control_plane.py` |

## Known limitations (be explicit about these)

* The demo graph covers a handful of drugs, devices and suppliers. Coverage gaps cause refusals, by design.
* Interaction/contraindication/dosing content is simplified and illustrative; clinically important nuances (indication-specific
  dosing, pediatrics, hepatic dosing, pharmacogenomics, drug-class edge cases) are out of scope.
* The critic is deterministic and conservative; it can reject correct-but-paraphrased answers from weaker models (false denies are
  preferred to false accepts).
* Entity grounding relies on the bundled vocabularies and a suffix heuristic for unknown drug-like terms; it is not a full NER model.
* eGFR/CrCl calculators are reference implementations; institutions often mandate specific equations or weight definitions.
* Regulatory checklists are simplified and dated; they do not replace reading the regulation or agency guidance.
* The 5-Gate readiness check can only attest to what it can measure; Gate 5 items (clinical validation sign-off, licensing evidence,
  change control) are attestations by people, and default to **false** in this repository.

## Before any real-world use

1. Define intended use and regulatory classification with qualified regulatory counsel.
2. Replace synthetic data with licensed, versioned sources; record provenance and licence terms.
3. Clinically validate the dispositions and calculators with qualified clinicians; extend the golden set from real, de-identified cases.
4. Establish QMS, risk management, cybersecurity and post-market monitoring processes.
5. Complete a privacy/security assessment (HIPAA / GDPR / local law) and the appropriate agreements with every sub-processor.
