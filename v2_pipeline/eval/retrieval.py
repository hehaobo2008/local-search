"""PC 侧检索：冻结分词 BM25、BGE 稠密、RRF 融合与同候选池组排序。

BGE 模型只读使用 DATA_SOURCES.md 锁定的 bge-small-zh-v1.5（ONNX）。
模型文件缺失时显式降级为 BM25-only，并在结果中指 fingerprints 中标注，
不伪造稠密分数。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np

from .contract import BM25, DEFAULT_POOL, DEFAULT_TOP_K, RRF_K, rrf_fuse, sha256_file, tokenize

DEFAULT_BGE_DIR = (
    str(Path(__file__).resolve().parents[2] / "work" / "models" / "bge-small-zh-v1.5")
)
QUERY_INSTRUCTION = "为这个句子生成表示以用于检索相关文章："


def _bge_dir(explicit: str | None = None) -> Path:
    return Path(explicit or os.environ.get("SAG2_BGE_MODEL_DIR") or DEFAULT_BGE_DIR)


class DenseEncoder:
    def __init__(self, model_dir: Path, max_length: int = 512):
        from onnxruntime import InferenceSession
        from tokenizers import Tokenizer

        self.model_dir = model_dir
        self.max_length = max_length
        self.tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=max_length)
        self.session = InferenceSession(
            str(model_dir / "onnx" / "model.onnx"),
            providers=["CPUExecutionProvider"],
        )
        self.model_sha256 = sha256_file(model_dir / "onnx" / "model.onnx")
        self.tokenizer_sha256 = sha256_file(model_dir / "tokenizer.json")

    def encode(self, texts: list[str], is_query: bool = False, batch_size: int = 8) -> np.ndarray:
        prepared = [
            QUERY_INSTRUCTION + text if is_query else text for text in texts
        ]
        encodings = self.tokenizer.encode_batch(prepared)
        vectors = []
        for start in range(0, len(encodings), batch_size):
            batch = encodings[start:start + batch_size]
            width = max(len(encoding.ids) for encoding in batch)
            input_ids = np.zeros((len(batch), width), dtype=np.int64)
            attention = np.zeros((len(batch), width), dtype=np.int64)
            type_ids = np.zeros((len(batch), width), dtype=np.int64)
            for index, encoding in enumerate(batch):
                length = len(encoding.ids)
                input_ids[index, :length] = encoding.ids
                attention[index, :length] = encoding.attention_mask
                type_ids[index, :length] = encoding.type_ids
            hidden = self.session.run(
                None,
                {
                    "input_ids": input_ids,
                    "attention_mask": attention,
                    "token_type_ids": type_ids,
                },
            )[0]
            cls = hidden[:, 0, :].astype(np.float32)
            norms = np.linalg.norm(cls, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            vectors.append(cls / norms)
        return np.vstack(vectors)


class PcRetriever:
    def __init__(
        self,
        bundle,
        artifacts_dir: str | Path,
        bge_model_dir: str | None = None,
        enable_dense: bool = True,
    ):
        self.bundle = bundle
        self.artifacts_dir = Path(artifacts_dir)
        self.bm25 = BM25(bundle.clauses)
        self.dense = None
        self.doc_vectors = None
        self.dense_status = {"enabled": False, "reason": "not_initialized"}
        if enable_dense:
            self._init_dense(bge_model_dir)

    def _init_dense(self, bge_model_dir: str | None) -> None:
        model_dir = _bge_dir(bge_model_dir)
        required = [model_dir / "tokenizer.json", model_dir / "onnx" / "model.onnx"]
        missing = [str(path) for path in required if not path.exists()]
        if missing:
            self.dense_status = {"enabled": False, "reason": "model_missing", "missing": missing}
            return
        try:
            self.dense = DenseEncoder(model_dir)
        except Exception as exc:  # onnxruntime / tokenizers failures are explicit
            self.dense_status = {
                "enabled": False,
                "reason": "initialization_failed",
                "error": "%s: %s" % (type(exc).__name__, exc),
            }
            return
        cache_dir = self.artifacts_dir / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        key = "%s_%s" % (
            self.dense.model_sha256[:16],
            self.bundle.meta["corpus_sha256"][:16],
        )
        cache_path = cache_dir / ("bge_docs_%s.npz" % key)
        expected_ids = [clause["article_id"] for clause in self.bundle.clauses]
        if cache_path.exists():
            data = np.load(cache_path)
            if list(data["ids"]) == expected_ids:
                self.doc_vectors = data["vectors"].astype(np.float32)
                self.dense_status = {
                    "enabled": True,
                    "cache_hit": True,
                    "cache_path": str(cache_path),
                    "model_sha256": self.dense.model_sha256,
                    "tokenizer_sha256": self.dense.tokenizer_sha256,
                }
                return
        texts = [
            "%s %s %s %s"
            % (clause["doc_title"], clause["chapter"], clause["article_no"], clause["text"])
            for clause in self.bundle.clauses
        ]
        self.doc_vectors = self.dense.encode(texts)
        np.savez_compressed(
            cache_path,
            ids=np.array(expected_ids),
            vectors=self.doc_vectors,
        )
        self.dense_status = {
            "enabled": True,
            "cache_hit": False,
            "cache_path": str(cache_path),
            "model_sha256": self.dense.model_sha256,
            "tokenizer_sha256": self.dense.tokenizer_sha256,
        }

    def ranking_bm25(self, question: str, top_k: int = DEFAULT_TOP_K) -> list[dict]:
        return self.bm25.ranking(question, top_k=top_k)

    def ranking_dense(self, question: str, top_k: int = DEFAULT_TOP_K) -> list[dict]:
        if self.dense is None or self.doc_vectors is None:
            return []
        query_vector = self.dense.encode([question], is_query=True)[0]
        scores = self.doc_vectors @ query_vector
        ids = [clause["article_id"] for clause in self.bundle.clauses]
        order = sorted(range(len(ids)), key=lambda index: (-scores[index], ids[index]))
        return [
            {"article_id": ids[index], "rank": rank, "score": float(scores[index])}
            for rank, index in enumerate(order[:top_k], start=1)
        ]

    def ranking_rrf(
        self,
        question: str,
        pool: int = DEFAULT_POOL,
        top_k: int = DEFAULT_TOP_K,
    ) -> list[dict]:
        bm25 = self.ranking_bm25(question, top_k=pool)
        dense = self.ranking_dense(question, top_k=pool) if self.dense is not None else []
        rankings = [[row["article_id"] for row in bm25]]
        if dense:
            rankings.append([row["article_id"] for row in dense])
        fused = rrf_fuse(rankings, k=RRF_K, pool=pool)[:top_k]
        for row in fused:
            row["source"] = "rrf"
        return fused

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
            "corpus_sha256": self.bundle.meta["corpus_sha256"],
            "corpus_file_sha256": self.bundle.meta["source_file_sha256"],
            "article_count": self.bundle.meta["article_count"],
            "bm25": {"k1": self.bm25.k1, "b": self.bm25.b},
            "rrf_k": RRF_K,
            "dense": self.dense_status,
        }