import json
import sqlite3
from pathlib import Path

import numpy as np

from .hash_utils import read_json, sha256_file
from .corpus_assets import load_reference_records
from .token_flow import extract_protected_tokens, tokenize_to_fts_column

REQUIRED_META = (
    "schema_version", "article_count", "vector_dim", "bge_model_sha256",
    "vectors_f32_sha256", "built_at_utc",
)
BYTES_PER_ROW = 512 * 4


def check(checks, code, ok, detail="", severity="FAIL"):
    checks.append({
        "code": code,
        "status": "PASS" if ok else severity,
        "detail": detail,
    })
    return ok


def parse_stripped_terms(raw_json) -> list[str]:
    try:
        values = json.loads(raw_json)
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(values, list):
        return []
    return [value.strip() for value in values if isinstance(value, str) and value.strip()]


def audit_term_bridge_links(term_bridge_links, article_by_id, text_by_id, min_df, max_df) -> dict:
    df_by_term = {}
    for term in {item["bridge_term"] for item in term_bridge_links if item["bridge_term"]}:
        df_by_term[term] = sum(1 for text in text_by_id.values() if term in text)
    source_term = []
    target_scope = []
    same_doc_version = []
    df_exact = []
    for item in term_bridge_links:
        from_id = item["from_id"]
        to_id = item["to_id"]
        term = item["bridge_term"] or ""
        if from_id not in article_by_id or to_id not in article_by_id:
            continue
        source = article_by_id[from_id]
        target = article_by_id[to_id]
        if not term:
            source_term.append((from_id, to_id, "empty_term"))
        elif term not in parse_stripped_terms(source["defined_terms_json"]):
            source_term.append((from_id, to_id, term))
        if (target["scope_tag"] or "").strip() != term:
            target_scope.append((from_id, to_id, term, (target["scope_tag"] or "").strip()))
        if source["doc_id"] == target["doc_id"] and source["version_id"] != target["version_id"]:
            same_doc_version.append((from_id, to_id, source["version_id"], target["version_id"]))
        if item["df_count"] != df_by_term.get(term, 0):
            df_exact.append((from_id, to_id, item["df_count"], df_by_term.get(term, 0)))
        if item["df_count"] < min_df or item["df_count"] > max_df:
            df_exact.append((from_id, to_id, item["df_count"], f"out_of_range {min_df}..{max_df}"))
    return {
        "source_term": source_term,
        "target_scope": target_scope,
        "same_doc_version": same_doc_version,
        "df_exact": df_exact,
        "df_by_term": df_by_term,
    }


def verify_corpus(db_path: Path, vectors_path: Path, expected_articles: int = 1008,
                  expected_documents: int = 20, mobile_manifest_path: Path | None = None,
                  term_bridge_max_df: int = 5,
                  reference_records_path: Path | None = None) -> dict:
    db_path = Path(db_path)
    vectors_path = Path(vectors_path)
    checks = []
    if not db_path.is_file():
        check(checks, "DB_EXISTS", False, str(db_path))
        return {"status": "FAILED", "checks": checks}
    if not vectors_path.is_file():
        check(checks, "VECTORS_EXISTS", False, str(vectors_path))
        return {"status": "FAILED", "checks": checks}

    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        meta = {row["key"]: row["value"] for row in connection.execute("SELECT key, value FROM corpus_meta")}
        for key in REQUIRED_META:
            check(checks, f"META_{key}", key in meta and meta[key] != "", f"value={meta.get(key, '')!r}")
        check(checks, "META_SCHEMA_VERSION", meta.get("schema_version") == "ls-v2-1", meta.get("schema_version", ""))
        check(checks, "META_VECTOR_DIM", meta.get("vector_dim") == "512", meta.get("vector_dim", ""))

        row = connection.execute("SELECT COUNT(*) AS n, MIN(rowid) AS lo, MAX(rowid) AS hi FROM clauses").fetchone()
        count = row["n"]
        check(checks, "ARTICLE_COUNT", count == expected_articles, f"{count} vs {expected_articles}")
        check(checks, "META_ARTICLE_COUNT", str(count) == meta.get("article_count"), meta.get("article_count", ""))
        check(checks, "ROWID_CONTIGUOUS", row["lo"] == 1 and row["hi"] == count, f"{row['lo']}..{row['hi']}")
        doc_count = connection.execute("SELECT COUNT(DISTINCT doc_id) FROM clauses").fetchone()[0]
        check(checks, "DOCUMENT_COUNT", doc_count == expected_documents, f"{doc_count} vs {expected_documents}")

        duplicate_ids = connection.execute(
            "SELECT COUNT(*) FROM (SELECT article_id FROM clauses GROUP BY article_id HAVING COUNT(*) > 1)").fetchone()[0]
        check(checks, "ARTICLE_ID_UNIQUE", duplicate_ids == 0, f"duplicate groups={duplicate_ids}")

        sha_mismatch = []
        empty_scope = 0
        invalid_json = 0
        article_by_id = {}
        text_by_id = {}
        for item in connection.execute(
                "SELECT rowid, article_id, doc_id, doc_title, version_id, article_no, chapter, text, sha256, "
                "scope_tag, defined_terms_json, actions_json FROM clauses ORDER BY rowid"):
            import hashlib
            actual = hashlib.sha256(item["text"].encode("utf-8")).hexdigest()
            if actual != item["sha256"]:
                sha_mismatch.append(item["article_id"])
            if not item["scope_tag"]:
                empty_scope += 1
            try:
                terms = json.loads(item["defined_terms_json"])
                actions = json.loads(item["actions_json"])
                if not isinstance(terms, list) or not isinstance(actions, list):
                    invalid_json += 1
            except json.JSONDecodeError:
                invalid_json += 1
            article_by_id[item["article_id"]] = item
            text_by_id[item["article_id"]] = item["text"]
        check(checks, "CLAUSE_TEXT_SHA256", not sha_mismatch, f"mismatches={len(sha_mismatch)}")
        check(checks, "SCOPE_TAG_NONEMPTY", empty_scope == 0, f"empty={empty_scope}")
        check(checks, "METADATA_JSON_ARRAYS", invalid_json == 0, f"invalid={invalid_json}")

        fts_row = connection.execute(
            "SELECT COUNT(*) AS n, MIN(rowid) AS lo, MAX(rowid) AS hi FROM clauses_fts").fetchone()
        check(checks, "FTS_ROW_COUNT", fts_row["n"] == count, f"{fts_row['n']} vs {count}")
        check(checks, "FTS_ROWID_RANGE", fts_row["lo"] == 1 and fts_row["hi"] == count,
              f"{fts_row['lo']}..{fts_row['hi']}")
        missing_fts = connection.execute(
            "SELECT COUNT(*) FROM clauses c LEFT JOIN clauses_fts f ON f.rowid = c.rowid "
            "WHERE f.rowid IS NULL").fetchone()[0]
        orphan_fts = connection.execute(
            "SELECT COUNT(*) FROM clauses_fts f LEFT JOIN clauses c ON c.rowid = f.rowid "
            "WHERE c.rowid IS NULL").fetchone()[0]
        check(checks, "FTS_ROWID_ONE_TO_ONE", missing_fts == 0 and orphan_fts == 0,
              f"missing={missing_fts} orphan={orphan_fts}")

        token_mismatch = []
        token_sets = {}
        for item in connection.execute("SELECT rowid, text FROM clauses ORDER BY rowid"):
            stored = connection.execute("SELECT tokens FROM clauses_fts WHERE rowid = ?", (item["rowid"],)).fetchone()
            expected = tokenize_to_fts_column(item["text"])
            if stored is None or stored["tokens"] != expected:
                token_mismatch.append(item["rowid"])
            token_sets[item["rowid"]] = expected.split(" ")
        check(checks, "FTS_TOKEN_FLOW_REPRODUCIBLE", not token_mismatch, f"mismatches={len(token_mismatch)}")

        decimal_terms = []
        for item in connection.execute("SELECT text FROM clauses ORDER BY rowid"):
            for term in extract_protected_tokens(item["text"]):
                if "." in term and term not in decimal_terms:
                    decimal_terms.append(term)
        sample_terms = ["第16条"] + decimal_terms[:4] + ["3.5", "3.05", "3.5.2"]
        protected_samples = {}
        fts_exactness = {}
        for term in sample_terms:
            expected_ids = [rowid for rowid, tokens in token_sets.items() if term in tokens]
            actual_ids = [row[0] for row in connection.execute(
                "SELECT rowid FROM clauses_fts WHERE tokens MATCH ? ORDER BY rowid", (f'"{term}"',))]
            protected_samples[term] = actual_ids[:5]
            fts_exactness[term] = {
                "expected_rows": len(expected_ids),
                "actual_rows": len(actual_ids),
                "exact_match": expected_ids == actual_ids,
            }
        check(checks, "FTS_PARAMETERIZED_MATCH", all(value["exact_match"] for value in fts_exactness.values()),
              json.dumps(fts_exactness, ensure_ascii=False))

        reference_records = {"status": "not_checked"}
        if reference_records_path is not None:
            records_path = Path(reference_records_path)
            if not records_path.is_file():
                check(checks, "REFERENCE_RECORDS_AVAILABLE", False, str(records_path))
            else:
                records = load_reference_records(records_path)
                mismatches = []
                for record in records:
                    article = article_by_id.get(record.get("articleId"))
                    if article is None:
                        mismatches.append((record.get("articleId"), "missing_article"))
                        continue
                    for record_key, column in (("docId", "doc_id"), ("docTitle", "doc_title"),
                                               ("articleNo", "article_no"), ("sha256", "sha256"),
                                               ("text", "text")):
                        if record.get(record_key) != article[column]:
                            mismatches.append((record.get("articleId"), record_key))
                check(checks, "REFERENCE_RECORDS_COUNT", len(records) == expected_articles,
                      f"{len(records)} vs {expected_articles}")
                check(checks, "REFERENCE_RECORDS_1008_MATCH", not mismatches,
                      f"mismatches={len(mismatches)} sample={mismatches[:5]}")
                reference_records = {
                    "status": "compared",
                    "path": str(records_path),
                    "records": len(records),
                    "mismatches": len(mismatches),
                }

        links = connection.execute("SELECT from_id, to_id, link_type, bridge_term, df_count FROM clause_links").fetchall()
        by_type = {"neighbor": [], "reference": [], "term_bridge": []}
        for item in links:
            by_type.setdefault(item["link_type"], []).append(item)
        orphan_links = [item for item in links
                        if item["from_id"] not in article_by_id or item["to_id"] not in article_by_id]
        check(checks, "LINKS_REFERENCE_EXISTING_ARTICLES", not orphan_links, f"orphan={len(orphan_links)}")

        neighbor_bad = []
        for item in by_type.get("neighbor", []):
            source = article_by_id[item["from_id"]]
            target = article_by_id[item["to_id"]]
            if source["doc_id"] != target["doc_id"] or source["version_id"] != target["version_id"] \
                    or source["chapter"] != target["chapter"]:
                neighbor_bad.append((item["from_id"], item["to_id"], "scope"))
        check(checks, "NEIGHBOR_SAME_DOC_VERSION_CHAPTER", not neighbor_bad, f"violations={len(neighbor_bad)}")

        reference_bad = [item for item in by_type.get("reference", [])
                         if article_by_id[item["from_id"]]["doc_id"] != article_by_id[item["to_id"]]["doc_id"]
                         or article_by_id[item["from_id"]]["version_id"] != article_by_id[item["to_id"]]["version_id"]]
        check(checks, "REFERENCE_SAME_DOC_VERSION", not reference_bad, f"violations={len(reference_bad)}")

        term_bridge_audit = audit_term_bridge_links(
            by_type.get("term_bridge", []), article_by_id, text_by_id, 2, term_bridge_max_df)
        check(checks, "TERM_BRIDGE_SOURCE_TERM_EXACT", not term_bridge_audit["source_term"],
              f"violations={len(term_bridge_audit['source_term'])} "
              f"sample={term_bridge_audit['source_term'][:5]}")
        check(checks, "TERM_BRIDGE_TARGET_SCOPE_EXACT", not term_bridge_audit["target_scope"],
              f"violations={len(term_bridge_audit['target_scope'])} "
              f"sample={term_bridge_audit['target_scope'][:5]}")
        check(checks, "TERM_BRIDGE_SAME_DOC_VERSION_BLOCKED", not term_bridge_audit["same_doc_version"],
              f"violations={len(term_bridge_audit['same_doc_version'])} "
              f"sample={term_bridge_audit['same_doc_version'][:5]}")
        check(checks, "TERM_BRIDGE_DF_EXACT", not term_bridge_audit["df_exact"],
              f"violations={len(term_bridge_audit['df_exact'])} "
              f"sample={term_bridge_audit['df_exact'][:5]}")

        vector_size = vectors_path.stat().st_size
        check(checks, "VECTORS_BYTES", vector_size == count * BYTES_PER_ROW,
              f"{vector_size} vs {count * BYTES_PER_ROW}")
        vectors = np.fromfile(vectors_path, dtype="<f4")
        check(checks, "VECTORS_ELEMENTS", vectors.size == count * 512, f"{vectors.size} vs {count * 512}")
        if vectors.size == count * 512:
            matrix = vectors.reshape(count, 512).astype(np.float64)
            norms = np.linalg.norm(matrix, axis=1)
            check(checks, "VECTORS_L2_NORMALIZED", bool(np.abs(norms - 1.0).max() <= 0.001),
                  f"max_deviation={np.abs(norms - 1.0).max()}")
            check(checks, "VECTORS_FINITE", bool(np.isfinite(matrix).all()), "")
        check(checks, "META_VECTORS_SHA256", sha256_file(vectors_path) == meta.get("vectors_f32_sha256"),
              meta.get("vectors_f32_sha256", ""))

        if mobile_manifest_path is not None and Path(mobile_manifest_path).is_file():
            mobile = read_json(Path(mobile_manifest_path))
            check(checks, "META_BGE_MODEL_SHA256_DECLARED", meta.get("bge_model_sha256") == mobile.get("modelSha256"),
                  f"db={meta.get('bge_model_sha256')} manifest={mobile.get('modelSha256')}")
            if meta.get("mobile_model_sha256_verified") == "true":
                check(checks, "MOBILE_MODEL_SHA256_VERIFIED", True, meta.get("mobile_model_sha256_status", ""))
            else:
                check(checks, "MOBILE_MODEL_SHA256_VERIFIED", False,
                      f"status={meta.get('mobile_model_sha256_status')}; device bytes unavailable",
                      severity="WARN")

        if meta.get("metadata_provenance") == "heuristic_rules_v1":
            check(checks, "METADATA_LOCAL_LLM", False,
                  "metadata came from deterministic heuristic rules, not a local 7B/14B model",
                  severity="WARN")
        else:
            check(checks, "METADATA_LOCAL_LLM", True, meta.get("metadata_model", ""))

        return {
            "status": "FAILED" if any(item["status"] == "FAIL" for item in checks)
            else "PASSED_WITH_WARNINGS" if any(item["status"] == "WARN" for item in checks)
            else "PASSED",
            "db_path": str(db_path),
            "vectors_path": str(vectors_path),
            "meta": meta,
            "counts": {
                "articles": count,
                "documents": doc_count,
                "links": {key: len(value) for key, value in by_type.items()},
            },
            "protected_token_match_samples": protected_samples,
            "fts_exactness": fts_exactness,
            "reference_records": reference_records,
            "checks": checks,
        }
    finally:
        connection.close()