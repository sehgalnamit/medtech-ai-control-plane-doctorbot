from datetime import date

import pytest

from core.occ import StaleWriteError
from knowledge_graph.cosmos_graph_engine import (
    CosmosGraphEngine, build_hybrid_query, container_properties, gremlin_path_query,
)
from knowledge_graph.hybrid_search import EMBED_DIM, embed, hybrid_rank, rrf_fuse
from knowledge_graph.local_graph_engine import LocalGraphEngine
from knowledge_graph.schema import EdgeLabel, Vertex, VertexType, tenant_partition, visible_partitions

AS_OF = date(2026, 6, 1)


def test_graph_is_populated_with_all_vertex_types(graph):
    s = graph.stats()
    for t in ("Drug", "Ingredient", "PharmacologicClass", "Condition", "LabBiomarker", "MonographSection", "RegulatoryRule", "SupplierCert"):
        assert s[f"v:{t}"] > 0


def test_expired_and_superseded_labels_never_surface(graph):
    now = {h.vertex.id for h in graph.neighbors("ing:metformin", "t", AS_OF, labels=[EdgeLabel.HAS_SECTION])}
    assert "mono:metformin:dosage:v2" in now and "mono:metformin:dosage:v1" not in now
    old = {h.vertex.id for h in graph.neighbors("ing:metformin", "t", date(2012, 1, 1), labels=[EdgeLabel.HAS_SECTION])}
    assert "mono:metformin:dosage:v1" in old and "mono:metformin:dosage:v2" not in old
    assert graph.is_superseded("mono:metformin:dosage:v1", "t", AS_OF)


def test_tenant_private_partition_isolation(graph):
    vid = "local:hospital_a:nsaid_anticoag_protocol"
    assert graph.get_vertex(vid, "hospital_a") is not None
    assert graph.get_vertex(vid, "hospital_b") is None
    assert tenant_partition("hospital_a") in visible_partitions("hospital_a")
    assert tenant_partition("hospital_a") not in visible_partitions("hospital_b")


def test_vertex_occ_on_graph_writes():
    g = LocalGraphEngine()
    v = g.upsert_vertex(Vertex(id="x", vtype=VertexType.DRUG, name="x"))
    g.upsert_vertex(v, expected_version=v.version)
    with pytest.raises(StaleWriteError):
        g.upsert_vertex(v, expected_version=v.version)
    with pytest.raises(StaleWriteError):
        g.upsert_vertex(Vertex(id="new", vtype=VertexType.DRUG, name="n"), expected_version=3)


def test_graph_json_roundtrip(graph, tmp_path):
    p = tmp_path / "g.json"
    graph.save(p)
    g2 = LocalGraphEngine.load(p)
    assert g2.stats() == graph.stats()


def test_hybrid_search_fuses_lexical_and_vector(graph):
    hits = graph.hybrid_search("anticoagulant bleeding", "t", AS_OF, top_k=5)
    assert hits and all(h.retrieval == "hybrid_vector_lexical" for h in hits)
    docs = {"a": "warfarin anticoagulant bleeding", "b": "nitrile gloves", "c": "pulse oximeter"}
    assert hybrid_rank(docs, "warfarin bleeding", 1)[0][0] == "a"


def test_rrf_and_embedding_properties():
    fused = rrf_fuse([["a", "b", "c"], ["b", "a"]])
    assert fused["a"] == pytest.approx(fused["b"]) and fused["c"] < fused["a"]
    v = embed("metformin")
    assert len(v) == EMBED_DIM and sum(x * x for x in v) == pytest.approx(1.0)


def test_cosmos_query_builders():
    sql, params = build_hybrid_query("metformin renal dosing", 5)
    assert "ORDER BY RANK RRF(VectorDistance(c.embedding, @emb), FullTextScore(c.text" in sql
    assert any(p["name"] == "@pks" for p in params)
    props = container_properties()
    assert props["partition_key"]["paths"] == ["/partition_key"]
    assert props["vector_embedding_policy"]["vectorEmbeddings"][0]["dimensions"] == EMBED_DIM
    q = gremlin_path_query("ing:warfarin", "ing:aspirin", "global_clinical_kb")
    assert q.startswith("g.V('ing:warfarin')") and "simplePath" in q
    with pytest.raises(ValueError):
        gremlin_path_query("x'); g.V().drop(); //", "y", "pk")


class FakeContainer:
    def __init__(self, rows=None):
        self.rows, self.upserts, self.queries = rows or [], [], []

    def query_items(self, query, parameters, enable_cross_partition_query):
        self.queries.append((query, parameters))
        return iter(self.rows)

    def upsert_item(self, doc, **kw):
        self.upserts.append((doc, kw))


def test_cosmos_adapter_writes_partitioned_docs_with_embedding_and_occ():
    fc = FakeContainer()
    eng = CosmosGraphEngine(container_client=fc)
    eng.upsert_vertex(Vertex(id="ing:x", vtype=VertexType.INGREDIENT, name="x"))
    doc, _ = fc.upserts[0]
    assert doc["doc_type"] == "vertex" and doc["partition_key"] == "global_clinical_kb" and len(doc["embedding"]) == EMBED_DIM
    fc.rows = [{"version": 3, "_etag": "e"}]
    with pytest.raises(StaleWriteError):
        eng.upsert_vertex(Vertex(id="ing:x", vtype=VertexType.INGREDIENT, name="x"), expected_version=2)


def test_cosmos_reads_are_scoped_to_visible_partitions():
    fc = FakeContainer()
    CosmosGraphEngine(container_client=fc).get_vertex("ing:x", "hospital_b")
    _, params = fc.queries[0]
    pks = next(p["value"] for p in params if p["name"] == "@pks")
    assert tenant_partition("hospital_b") in pks and tenant_partition("hospital_a") not in pks
