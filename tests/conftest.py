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
