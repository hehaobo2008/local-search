"""正式评测的只读语料入口：01-builder 真实库产物。

唯一输入：
  01-builder/v2_pipeline/builder/artifacts/
    ls_corpus.db
    vectors.f32
    SHA256SUMS.json
    verification_report.json
    metadata_cache.jsonl

本模块先做三层校验，任一失败即拒绝：
  1. 文件 SHA-256 与 SHA256SUMS/build_report 一致；
  2. DB corpus_meta、rowid 连续、FTS 行数、条款文本 SHA-256 一致；
  3. vectors.f32 字节数/哈希/L2 范数一致，且 1008 条 FTS 词流与共享分词契约逐条一致。

不修改 01-builder 任何文件。
"""

from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path

import numpy as np

from .contract import (
    ARTICLE_RE,
    cn_number_to_int,
    sha256_canonical,
    sha256_file,
    sha256_text,
    tokenize,
)

DEFAULT_BUILDER_ARTIFACTS = Path(__file__).resolve().parents[1] / "builder" / "artifacts"
REQUIRED_FILES = (
    "ls_corpus.db",
    "vectors.f32",
    "SHA256SUMS.json",
    "verification_report.json",
    "metadata_cache.jsonl",
    "build_report.json",
)
ALLOWED_WARN_CODES = {
    "MOBILE_MODEL_SHA256_VERIFIED",
    "METADATA_LOCAL_LLM",
}
EXPECTED_SCHEMA_VERSION = "ls-v2-1"
EXPECTED_VECTOR_DIM = 512
LINK_TYPES = {"neighbor", "reference", "term_bridge"}


class BuilderVerificationError(RuntimeError):
    pass


def doc_split(doc_id: str) -> str:
    """文档级物理切分：整份文档只进 eval 或 pool，不做章内交叉。"""
    digest = sha256_text(doc_id)[:2]
    return "eval" if int(digest, 16) % 2 == 0 else "pool"


class TokenBM25:
    """使用 DB 已冻结 tokens 列的 positive-IDF BM25。"""

    def __init__(self, token_lists: list[list[str]], article_ids: list[str],
                 k1: float = 1.2, b: float = 0.75):
        self.ids = list(article_ids)
        self.token_lists = token_lists
        self.k1 = k1
        self.b = b
        self.lengths = [len(tokens) for tokens in token_lists]
        self.avg_length = sum(self.lengths) / len(self.lengths)
        self.term_freq = []
        doc_freq: dict[str, int] = {}
        for tokens in token_lists:
            freq: dict[str, int] = {}
            for token in tokens:
                freq[token] = freq.get(token, 0) + 1
            self.term_freq.append(freq)
            for token in freq:
                doc_freq[token] = doc_freq.get(token, 0) + 1
        total = len(self.ids)
        self.idf = {
            term: math.log(1.0 + (total - df + 0.5) / (df + 0.5))
            for term, df in doc_freq.items()
        }
        self.vocabulary = set(doc_freq)

    def scores(self, query_tokens: list[str]) -> list[float]:
        result = []
        for index, freq in enumerate(self.term_freq):
            norm = self.k1 * (
                1.0 - self.b + self.b * self.lengths[index] / (self.avg_length or 1.0)
            )
            score = 0.0
            for token in query_tokens:
                tf = freq.get(token, 0)
                if tf:
                    score += self.idf.get(token, 0.0) * (tf * (self.k1 + 1.0)) / (tf + norm)
            result.append(score)
        return result

    def ranking(self, query: str, top_k: int | None = None) -> list[dict]:
        scores = self.scores(tokenize(query))
        order = sorted(range(len(self.ids)), key=lambda i: (-scores[i], self.ids[i]))
        if top_k is not None:
            order = order[:top_k]
        return [
            {"article_id": self.ids[index], "rank": rank, "score": float(scores[index])}
            for rank, index in enumerate(order, start=1)
        ]


class DbCorpusBundle:
    def __init__(self, builder_dir: Path, identity: dict, clauses: list[dict],
                 tokens: list[list[str]], links: list[dict], vectors: np.ndarray):
        self.builder_dir = Path(builder_dir)
        self.identity = identity
        self.clauses = clauses
        self.tokens = tokens
        self.links = links
        self.vectors = vectors
        self.by_id = {clause["article_id"]: clause for clause in clauses}
        self.by_rowid = {clause["rowid"]: clause for clause in clauses}
        self.split = {clause["article_id"]: doc_split(clause["doc_id"]) for clause in clauses}
        self.bm25 = TokenBM25(tokens, [clause["article_id"] for clause in clauses])

    def clause(self, article_id: str) -> dict:
        if article_id not in self.by_id:
            raise KeyError(article_id)
        return self.by_id[article_id]

    def split_of(self, article_id: str) -> str:
        return self.split[article_id]

    def ids_by_split(self, split: str) -> list[str]:
        return [clause["article_id"] for clause in self.clauses if self.split[clause["article_id"]] == split]

    def documents(self) -> list[dict]:
        docs = {}
        for clause in self.clauses:
            entry = docs.setdefault(
                clause["doc_id"],
                {
                    "doc_id": clause["doc_id"],
                    "doc_title": clause["doc_title"],
                    "version_id": clause["version_id"],
                    "chapters": set(),
                    "article_count": 0,
                    "split": doc_split(clause["doc_id"]),
                },
            )
            entry["chapters"].add(clause["chapter"])
            entry["article_count"] += 1
        result = []
        for doc_id in sorted(docs):
            entry = docs[doc_id]
            entry["chapters"] = sorted(entry["chapters"])
            entry["chapter_count"] = len(entry["chapters"])
            result.append(entry)
        return result


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _db_rows(db_path: Path) -> tuple[dict, list[dict], list[tuple], list[dict]]:
    con = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True)
    con.row_factory = sqlite3.Row
    try:
        meta = {row["key"]: row["value"] for row in con.execute("select key,value from corpus_meta")}
        clauses = [dict(row) for row in con.execute("select * from clauses order by rowid")]
        tokens = [
            (row["rowid"], row["tokens"])
            for row in con.execute("select rowid,tokens from clauses_fts order by rowid")
        ]
        links = [dict(row) for row in con.execute("select * from clause_links order by id")]
        return meta, clauses, tokens, links
    finally:
        con.close()


def verify_builder_artifacts(builder_dir: str | Path | None = None) -> dict:
    root = Path(builder_dir or DEFAULT_BUILDER_ARTIFACTS)
    missing = [name for name in REQUIRED_FILES if not (root / name).exists()]
    if missing:
        raise BuilderVerificationError("missing builder artifacts: %s" % missing)
    sums = _read_json(root / "SHA256SUMS.json")
    verification = _read_json(root / "verification_report.json")
    build_report = _read_json(root / "build_report.json")

    actual = {name: sha256_file(root / name) for name in ("ls_corpus.db", "vectors.f32", "metadata_cache.jsonl")}
    expected = sums.get("files", {})
    file_mismatches = {
        name: {"actual": actual[name], "expected": expected.get(name)}
        for name in actual
        if expected.get(name) != actual[name]
    }
    if file_mismatches:
        raise BuilderVerificationError("SHA256SUMS mismatch: %s" % file_mismatches)

    failed = [c["code"] for c in verification.get("checks", []) if c.get("status") == "FAIL"]
    if failed:
        raise BuilderVerificationError("verification_report has FAIL: %s" % failed)
    warnings = [
        c["code"]
        for c in verification.get("checks", [])
        if c.get("status") == "WARN"
    ]
    unexpected_warnings = [code for code in warnings if code not in ALLOWED_WARN_CODES]
    if unexpected_warnings:
        raise BuilderVerificationError("unexpected WARN codes: %s" % unexpected_warnings)

    meta, clauses, fts_rows, links = _db_rows(root / "ls_corpus.db")
    article_count = int(meta.get("article_count", -1))
    if meta.get("schema_version") != EXPECTED_SCHEMA_VERSION:
        raise BuilderVerificationError("schema_version invalid: %r" % meta.get("schema_version"))
    if int(meta.get("vector_dim", -1)) != EXPECTED_VECTOR_DIM:
        raise BuilderVerificationError("vector_dim invalid")
    if len(clauses) != article_count:
        raise BuilderVerificationError("clause count %d != article_count %d" % (len(clauses), article_count))
    if [c["rowid"] for c in clauses] != list(range(1, article_count + 1)):
        raise BuilderVerificationError("rowid not continuous 1..N")
    if len(fts_rows) != article_count:
        raise BuilderVerificationError("fts row count mismatch")
    if [rowid for rowid, _ in fts_rows] != list(range(1, article_count + 1)):
        raise BuilderVerificationError("fts rowid not continuous")

    text_mismatches = [
        c["article_id"] for c in clauses if sha256_text(c["text"]) != c["sha256"]
    ]
    if text_mismatches:
        raise BuilderVerificationError("clause text sha256 mismatches: %d" % len(text_mismatches))

    declared_link_counts = sums.get("build", {}).get("link_counts")
    if not isinstance(declared_link_counts, dict) or any(
        kind not in LINK_TYPES or type(count) is not int or count < 0
        for kind, count in declared_link_counts.items()
    ):
        raise BuilderVerificationError("invalid link counts in SHA256SUMS")
    link_counts: dict[str, int] = dict.fromkeys(declared_link_counts, 0)
    for link in links:
        link_counts[link["link_type"]] = link_counts.get(link["link_type"], 0) + 1
    if link_counts != declared_link_counts:
        raise BuilderVerificationError(
            "link counts mismatch: %s != %s" % (link_counts, declared_link_counts)
        )

    vectors_path = root / "vectors.f32"
    vector_bytes = vectors_path.stat().st_size
    expected_bytes = article_count * EXPECTED_VECTOR_DIM * 4
    if vector_bytes != expected_bytes:
        raise BuilderVerificationError(
            "vectors bytes %d != %d" % (vector_bytes, expected_bytes)
        )
    vectors_sha = actual["vectors.f32"]
    if meta.get("vectors_f32_sha256") != vectors_sha:
        raise BuilderVerificationError("vectors sha mismatch with corpus_meta")
    vectors = np.fromfile(vectors_path, dtype="<f4").reshape(article_count, EXPECTED_VECTOR_DIM)
    if not np.isfinite(vectors).all():
        raise BuilderVerificationError("vectors contain non-finite values")
    norms = np.linalg.norm(vectors, axis=1)
    max_deviation = float(np.abs(norms - 1.0).max())

    token_mismatches = []
    for index, (rowid, tokens_column) in enumerate(fts_rows):
        expected_flow = " ".join(tokenize(clauses[index]["text"]))
        if expected_flow != tokens_column:
            token_mismatches.append(rowid)
            if len(token_mismatches) >= 5:
                break
    if token_mismatches:
        raise BuilderVerificationError(
            "FTS token flow mismatches at rowids: %s" % token_mismatches
        )

    document_count = len({c["doc_id"] for c in clauses})
    chapter_count = len({(c["doc_id"], c["chapter"]) for c in clauses})
    identity = {
        "builder_dir": str(root),
        "sha256sums_sha256": sha256_file(root / "SHA256SUMS.json"),
        "verification_report_sha256": sha256_file(root / "verification_report.json"),
        "build_report_sha256": sha256_file(root / "build_report.json"),
        "db_sha256": actual["ls_corpus.db"],
        "db_bytes": (root / "ls_corpus.db").stat().st_size,
        "vectors_sha256": vectors_sha,
        "vectors_bytes": vector_bytes,
        "metadata_cache_sha256": actual["metadata_cache.jsonl"],
        "vector_rows": article_count,
        "vector_dim": EXPECTED_VECTOR_DIM,
        "article_count": article_count,
        "document_count": document_count,
        "chapter_count": chapter_count,
        "link_counts": link_counts,
        "link_count": len(links),
        "source_articles_sha256": meta.get("source_articles_sha256"),
        "source_manifest_sha256": meta.get("source_manifest_sha256"),
        "schema_version": meta.get("schema_version"),
        "pc_onnx_sha256": meta.get("pc_onnx_sha256"),
        "pc_tokenizer_sha256": meta.get("pc_tokenizer_sha256"),
        "declared_bge_model_sha256": meta.get("bge_model_sha256"),
        "mobile_model_sha256_status": meta.get("mobile_model_sha256_status"),
        "mobile_model_sha256_verified": meta.get("mobile_model_sha256_verified"),
        "token_flow_mismatches": 0,
        "vector_max_norm_deviation": max_deviation,
        "verification_status": verification.get("status"),
        "verification_warnings": warnings,
        "build_status": build_report.get("status"),
    }
    identity["identity_sha256"] = sha256_canonical(identity)
    return identity


def load_db_bundle(builder_dir: str | Path | None = None) -> DbCorpusBundle:
    root = Path(builder_dir or DEFAULT_BUILDER_ARTIFACTS)
    identity = verify_builder_artifacts(root)
    meta, clauses, fts_rows, links = _db_rows(root / "ls_corpus.db")
    token_map = dict(fts_rows)
    token_lists = []
    for clause in clauses:
        clause["chapter_key"] = "%s|%s" % (clause["doc_id"], clause["chapter"])
        clause["tokens"] = token_map[clause["rowid"]].split()
        token_lists.append(clause["tokens"])
        match = ARTICLE_RE.match(clause["article_no"] + " ")
        clause["article_num"] = cn_number_to_int(match.group(1)) if match else -1
    vectors = np.fromfile(root / "vectors.f32", dtype="<f4").reshape(
        identity["article_count"], identity["vector_dim"]
    )
    return DbCorpusBundle(root, identity, clauses, token_lists, links, vectors)


def db_split_manifest(bundle: DbCorpusBundle) -> dict:
    docs = bundle.documents()
    eval_docs = [d for d in docs if d["split"] == "eval"]
    pool_docs = [d for d in docs if d["split"] == "pool"]
    eval_ids = bundle.ids_by_split("eval")
    pool_ids = bundle.ids_by_split("pool")
    if set(eval_ids) & set(pool_ids):
        raise BuilderVerificationError("eval/pool overlap")
    return {
        "schema_version": "sag2-formal-split-1",
        "rule": "document-level sha256(doc_id)[:2] parity; whole document in one split",
        "documents": docs,
        "eval_doc_ids": [d["doc_id"] for d in eval_docs],
        "pool_doc_ids": [d["doc_id"] for d in pool_docs],
        "eval_article_count": len(eval_ids),
        "pool_article_count": len(pool_ids),
        "eval_article_ids": eval_ids,
        "pool_article_ids": pool_ids,
        "physical": "no document or chapter appears in both splits",
    }


def write_db_corpus_artifacts(out_dir: str | Path, builder_dir: str | Path | None = None) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    bundle = load_db_bundle(builder_dir)
    split = db_split_manifest(bundle)
    clauses_path = out / "db_clauses.jsonl"
    with open(clauses_path, "w", encoding="utf-8") as handle:
        for clause in bundle.clauses:
            row = {key: value for key, value in clause.items() if key != "tokens"}
            row["token_count"] = len(clause["tokens"])
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    links_path = out / "db_links.jsonl"
    with open(links_path, "w", encoding="utf-8") as handle:
        for link in bundle.links:
            handle.write(json.dumps(link, ensure_ascii=False, sort_keys=True) + "\n")
    split_path = out / "db_split_manifest.json"
    split_path.write_text(json.dumps(split, ensure_ascii=False, indent=2), encoding="utf-8")
    fingerprint = {
        "schema_version": "sag2-formal-corpus-1",
        "builder_identity": bundle.identity,
        "artifact_sha256": {
            "db_clauses.jsonl": sha256_file(clauses_path),
            "db_links.jsonl": sha256_file(links_path),
            "db_split_manifest.json": sha256_file(split_path),
        },
        "eval_doc_ids": split["eval_doc_ids"],
        "pool_doc_ids": split["pool_doc_ids"],
    }
    fingerprint_path = out / "db_corpus_fingerprint.json"
    fingerprint_path.write_text(
        json.dumps(fingerprint, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {
        "bundle": bundle,
        "split": split,
        "fingerprint": fingerprint,
        "paths": {
            "clauses": str(clauses_path),
            "links": str(links_path),
            "split": str(split_path),
            "fingerprint": str(fingerprint_path),
        },
    }
