import argparse
import hashlib
import json
import sys
from pathlib import Path

EXPERIMENT_DIR = Path(__file__).resolve().parent
DEFAULT_SOURCE = EXPERIMENT_DIR / "reports" / "verbatim_scope_v2_20261129.json"
DEFAULT_ORIGINAL = EXPERIMENT_DIR / "reports" / "verbatim_scope_v2_original_auto_20261129.json"
DEFAULT_REVIEW = EXPERIMENT_DIR / "reports" / "slot_manual_review_20261129.json"
DEFAULT_COMPARISON = EXPERIMENT_DIR / "reports" / "slot_round_comparison_20261129.json"

MANUAL_REVIEWS = {
    ("rail_07_art038", "rail_07_art037"): {
        "recommended_candidate_id": "v2-auto-1",
        "manual_verdict": "rejected_not_high_confidence",
        "manual_reason": "源文只在列举场所时提及“高速铁路车站”，没有赋予定义或等级，不能算高置信边。",
        "question_authoring_eligibility": "not_eligible",
        "question_authoring_reason": "缺少定义或等级依据，不作为隐性题造题素材。",
        "bm25_manual_evidence": None,
    },
    ("rail_13_art012", "rail_13_art034"): {
        "recommended_candidate_id": "v2-auto-2",
        "manual_verdict": "candidate_level_human_judgment",
        "manual_reason": "“初步设计文件”第一条赋予“确定建设规模和投资的主要依据”的地位，适合作候选级人工判断。",
        "question_authoring_eligibility": "candidate_for_manual_judgment_not_proven",
        "question_authoring_reason": "三种不含桥接词的单问句，纯 BM25 Top-3 三次均召回两条；仅证明可被 BM25 召回，未证实为合格隐性题。",
        "bm25_manual_evidence": {
            "variant_count": 3,
            "question_form": "single_question_without_bridge_term",
            "top_k": 3,
            "both_clauses_recalled": "3/3",
            "source": "general_planner_manual_review",
            "independently_rerun_in_builder": False,
        },
    },
}


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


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


def original_auto_eligible(pair: dict) -> bool:
    return (
        pair["exact_equal"]
        and 2 <= pair["df_count"] <= 5
        and not pair["direct_reference"]
        and pair["source_evidence"]["found"]
        and pair["target_evidence"]["found"]
        and not (pair["same_doc"] and not pair["same_version"])
    )


def select_original_auto(source: dict) -> tuple[list[dict], list[dict]]:
    raw_pairs = source["candidates"]["rejected"]
    if len(raw_pairs) != 14:
        raise ValueError(f"expected 14 raw exact matches, got {len(raw_pairs)}")
    matches = [{**pair, "original_auto_eligible": original_auto_eligible(pair)} for pair in raw_pairs]
    automatic = [pair for pair in matches if pair["original_auto_eligible"]]
    if len(automatic) != 2:
        raise ValueError(f"expected 2 original automatic candidates, got {len(automatic)}")
    return matches, automatic


def build_original_report(source: dict, source_path: Path, matches: list[dict],
                          automatic: list[dict]) -> dict:
    return {
        "schema_version": "slot-original-auto-1",
        "status": "preserved_original_auto_candidates",
        "provenance": {
            "source_report": str(source_path),
            "source_report_sha256": sha256_file(source_path),
            "source_prompt_version": source["prompt"]["version"],
            "source_prompt_sha256": source["prompt"]["sha256"],
            "source_cache_sha256": source["extraction"]["cache_sha256"],
            "source_cache_hits": source["extraction"]["cache_hits"],
            "note": "Derived from verbatim_scope_v2 raw exact pairs. The original automatic rule "
                    "did not apply source-definition or target-definition guards.",
        },
        "sample": source["sample"],
        "prompt": source["prompt"],
        "ecosystem": source["ecosystem"],
        "baseline": source["baseline"],
        "new_slot_statistics": source["new_slot_statistics"],
        "original_counts": {
            "raw_exact_matches": len(matches),
            "automatic_candidates": len(automatic),
            "df_rejected": len(matches) - len(automatic),
        },
        "original_automatic_rule": {
            "exact_equal": True,
            "df_min": 2,
            "df_max": 5,
            "direct_reference": "forbidden",
            "evidence": "source and target evidence must be found",
            "same_doc_cross_version": "forbidden",
            "source_definition_guard": False,
            "target_definition_clause_guard": False,
        },
        "all_14_matches": matches,
        "automatic_candidates": automatic,
        "scope_note": "Only the two original v2 automatic candidates are preserved here. "
                      "The v4 candidate is a separate later experiment and is not reviewed in this file.",
    }


def build_review_report(original: dict, original_path: Path) -> dict:
    candidates = original["automatic_candidates"]
    selected = {(item["source_article_id"], item["target_article_id"]): item for item in candidates}
    if set(selected) != set(MANUAL_REVIEWS):
        raise ValueError(f"manual review keys do not match candidates: {sorted(selected)}")
    reviews = []
    for key, review in MANUAL_REVIEWS.items():
        candidate = selected[key]
        reviews.append({
            "candidate_id": review["recommended_candidate_id"],
            "source_article_id": candidate["source_article_id"],
            "source_doc_id": candidate["source_doc_id"],
            "source_term": candidate["source_term"],
            "target_article_id": candidate["target_article_id"],
            "target_doc_id": candidate["target_doc_id"],
            "target_scope_tag": candidate["target_scope_tag"],
            "exact_equal": candidate["exact_equal"],
            "df_count": candidate["df_count"],
            "direct_reference": candidate["direct_reference"],
            "same_doc": candidate["same_doc"],
            "same_version": candidate["same_version"],
            "source_definition_cues": candidate["source_definition_cues"],
            "source_definition_text": candidate["source_definition_text"],
            "source_evidence": candidate["source_evidence"],
            "target_scope_text": candidate["target_scope_text"],
            "target_evidence": candidate["target_evidence"],
            **review,
        })
    eligible = [item for item in reviews if item["question_authoring_eligibility"] != "not_eligible"]
    return {
        "schema_version": "slot-manual-review-1",
        "status": "reviewed_no_proven_qualified_implicit_question",
        "reviewer": "general_planner",
        "review_date": "2026-11-29",
        "source_original_report": str(original_path),
        "source_original_report_sha256": sha256_file(original_path),
        "sample": original["sample"],
        "original_counts": original["original_counts"],
        "manual_reviews": reviews,
        "question_authoring_eligibility": {
            "candidate_for_manual_judgment_count": len(eligible),
            "not_eligible_count": sum(1 for item in reviews
                                      if item["question_authoring_eligibility"] == "not_eligible"),
            "proven_qualified_count": 0,
            "proven_qualified_implicit_question": False,
        },
        "overall": {
            "proven_qualified_implicit_question": False,
            "default_config_advanced": False,
            "full_corpus_extraction_advanced": False,
            "production_frozen_snapshot_changed": False,
        },
        "scope_note": "This review covers only the two original v2 automatic candidates. "
                      "No v4 candidate or production promotion is included.",
    }


def update_comparison(path: Path, original: dict, review: dict,
                      original_path: Path, review_path: Path) -> None:
    comparison = read_json(path)
    comparison["v2_original_auto_candidates"] = original["original_counts"]["automatic_candidates"]
    comparison["v2_original_raw_exact_matches"] = original["original_counts"]["raw_exact_matches"]
    comparison["v2_guarded_accepted_candidates"] = 0
    comparison["original_auto_report"] = str(original_path)
    comparison["manual_review_report"] = str(review_path)
    comparison["manual_review_status"] = review["status"]
    comparison["proven_qualified_implicit_question"] = False
    comparison["default_config_advanced"] = False
    comparison["full_corpus_extraction_advanced"] = False
    comparison["selected_experiment_usage"] = "manual_review_only_not_promoted"
    comparison["selected_experiment_default"] = False
    comparison["selected_experiment_full_corpus"] = False
    write_json(path, comparison)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Preserve v2 original auto candidates and manual review")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--original-out", type=Path, default=DEFAULT_ORIGINAL)
    parser.add_argument("--review-out", type=Path, default=DEFAULT_REVIEW)
    parser.add_argument("--comparison", type=Path, default=DEFAULT_COMPARISON)
    return parser.parse_args(argv)


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args(argv)
    source = read_json(args.source)
    matches, automatic = select_original_auto(source)
    original = build_original_report(source, args.source, matches, automatic)
    write_json(args.original_out, original)
    review = build_review_report(original, args.original_out)
    write_json(args.review_out, review)
    if args.comparison.is_file():
        update_comparison(args.comparison, original, review, args.original_out, args.review_out)
    print(json.dumps({
        "status": "preserved",
        "raw_exact_matches": len(matches),
        "automatic_candidates": len(automatic),
        "manual_reviews": len(review["manual_reviews"]),
        "question_authoring_eligibility": review["question_authoring_eligibility"],
        "original_report": str(args.original_out),
        "manual_review_report": str(args.review_out),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())