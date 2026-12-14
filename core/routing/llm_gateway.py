"""Multi-provider, model-agnostic LLM gateway controlled by `LLM_PROVIDER`.

mock               $0, no network: deterministic synthesizer grounded in the supplied FACTS_JSON (default)
ollama             $0 local open-weight models (OpenAI-compatible, http://localhost:11434/v1)
free_cloud         $0 free-tier OpenAI-compatible APIs (GitHub Models, Groq, OpenRouter, Gemini...) - SYNTHETIC data only
openai_compatible  OpenAI / Anthropic OpenAI-compat / private gateways
azure_openai       Azure OpenAI / Microsoft Foundry v1 API (API key or Entra ID), ZDR posture
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Protocol

import httpx
from pydantic import BaseModel

from core.safety.guards import redact_phi
from core.settings import Settings
from memory.context_builder import PromptParts


class LLMError(Exception):
    pass


class LLMResponse(BaseModel):
    text: str
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    actual_cost_usd: float = 0.0
    reference_cost_usd: float = 0.0
    latency_ms: float = 0.0
    fallback_used: bool = False
    phi_findings: list[str] = []
    note: str = ""


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


class Provider(Protocol):
    name: str
    model: str
    billable: bool
    external: bool

    def complete(self, parts: PromptParts, max_tokens: int) -> tuple[str, int | None, int | None]: ...


class MockProvider:
    """Deterministic, offline. `mode` lets the demo/tests simulate a misbehaving model."""

    name = "mock"
    billable = False
    external = False

    def __init__(self, mode: str = "grounded", model: str = "mock-grounded-synthesizer-v1"):
        self.mode, self.model = mode, model

    @staticmethod
    def _facts(prompt: str) -> list[dict[str, Any]]:
        m = re.search(r"FACTS_JSON:\n(.*?)\nEND_FACTS", prompt, re.S)
        return json.loads(m.group(1)) if m else []

    def complete(self, parts: PromptParts, max_tokens: int) -> tuple[str, int | None, int | None]:
        facts = self._facts(parts.render())
        if not facts:
            return "INSUFFICIENT_GROUNDING", None, None
        lines = []
        for f in facts:
            tags = "".join(f["cite"]) if self.mode != "uncited" else ""
            lines.append(f"- {f['text']} {tags}".rstrip())
        if self.mode == "hallucinate":  # fabricated, but cited to a real id, to prove the critic catches it
            first = (facts[0]["cite"] or ["[C1]"])[0]
            lines.append(f"- Naproxen 500 mg every 4 hours is also recommended for analgesia {first}")
        return "\n".join(lines), None, None


class OpenAICompatProvider:
    external = True

    def __init__(self, name: str, base_url: str, api_key: str, model: str, *, billable: bool, extra_headers: dict[str, str] | None = None,
                 timeout: float = 45.0, auth_header: str = "Authorization"):
        self.name, self.base_url, self.api_key, self.model = name, base_url.rstrip("/"), api_key, model
        self.billable, self.timeout, self.extra = billable, timeout, extra_headers or {}
        self.auth_header = auth_header

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json", **self.extra}
        if self.api_key:
            h[self.auth_header] = f"Bearer {self.api_key}" if self.auth_header == "Authorization" else self.api_key
        return h

    def complete(self, parts: PromptParts, max_tokens: int) -> tuple[str, int | None, int | None]:
        user = "\n\n".join(p for p in (parts.tenant_context, parts.session_context, parts.facts_block, parts.question) if p)
        body = {
            "model": self.model, "temperature": 0, "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": parts.static_prefix}, {"role": "user", "content": user}],
        }
        try:
            r = httpx.post(f"{self.base_url}/chat/completions", headers=self._headers(), json=body, timeout=self.timeout)
            r.raise_for_status()
            data = r.json()
            text = data["choices"][0]["message"]["content"] or ""
            u = data.get("usage") or {}
            return text, u.get("prompt_tokens"), u.get("completion_tokens")
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
            raise LLMError(f"{self.name} call failed: {exc}") from exc


class AzureOpenAIProvider(OpenAICompatProvider):
    """Azure OpenAI / Microsoft Foundry v1 API. The `model` is the deployment name."""

    def __init__(self, endpoint: str, deployment: str, api_key: str = ""):
        super().__init__("azure_openai", endpoint.rstrip("/") + "/openai/v1", api_key, deployment, billable=True)
        self._token: str | None = None

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.api_key:
            h["api-key"] = self.api_key
        else:  # Entra ID (keyless) - recommended
            from azure.identity import DefaultAzureCredential  # lazy

            self._token = self._token or DefaultAzureCredential().get_token("https://cognitiveservices.azure.com/.default").token
            h["Authorization"] = f"Bearer {self._token}"
        return h


class VertexAIProvider(OpenAICompatProvider):
    """Vertex AI Gemini via its OpenAI-compatible endpoint; ADC / workload identity, no API key."""

    def __init__(self, project: str, location: str, model: str):
        base = f"https://{location}-aiplatform.googleapis.com/v1beta1/projects/{project}/locations/{location}/endpoints/openapi"
        super().__init__("vertex_ai", base, "", model, billable=True)
        self._creds: Any = None

    def _headers(self) -> dict[str, str]:
        import google.auth  # lazy: pip install .[gcp]
        from google.auth.transport.requests import Request

        if self._creds is None:
            self._creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        if not self._creds.valid:
            self._creds.refresh(Request())
        return {"Content-Type": "application/json", "Authorization": f"Bearer {self._creds.token}"}


class LLMGateway:
    def __init__(self, provider: Provider, settings: Settings, fallback: Provider | None = None):
        self.provider, self.settings = provider, settings
        self.fallback = fallback if settings.llm_fallback_to_mock else None

    # ---- construction -------------------------------------------------------
    @classmethod
    def from_settings(cls, s: Settings) -> "LLMGateway":
        mock = MockProvider()
        p: Provider = mock
        name = s.llm_provider
        if name == "azure_openai" and s.azure_openai_endpoint and s.azure_openai_deployment:
            p = AzureOpenAIProvider(s.azure_openai_endpoint, s.azure_openai_deployment, s.azure_openai_api_key)
        elif name == "vertex_ai" and s.vertex_project:
            p = VertexAIProvider(s.vertex_project, s.vertex_location, s.llm_model_name or "google/gemini-2.0-flash")
        elif name == "openai_compatible" and s.openai_api_key:
            p = OpenAICompatProvider("openai_compatible", s.openai_base_url, s.openai_api_key, s.llm_model_name or "gpt-4o-mini", billable=True)
        elif name == "ollama":
            p = OpenAICompatProvider("ollama", s.ollama_base_url, "", s.llm_model_name or "llama3.2:3b", billable=False)
            p.external = False  # type: ignore[misc]
        elif name == "free_cloud" and s.free_llm_base_url and s.free_llm_api_key:
            p = OpenAICompatProvider("free_cloud", s.free_llm_base_url, s.free_llm_api_key, s.llm_model_name or "openai/gpt-4.1-mini", billable=False)
        return cls(p, s, fallback=mock)

    # ---- inference ----------------------------------------------------------
    def _cost(self, pt: int, ct: int) -> float:
        return pt / 1e6 * self.settings.llm_price_in_per_1m + ct / 1e6 * self.settings.llm_price_out_per_1m

    def complete(self, parts: PromptParts, max_tokens: int = 700) -> LLMResponse:
        findings: list[str] = []
        send = parts
        if self.settings.phi_redaction and self.provider.external:
            red_q, f1 = redact_phi(parts.question)
            red_s, f2 = redact_phi(parts.session_context)
            findings = sorted(set(f1 + f2))
            send = parts.model_copy(update={"question": red_q, "session_context": red_s})
        t0 = time.perf_counter()
        used, fallback_used, note = self.provider, False, ""
        try:
            text, pt, ct = used.complete(send, max_tokens)
        except Exception as exc:  # noqa: BLE001 - provider/network/credential failure
            if self.fallback is None:
                raise LLMError(str(exc)) from exc
            used, fallback_used, note = self.fallback, True, f"fell back to mock: {exc}"
            text, pt, ct = used.complete(parts, max_tokens)
        pt = pt if pt is not None else estimate_tokens(send.render())
        ct = ct if ct is not None else estimate_tokens(text)
        ref = self._cost(pt, ct)
        return LLMResponse(
            text=text.strip(), provider=used.name, model=used.model, prompt_tokens=pt, completion_tokens=ct,
            actual_cost_usd=ref if used.billable else 0.0, reference_cost_usd=ref,
            latency_ms=(time.perf_counter() - t0) * 1000, fallback_used=fallback_used, phi_findings=findings, note=note,
        )
