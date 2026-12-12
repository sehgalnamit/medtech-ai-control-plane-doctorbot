"""Long-term memory: episodic decision audit, verified facts, tenant policies.

Hard filters (applied BEFORE ranking): tenant scope, effective/expiry window, jurisdiction.
Expired labels, superseded circulars and other tenants' records can never surface.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Callable

from core.occ import StaleWriteError, VersionedStateStore
from knowledge_graph.hybrid_search import tokenize
from memory.models import LongTermMemoryRecord

GLOBAL_TENANT = "global"


class LongTermMemory:
    def __init__(self, path: str | Path | None = None, store: VersionedStateStore | None = None):
        self._store = store or VersionedStateStore(path or None)

    def write(self, rec: LongTermMemoryRecord) -> LongTermMemoryRecord:
        saved = self._store.create(rec.record_id, rec.model_dump(mode="json"))
        return rec.model_copy(update={"occ_version": saved.version})

    def get(self, record_id: str) -> LongTermMemoryRecord | None:
        r = self._store.get(record_id)
        return LongTermMemoryRecord.model_validate({**r.value, "occ_version": r.version}) if r else None

    def update(
        self, record_id: str, fn: Callable[[LongTermMemoryRecord], LongTermMemoryRecord], expected_version: int,
    ) -> LongTermMemoryRecord:
        """OCC update: rejects the write if the record changed since `expected_version` was read."""
        cur = self.get(record_id)
        if cur is None:
            raise KeyError(record_id)
        new = fn(cur.model_copy(deep=True))
        saved = self._store.put(record_id, new.model_dump(mode="json"), expected_version)
        return new.model_copy(update={"occ_version": saved.version})

    def append_audit(self, tenant_id: str, summary: str, structured: dict, graph_path_ids: list[str] | None = None,
                     jurisdiction: str | None = None, as_of: date | None = None) -> LongTermMemoryRecord:
        return self.write(LongTermMemoryRecord(
            tenant_id=tenant_id, memory_type="episodic_audit", content=summary, structured=structured,
            graph_path_ids=graph_path_ids or [], jurisdiction=jurisdiction, effective_date=as_of,
        ))

    def query(
        self, tenant_id: str, as_of: date, *, jurisdiction: str | None = None,
        memory_types: list[str] | None = None, text: str = "", limit: int = 5,
    ) -> list[LongTermMemoryRecord]:
        out: list[tuple[float, LongTermMemoryRecord]] = []
        q = set(tokenize(text))
        for key in self._store.keys():
            r = self.get(key)
            if r is None or r.tenant_id not in (tenant_id, GLOBAL_TENANT):
                continue
            if memory_types and r.memory_type not in memory_types:
                continue
            if r.effective_date and as_of < r.effective_date:
                continue
            if r.expiry_date and as_of > r.expiry_date:
                continue
            if r.jurisdiction not in (None, "GLOBAL", jurisdiction):
                continue
            overlap = len(q & set(tokenize(r.content))) if q else 0
            if q and overlap == 0:
                continue
            out.append((float(overlap), r))
        out.sort(key=lambda t: (-t[0], t[1].created_at), reverse=False)
        return [r for _, r in out[:limit]]

    def count(self) -> int:
        return len(self._store.keys())
