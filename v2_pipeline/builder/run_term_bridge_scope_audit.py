import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

from .clause_link_builder import link_counts
from .corpus_verifier import parse_stripped_terms, verify_corpus
from .hash_utils import sha256_file

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LEGACY_DIR = ROOT / "v2_pipeline" / "builder" / "artifacts_llm_20261129"
DEFAULT_CANDIDATE_DIR = ROOT / "v2_pipeline" / "builder" / "artifacts_term_scope_candidate_20261129"
DEFAULT_REFERENCE_RECORDS = (ROOT / "work" / "local_search_20261109" / "fair_product_next" /
                     "ls20_profile" / "index_v1" / "records.jsonl")
DEFAULT_MOBILE_MANIFEST = (ROOT / "harmony_native" / "entry" / "src" / "main" / "resources" /
                           "rawfile" / "embedding" / "model-manifest.json")


def load_clause_rows(db_path: Path) -> dict:
    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        rows = {}
        for item in connection.execute(
                "SELECT article_id, doc_id, version_id, scope_tag, defined_terms_json FROM clauses"):
            rows[item["article_id"]] = {
                "doc_id": item["doc_id"],
                "version_id": item["version_id"],
                "scope_tag": item["scope_tag"],
                "terms": parse_stripped_terms(item["defined_terms_json"]),
            }
        return rows
    finally:
        connection.close()


def load_link_rows(db_path: Path) -> list[dict]:
    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        return [dict(item) for item in connection.execute(
            "SELECT from_id, to_id, link_type, bridge_term, df_count FROM clause_links")]
    finally:
        connection.close()


def summarize_scope_slots(rows: dict) -> dict:
    scope_counter = Counter((item["scope_tag"] or "").strip() for item in rows.values())
    all_terms = Counter()
    for item in rows.values():
        all_terms.update(item["terms"])
    scope_values = {value for value in scope_counter if value}
    return {
        "distinct_scope_tags": len(scope_counter),
        "scope_tag_top": scope_counter.most_common(10),
        "placeholder_same_scope": scope_counter.get("同版适用范围", 0),
        "fallback_doc_version": sum(
            1 for item in rows.values() if ":" in (item["scope_tag"] or "") and "snapshot:" in item["scope_tag"]),
        "defined_term_occurrences": sum(all_terms.values()),
        "defined_term_unique": len(all_terms),
        "terms_equal_any_scope": sum(1 for term in all_terms if term in scope_values),
    }


def summarize_legacy_links(rows: dict, links: list[dict]) -> dict:
    term_links = [item for item in links if item["link_type"] == "term_bridge"]
    source_term = 0
    target_scope = 0
    both = 0
    cross_version = 0
    for item in term_links:
        source = rows.get(item["from_id"])
        target = rows.get(item["to_id"])
        if source is None or target is None:
            continue
        term = (item["bridge_term"] or "").strip()
        has_source = term in source["terms"]
        has_scope = (target["scope_tag"] or "").strip() == term
        source_term += int(has_source)
        target_scope += int(has_scope)
        both += int(has_source and has_scope)
        if source["doc_id"] == target["doc_id"] and source["version_id"] != target["version_id"]:
            cross_version += 1
    global_pairs = 0
    for article_id, source in rows.items():
        for target_id, target in rows.items():
            if article_id == target_id:
                continue
            tag = (target["scope_tag"] or "").strip()
            if tag and tag in source["terms"]:
                global_pairs += 1
    return {
        "term_bridge_links": len(term_links),
        "source_defined_term_exact": source_term,
        "target_scope_exact": target_scope,
        "both_exact": both,
        "same_doc_cross_version_links": cross_version,
        "global_source_terms_equal_other_target_scope_pairs": global_pairs,
    }


def verification_summary(result: dict) -> dict:
    return {
        "status": result["status"],
        "counts": result.get("counts"),
        "checks": {item["code"]: item["status"] for item in result["checks"]},
        "term_bridge_checks": {
            item["code"]: item["detail"] for item in result["checks"]
            if item["code"].startswith("TERM_BRIDGE")
        },
        "warnings": [item["detail"] for item in result["checks"] if item["status"] == "WARN"],
        "failures": [item["detail"] for item in result["checks"] if item["status"] == "FAIL"],
    }


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Audit term_bridge scope semantics and legacy rejection")
    parser.add_argument("--legacy-dir", type=Path, default=DEFAULT_LEGACY_DIR)
    parser.add_argument("--candidate-dir", type=Path, default=DEFAULT_CANDIDATE_DIR)
    parser.add_argument("--reference-records", type=Path, default=DEFAULT_REFERENCE_RECORDS)
    parser.add_argument("--mobile-manifest", type=Path, default=DEFAULT_MOBILE_MANIFEST)
    parser.add_argument("--json-out", type=Path, default=None)
    return parser.parse_args(argv)


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args(argv)
    legacy_db = args.legacy_dir / "ls_corpus.db"
    legacy_vectors = args.legacy_dir / "vectors.f32"
    candidate_db = args.candidate_dir / "ls_corpus.db"
    candidate_vectors = args.candidate_dir / "vectors.f32"
    for path in (legacy_db, legacy_vectors, candidate_db, candidate_vectors):
        if not path.is_file():
            print(json.dumps({"status": "failed", "reason": "missing artifact", "path": str(path)},
                             ensure_ascii=False, indent=2))
            return 2
    legacy_before = {"ls_corpus.db": sha256_file(legacy_db), "vectors.f32": sha256_file(legacy_vectors)}
    legacy_rows = load_clause_rows(legacy_db)
    legacy_links = load_link_rows(legacy_db)
    legacy_verify = verify_corpus(legacy_db, legacy_vectors, 1008, 20, args.mobile_manifest, 5,
                                  args.reference_records)
    candidate_rows = load_clause_rows(candidate_db)
    candidate_links = load_link_rows(candidate_db)
    candidate_verify = verify_corpus(candidate_db, candidate_vectors, 1008, 20, args.mobile_manifest, 5,
                                     args.reference_records)
    legacy_after = {"ls_corpus.db": sha256_file(legacy_db), "vectors.f32": sha256_file(legacy_vectors)}
    report = {
        "status": "audited",
        "legacy_snapshot": {
            "directory": str(args.legacy_dir),
            "hashes_before": legacy_before,
            "hashes_after": legacy_after,
            "unchanged": legacy_before == legacy_after,
            "clauses": len(legacy_rows),
            "scope_slots": summarize_scope_slots(legacy_rows),
            "links": summarize_legacy_links(legacy_rows, legacy_links),
            "verification": verification_summary(legacy_verify),
        },
        "term_scope_candidate": {
            "directory": str(args.candidate_dir),
            "clauses": len(candidate_rows),
            "scope_slots": summarize_scope_slots(candidate_rows),
            "link_counts": link_counts(candidate_links),
            "verification": verification_summary(candidate_verify),
        },
        "prompt_improvement_proposals": [
            "将 scope_tag 从占位标签改为条款原文中的适用范围短语，禁止输出“同版适用范围”等模板值。",
            "若条款没有明确的适用范围句，scope_tag 输出空字符串，由构建侧回退为 doc:version，而不是写占位词。",
            "逐条给出 scope_tag 的原文定位片段，供构建侧复核抽取是否来自该条正文。",
            "defined_terms 只保留原文中“所称/是指/包括”等定义句里的术语原文，禁止泛化为上位词。",
        ],
    }
    text = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())