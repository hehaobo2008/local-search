"""正式评测检索：DB 冻结 token 流 BM25 + vectors.f32 稠密 + RRF。

所有分量均来自 01-builder 已指纹核验的产物：
  * BM25 使用 clauses_fts.tokens 列，不再重新分词建库；
  * 稠密使用 vectors.f32，按 rowid 对齐；
  * 查询编码使用已验证的 BGE ONNX，ONNX/tokenizer SHA-256 必须与库声明一致。
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from .contract import DEFAULT_POOL, DEFAULT_TOP_K, RRF_K, rrf_fuse
from .db_corpus import DbCorpusBundle
from .retrieval import DenseEncoder, _bge_dir


class FormalRetrievalError(RuntimeError):
    pass


class DbRetriever:
    def __init__(self, bundle: DbCorpusBundle, bge_model_dir: str | None = None):
        self.bundle = bundle
        self.bm25 = bundle.bm25
        self.links = bundle.links
        model_dir = _bge_dir(bge_model_dir)
        if not (model_dir / "onnx" / "model.onnx").exists():
            raise FormalRetrievalError("BGE ONNX missing: %s" % model_dir)
        self.dense = DenseEncoder(model_dir)
        expected_onnx = bundle.identity.get("pc_onnx_sha256")
        expected_tokenizer = bundle.identity.get("pc_tokenizer_sha256")
        if self.dense.model_sha256 != expected_onnx:
            raise FormalRetrievalError(
                "BGE onnx hash mismatch: %s != %s" % (self.dense.model_sha256, expected_onnx)
            )
        if self.dense.tokenizer_sha256 != expected_tokenizer:
            raise FormalRetrievalError(
                "BGE tokenizer hash mismatch: %s != %s"
                % (self.dense.tokenizer_sha256, expected_tokenizer)
            )
        self.doc_vectors = bundle.vectors

    def ranking_bm25(self, question: str, top_k: int = DEFAULT_TOP_K) -> list[dict]:
        return self.bm25.ranking(question, top_k=top_k)

    def ranking_dense(self, question: str, top_k: int = DEFAULT_TOP_K) -> list[dict]:
        query_vector = self.dense.encode([question], is_query=True)[0]
        scores = self.doc_vectors @ query_vector
        ids = [clause["article_id"] for clause in self.bundle.clauses]
        order = sorted(range(len(ids)), key=lambda index: (-scores[index], ids[index]))
        return [
            {"article_id": ids[index], "rank": rank, "score": float(scores[index])}
            for rank, index in enumerate(order[:top_k], start=1)
        ]

    def ranking_rrf(self, question: str, pool: int = DEFAULT_POOL,
                    top_k: int = DEFAULT_TOP_K) -> list[dict]:
        bm25 = self.ranking_bm25(question, top_k=pool)
        dense = self.ranking_dense(question, top_k=pool)
        rows = rrf_fuse(
            [[row["article_id"] for row in bm25], [row["article_id"] for row in dense]],
            k=RRF_K,
            pool=pool,
        )[:top_k]
        for row in rows:
            row["source"] = "rrf"
        return rows

    def enrich(self, rows: list[dict], source: str = "hop1") -> list[dict]:
        enriched = []
        for row in rows:
            clause = self.bundle.clause(row["article_id"])
            enriched.append(
                {
                    "article_id": clause["article_id"],
                    "rank": row.get("rank"),
                    "score": float(row.get("score", 0.0)),
                    "source": row.get("source", source),
                    "doc_id": clause["doc_id"],
                    "doc_title": clause["doc_title"],
                    "version_id": clause["version_id"],
                    "article_no": clause["article_no"],
                    "chapter": clause["chapter"],
                    "text": clause["text"],
                    "pdf_page_start": clause["pdf_page_start"],
                    "source_url": clause["source_url"],
                    "sha256": clause["sha256"],
                }
            )
        return enriched

    def fingerprint(self) -> dict:
        return {
            "builder_identity": self.bundle.identity,
            "bm25": {"k1": self.bm25.k1, "b": self.bm25.b, "token_source": "clauses_fts.tokens"},
            "rrf_k": RRF_K,
            "dense": {
                "enabled": True,
                "model_sha256": self.dense.model_sha256,
                "tokenizer_sha256": self.dense.tokenizer_sha256,
                "vectors_sha256": self.bundle.identity["vectors_sha256"],
                "vector_rows": int(self.doc_vectors.shape[0]),
                "vector_dim": int(self.doc_vectors.shape[1]),
            },
        }