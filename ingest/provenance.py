"""Provenance register: every external source, licence, retrieval time and record count."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class Provenance:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self.sources: dict[str, dict[str, Any]] = {}
        if self.path and self.path.exists():
            self.sources = json.loads(self.path.read_text(encoding="utf-8")).get("sources", {})

    def record(self, key: str, *, name: str, url: str, licence: str, records: int, commercial_use_ok: bool | None, notes: str = "",
               status: str = "ok") -> None:
        self.sources[key] = {"name": name, "url": url, "licence": licence, "records": records, "commercial_use_ok": commercial_use_ok,
                             "notes": notes, "status": status, "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        self.save()

    def save(self) -> None:
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"sources": self.sources}, indent=2), encoding="utf-8")

    def non_commercial_sources(self) -> list[str]:
        return [k for k, v in self.sources.items() if v.get("commercial_use_ok") is False and v.get("status") == "ok"]
