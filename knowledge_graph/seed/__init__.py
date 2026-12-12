"""Demo knowledge-graph builder (offline, deterministic)."""
from __future__ import annotations

from knowledge_graph.local_graph_engine import LocalGraphEngine
from knowledge_graph.seed.clinical import seed_clinical
from knowledge_graph.seed.regulatory import seed_regulatory
from knowledge_graph.seed.sourcing import seed_sourcing
from ontology.semantic_resolver import SemanticResolver


def build_demo_graph(resolver: SemanticResolver | None = None) -> LocalGraphEngine:
    g = LocalGraphEngine()
    seed_clinical(g)
    seed_regulatory(g, resolver)
    seed_sourcing(g)
    return g


def seed_into(graph, resolver: SemanticResolver | None = None) -> dict:
    """Seed any GraphStore (e.g. CosmosGraphEngine) with the demo reference graph."""
    return {
        "clinical": seed_clinical(graph),
        "regulatory": seed_regulatory(graph, resolver),
        "sourcing": seed_sourcing(graph),
    }
