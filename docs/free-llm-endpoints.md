# Free / $0 LLM endpoints for the demo

The control plane works with **no LLM at all** (the default `mock` provider is deterministic and grounded). A real model is
only needed if you want to show natural-language synthesis. Pick one option, set it in `.env`, then run:

```
python -m demo.check_llm          # confirms the endpoint works AND that the model obeys the citation contract
python -m demo.c_suite_showcase   # full walkthrough with that model
```

> **Safety rule for every free option:** use **synthetic data only**. Free tiers are not covered by a BAA, may log prompts and
> may train on them. The gateway redacts obvious PHI/PII (`PHI_REDACTION=true`) before any external call, but that is
> defence-in-depth, not de-identification.

| # | Option | Cost | Needs | Best for |
|---|---|---|---|---|
| 1 | **Ollama (local)** | $0, offline | Install Ollama, ~2-5 GB disk | Air-gapped demos, privacy story, no rate limits |
| 2 | **GitHub Models** | Free tier with your GitHub account | A GitHub personal access token (`models` permission) | Easiest hosted option; GPT-4.1 / Llama class models |
| 3 | **Groq** | Free tier | Free API key | Very fast open-weight models |
| 4 | **OpenRouter `:free` models** | Free daily quota | Free API key | Trying many open models |
| 5 | **Google Gemini API** | Free tier | Free API key (AI Studio) | Large context, OpenAI-compatible endpoint |
| 6 | **Azure free credits -> Azure OpenAI** | Credits | Azure account | The "production-shaped" demo (set `LLM_PROVIDER=azure_openai`) |

Free-tier limits and model names change often - check each provider's page before the demo. The values below were current when written.

## 1. Ollama - local open-weight models ($0)

```bash
# install from https://ollama.com/download, then:
ollama pull llama3.2:3b          # small and fast; for stricter citation following try llama3.1:8b or qwen2.5:7b
```

`.env`:

```
LLM_PROVIDER=ollama
LLM_MODEL_NAME=llama3.2:3b
OLLAMA_BASE_URL=http://localhost:11434/v1
```

Docker alternative: `docker compose --profile ollama up --build` then `docker compose exec ollama ollama pull llama3.2:3b`
(and set `OLLAMA_BASE_URL=http://ollama:11434/v1`). Local inference is treated as non-external, so no redaction is applied
(data never leaves the machine).

## 2. GitHub Models (hosted, free tier)

1. GitHub -> Settings -> Developer settings -> Personal access tokens -> generate a token with the **`models`** (read) permission.
2. `.env`:

```
LLM_PROVIDER=free_cloud
FREE_LLM_BASE_URL=https://models.github.ai/inference
FREE_LLM_API_KEY=<your GitHub token>
LLM_MODEL_NAME=openai/gpt-4.1-mini
```

Notes: model ids are `publisher/name` (browse them at <https://github.com/marketplace/models>). Free-tier requests are
rate-limited per minute/day and have small input/output token caps (roughly 8K in / 4K out) - plenty for this demo.

## 3. Groq

Create a key at <https://console.groq.com>, then:

```
LLM_PROVIDER=free_cloud
FREE_LLM_BASE_URL=https://api.groq.com/openai/v1
FREE_LLM_API_KEY=<groq key>
LLM_MODEL_NAME=llama-3.3-70b-versatile
```

## 4. OpenRouter free models

Create a key at <https://openrouter.ai>, choose a model whose id ends in `:free`:

```
LLM_PROVIDER=free_cloud
FREE_LLM_BASE_URL=https://openrouter.ai/api/v1
FREE_LLM_API_KEY=<openrouter key>
LLM_MODEL_NAME=meta-llama/llama-3.3-70b-instruct:free
```

## 5. Google Gemini (OpenAI-compatible endpoint)

Create a key in Google AI Studio, then:

```
LLM_PROVIDER=free_cloud
FREE_LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
FREE_LLM_API_KEY=<gemini key>
LLM_MODEL_NAME=gemini-2.0-flash
```

## 6. Azure OpenAI / Microsoft Foundry (credits)

```
LLM_PROVIDER=azure_openai
AZURE_OPENAI_ENDPOINT=https://<resource>.openai.azure.com
AZURE_OPENAI_DEPLOYMENT=<deployment name>
AZURE_OPENAI_API_KEY=<key>          # leave empty to use Entra ID (DefaultAzureCredential) - preferred
```

The gateway calls the v1 API at `<endpoint>/openai/v1/chat/completions` with the deployment name as the model.
`infra/azure/main.bicep` provisions this keyless (Entra ID + managed identity) with private endpoints.

## 7. Google Vertex AI (credits / production)

```
LLM_PROVIDER=vertex_ai
VERTEX_PROJECT=<gcp project id>
VERTEX_LOCATION=us-central1
LLM_MODEL_NAME=google/gemini-2.0-flash
```

Needs `pip install ".[gcp]"` and Application Default Credentials (`gcloud auth application-default login`, or the Cloud Run service account). No API key is used.
The free Gemini API (option 5) is the zero-cost alternative. See [deployment-gcp.md](deployment-gcp.md) for the Terraform deployment.

## What "works" means: the citation contract

The model must (a) use only supplied facts, (b) end every claim with its `[C#]` tags, (c) copy numbers verbatim. The **critic**
enforces this. Small or poorly instruction-tuned models sometimes break the format; the result is a **`DENY` (fail-closed)**, not a
wrong answer - which is the point. If `python -m demo.check_llm` reports critic issues, switch to a larger model
(for example Llama 3.3 70B or GPT-4.1-mini class). Temperature is fixed at 0.

## Behaviour when something is wrong

| Situation | Result |
|---|---|
| Provider selected but key missing | Gateway silently selects the `mock` provider (visible in `/health` and `check_llm`) |
| Network error / rate limit / 5xx | With `LLM_FALLBACK_TO_MOCK=true` (default): falls back to the `mock` synthesizer immediately (`fallback_used=true`). With it `false`: one bounded retry (circuit breaker), then `DENY` (fail-closed) |
| Model output ungrounded | Critic -> `DENY` |

## Cost accounting for free providers

Billed cost is `$0`, but FinOps also records a **reference cost** at `LLM_PRICE_PER_1M_INPUT/OUTPUT` so the unit-economics story
(margin, cost per request) stays meaningful. `FINOPS_COST_BASIS=actual` switches the meter to billed cost.
