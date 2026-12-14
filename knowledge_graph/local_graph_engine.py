"""Offline property-graph + hybrid retrieval engine (zero cloud credentials, JSON persisted)."""
from __future__ import annotations

import json
import threading
from datetime import date
from pathlib import Path

from core.occ import StaleWriteError
from knowledge_graph.base import Hop, SearchHit
from knowledge_graph.hybrid_search import hybrid_rank
from knowledge_graph.schema import Edge, EdgeLabel, Vertex, VertexType, visible_partitions


class LocalGraphEngine:
    def __init__(self) -> None:
        self._v: dict[str, Vertex] = {}
        self._e: dict[str, Edge] = {}
        self._out: dict[str, list[str]] = {}
        self._in: dict[str, list[str]] = {}
        self._lock = threading.RLock()

    # ---- writes -----------------------------------------------------------
    def upsert_vertex(self, v: Vertex, expected_version: int | None = None) -> Vertex:
        """Insert/update. With `expected_version`, stale concurrent writers are rejected (OCC)."""
        with self._lock:
            cur = self._v.get(v.id)
            if cur is not None:
                if expected_version is not None and cur.version != expected_version:
                    raise StaleWriteError(v.id, expected_version, cur.version)
                v = v.model_copy(update={"version": cur.version + 1})
            elif expected_version not in (None, 0):
                raise StaleWriteError(v.id, expected_version, 0)
            self._v[v.id] = v
            return v

    def upsert_edge(self, e: Edge) -> Edge:
        with self._lock:
            if e.id not in self._e:
                self._out.setdefault(e.source_id, []).append(e.id)
                self._in.setdefault(e.target_id, []).append(e.id)
            self._e[e.id] = e
            return e

    # ---- reads ------------------------------------------------------------
    def _visible(self, partition_key: str, tenant_id: str) -> bool:
        return partition_key in visible_partitions(tenant_id)

    def get_vertex(self, vid: str, tenant_id: str, as_of: date | None = None) -> Vertex | None:
        v = self._v.get(vid)
        if v is None or not self._visible(v.partition_key, tenant_id):
            return None
        if as_of is not None and not v.is_active(as_of):
            return None
        return v

    def get_edge(self, edge_id: str, tenant_id: str) -> Edge | None:
        e = self._e.get(edge_id)
        return e if e is not None and self._visible(e.partition_key, tenant_id) else None

    def neighbors(
        self, vid: str, tenant_id: str, as_of: date, *,
        labels: list[EdgeLabel] | None = None, direction: str = "out",
    ) -> list[Hop]:
        ids: list[tuple[str, bool]] = []
        if direction in ("out", "both"):
            ids += [(i, True) for i in self._out.get(vid, [])]
        if direction in ("in", "both"):
            ids += [(i, False) for i in self._in.get(vid, [])]
        hops: list[Hop] = []
        for eid, outgoing in ids:
            e = self._e[eid]
            if labels and e.label not in labels:
                continue
            if not self._visible(e.partition_key, tenant_id) or not e.is_active(as_of):
                continue
            far = self.get_vertex(e.target_id if outgoing else e.source_id, tenant_id, as_of)
            if far is not None:
                hops.append(Hop(edge=e, vertex=far))
        return hops

    def is_superseded(self, vid: str, tenant_id: str, as_of: date) -> bool:
        for eid in self._out.get(vid, []):
            e = self._e[eid]
            if e.label == EdgeLabel.SUPERSEDED_BY and self._visible(e.partition_key, tenant_id):
                if e.effective_date is None or e.effective_date <= as_of:
                    return True
        return False

    def hybrid_search(
        self, query: str, tenant_id: str, as_of: date, top_k: int = 5,
        vertex_types: list[VertexType] | None = None,
    ) -> list[SearchHit]:
        docs = {
            v.id: v.text() for v in self._v.values()
            if self._visible(v.partition_key, tenant_id) and v.is_active(as_of)
            and (not vertex_types or v.vtype in vertex_types)
        }
        return [SearchHit(vertex=self._v[i], score=s) for i, s in hybrid_rank(docs, query, top_k)]

    def delete_partition(self, partition_key: str) -> int:
        """Remove every vertex/edge in a partition (used to refresh a tenant's uploaded catalogue)."""
        with self._lock:
            vids = [i for i, v in self._v.items() if v.partition_key == partition_key]
            eids = [i for i, e in self._e.items() if e.partition_key == partition_key]
            for i in vids:
                del self._v[i]
            for i in eids:
                e = self._e.pop(i)
                if i in self._out.get(e.source_id, []):
                    self._out[e.source_id].remove(i)
                if i in self._in.get(e.target_id, []):
                    self._in[e.target_id].remove(i)
        return len(vids) + len(eids)

    # ---- ops --------------------------------------------------------------
    def stats(self) -> dict[str, int]:
        by_type: dict[str, int] = {}
        for v in self._v.values():
            by_type[v.vtype.value] = by_type.get(v.vtype.value, 0) + 1
        return {"vertices": len(self._v), "edges": len(self._e), **{f"v:{k}": n for k, n in sorted(by_type.items())}}

    def vertices(self) -> list[Vertex]:
        return list(self._v.values())

    def edges(self) -> list[Edge]:
        return list(self._e.values())

    def save(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({
            "vertices": [v.model_dump(mode="json") for v in self._v.values()],
            "edges": [e.model_dump(mode="json") for e in self._e.values()],
        }, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "LocalGraphEngine":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        g = cls()
        for v in raw["vertices"]:
            g._v[v["id"]] = Vertex.model_validate(v)
        for e in raw["edges"]:
            g.upsert_edge(Edge.model_validate(e))
        return g
