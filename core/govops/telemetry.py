"""OpenTelemetry-compatible tracing + tamper-evident (hash-chained) audit log."""
from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from pydantic import BaseModel, Field

from core.binding import canonical_json
from core.models import utcnow


class Span(BaseModel):
    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    name: str
    start_ns: int
    end_ns: int | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    status: str = "OK"
    events: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def duration_ms(self) -> float:
        return ((self.end_ns or time.time_ns()) - self.start_ns) / 1e6

    def add_event(self, name: str, **attrs: Any) -> None:
        self.events.append({"name": name, "time_ns": time.time_ns(), "attributes": attrs})


class AuditLog:
    """Append-only, hash-chained log. `verify()` detects any edit, deletion or reorder."""

    GENESIS = "0" * 64

    def __init__(self, path: str | Path | None = None):
        self._entries: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._path = Path(path) if path else None
        if self._path:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            if self._path.exists():
                for line in self._path.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        self._entries.append(json.loads(line))

    @staticmethod
    def _digest(prev: str, seq: int, ts: str, event_type: str, payload: Any) -> str:
        body = canonical_json({"prev": prev, "seq": seq, "ts": ts, "type": event_type, "payload": payload})
        return hashlib.sha256(body.encode("utf-8")).hexdigest()

    def append(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            prev = self._entries[-1]["hash"] if self._entries else self.GENESIS
            seq = len(self._entries)
            ts = utcnow().isoformat()
            payload = json.loads(canonical_json(payload))
            entry = {
                "seq": seq, "ts": ts, "type": event_type, "payload": payload,
                "prev_hash": prev, "hash": self._digest(prev, seq, ts, event_type, payload),
            }
            self._entries.append(entry)
            if self._path:
                with self._path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry) + "\n")
            return entry

    def verify(self) -> tuple[bool, str]:
        prev = self.GENESIS
        for i, e in enumerate(self._entries):
            if e["seq"] != i or e["prev_hash"] != prev:
                return False, f"chain broken at seq {i}"
            if e["hash"] != self._digest(prev, e["seq"], e["ts"], e["type"], e["payload"]):
                return False, f"entry {i} content altered"
            prev = e["hash"]
        return True, f"{len(self._entries)} entries verified"

    def entries(self) -> list[dict[str, Any]]:
        return list(self._entries)

    def tail(self, n: int = 20) -> list[dict[str, Any]]:
        return list(self._entries[-n:])


class Tracer:
    def __init__(self, audit: AuditLog | None = None, max_spans: int = 5000):
        self.audit = audit
        self._spans: list[Span] = []
        self._max = max_spans
        self._lock = threading.Lock()

    @staticmethod
    def new_trace_id() -> str:
        return secrets.token_hex(16)

    @contextmanager
    def span(self, name: str, trace_id: str, parent_span_id: str | None = None, **attrs: Any) -> Iterator[Span]:
        sp = Span(
            trace_id=trace_id, span_id=secrets.token_hex(8), parent_span_id=parent_span_id,
            name=name, start_ns=time.time_ns(), attributes=dict(attrs),
        )
        try:
            yield sp
        except BaseException as exc:  # noqa: BLE001 - re-raised
            sp.status = "ERROR"
            sp.attributes["exception.type"] = type(exc).__name__
            sp.attributes["exception.message"] = str(exc)[:300]
            raise
        finally:
            sp.end_ns = time.time_ns()
            with self._lock:
                self._spans.append(sp)
                if len(self._spans) > self._max:
                    del self._spans[: len(self._spans) - self._max]

    def spans(self, trace_id: str | None = None) -> list[Span]:
        with self._lock:
            return [s for s in self._spans if trace_id is None or s.trace_id == trace_id]

    def export_otlp(self, trace_id: str | None = None) -> dict[str, Any]:
        """OTLP/JSON-shaped export that any OpenTelemetry collector bridge can ingest."""
        def attrs(d: dict[str, Any]) -> list[dict[str, Any]]:
            return [{"key": k, "value": {"stringValue": str(v)}} for k, v in d.items()]

        spans = [
            {
                "traceId": s.trace_id, "spanId": s.span_id, "parentSpanId": s.parent_span_id or "",
                "name": s.name, "startTimeUnixNano": str(s.start_ns), "endTimeUnixNano": str(s.end_ns or s.start_ns),
                "attributes": attrs(s.attributes),
                "events": [{"name": e["name"], "timeUnixNano": str(e["time_ns"]), "attributes": attrs(e["attributes"])} for e in s.events],
                "status": {"code": "STATUS_CODE_OK" if s.status == "OK" else "STATUS_CODE_ERROR"},
            }
            for s in self.spans(trace_id)
        ]
        return {
            "resourceSpans": [{
                "resource": {"attributes": attrs({"service.name": "medtech-ai-control-plane"})},
                "scopeSpans": [{"scope": {"name": "core.govops"}, "spans": spans}],
            }]
        }
