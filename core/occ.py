"""Optimistic Concurrency Control: versioned state store that rejects stale writes."""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, Field

from core.models import utcnow


class StaleWriteError(Exception):
    def __init__(self, key: str, expected: int, actual: int):
        super().__init__(f"stale write rejected for '{key}': expected version {expected}, current is {actual}")
        self.key, self.expected, self.actual = key, expected, actual


class VersionedRecord(BaseModel):
    key: str
    version: int = 1
    value: dict[str, Any] = Field(default_factory=dict)
    updated_at: datetime = Field(default_factory=utcnow)


class VersionedStateStore:
    """Compare-and-swap store. Optionally JSON-persisted."""

    def __init__(self, path: str | Path | None = None):
        self._data: dict[str, VersionedRecord] = {}
        self._lock = threading.RLock()
        self._path = Path(path) if path else None
        if self._path and self._path.exists():
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            self._data = {k: VersionedRecord.model_validate(v) for k, v in raw.items()}

    def _persist(self) -> None:
        if not self._path:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {k: v.model_dump(mode="json") for k, v in self._data.items()}
        self._path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def get(self, key: str) -> VersionedRecord | None:
        with self._lock:
            rec = self._data.get(key)
            return rec.model_copy(deep=True) if rec else None

    def keys(self) -> list[str]:
        with self._lock:
            return list(self._data)

    def create(self, key: str, value: dict[str, Any]) -> VersionedRecord:
        with self._lock:
            if key in self._data:
                raise StaleWriteError(key, 0, self._data[key].version)
            rec = VersionedRecord(key=key, version=1, value=value)
            self._data[key] = rec
            self._persist()
            return rec.model_copy(deep=True)

    def put(self, key: str, value: dict[str, Any], expected_version: int) -> VersionedRecord:
        with self._lock:
            cur = self._data.get(key)
            actual = cur.version if cur else 0
            if actual != expected_version:
                raise StaleWriteError(key, expected_version, actual)
            rec = VersionedRecord(key=key, version=actual + 1, value=value)
            self._data[key] = rec
            self._persist()
            return rec.model_copy(deep=True)

    def update(self, key: str, fn: Callable[[dict[str, Any]], dict[str, Any]], retries: int = 3) -> VersionedRecord:
        """Read-modify-write with bounded optimistic retries."""
        last: StaleWriteError | None = None
        for _ in range(retries):
            cur = self.get(key)
            try:
                if cur is None:
                    return self.create(key, fn({}))
                return self.put(key, fn(dict(cur.value)), cur.version)
            except StaleWriteError as exc:
                last = exc
        assert last is not None
        raise last
