import argparse
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

EXPERIMENT_DIR = Path(__file__).resolve().parent
DEFAULT_SOURCE = EXPERIMENT_DIR / "reports" / "verbatim_scope_v4_pool_expand_20261129.json"
DEFAULT_OUT = EXPERIMENT_DIR / "reports" / "dev_pool_expand_high_confidence_20261129.json"

MANUAL_REVIEWS = {
    ("rail_05_art029", "rail_05_art023"): {
        "manual_verdict": "rejected_parallel_list",
        "manual_reason": "源文把“铁路运输服务质量调查”列入铁路监管部门公告事项清单，没有定义、分级或明确适用前提；目标同词出现，属于并列清单/单纯同词。",
        "question_authoring_eligibility": "not_eligible",
    },
    ("rail_10_art027", "rail_10_art028"): {
        "manual_verdict": "rejected_parallel_list",
        "manual_reason": "源文在“施工单位主要负责人、项目负责人、专职安全生产管理人员”并列人员清单中提及该词，没有定义、分级或适用范围；目标同词，属于并列。",
        "question_authoring_eligibility": "not_eligible",
    },
    ("rail_13_art025", "rail_08_art084"): {
        "manual_verdict": "accepted_high_confidence",
        "manual_reason": "源文明确“高速铁路和地质构造复杂的铁路建设工程实行工程地质勘察监理制度”，给出类别与强制规则前提；目标第八十四条正是未对该类别实行监理的处罚。跨文档、精确同词、DF=3、无任意方向条号引用。",
        "continuation_reason": "第二十五条对该类别设定强制工程地质勘察监理义务；第八十四条对未履行该义务设定责令改正与罚款，形成“适用范围/强制前提→违反后果”的连续推理。",
        "question_authoring_eligibility": "candidate_for_02_eval_manual_authoring_not_proven",
    },
    ("rail_14_art008", "rail_13_art034"): {
        "manual_verdict": "rejected_parallel_list",
        "manual_reason": "源文把“初步设计文件”列入竣工验收依据文件清单，没有定义、分级或适用范围；目标同词，属于文件清单并列。",
        "question_authoring_eligibility": "not_eligible",
    },
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, payload) -> None:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def short_quote(text: str) -> str:
    text = text.strip()
    for separator in ("。", "；", "\n"):
        if separator in text:
            return text.split(separator, 1)[0] + separator
    return text


def load_article_meta(db_path: Path) -> dict:
    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        return {item["article_id"]: {
            "doc_id": item["doc_id"],
            "doc_title": item["doc_title"],
            "article_no": item["article_no"],
            "version_id": item["version_id"],
        } for item in connection.execute(
            "SELECT article_id, doc_id, doc_title, article_no, version_id FROM clauses")}
    finally:
        connection.close()


def reference_any_direction(db_path: Path, left: str, right: str) -> bool:
    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        count = connection.execute(
            "SELECT COUNT(*) FROM clause_links WHERE link_type='reference' AND "
            "((from_id=? AND to_id=?) OR (from_id=? AND to_id=?))",
            (left, right, right, left)).fetchone()[0]
        return count > 0
    finally:
        connection.close()


def slot_statistics(slots: list[dict]) -> dict:
    scopes = Counter(slot["scope_tag"] for slot in slots if slot["scope_tag"])
    terms = [slot.get("defined_terms", []) for slot in slots]
    return {
        "articles": len(slots),
        "scope_placeholder": sum(1 for slot in slots if slot["scope_tag"] == "同版适用范围"),
        "scope_empty": sum(1 for slot in slots if not slot["scope_tag"]),
        "scope_distinct_nonempty": len(scopes),
        "defined_term_occurrences": sum(len(items) for items in terms),
        "defined_term_unique": len({term for items in terms for term in items}),
    }


def enrich_pair(pair: dict, article_meta: dict, db_path: Path) -> dict:
    source_meta = article_meta[pair["source_article_id"]]
    target_meta = article_meta[pair["target_article_id"]]
    return {
        **pair,
        "source_article_no": source_meta["article_no"],
        "source_doc_title": source_meta["doc_title"],
        "target_article_no": target_meta["article_no"],
        "target_doc_title": target_meta["doc_title"],
        "source_short_quote": short_quote(pair["source_definition_text"]),
        "target_short_quote": short_quote(pair["target_scope_text"]),
        "reference_any_direction": reference_any_direction(
            db_path, pair["source_article_id"], pair["target_article_id"]),
    }


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Build the 02-eval DEV report for the expanded pool")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    return parser.parse_args(argv)


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args(argv)
    report = read_json(args.source)
    db_path = Path(report["ecosystem"]["corpus_db"])
    article_meta = load_article_meta(db_path)
    all_pairs = report["candidates"]["accepted"] + report["candidates"]["rejected"]
    new_pairs = [pair for pair in all_pairs if pair["source_is_new"] or pair["target_is_new"]]
    new_low_df = [pair for pair in new_pairs if 2 <= pair["df_count"] <= 5]
    if len(new_low_df) != 4:
        raise ValueError(f"expected 4 new low-DF pairs, got {len(new_low_df)}")
    manual = []
    for pair in new_low_df:
        key = (pair["source_article_id"], pair["target_article_id"])
        if key not in MANUAL_REVIEWS:
            raise ValueError(f"missing manual review for {key}")
        enriched = enrich_pair(pair, article_meta, db_path)
        if enriched["reference_any_direction"]:
            raise ValueError(f"reference edge found for {key}")
        manual.append({**enriched, **MANUAL_REVIEWS[key]})
    accepted = [item for item in manual if item["manual_verdict"] == "accepted_high_confidence"]
    rejected = [item for item in manual if item["manual_verdict"] != "accepted_high_confidence"]
    if len(accepted) != 1 or len(rejected) != 3:
        raise ValueError(f"unexpected manual split: accepted={len(accepted)} rejected={len(rejected)}")
    existing = [pair for pair in report["candidates"]["accepted"] if pair["pair_batch"] == "reuse-reuse"]
    if len(existing) != 1:
        raise ValueError(f"expected 1 existing strict candidate, got {len(existing)}")
    existing_enriched = enrich_pair(existing[0], article_meta, db_path)
    if existing_enriched["reference_any_direction"]:
        raise ValueError("existing candidate has a reference edge")
    new_doc_ids = set(report["round_scope"]["new_doc_ids"])
    new_doc_statistics = {}
    for doc_id in sorted(new_doc_ids):
        doc_slots = [slot for slot in report["slots"].values() if slot["doc_id"] == doc_id]
        new_doc_statistics[doc_id] = {
            "doc_title": next((item["doc_title"] for item in article_meta.values()
                               if item["doc_id"] == doc_id), ""),
            "article_count": len(doc_slots),
            **slot_statistics(doc_slots),
        }
    df_rejected_examples = []
    example_keys = [
        ("rail_14_art004", "rail_14_art011"),
        ("rail_14_art004", "rail_14_art014"),
        ("rail_03_art003", "rail_03_art006"),
        ("rail_18_art004", "rail_06_art005"),
    ]
    by_key = {(pair["source_article_id"], pair["target_article_id"]): pair for pair in all_pairs}
    for key in example_keys:
        pair = by_key.get(key)
        if pair is not None:
            df_rejected_examples.append({
                "source_article_id": pair["source_article_id"],
                "source_article_no": article_meta[pair["source_article_id"]]["article_no"],
                "target_article_id": pair["target_article_id"],
                "target_article_no": article_meta[pair["target_article_id"]]["article_no"],
                "term": pair["source_term"],
                "df_count": pair["df_count"],
                "reject_reasons": pair.get("reject_reasons", []),
                "source_short_quote": short_quote(pair["source_definition_text"]),
                "target_short_quote": short_quote(pair["target_scope_text"]),
            })
    output = {
        "schema_version": "dev-pool-expand-high-confidence-1",
        "status": "dev_report_ready",
        "report_for": "02-eval",
        "source_report": str(args.source),
        "source_report_sha256": sha256_file(args.source),
        "sample": {
            "sample_id": report["sample"]["sample_id"],
            "sample_manifest": report["sample"]["manifest_path"],
            "sample_manifest_sha256": report["sample"]["manifest_sha256"],
            "sample_doc_ids": report["sample"]["sample_doc_ids"],
            "sample_article_count": report["sample"]["article_count"],
            "new_doc_ids": sorted(new_doc_ids),
            "reuse_doc_ids": report["sample"]["reuse_doc_ids"],
            "prompt_version": report["prompt"]["version"],
            "prompt_sha256": report["prompt"]["sha256"],
        },
        "dependencies": {
            "python_version": report["ecosystem"]["python_version"],
            "ollama_endpoint": report["ecosystem"]["ollama"]["endpoint"],
            "ollama_version": report["ecosystem"]["ollama"]["version"],
            "model": report["ecosystem"]["model"],
            "model_digest": report["ecosystem"]["model_digest"],
            "code_base": report["ecosystem"]["code_base"],
            "corpus_db": report["ecosystem"]["corpus_db"],
            "corpus_db_sha256": report["ecosystem"]["corpus_db_sha256"],
            "reuse_cache_paths": report["reuse_batch"]["reuse_cache_paths"],
            "reuse_cache_unchanged": report["reuse_batch"]["reuse_cache_unchanged"],
            "new_cache_path": report["extraction"]["cache_path"],
            "new_cache_sha256": report["extraction"]["cache_sha256"],
            "new_cache_entries": report["extraction"]["cache_entries"],
        },
        "round_numbers": {
            "new_doc_ids": sorted(new_doc_ids),
            "new_articles": report["round_scope"]["new_article_count"],
            "new_slot_statistics": report["round_scope"]["new_slot_statistics"],
            "new_doc_statistics": new_doc_statistics,
            "new_related_raw_exact_pairs": len(new_pairs),
            "new_low_df_pairs": len(new_low_df),
            "new_auto_strict_pairs": sum(1 for pair in report["candidates"]["accepted"]
                                         if pair["source_is_new"] or pair["target_is_new"]),
        },
        "expanded_pool_numbers": {
            "expanded_articles": report["expanded_pool"]["article_count"],
            "expanded_slot_statistics": report["expanded_pool"]["expanded_slot_statistics"],
            "expanded_auto_strict_pairs": report["candidates"]["accepted_pairs"],
            "raw_exact_pairs": report["candidates"]["raw_exact_pairs"],
            "rejected_pairs": report["candidates"]["rejected_pairs"],
            "rejected_reasons": report["candidates"]["rejected_reasons"],
        },
        "new_low_df_manual_review": manual,
        "new_high_confidence_candidates": accepted,
        "new_low_df_rejected": rejected,
        "existing_strict_candidates": [{
            **existing_enriched,
            "manual_verdict": "existing_candidate_not_new_not_proven",
            "continuation_reason": "第三条定义铁路建设工程设计的活动与阶段；第十一条规定其在勘察成果验收后开展、初步设计审批后开展施工图设计。",
            "question_authoring_eligibility": "existing_candidate_not_proven",
        }],
        "df_rejected_examples": df_rejected_examples,
        "question_authoring_status": {
            "new_high_confidence_candidate_count": len(accepted),
            "existing_candidate_count": len(existing),
            "proven_qualified_implicit_question": False,
            "new_pair_authoring_status": "candidate_for_02_eval_manual_authoring_not_proven",
            "note": "DEV 报告只交付可人工核对的配对；是否成为合格隐性题由 02-eval 按题面/BM25/必要性门槛另行判定。",
        },
        "constraints": {
            "default_config_advanced": False,
            "full_corpus_extraction_advanced": False,
            "production_frozen_snapshot_changed": False,
            "formal_eval_questions_read": False,
            "eval_documents_used_for_extraction": False,
            "eval_documents_used_for_df_only": True,
            "cloud_api": False,
        },
    }
    write_json(args.out, output)
    print(json.dumps({
        "status": output["status"],
        "new_articles": output["round_numbers"]["new_articles"],
        "new_low_df_pairs": len(new_low_df),
        "new_high_confidence_pairs": len(accepted),
        "new_rejected_low_df_pairs": len(rejected),
        "existing_strict_candidates": len(existing),
        "report": str(args.out),
        "report_sha256": sha256_file(args.out),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())