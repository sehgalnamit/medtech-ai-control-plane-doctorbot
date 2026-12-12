"""Hybrid retrieval primitives: BM25 (lexical) + hashed-ngram vectors, fused with RRF.

The offline embedder is deterministic and credential-free. For production, swap `embed()`
for an embedding deployment; Cosmos DB for NoSQL performs the same fusion server-side
(`ORDER BY RANK RRF(VectorDistance(...), FullTextScore(...))`).
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter

EMBED_DIM = 256
_TOKEN = re.compile(r"[a-z0-9][a-z0-9\-\.]*")
_STOP = {"the", "a", "an", "of", "and", "or", "for", "to", "in", "on", "with", "is", "are", "can", "what", "does"}


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


def embed(text: str, dim: int = EMBED_DIM) -> list[float]:
    """Hashed character-trigram + word embedding, L2 normalised."""
    vec = [0.0] * dim
    for tok in tokenize(text):
        padded = f"^{tok}$"
        grams = [padded[i : i + 3] for i in range(max(1, len(padded) - 2))] + [f"w:{tok}"]
        for g in grams:
            h = int(hashlib.md5(g.encode("utf-8")).hexdigest(), 16)  # noqa: S324 - non-crypto hashing
            vec[h % dim] += 1.0 if (h >> 8) & 1 else -1.0
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


class BM25:
    def __init__(self, docs: dict[str, str], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.tf: dict[str, Counter[str]] = {d: Counter(tokenize(t)) for d, t in docs.items()}
        self.len = {d: sum(c.values()) for d, c in self.tf.items()}
        self.avg = (sum(self.len.values()) / len(self.len)) if self.len else 1.0
        df: Counter[str] = Counter()
        for c in self.tf.values():
            df.update(c.keys())
        n = len(self.tf)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def score(self, query: str) -> dict[str, float]:
        q = tokenize(query)
        out: dict[str, float] = {}
        for d, tf in self.tf.items():
            s = 0.0
            for t in q:
                f = tf.get(t, 0)
                if not f:
                    continue
                s += self.idf.get(t, 0.0) * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * self.len[d] / self.avg))
            if s > 0:
                out[d] = s
        return out


def rrf_fuse(rankings: list[list[str]], k: int = 60) -> dict[str, float]:
    """Reciprocal Rank Fusion over any number of ranked id lists."""
    fused: dict[str, float] = {}
    for ranking in rankings:
        for rank, doc_id in enumerate(ranking, start=1):
            fused[doc_id] = fused.get(doc_id, 0.0) + 1.0 / (k + rank)
    return fused


def hybrid_rank(docs: dict[str, str], query: str, top_k: int = 5) -> list[tuple[str, float]]:
    if not docs:
        return []
    lex = BM25(docs).score(query)
    lex_rank = [d for d, _ in sorted(lex.items(), key=lambda kv: -kv[1])]
    qv = embed(query)
    vec_scores = {d: cosine(qv, embed(t)) for d, t in docs.items()}
    vec_rank = [d for d, s in sorted(vec_scores.items(), key=lambda kv: -kv[1]) if s > 0.05]
    fused = rrf_fuse([lex_rank, vec_rank])
    return sorted(fused.items(), key=lambda kv: -kv[1])[:top_k]
