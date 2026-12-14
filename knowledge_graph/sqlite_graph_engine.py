"""Persistent property graph: in-memory engine with SQLite write-through (durable across restarts).

Suited to a single API process and reference graphs up to roughly 10^5 elements. For multi-instance or
larger deployments use the Cosmos DB adapter (or add a Postgres GraphStore).
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from knowledge_graph.local_graph_engine import LocalGraphEngine
from knowledge_graph.schema import Edge, Vertex

_SCHEMA = """
CREATE TABLE IF NOT EXISTS vertices (id TEXT PRIMARY KEY, partition_key TEXT NOT NULL, vtype TEXT NOT NULL, version INTEGER NOT NULL, doc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS edges (id TEXT PRIMARY KEY, partition_key TEXT NOT NULL, label TEXT NOT NULL, source_id TEXT NOT NULL, target_id TEXT NOT NULL, doc TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_edges_src ON edges(source_id);
CREATE INDEX IF NOT EXISTS ix_edges_dst ON edges(target_id);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class SQLiteGraphEngine(LocalGraphEngine):
    def __init__(self, path: str | Path):
        super().__init__()
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db_lock = threading.Lock()
        self._db.executescript(_SCHEMA)
        for (doc,) in self._db.execute("SELECT doc FROM vertices"):
            v = Vertex.model_validate_json(doc)
            self._v[v.id] = v
        for (doc,) in self._db.execute("SELECT doc FROM edges"):
            e = Edge.model_validate_json(doc)
            super().upsert_edge(e)

    def upsert_vertex(self, v: Vertex, expected_version: int | None = None) -> Vertex:
        saved = super().upsert_vertex(v, expected_version)
        with self._db_lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO vertices VALUES (?,?,?,?,?)",
                             (saved.id, saved.partition_key, saved.vtype.value, saved.version, saved.model_dump_json()))
        return saved

    def upsert_edge(self, e: Edge) -> Edge:
        saved = super().upsert_edge(e)
        with self._db_lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO edges VALUES (?,?,?,?,?,?)",
                             (saved.id, saved.partition_key, saved.label.value, saved.source_id, saved.target_id, saved.model_dump_json()))
        return saved

    def delete_partition(self, partition_key: str) -> int:
        n = super().delete_partition(partition_key)
        with self._db_lock, self._db:
            self._db.execute("DELETE FROM vertices WHERE partition_key=?", (partition_key,))
            self._db.execute("DELETE FROM edges WHERE partition_key=?", (partition_key,))
        return n

    def set_meta(self, key: str, value: object) -> None:
        with self._db_lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, json.dumps(value, default=str)))

    def get_meta(self, key: str, default: object = None) -> object:
        row = self._db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def is_empty(self) -> bool:
        return not self._v

    def close(self) -> None:
        self._db.close()
