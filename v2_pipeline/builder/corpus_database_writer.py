import json
import sqlite3
from pathlib import Path

import numpy as np

from .hash_utils import sha256_file
from .token_flow import tokenize_to_fts_column

DEFAULT_CONTRACT_SQL = Path(__file__).resolve().parents[2] / "contracts" / "corpus_schema.sql"
VECTOR_DIM = 512
BYTES_PER_ROW = VECTOR_DIM * 4


def write_vectors_f32(vectors: np.ndarray, path: Path) -> dict:
    array = np.asarray(vectors, dtype="<f4")
    if array.ndim != 2 or array.shape[1] != VECTOR_DIM:
        raise ValueError(f"vectors must have shape (N, {VECTOR_DIM}), got {array.shape}")
    if not np.isfinite(array).all():
        raise ValueError("vectors contain non-finite values")
    norms = np.linalg.norm(array.astype(np.float64), axis=1)
    if len(norms) and (np.abs(norms - 1.0) > 0.001).any():
        raise ValueError(f"vectors are not L2 normalized: max deviation {np.abs(norms - 1.0).max()}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(array.tobytes(order="C"))
    expected_bytes = array.shape[0] * BYTES_PER_ROW
    if path.stat().st_size != expected_bytes:
        raise ValueError(f"vector sidecar size mismatch: {path.stat().st_size} != {expected_bytes}")
    return {
        "rows": int(array.shape[0]),
        "dim": VECTOR_DIM,
        "dtype": "float32",
        "little_endian": True,
        "bytes": expected_bytes,
        "norm_min": float(norms.min()) if len(norms) else 0.0,
        "norm_max": float(norms.max()) if len(norms) else 0.0,
        "max_norm_deviation": float(np.abs(norms - 1.0).max()) if len(norms) else 0.0,
    }


def build_corpus_database(articles, links, output_db: Path, meta: dict,
                          contract_sql_path: Path = DEFAULT_CONTRACT_SQL) -> dict:
    output_db.parent.mkdir(parents=True, exist_ok=True)
    if output_db.exists():
        output_db.unlink()
    sql = Path(contract_sql_path).read_text(encoding="utf-8")
    connection = sqlite3.connect(str(output_db))
    try:
        connection.executescript(sql)
        connection.execute("BEGIN")
        for article in articles:
            connection.execute(
                "INSERT INTO clauses(rowid, article_id, doc_id, doc_title, version_id, article_no, "
                "chapter, text, pdf_page_start, pdf_pages_all_json, source_url, sha256, scope_tag, "
                "defined_terms_json, actions_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    article.rowid,
                    article.article_id,
                    article.doc_id,
                    article.doc_title,
                    article.version_id,
                    article.article_no,
                    article.chapter,
                    article.text,
                    article.pdf_page_start,
                    json.dumps(article.pdf_pages_all, ensure_ascii=False),
                    article.source_url,
                    article.sha256,
                    article.scope_tag,
                    json.dumps(article.defined_terms, ensure_ascii=False),
                    json.dumps(article.actions, ensure_ascii=False),
                ),
            )
            connection.execute(
                "INSERT INTO clauses_fts(rowid, article_id, tokens) VALUES (?,?,?)",
                (article.rowid, article.article_id, tokenize_to_fts_column(article.text)),
            )
        for item in links:
            connection.execute(
                "INSERT INTO clause_links(from_id, to_id, link_type, bridge_term, df_count) "
                "VALUES (?,?,?,?,?)",
                (item["from_id"], item["to_id"], item["link_type"],
                 item["bridge_term"], item["df_count"]),
            )
        for key, value in meta.items():
            connection.execute("INSERT INTO corpus_meta(key, value) VALUES (?,?)", (key, str(value)))
        connection.commit()
        rowid_min, rowid_max, count = connection.execute(
            "SELECT MIN(rowid), MAX(rowid), COUNT(*) FROM clauses").fetchone()
        if count != len(articles) or rowid_min != 1 or rowid_max != len(articles):
            raise ValueError("clauses rowid is not contiguous from 1")
        fts_count = connection.execute("SELECT COUNT(*) FROM clauses_fts").fetchone()[0]
        if fts_count != len(articles):
            raise ValueError("clauses_fts row count does not match clauses")
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise ValueError(f"sqlite integrity_check failed: {integrity}")
    finally:
        connection.close()
    return {
        "path": str(output_db),
        "bytes": output_db.stat().st_size,
        "sha256": sha256_file(output_db),
        "rows": len(articles),
        "links": len(links),
    }


def logical_digest(output_db: Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    connection = sqlite3.connect(f"file:{output_db}?mode=ro", uri=True)
    try:
        for row in connection.execute(
                "SELECT rowid, article_id, doc_id, doc_title, version_id, article_no, chapter, text, "
                "pdf_page_start, pdf_pages_all_json, source_url, sha256, scope_tag, "
                "defined_terms_json, actions_json FROM clauses ORDER BY rowid"):
            digest.update(json.dumps(row, ensure_ascii=False).encode("utf-8"))
        for row in connection.execute(
                "SELECT rowid, article_id, tokens FROM clauses_fts ORDER BY rowid"):
            digest.update(json.dumps(row, ensure_ascii=False).encode("utf-8"))
        for row in connection.execute(
                "SELECT from_id, to_id, link_type, bridge_term, df_count FROM clause_links "
                "ORDER BY id"):
            digest.update(json.dumps(row, ensure_ascii=False).encode("utf-8"))
        for row in connection.execute("SELECT key, value FROM corpus_meta ORDER BY key"):
            digest.update(json.dumps(row, ensure_ascii=False).encode("utf-8"))
    finally:
        connection.close()
    return digest.hexdigest()