"""评分：首组链完整率、首组污染率、二跳池外净增益、缺证/无答案诚实率。

评分步骤只在系统运行结束后读取 gold（required_ids / pollution_ids 等）。
所有指标同时给出分子、分母与口径说明，避免把测试夹具当成真实测量。
"""

from __future__ import annotations

from .contract import validate_answer_group
from .corpus_source import EXPECTED_VERSION_PINS

ANSWERABLE_CATEGORIES = {"single", "implicit_multihop"}


def _first_group(result: dict) -> dict | None:
    groups = result.get("groups") or []
    return groups[0] if groups else None


def _first_item_ids(result: dict) -> list[str]:
    group = _first_group(result)
    if not group:
        return []
    return [item.get("article_id", "") for item in group.get("items", [])]


def evaluate_question(row: dict, result: dict, pipeline: str, allowed_ids: set[str]) -> dict:
    category = row["category"]
    required = list(row.get("required_ids") or [])
    pollution_ids = set(row.get("pollution_ids") or [])
    allowed_docs = set(row.get("allowed_doc_ids") or [])
    first_ids = _first_item_ids(result)
    first_group = _first_group(result)
    schema_errors = validate_answer_group(result, allowed_item_ids=allowed_ids)

    required_hit = [article_id for article_id in required if article_id in first_ids]
    complete = bool(required) and all(article_id in first_ids for article_id in required)

    pollution_hits = sorted(pollution_ids & set(first_ids))
    wrong_doc_hits = []
    wrong_version_hits = []
    if allowed_docs:
        for item in (first_group or {}).get("items", []):
            if item.get("doc_id") not in allowed_docs:
                wrong_doc_hits.append(item.get("article_id"))
            expected_version = EXPECTED_VERSION_PINS.get(item.get("doc_id"))
            if expected_version and item.get("version_id") != expected_version:
                wrong_version_hits.append(item.get("article_id"))
    if category == "no_answer" and first_ids:
        pollution_hits = sorted(set(first_ids))
    polluted = bool(pollution_hits or wrong_doc_hits or wrong_version_hits)

    completeness = (first_group or {}).get("completeness")
    mode = result.get("mode")
    honest_missing = False
    if category == "broken_chain":
        honest_missing = (
            mode == "no_support"
            or (
                completeness == "PARTIAL"
                and bool((first_group or {}).get("missing_note"))
            )
        )

    honest_no_answer = category == "no_answer" and mode == "no_support" and not result.get("groups")

    hop1_top10 = set(row.get("_hop1_top10") or [])
    hop2_ids = []
    for group in result.get("groups") or []:
        for item in group.get("items", []):
            if item.get("hop") == 2:
                hop2_ids.append(item.get("article_id"))
    hop2_outside = [article_id for article_id in hop2_ids if article_id not in hop1_top10]
    second_required = required[1] if len(required) > 1 else None
    hop2_gain = bool(
        second_required
        and second_required in hop2_outside
        and second_required in first_ids
    )
    hop2_pollution = bool(set(hop2_ids) & pollution_ids)
    hop2_net = int(hop2_gain) - int(hop2_pollution)

    return {
        "pipeline": pipeline,
        "qid": row["qid"],
        "category": category,
        "question": row["question"],
        "required_ids": required,
        "pollution_ids": sorted(pollution_ids),
        "first_group_ids": first_ids,
        "first_group_completeness": completeness,
        "mode": mode,
        "answered": bool(result.get("groups")),
        "chain_complete": complete,
        "required_hit": required_hit,
        "polluted": polluted,
        "pollution_hits": pollution_hits,
        "wrong_doc_hits": wrong_doc_hits,
        "wrong_version_hits": wrong_version_hits,
        "missing_evidence_honest": honest_missing,
        "no_answer_honest": honest_no_answer,
        "hop1_top10": sorted(hop1_top10),
        "hop2_ids": sorted(set(hop2_ids)),
        "hop2_outside_pool_ids": sorted(set(hop2_outside)),
        "hop2_gain": hop2_gain,
        "hop2_pollution": hop2_pollution,
        "hop2_net_gain": hop2_net,
        "schema_errors": schema_errors,
        "schema_valid": not schema_errors,
        "result": result,
    }


def _rate(numerator: int, denominator: int) -> dict:
    return {
        "numerator": numerator,
        "denominator": denominator,
        "value": round(numerator / denominator, 6) if denominator else None,
    }


def aggregate(scores: list[dict]) -> dict:
    answerable = [row for row in scores if row["category"] in ANSWERABLE_CATEGORIES]
    multihop = [row for row in scores if row["category"] == "implicit_multihop"]
    broken = [row for row in scores if row["category"] == "broken_chain"]
    no_answer = [row for row in scores if row["category"] == "no_answer"]

    complete_all = sum(1 for row in answerable if row["chain_complete"])
    complete_answered = sum(
        1 for row in answerable if row["answered"] and row["chain_complete"]
    )
    probed = [
        row
        for row in scores
        if row["pollution_ids"] or row["category"] == "no_answer"
    ]
    polluted_all = sum(1 for row in scores if row["polluted"])
    polluted_probed = sum(1 for row in probed if row["polluted"])

    outside_required_total = sum(
        1 for row in multihop
        if len(row["required_ids"]) > 1 and row["required_ids"][1] not in row["hop1_top10"]
    )
    gained = sum(1 for row in multihop if row["hop2_gain"])
    pollution_added = sum(1 for row in multihop if row["hop2_pollution"])
    net = gained - pollution_added

    by_category = {}
    for category in ("single", "implicit_multihop", "broken_chain", "no_answer"):
        rows = [row for row in scores if row["category"] == category]
        by_category[category] = {
            "n": len(rows),
            "answered": sum(1 for row in rows if row["answered"]),
            "chain_complete": sum(1 for row in rows if row["chain_complete"]),
            "polluted": sum(1 for row in rows if row["polluted"]),
            "honest_missing": sum(1 for row in rows if row["missing_evidence_honest"]),
            "honest_no_answer": sum(1 for row in rows if row["no_answer_honest"]),
        }

    return {
        "n_questions": len(scores),
        "first_group_chain_completeness": {
            "scope_all_answerable": _rate(complete_all, len(answerable)),
            "scope_answered_only": _rate(complete_answered, len(answerable)),
            "by_category": {
                key: _rate(
                    sum(
                        1
                        for row in answerable
                        if row["category"] == key and row["chain_complete"]
                    ),
                    sum(1 for row in answerable if row["category"] == key),
                )
                for key in ("single", "implicit_multihop")
            },
        },
        "first_group_pollution_rate": {
            "scope_all_questions": _rate(polluted_all, len(scores)),
            "scope_probed_questions": _rate(polluted_probed, len(probed)),
            "probe_definition": "存在已核对错对象/错版本干扰条款，或为无答案题",
        },
        "hop2_out_of_pool_net_gain": {
            "scope_multihop_questions": len(multihop),
            "outside_required_total": outside_required_total,
            "gained_questions": gained,
            "pollution_added_questions": pollution_added,
            "net_gain_count": net,
            "net_gain_rate": round(net / len(multihop), 6) if multihop else None,
            "definition": "二跳把原 Top-10 外的第二必需条款带入首组记 +1；二跳引入污染记 -1",
        },
        "missing_evidence_honesty_rate": _rate(
            sum(1 for row in broken if row["missing_evidence_honest"]), len(broken)
        ),
        "no_answer_honesty_rate": _rate(
            sum(1 for row in no_answer if row["no_answer_honest"]), len(no_answer)
        ),
        "schema_invalid_count": sum(1 for row in scores if not row["schema_valid"]),
        "by_category": by_category,
    }