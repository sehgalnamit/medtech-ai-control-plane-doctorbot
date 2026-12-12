# Business case and ROI

> **Every figure below is an illustrative model assumption, not a forecast, benchmark or customer result.**
> Replace the defaults in [`core/finops/roi_model.py`](../core/finops/roi_model.py) with your own measured data
> before using any number in a business case. The live FinOps meter (`/v1/finops/summary`) replaces the assumptions with
> measured per-request values as soon as the system runs.

## The economic argument in one paragraph

In regulated MedTech the dominant cost of AI is not inference - it is **human review time, rework, and the tail risk of one
wrong answer**. The control plane attacks all three: System 1 answers (or refuses) deterministically at near-zero marginal cost;
the LLM is a bounded, cheap synthesis step that is skipped entirely on `DENY` and on deterministic-only routes; and an
independent critic plus fail-closed policy turns "possible hallucination" into a counted, auditable `DENY`/`ESCALATE`
instead of a silent error.

## Where the money moves

```mermaid
flowchart LR
    REQ["Request"]:::a --> S1["System 1<br/>deterministic<br/>about $0 marginal"]:::b
    S1 -->|DENY| D["No LLM spend<br/>no review cost<br/>risk avoided"]:::c
    S1 -->|deterministic-only| R["Rendered from graph<br/>no LLM spend"]:::b
    S1 -->|synthesis| L["System 2 LLM<br/>cents or fractions of a cent"]:::d
    L --> CR["Critic<br/>no extra LLM cost"]:::e
    CR -->|ESCALATE| H["Human review<br/>pre-assembled evidence,<br/>minutes not hours"]:::f
    CR -->|AUTO_EXECUTE| V["Value realised<br/>analyst minutes saved"]:::g
    H --> V
    classDef a fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef b fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef c fill:#fecaca,stroke:#b91c1c,color:#7f1d1d
    classDef d fill:#fef9c3,stroke:#ca8a04,color:#713f12
    classDef e fill:#fee2e2,stroke:#dc2626,color:#7f1d1d
    classDef f fill:#fde68a,stroke:#d97706,color:#78350f
    classDef g fill:#bbf7d0,stroke:#15803d,color:#14532d
```

## Unit economics in the product (`core/finops/meter.py`)

Per request, per use case and per tenant the control plane records: tokens, inference cost (billed and at a *reference*
price, so free/local models still show meaningful economics), amortised infra cost, revenue, gross margin, analyst minutes
saved (full for `AUTO_EXECUTE`, a configurable fraction for `ESCALATE`, zero for `DENY`) and labour value.
`FINOPS_COST_BASIS=reference|actual` selects which cost drives margin.

Hard **circuit breakers** (`core/finops/circuit_breaker.py`) cap steps, retries, tokens, cost and wall-clock per request;
a trip becomes an auditable `DENY`, never a runaway loop.

## Three illustrative scenarios (`python -c "from core.finops.roi_model import run_all_illustrative as r; print(r())"`)

### 1. DoctorBot SaaS

| Assumption (editable) | Default |
|---|---|
| Paying clinicians | 5,000 |
| Price per clinician per month | $49 |
| Queries per clinician per month | 120 |
| Inference + infra per query | $0.004 + $0.0015 |
| Escalation rate / pharmacist cost per review | 3% / $2.00 |
| Graph hosting + content licensing + support per month | $4.5k + $12k + $6k |

| Output | Result |
|---|---|
| Monthly revenue | $245,000 |
| Monthly COGS (inference, infra, pharmacist review, fixed) | $61,800 |
| **Gross margin** | **74.8%** |
| Fully loaded cost per query | $0.103 |
| Break-even clinicians | 547 |

Sensitivity to watch: **escalation rate** and **content licensing** dominate; inference is about 1-2% of COGS.

### 2. Internal regulatory / CRO productivity

| Assumption | Default |
|---|---|
| Submissions per year | 40 |
| Manual hours per submission / automatable fraction | 120 h / 35% |
| Loaded rate | $95/h |
| Rework cycles avoided per year x cost | 12 x $8,000 |
| Platform cost per year | $180,000 |

Result: 1,680 hours saved, $255.6k gross benefit, **$75.6k net, 42% ROI, 8.5-month payback**.
The deterministic checklist (mandatory documents with exact clauses) is the main driver of avoided rework.

### 3. B2B healthcare sourcing

| Assumption | Default |
|---|---|
| RFQs per year / auto-execute rate | 12,000 / 70% |
| Manual vs automated minutes per RFQ | 45 vs 8 |
| Analyst rate | $60/h |
| Compliance error rate before -> after | 3.0% -> 0.5% |
| Cost per compliance error | $2,500 |
| Platform cost per year | $250,000 |

Result: 5,180 hours saved, 300 errors avoided; **$810.8k net, 324% ROI, 2.8-month payback**. Expired-certificate
exclusion and hash-bound quotes are what convert "faster" into "fewer expensive mistakes".

## What the CFO should ask for next

1. Replace assumptions with 4 weeks of measured data from the FinOps meter (cost per resolved request, escalation rate, minutes saved).
2. Put a cost ceiling per use case in each `domain.yaml` (`finops_limits`) and review the breaker-trip rate weekly.
3. Treat the **escalation rate** as the primary margin lever: every new graph edge or calculator that converts an `ESCALATE` into a safe `AUTO_EXECUTE` is direct margin.
4. Track avoided-incident value separately; it is real but should not be mixed into the labour-savings figure.

## Risks that the numbers do not capture

* Clinical validation, notified-body/agency engagement and licensed-content costs (Gate 5 evidence) are real programme costs.
* Regulatory status of clinical decision support software varies by jurisdiction and intended use; see
  [`clinical-safety-and-intended-use.md`](clinical-safety-and-intended-use.md).
