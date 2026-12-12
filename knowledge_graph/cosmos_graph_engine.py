"""Azure Cosmos DB adapter.

* Graph persistence + traversal: Cosmos DB for NoSQL documents (`doc_type` = vertex | edge,
  partition key `/partition_key`) - the same schema is also loadable via the Gremlin API.
* Hybrid retrieval: native Cosmos DB vector search + full-text (BM25) fused with RRF server-side.
* Optimistic concurrency: version check + etag `if_match` on conditional upserts.
* Gremlin: `gremlin_path_query()` builds property-graph traversals; `run_gremlin()` executes them.

`azure-cosmos`, `azure-identity` and `gremlinpython` are imported lazily (extras: `pip install .[azure]`),
so the offline demo never needs them. A `container_client` can be injected for tests.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from core.occ import StaleWriteError
from knowledge_graph.base import Hop, SearchHit
from knowledge_graph.hybrid_search import EMBED_DIM, embed, tokenize
from knowledge_graph.schema import (
    Edge, EdgeLabel, Vertex, VertexType, edge_to_cosmos_doc, vertex_to_cosmos_doc, visible_partitions,
)


def container_properties(partition_key_path: str = "/partition_key") -> dict[str, Any]:
    """Vector + full-text + indexing policy required for hybrid (RRF) search."""
    return {
        "partition_key": {"paths": [partition_key_path], "kind": "Hash"},
        "vector_embedding_policy": {
            "vectorEmbeddings": [{"path": "/embedding", "dataType": "float32", "distanceFunction": "cosine", "dimensions": EMBED_DIM}]
        },
        "full_text_policy": {"defaultLanguage": "en-US", "fullTextPaths": [{"path": "/text", "language": "en-US"}]},
        "indexing_policy": {
            "indexingMode": "consistent",
            "automatic": True,
            "includedPaths": [{"path": "/*"}],
            "excludedPaths": [{"path": "/embedding/*"}, {"path": '/"_etag"/?'}],
            "vectorIndexes": [{"path": "/embedding", "type": "diskANN"}],
            "fullTextIndexes": [{"path": "/text"}],
        },
    }


def build_hybrid_query(query: str, top_k: int, vertex_types: list[VertexType] | None = None) -> tuple[str, list[dict[str, Any]]]:
    """Cosmos NoSQL hybrid search: vector distance + BM25 full-text via RRF."""
    terms = tokenize(query)[:8] or ["_"]
    params: list[dict[str, Any]] = [
        {"name": "@emb", "value": embed(query)},
        {"name": "@pks", "value": []},  # filled by caller
        {"name": "@asof", "value": ""},
    ]
    term_args = []
    for i, t in enumerate(terms):
        params.append({"name": f"@t{i}", "value": t})
        term_args.append(f"@t{i}")
    type_clause = ""
    if vertex_types:
        params.append({"name": "@vtypes", "value": [t.value for t in vertex_types]})
        type_clause = " AND ARRAY_CONTAINS(@vtypes, c.vtype)"
    sql = (
        f"SELECT TOP {int(top_k)} c.id, c.vtype, c.name, c.partition_key, c.properties, c.codes, "
        "c.source_url, c.effective_date, c.expiry_date, c.version "
        "FROM c WHERE c.doc_type = 'vertex' AND ARRAY_CONTAINS(@pks, c.partition_key)"
        " AND (NOT IS_DEFINED(c.effective_date) OR IS_NULL(c.effective_date) OR c.effective_date <= @asof)"
        " AND (NOT IS_DEFINED(c.expiry_date) OR IS_NULL(c.expiry_date) OR c.expiry_date >= @asof)"
        f"{type_clause} "
        f"ORDER BY RANK RRF(VectorDistance(c.embedding, @emb), FullTextScore(c.text, {', '.join(term_args)}))"
    )
    return sql, params


def _gq(value: str) -> str:
    """Quote a Gremlin string literal."""
    if not re.fullmatch(r"[\w:.\-|>@/ ]+", value):
        raise ValueError(f"unsafe gremlin literal: {value!r}")
    return "'" + value.replace("'", "\\'") + "'"


def gremlin_path_query(src: str, dst: str, partition_key: str, max_hops: int = 3, limit: int = 5) -> str:
    return (
        f"g.V({_gq(src)}).has('partition_key', {_gq(partition_key)})"
        f".repeat(bothE().otherV().simplePath()).until(hasId({_gq(dst)}).or().loops().is(gte({int(max_hops)})))"
        f".hasId({_gq(dst)}).path().by(valueMap(true)).limit({int(limit)})"
    )


def gremlin_add_vertex(v: Vertex) -> str:
    props = f".property('partition_key', {_gq(v.partition_key)}).property('name', {_gq(v.name)})"
    return f"g.addV({_gq(v.vtype.value)}).property(id, {_gq(v.id)}){props}"


def gremlin_add_edge(e: Edge) -> str:
    return f"g.V({_gq(e.source_id)}).addE({_gq(e.label.value)}).to(g.V({_gq(e.target_id)})).property('confidence', {e.confidence})"


class CosmosGraphEngine:
    def __init__(
        self, *, endpoint: str = "", key: str = "", database: str = "medtech_cp", container: str = "graph",
        gremlin_endpoint: str = "", gremlin_key: str = "", container_client: Any = None,
    ) -> None:
        self.endpoint, self.key = endpoint, key
        self.database, self.container_name = database, container
        self.gremlin_endpoint, self.gremlin_key = gremlin_endpoint, gremlin_key
        self._container = container_client

    # ---- client -----------------------------------------------------------
    def _client(self) -> Any:
        if self._container is not None:
            return self._container
        from azure.cosmos import CosmosClient  # lazy

        if self.key:
            cred: Any = self.key
        else:
            from azure.identity import DefaultAzureCredential  # lazy

            cred = DefaultAzureCredential()
        client = CosmosClient(self.endpoint, credential=cred)
        self._container = client.get_database_client(self.database).get_container_client(self.container_name)
        return self._container

    def ensure_container(self) -> None:
        from azure.cosmos import CosmosClient, PartitionKey  # lazy

        props = container_properties()
        cred: Any = self.key
        if not cred:
            from azure.identity import DefaultAzureCredential

            cred = DefaultAzureCredential()
        db = CosmosClient(self.endpoint, credential=cred).create_database_if_not_exists(self.database)
        db.create_container_if_not_exists(
            id=self.container_name, partition_key=PartitionKey(path="/partition_key"),
            indexing_policy=props["indexing_policy"], vector_embedding_policy=props["vector_embedding_policy"],
            full_text_policy=props["full_text_policy"],
        )

    def _query(self, sql: str, params: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return list(self._client().query_items(query=sql, parameters=params, enable_cross_partition_query=True))

    # ---- writes -----------------------------------------------------------
    def upsert_vertex(self, v: Vertex, expected_version: int | None = None) -> Vertex:
        c = self._client()
        existing = self._query("SELECT c.version, c._etag FROM c WHERE c.id=@id AND c.partition_key=@pk",
                               [{"name": "@id", "value": v.id}, {"name": "@pk", "value": v.partition_key}])
        kwargs: dict[str, Any] = {}
        if existing:
            cur = existing[0]["version"]
            if expected_version is not None and cur != expected_version:
                raise StaleWriteError(v.id, expected_version, cur)
            v = v.model_copy(update={"version": cur + 1})
            try:
                from azure.core import MatchConditions  # lazy; optional dependency

                kwargs = {"etag": existing[0]["_etag"], "match_condition": MatchConditions.IfNotModified}
            except ImportError:  # offline / test doubles
                kwargs = {"etag": existing[0]["_etag"], "match_condition": "IfNotModified"}
        elif expected_version not in (None, 0):
            raise StaleWriteError(v.id, expected_version, 0)
        c.upsert_item(vertex_to_cosmos_doc(v, embed(v.text())), **kwargs)
        return v

    def upsert_edge(self, e: Edge) -> Edge:
        self._client().upsert_item(edge_to_cosmos_doc(e))
        return e

    # ---- reads ------------------------------------------------------------
    def _doc_to_vertex(self, d: dict[str, Any]) -> Vertex:
        keep = {k: d[k] for k in Vertex.model_fields if k in d}
        return Vertex.model_validate(keep)

    def get_vertex(self, vid: str, tenant_id: str, as_of: date | None = None) -> Vertex | None:
        rows = self._query(
            "SELECT * FROM c WHERE c.doc_type='vertex' AND c.id=@id AND ARRAY_CONTAINS(@pks, c.partition_key)",
            [{"name": "@id", "value": vid}, {"name": "@pks", "value": visible_partitions(tenant_id)}],
        )
        if not rows:
            return None
        v = self._doc_to_vertex(rows[0])
        return v if as_of is None or v.is_active(as_of) else None

    def get_edge(self, edge_id: str, tenant_id: str) -> Edge | None:
        rows = self._query(
            "SELECT * FROM c WHERE c.doc_type='edge' AND c.id=@id AND ARRAY_CONTAINS(@pks, c.partition_key)",
            [{"name": "@id", "value": edge_id}, {"name": "@pks", "value": visible_partitions(tenant_id)}],
        )
        return Edge.model_validate({k: rows[0][k] for k in Edge.model_fields if k in rows[0]}) if rows else None

    def neighbors(
        self, vid: str, tenant_id: str, as_of: date, *,
        labels: list[EdgeLabel] | None = None, direction: str = "out",
    ) -> list[Hop]:
        pks = visible_partitions(tenant_id)
        clauses = []
        if direction in ("out", "both"):
            clauses.append("c.source_id=@vid")
        if direction in ("in", "both"):
            clauses.append("c.target_id=@vid")
        sql = f"SELECT * FROM c WHERE c.doc_type='edge' AND ({' OR '.join(clauses)}) AND ARRAY_CONTAINS(@pks, c.partition_key)"
        rows = self._query(sql, [{"name": "@vid", "value": vid}, {"name": "@pks", "value": pks}])
        hops: list[Hop] = []
        for r in rows:
            e = Edge.model_validate({k: r[k] for k in Edge.model_fields if k in r})
            if (labels and e.label not in labels) or not e.is_active(as_of):
                continue
            far_id = e.target_id if e.source_id == vid else e.source_id
            far = self.get_vertex(far_id, tenant_id, as_of)
            if far is not None:
                hops.append(Hop(edge=e, vertex=far))
        return hops

    def is_superseded(self, vid: str, tenant_id: str, as_of: date) -> bool:
        rows = self._query(
            "SELECT c.effective_date FROM c WHERE c.doc_type='edge' AND c.label='SUPERSEDED_BY' AND c.source_id=@vid"
            " AND ARRAY_CONTAINS(@pks, c.partition_key)",
            [{"name": "@vid", "value": vid}, {"name": "@pks", "value": visible_partitions(tenant_id)}],
        )
        return any(not r.get("effective_date") or r["effective_date"] <= as_of.isoformat() for r in rows)

    def hybrid_search(
        self, query: str, tenant_id: str, as_of: date, top_k: int = 5,
        vertex_types: list[VertexType] | None = None,
    ) -> list[SearchHit]:
        sql, params = build_hybrid_query(query, top_k, vertex_types)
        for p in params:
            if p["name"] == "@pks":
                p["value"] = visible_partitions(tenant_id)
            elif p["name"] == "@asof":
                p["value"] = as_of.isoformat()
        rows = self._query(sql, params)
        return [SearchHit(vertex=self._doc_to_vertex(r), score=1.0 / (i + 1), retrieval="cosmos_hybrid_rrf") for i, r in enumerate(rows)]

    # ---- gremlin ----------------------------------------------------------
    def run_gremlin(self, query: str) -> list[Any]:  # pragma: no cover - requires live Gremlin account
        from gremlin_python.driver import client, serializer  # lazy

        host = self.gremlin_endpoint
        c = client.Client(
            host, "g", username=f"/dbs/{self.database}/colls/{self.container_name}", password=self.gremlin_key,
            message_serializer=serializer.GraphSONSerializersV2d0(),
        )
        try:
            return c.submit(query).all().result()
        finally:
            c.close()
