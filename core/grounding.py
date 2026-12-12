"""Citation/provenance bookkeeping helpers used by System 1 domain handlers."""
from __future__ import annotations

from datetime import date

from core.models import Citation, Fact, PathHop
from knowledge_graph.schema import Edge, Vertex


def hops_from(edges: list[Edge]) -> list[PathHop]:
    return [PathHop(edge_id=e.id, source_id=e.source_id, label=e.label.value, target_id=e.target_id) for e in edges]


class CitationBook:
    def __init__(self) -> None:
        self._items: list[Citation] = []
        self._index: dict[tuple, str] = {}

    def add(
        self, *, edges: list[Edge] | None = None, anchor: Vertex | None = None, snippet: str = "",
        source_url: str | None = None, effective_date: date | None = None, monograph_id: str | None = None,
    ) -> str:
        hops = hops_from(edges or [])
        key = (tuple(h.edge_id for h in hops), anchor.id if anchor else None)
        if key in self._index:
            return self._index[key]
        cid = f"C{len(self._items) + 1}"
        self._items.append(Citation(
            citation_id=cid, kind="graph_path" if hops else "record", hops=hops, anchor_vertex_id=anchor.id if anchor else None,
            source_url=source_url or (edges[-1].source_url if edges else (anchor.source_url if anchor else None)),
            effective_date=effective_date or (edges[-1].effective_date if edges else (anchor.effective_date if anchor else None)),
            monograph_id=monograph_id, snippet=snippet[:240],
        ))
        self._index[key] = cid
        return cid

    @property
    def items(self) -> list[Citation]:
        return list(self._items)


class FactBook:
    def __init__(self) -> None:
        self._items: list[Fact] = []

    def add(self, text: str, citation_ids: list[str], **data) -> Fact:
        f = Fact(fact_id=f"F{len(self._items) + 1}", text=text, citation_ids=list(dict.fromkeys(citation_ids)), data=data)
        self._items.append(f)
        return f

    @property
    def items(self) -> list[Fact]:
        return list(self._items)
