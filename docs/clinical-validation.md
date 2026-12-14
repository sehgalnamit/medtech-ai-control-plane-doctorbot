# Clinical validation workbench and licensed interaction data

Two things stand between this repo and a clinically credible product: **licensed interaction data** and **documented clinician validation**.
Neither can be produced by code alone. This repo now gives you the plumbing so both are explicit, auditable and cheap to repeat.

## 1. Plug in a licensed interaction source

DDInter (default) is non-commercial. A licensed feed (Medi-Span, Lexicomp, PDR, ...) loads from a CSV through the same graph edges, so nothing else changes.

```bash
python -m ingest.run --interaction-csv feed.csv --interaction-name "Vendor X" \
   --interaction-licence "Commercial licence #123" --interaction-commercial-ok
```

| Column | Required | Notes |
|---|---|---|
| `drug_a`, `drug_b` | yes | ingredient names (matched to ingested drugs; others are counted as `unmatched`) |
| `severity` | yes | `Major` / `Severe` / `Contraindicated` -> Major; `Moderate`; `Minor` / `Mild` -> Mild |
| `mechanism`, `management` | no | shown to clinicians and cited |
| `confidence` | no | 0-1, default 0.9; below the domain threshold (0.7) the pair escalates |
| `evidence_url` | no | per-pair citation link |

* DDInter is skipped when a licensed feed is given (add `--with-ddinter` to load both; licensed rows win on conflicts).
* `--interaction-commercial-ok` is **your attestation** that you hold the licence. It is stored in `provenance.json`, shown in the UI, and drives the
  "licensed data sources recorded" check in Gate 5. Without it, or while DDInter is loaded, that check stays red.
* Bad rows are reported (`row_errors`), not silently dropped.

## 2. Clinician validation workbench (Clinical validation tab / `/v1/validation/*`)

```mermaid
flowchart LR
    G["Suggested cases from the graph<br/>lookups, DDI by severity, dosing,<br/>negatives"]:::a --> C["Cases: real system output<br/>+ facts + citations + data version"]:::b
    I["Clinician-written cases (CSV)"]:::a --> C
    C --> R["Two independent reviewers<br/>open case, min review time,<br/>verdict + comment"]:::c
    R -->|disagree or unclear| J["Adjudication<br/>(a third person)"]:::d
    R -->|unanimous| F["Final verdict"]:::e
    J --> F
    F --> S{"Thresholds met?<br/>cases, rate, 0 unsafe,<br/>nothing stale"}:::f
    S -->|yes| SO["Sign-off: who, credential,<br/>statement, data version"]:::g
    SO --> G5["Gate 5: clinical validation = true"]:::g
    SO --> GS["Validated cases become<br/>a regression golden set"]:::g
    CH["Re-ingestion, new case,<br/>or re-opened case"]:::h -.->|invalidates| SO
    classDef a fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef b fill:#ede9fe,stroke:#7c3aed,color:#3b0764
    classDef c fill:#fef9c3,stroke:#ca8a04,color:#713f12
    classDef d fill:#fee2e2,stroke:#dc2626,color:#7f1d1d
    classDef e fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef f fill:#fde68a,stroke:#d97706,color:#78350f
    classDef g fill:#bbf7d0,stroke:#15803d,color:#14532d
    classDef h fill:#fecaca,stroke:#b91c1c,color:#7f1d1d
```

**Verdicts:** `correct` (appropriate and faithful to the cited sources), `incorrect` (wrong or misleading), `unsafe` (could cause harm, for example a Major pair that auto-executed),
`unclear` (needs adjudication).

**Rules the system enforces** (each is tested):
* a case's creator cannot review it; a reviewer reviews a case once; a case must be opened before it can be reviewed;
* minimum review time (`VALIDATION_MIN_REVIEW_SECONDS`, default 10 s) and a mandatory comment for anything other than `correct`;
* at least two distinct reviewers, unanimous, or an adjudicator who is a different person;
* sign-off requires `VALIDATION_MIN_CASES` (default 30) decided cases, correct-rate >= 95%, zero `unsafe`, no case on stale reference data, plus a credential and a
  statement of at least 30 characters;
* sign-off is **invalidated automatically** when reference data changes (a hash of the global graph), when cases are added, or when a case is re-opened;
* every review, adjudication and sign-off is written to the hash-chained audit log.

**Workflow:** `POST /v1/validation/cases/generate` (admin) -> reviewers `GET /v1/validation/cases?reviewer_id=...`, `POST .../open`, `POST .../review` -> `POST .../adjudicate` ->
`GET /v1/validation/summary` -> `POST /v1/validation/signoff`. `GET /v1/validation/golden` exports the validated cases; once signed off they are also run by `GET /v1/readiness`
as regression tests, so a later data change that alters a validated answer is caught.

### What this does NOT do
* It does not verify that a reviewer is a qualified clinician. The credential is free text: your organisation must control who gets a reviewer identity (use `API_KEYS`).
* A completed sign-off is evidence for your quality system, not clinical or regulatory approval. Intended use, risk management (ISO 14971), software lifecycle (IEC 62304),
  and any regulatory submission remain your responsibility. See [clinical-safety-and-intended-use.md](clinical-safety-and-intended-use.md).
* Suggested cases are a starting set drawn from the graph, not a clinical test plan. Have clinicians add cases for the patient groups, drugs and failure modes that matter to you.

## Cost reality
Software, test sets and this workbench are free. Real costs are a licensed interaction feed, clinician review time (each case takes a few minutes; 30 cases x 2 reviewers is
roughly a day of clinician time), and any regulatory/quality work. Cloud and LLM usage can stay on free tiers while you validate.
