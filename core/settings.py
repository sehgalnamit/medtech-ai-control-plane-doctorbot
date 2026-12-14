"""Environment-driven settings (tiny .env loader, no extra dependency)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _b(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


class Settings(BaseModel):
    llm_provider: Literal["mock", "ollama", "free_cloud", "openai_compatible", "azure_openai", "vertex_ai"] = "mock"
    llm_model_name: str = ""
    llm_fallback_to_mock: bool = True
    phi_redaction: bool = True
    llm_price_in_per_1m: float = 0.15
    llm_price_out_per_1m: float = 0.60
    finops_cost_basis: Literal["reference", "actual"] = "reference"

    ollama_base_url: str = "http://localhost:11434/v1"
    free_llm_base_url: str = ""
    free_llm_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_api_key: str = ""
    azure_openai_endpoint: str = ""
    azure_openai_api_key: str = ""
    azure_openai_deployment: str = ""
    vertex_project: str = ""
    vertex_location: str = "us-central1"

    # demo = bundled synthetic data, in-memory | live = ingested real public data, persisted under data_dir
    data_mode: Literal["demo", "live"] = "demo"
    data_dir: str = "./data"
    graph_backend: Literal["local", "sqlite", "cosmos"] = "local"
    graph_db_path: str = ""
    cosmos_endpoint: str = ""
    cosmos_key: str = ""
    cosmos_database: str = "medtech_cp"
    cosmos_container: str = "graph"
    cosmos_gremlin_endpoint: str = ""
    cosmos_gremlin_key: str = ""

    binding_secret: str = "dev-only-change-me"
    audit_log_path: str = ""
    long_term_memory_path: str = ""
    api_keys: str = ""
    admin_key: str = ""
    hitl_min_review_seconds: float = 5.0
    openfda_api_key: str = ""
    validation_min_cases: int = 30
    validation_min_review_seconds: float = 10.0

    @property
    def live(self) -> bool:
        return self.data_mode == "live"

    def data_path(self, *parts: str) -> Path:
        return Path(self.data_dir).joinpath(*parts)

    def graph_path(self) -> Path:
        return Path(self.graph_db_path) if self.graph_db_path else self.data_path("graph.sqlite")

    def ontology_paths(self) -> tuple[Path, Path]:
        d = self.data_path("ontology")
        return d / "rxnorm_ingested.json", d / "devices_ingested.json"


def load_settings(env_file: str | Path | None = ".env") -> Settings:
    if env_file:
        _load_dotenv(Path(env_file))
    e = os.environ.get
    mode = (e("DATA_MODE") or "demo").strip().lower()
    return Settings(
        llm_provider=(e("LLM_PROVIDER") or "mock").strip().lower(),  # type: ignore[arg-type]
        llm_model_name=e("LLM_MODEL_NAME", ""),
        llm_fallback_to_mock=_b("LLM_FALLBACK_TO_MOCK", True),
        phi_redaction=_b("PHI_REDACTION", True),
        llm_price_in_per_1m=_f("LLM_PRICE_PER_1M_INPUT", 0.15),
        llm_price_out_per_1m=_f("LLM_PRICE_PER_1M_OUTPUT", 0.60),
        finops_cost_basis=(e("FINOPS_COST_BASIS") or "reference").strip().lower(),  # type: ignore[arg-type]
        ollama_base_url=e("OLLAMA_BASE_URL") or "http://localhost:11434/v1",
        free_llm_base_url=e("FREE_LLM_BASE_URL", ""),
        free_llm_api_key=e("FREE_LLM_API_KEY", ""),
        openai_base_url=e("OPENAI_BASE_URL") or "https://api.openai.com/v1",
        openai_api_key=e("OPENAI_API_KEY", ""),
        azure_openai_endpoint=e("AZURE_OPENAI_ENDPOINT", ""),
        azure_openai_api_key=e("AZURE_OPENAI_API_KEY", ""),
        azure_openai_deployment=e("AZURE_OPENAI_DEPLOYMENT", ""),
        vertex_project=e("VERTEX_PROJECT") or e("GOOGLE_CLOUD_PROJECT") or "",
        vertex_location=e("VERTEX_LOCATION") or "us-central1",
        data_mode=mode,  # type: ignore[arg-type]
        data_dir=e("DATA_DIR") or "./data",
        graph_backend=(e("GRAPH_BACKEND") or ("sqlite" if mode == "live" else "local")).strip().lower(),  # type: ignore[arg-type]
        graph_db_path=e("GRAPH_DB_PATH", ""),
        cosmos_endpoint=e("COSMOS_ENDPOINT", ""),
        cosmos_key=e("COSMOS_KEY", ""),
        cosmos_database=e("COSMOS_DATABASE") or "medtech_cp",
        cosmos_container=e("COSMOS_CONTAINER") or "graph",
        cosmos_gremlin_endpoint=e("COSMOS_GREMLIN_ENDPOINT", ""),
        cosmos_gremlin_key=e("COSMOS_GREMLIN_KEY", ""),
        binding_secret=e("BINDING_SECRET") or "dev-only-change-me",
        audit_log_path=e("AUDIT_LOG_PATH", ""),
        long_term_memory_path=e("LONG_TERM_MEMORY_PATH", ""),
        api_keys=e("API_KEYS", ""),
        admin_key=e("ADMIN_KEY", ""),
        hitl_min_review_seconds=_f("HITL_MIN_REVIEW_SECONDS", 5.0),
        openfda_api_key=e("OPENFDA_API_KEY", ""),
        validation_min_cases=int(_f("VALIDATION_MIN_CASES", 30)),
        validation_min_review_seconds=_f("VALIDATION_MIN_REVIEW_SECONDS", 10.0),
    )
