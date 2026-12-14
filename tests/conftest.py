from __future__ import annotations

from datetime import date

import pytest

from core.control_plane import ControlPlane
from core.settings import Settings
from knowledge_graph.seed import build_demo_graph
from ontology.semantic_resolver import SemanticResolver

REF = date(2026, 6, 1)


@pytest.fixture(scope="session")
def resolver() -> SemanticResolver:
    return SemanticResolver()


@pytest.fixture(scope="session")
def graph(resolver):
    return build_demo_graph(resolver)


@pytest.fixture
def cp() -> ControlPlane:
    return ControlPlane.build(Settings(hitl_min_review_seconds=0.0), today=lambda: REF)


@pytest.fixture(scope="module")
def live_env(tmp_path_factory):
    """Real-data ingestion replayed offline from captured public API responses (warfarin, aspirin, metformin, pulse oximeter)."""
    from ingest.run import run_ingestion
    from tests.fakes import DDINTER_CSV, fake_client

    d = tmp_path_factory.mktemp("live")
    dd = d / "ddinter"
    dd.mkdir()
    (dd / "ddinter_downloads_code_A.csv").write_text(DDINTER_CSV, encoding="utf-8")
    s = Settings(data_mode="live", data_dir=str(d), hitl_min_review_seconds=0.0, binding_secret="test-secret")
    rep = run_ingestion(s, drugs=["warfarin", "aspirin", "metformin"], ddinter_dir=dd, client=fake_client(), log=lambda m: None)
    return {"settings": s, "report": rep, "dir": d}


@pytest.fixture
def live_cp(live_env) -> ControlPlane:
    return ControlPlane.build(live_env["settings"], today=lambda: date(2027, 1, 15))
