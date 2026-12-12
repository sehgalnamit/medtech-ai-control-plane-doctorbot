# Article draft: an AI control plane for regulated MedTech

*Companion draft for articles.namitsehgal.com - repository: **[GITHUB_REPO_LINK]** - suggested title and slug below; edit freely.*

**Title:** Don't Let the Model Decide: A Deterministic AI Control Plane for Clinical Decision Support, Regulatory Dossiers and B2B Sourcing
**Slug:** `deterministic-ai-control-plane-medtech`
**Hero image:** [HERO_IMAGE - architecture flowchart from docs/architecture-diagrams.md]

---

## 1. The problem: one wrong answer is a patient-safety event

Most "AI for healthcare" demos stop at a chat box over a vector index. In regulated MedTech that fails in three ways: the model
invents things, retrieval returns plausible-but-wrong or outdated evidence, and nobody can later prove why an action was taken.
[PERSONAL_ANECDOTE_OR_CUSTOMER_STORY_PLACEHOLDER]

## 2. The idea: make the LLM the *last* and *smallest* step

The control plane runs **System 1** first - ontology resolution, graph traversal, calculators and policy rules, all deterministic.
Only then does **System 2**, a bounded LLM, rephrase facts that System 1 already proved. An independent deterministic critic checks
every citation before anything leaves the building, and it fails closed.

[DIAGRAM: Control plane + dual-brain + critic - docs/architecture-diagrams.md section 1]

## 3. Why vector-only RAG is the wrong foundation here

Four concrete failure modes, each with the control-plane answer: missing multi-hop dependencies, semantic neighbours that are not
clinical neighbours, stale labels (the 2008 vs current metformin renal cut-off), and *absence read as safety*. The graph fix: typed
edges (`INTERACTS_WITH{severity}`, `CONTRAINDICATED_FOR`, `REQUIRES_BIOMARKER_THRESHOLD`, `SUPERSEDED_BY`), explicit `node -> edge -> node`
citations, and a rule that a missing edge means **refuse**, not guess.
[DIAGRAM: Cosmos DB graph + semantic layer - section 2]

## 4. The seven pillars in plain English

1. **Producer-critic and dual-brain routing** - deterministic first, LLM second, critic third.
2. **Memory with hygiene** - short-term pruned and bounded; long-term filtered by tenant, effective date and jurisdiction *before* ranking.
3. **Optimistic concurrency** - the stale writer loses, by design.
4. **GovOps sidecar** - every intent and tool call becomes `AUTO_EXECUTE`, `ESCALATE` or `DENY`, with traces and a hash-chained audit log.
5. **Action binding `H(A) == H(B)`** - approve a payload once; any later edit is rejected.
6. **FinOps and circuit breakers** - cost, steps and time are budgets, not hopes.
7. **Human-AI complementarity** - escalation queue with anti-rubber-stamping controls, and a release gate that is an AND over five gates.

## 5. Three businesses, one engine

* **DoctorBot** - PDR-structured monographs + RxNorm/ATC/ICD/LOINC; renal dosing, Major-DDI escalation, stale-label denial.
* **Regulatory copilot** - device and jurisdiction resolution, mandatory-document checklists with exact clauses, QSR -> QMSR style supersession.
* **B2B sourcing** - certificate-expiry validation, MOQ, Incoterms landed cost, hash-bound quotes.

Each is a YAML domain pack: allowed actions and tools, signal-to-disposition policies, budgets, prompts, economics.

## 6. What the demo shows (3 minutes)

[EMBED: terminal recording of `python -m demo.c_suite_showcase`]
Walk the readers through: grounded `AUTO_EXECUTE`, Major-DDI `ESCALATE` with a rejected rubber-stamp, `DENY` on stale label and missing path,
the hallucinating-model block, tenant isolation, OCC rejection, quote-tamper rejection, live unit economics, and a release gate that
honestly says *not ready*.

## 7. Zero-cost to try

Runs offline with a deterministic mock synthesizer; optional free endpoints (Ollama, GitHub Models, Groq, OpenRouter, Gemini) - with a hard
rule: synthetic data only. [LINK: docs/free-llm-endpoints.md]

## 8. Lessons learned and honest limits

* The critic will sometimes reject a correct paraphrase from a weak model - a false deny is cheaper than a false accept.
* The data in the repo is synthetic; real value needs licensed content, clinical validation and a quality system.
* Gate 5 (regulatory evidence) cannot be automated away - it is people and paperwork.
[YOUR_LESSONS_PLACEHOLDER]

## 9. Try it

```bash
git clone [GITHUB_REPO_LINK]
cd medtech-ai-control-plane-doctorbot && pip install -e ".[dev]" && pytest && python -m demo.c_suite_showcase
```

*Disclaimer: reference implementation and demo data only; not medical, regulatory or legal advice.*

---
**Suggested tags:** AI governance, MedTech, clinical decision support, knowledge graph, Azure Cosmos DB, FinOps, human-in-the-loop
**Call to action:** [CTA_PLACEHOLDER - e.g. discuss a pilot / star the repo]
