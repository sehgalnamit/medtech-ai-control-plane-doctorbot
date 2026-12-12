"""GraphStore protocol + shared traversal helpers."""
from __future__ import annotations

from datetime import date
from typing import Protocol

from pydantic import BaseModel

from knowledge_graph.schema import Edge, EdgeLabel, Vertex, VertexType


class Hop(BaseModel):
    edge: Edge
    vertex: Vertex  # the vertex at the far end of the edge (relative to the traversal direction)


class SearchHit(BaseModel):
    vertex: Vertex
    score: float
    retrieval: str = "hybrid_vector_lexical"  # NOT a graph path: never valid grounding for clinical claims


class GraphStore(Protocol):
    def upsert_vertex(self, v: Vertex, expected_version: int | None = None) -> Vertex: ...
    def upsert_edge(self, e: Edge) -> Edge: ...
    def get_vertex(self, vid: str, tenant_id: str, as_of: date | None = None) -> Vertex | None: ...
    def get_edge(self, edge_id: str, tenant_id: str) -> Edge | None: ...
    def neighbors(
        self, vid: str, tenant_id: str, as_of: date, *,
        labels: list[EdgeLabel] | None = None, direction: str = "out",
    ) -> list[Hop]: ...
    def is_superseded(self, vid: str, tenant_id: str, as_of: date) -> bool: ...
    def hybrid_search(
        self, query: str, tenant_id: str, as_of: date, top_k: int = 5,
        vertex_types: list[VertexType] | None = None,
    ) -> list[SearchHit]: ...


def bfs_paths(
    store: GraphStore, src: str, dst: str, tenant_id: str, as_of: date, *,
    max_hops: int = 3, labels: list[EdgeLabel] | None = None,
) -> list[list[Edge]]:
    """Bounded multi-hop path finder (undirected over typed edges). Returns edge lists."""
    results: list[list[Edge]] = []
    frontier: list[tuple[str, list[Edge], set[str]]] = [(src, [], {src})]
    for _ in range(max_hops):
        nxt: list[tuple[str, list[Edge], set[str]]] = []
        for node, path, seen in frontier:
            for h in store.neighbors(node, tenant_id, as_of, labels=labels, direction="both"):
                far = h.vertex.id
                if far in seen:
                    continue
                new_path = [*path, h.edge]
                if far == dst:
                    results.append(new_path)
                else:
                    nxt.append((far, new_path, seen | {far}))
        frontier = nxt
        if not frontier:
            break
    return results
