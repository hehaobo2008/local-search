"""正式门禁诊断：只读既有 per_question_results 与 model_calls，不调参。

输出可复现计数，区分：
  1. 候选覆盖（required 是否在 hop1 Top-10 / Top-3 / Top-1）；
  2. 模型决策（COMPLETE/NEED_HOP/PARTIAL/NO_SUPPORT、bridge_query 是否为空）；
  3. 后备/非法（模型 JSON 非法、按规则兜底）；
  4. 组排序（首组大小、跨文档/跨章、污染）；
  5. 错误拒答（可答题 NO_SUPPORT、断链题 COMPLETE、无答案题出证据）。

用法：
  python -m v2_pipeline.eval.diagnose_formal_gate \
    --per-question v2_pipeline/eval/reports/formal/per_question_results.jsonl \
    --model-calls v2_pipeline/eval/reports/formal/model_calls.jsonl \
    --questions v2_pipeline/eval/formal/questions/formal_questions.jsonl \
    --out-dir v2_pipeline/eval/reports/formal_diagnosis
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .contract import sha256_file

ANSWERABLE = {"single", "implicit_multihop"}


def _load(path: str | Path) -> list[dict]:
    rows = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _decision(row: dict) -> dict:
    return (row.get("diagnostics") or {}).get("decision") or {}


def _first_group(row: dict) -> dict | None:
    groups = (row.get("result") or {}).get("groups") or []
    return groups[0] if groups else None


def diagnose(per_question: list[dict], model_calls: list[dict], questions: list[dict]) -> dict:
    by_qid = {row["qid"]: row for row in questions}
    routes = sorted({row["pipeline"] for row in per_question})
    per_route = {route: {} for route in routes}
    per_question_rows = []

    for route in routes:
        rows = [row for row in per_question if row["pipeline"] == route]
        multihop = [row for row in rows if row["category"] == "implicit_multihop"]
        single = [row for row in rows if row["category"] == "single"]
        broken = [row for row in rows if row["category"] == "broken_chain"]
        no_answer = [row for row in rows if row["category"] == "no_answer"]

        coverage = {"multihop_n": len(multihop)}
        if multihop:
            first_top10 = first_top3 = first_top1 = second_top10 = second_top3 = both_top10 = 0
            for row in multihop:
                top10 = row.get("hop1_top10") or []
                required = row.get("required_ids") or []
                if required:
                    first = required[0]
                    first_top10 += first in top10
                    first_top3 += first in top10[:3]
                    first_top1 += first in top10[:1]
                    if len(required) > 1:
                        second = required[1]
                        second_top10 += second in top10
                        second_top3 += second in top10[:3]
                        both_top10 += first in top10 and second in top10
            coverage.update(
                {
                    "first_in_top10": first_top10,
                    "first_in_top3": first_top3,
                    "first_is_top1": first_top1,
                    "second_in_top10": second_top10,
                    "second_in_top3": second_top3,
                    "both_in_top10": both_top10,
                    "outside_required_total": len(multihop) - second_top10,
                }
            )

        decisions = [row for row in rows if _decision(row)]
        status_counts = Counter(_decision(row).get("status") for row in decisions)
        reason_counts = Counter(_decision(row).get("_reason") for row in decisions)
        need_hop = [row for row in decisions if _decision(row).get("status") == "NEED_HOP"]
        complete_with_bridge = [
            row for row in decisions
            if _decision(row).get("status") == "COMPLETE" and _decision(row).get("bridge_query")
        ]
        invalid = [row for row in decisions if _decision(row).get("_reason") == "invalid_model_decision"]
        fallback = [row for row in decisions if _decision(row).get("_reason") == "invalid_model_decision"]

        group_stats = []
        for row in rows:
            group = _first_group(row)
            items = (group or {}).get("items", [])
            docs = {item.get("doc_id") for item in items}
            chapters = {item.get("chapter") for item in items}
            group_stats.append(
                {
                    "qid": row["qid"],
                    "category": row["category"],
                    "size": len(items),
                    "docs": sorted(docs),
                    "chapters": sorted(chapters),
                    "cross_doc": len(docs) > 1,
                    "cross_chapter": len(chapters) > 1,
                    "completeness": (group or {}).get("completeness"),
                }
            )
        cross_doc = sum(1 for item in group_stats if item["cross_doc"])
        cross_chapter = sum(1 for item in group_stats if item["cross_chapter"])
        empty_groups = sum(1 for item in group_stats if item["size"] == 0)

        answerable_no_support = [
            row for row in rows
            if row["category"] in ANSWERABLE and row.get("mode") == "no_support"
        ]
        broken_no_support = [row for row in broken if row.get("mode") == "no_support"]
        broken_complete = [
            row for row in broken
            if (row.get("first_group_completeness") == "COMPLETE")
        ]
        broken_partial = [
            row for row in broken
            if (row.get("first_group_completeness") == "PARTIAL")
        ]
        na_evidence = [row for row in no_answer if (row.get("first_group_ids") or [])]

        per_route[route] = {
            "n": len(rows),
            "answerable_n": len(single) + len(multihop),
            "complete_answerable": sum(1 for row in single + multihop if row.get("chain_complete")),
            "complete_single": sum(1 for row in single if row.get("chain_complete")),
            "complete_multihop": sum(1 for row in multihop if row.get("chain_complete")),
            "coverage": coverage,
            "decision": {
                "calls": len(decisions),
                "status_counts": dict(status_counts),
                "reason_counts": dict(reason_counts),
                "need_hop": len(need_hop),
                "need_hop_qids": [row["qid"] for row in need_hop],
                "complete_with_bridge_query": len(complete_with_bridge),
                "invalid_or_fallback": len(invalid),
                "invalid_qids": [row["qid"] for row in invalid],
            },
            "two_hop": {
                "triggered": len(need_hop),
                "outside_required_total": coverage.get("outside_required_total", 0),
                "outside_by_qid": {
                    row["qid"]: [aid for aid in row.get("required_ids", [])[1:] if aid not in (row.get("hop1_top10") or [])]
                    for row in multihop
                },
                "hop2_added_by_qid": {
                    row["qid"]: row.get("hop2_ids") or [] for row in multihop
                },
            },
            "group_ranking": {
                "cross_doc": cross_doc,
                "cross_chapter": cross_chapter,
                "empty_groups": empty_groups,
                "groups": group_stats,
            },
            "refusals": {
                "answerable_no_support": len(answerable_no_support),
                "answerable_no_support_qids": [row["qid"] for row in answerable_no_support],
                "broken_no_support": len(broken_no_support),
                "broken_complete": len(broken_complete),
                "broken_complete_qids": [row["qid"] for row in broken_complete],
                "broken_partial": len(broken_partial),
                "no_answer_with_evidence": len(na_evidence),
                "no_answer_with_evidence_qids": [row["qid"] for row in na_evidence],
            },
            "pollution": {
                "questions": len(rows),
                "polluted": sum(1 for row in rows if row.get("polluted")),
                "wrong_doc": sum(1 for row in rows if row.get("wrong_doc_hits")),
                "wrong_chapter": sum(1 for row in rows if row.get("wrong_chapter_hits")),
            },
        }

        for row in rows:
            decision = _decision(row)
            top10 = row.get("hop1_top10") or []
            required = row.get("required_ids") or []
            per_question_rows.append(
                {
                    "route": route,
                    "qid": row["qid"],
                    "category": row["category"],
                    "question": row["question"],
                    "required_ids": required,
                    "hop1_top10": top10,
                    "required_ranks": {
                        aid: (top10.index(aid) + 1 if aid in top10 else None) for aid in required
                    },
                    "decision_status": decision.get("status"),
                    "decision_reason": decision.get("_reason"),
                    "bridge_query": decision.get("bridge_query"),
                    "selected_ids": decision.get("selected_ids"),
                    "missing_aspect": decision.get("missing_aspect"),
                    "need_hop": decision.get("status") == "NEED_HOP",
                    "hop2_ids": row.get("hop2_ids") or [],
                    "hop2_outside_pool_ids": row.get("hop2_outside_pool_ids") or [],
                    "first_group_ids": row.get("first_group_ids") or [],
                    "first_group_completeness": row.get("first_group_completeness"),
                    "chain_complete": row.get("chain_complete"),
                    "mode": row.get("mode"),
                    "polluted": row.get("polluted"),
                    "wrong_doc_hits": row.get("wrong_doc_hits") or [],
                    "wrong_chapter_hits": row.get("wrong_chapter_hits") or [],
                    "fallback_or_invalid": decision.get("_reason") == "invalid_model_decision",
                }
            )

    model_status = Counter()
    model_invalid = 0
    for call in model_calls:
        parsed = call.get("parsed") or {}
        if isinstance(parsed, dict) and parsed.get("status"):
            model_status[parsed["status"]] += 1
        if call.get("error") or call.get("invalid_reason") or not parsed:
            model_invalid += 1

    return {
        "schema_version": "sag2-formal-gate-diagnosis-1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "inputs": {
            "per_question": per_question[0]["_path"] if per_question and "_path" in per_question[0] else None,
            "model_calls_count": len(model_calls),
            "questions_count": len(questions),
            "question_qids": [row["qid"] for row in questions],
            "category_counts": dict(Counter(row["category"] for row in questions)),
        },
        "model_call_status_counts": dict(model_status),
        "model_call_invalid": model_invalid,
        "routes": per_route,
        "per_question": per_question_rows,
        "cause_buckets": {
            "candidate_in_pool": {
                route: per_route[route]["coverage"].get("outside_required_total", 0)
                for route in routes
            },
            "decision_not_need_hop": {
                route: per_route[route]["decision"]["status_counts"].get("COMPLETE", 0)
                for route in routes
            },
            "need_hop_without_bridge": {
                route: sum(
                    1
                    for row in per_question_rows
                    if row["route"] == route
                    and row["decision_status"] == "NEED_HOP"
                    and not row["bridge_query"]
                )
                for route in routes
            },
            "invalid_or_rule_fallback": {
                route: per_route[route]["decision"]["invalid_or_fallback"] for route in routes
            },
            "group_ranking_cross_doc": {
                route: per_route[route]["group_ranking"]["cross_doc"] for route in routes
            },
        },
    }


def _markdown(report: dict) -> str:
    lines = [
        "# 正式门禁诊断（只读，不调参）",
        "",
        "- 生成时间（UTC）：%s" % report["generated_at_utc"],
        "- 输入逐题结果：%s 条；模型调用：%s 条；冻结题：%s 条"
        % (len(report["per_question"]), report["inputs"]["model_calls_count"], report["inputs"]["questions_count"]),
        "",
        "## 路线总览",
        "",
        "| 路线 | 可答完整 | 单条完整 | 多跳完整 | 首条 Top10/Top3/Top1 | 第二条 Top10/Top3 | 决策 COMPLETE/NEED_HOP/PARTIAL/NO_SUPPORT | 二跳触发 | 首组跨文档 | 可答 NO_SUPPORT | 断链 COMPLETE | 无答案出证据 |",
        "|---|---:|---:|---:|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for route, row in report["routes"].items():
        cov = row["coverage"]
        dec = row["decision"]["status_counts"]
        lines.append(
            "| %s | %d/%d | %d | %d | %s/%s/%s | %s/%s | %s/%s/%s/%s | %d | %d | %d | %d | %d |"
            % (
                route,
                row["complete_answerable"], row["answerable_n"],
                row["complete_single"], row["complete_multihop"],
                cov.get("first_in_top10", 0), cov.get("first_in_top3", 0), cov.get("first_is_top1", 0),
                cov.get("second_in_top10", 0), cov.get("second_in_top3", 0),
                dec.get("COMPLETE", 0), dec.get("NEED_HOP", 0), dec.get("PARTIAL", 0), dec.get("NO_SUPPORT", 0),
                row["two_hop"]["triggered"], row["group_ranking"]["cross_doc"],
                row["refusals"]["answerable_no_support"], row["refusals"]["broken_complete"],
                row["refusals"]["no_answer_with_evidence"],
            )
        )
    lines.extend(
        [
            "",
            "## 多跳逐题",
            "",
            "| 路线 | qid | required_ranks | 决策 | 二跳 trigger | hop2 | 首组 | 完整 |",
            "|---|---|---|---|---|---|---|---|",
        ]
    )
    for row in report["per_question"]:
        if row["category"] != "implicit_multihop":
            continue
        lines.append(
            "| %s | %s | %s | %s/%s | %s | %s | %s | %s |"
            % (
                row["route"], row["qid"], row["required_ranks"],
                row["decision_status"], row["decision_reason"], row["need_hop"],
                row["hop2_ids"], row["first_group_ids"], row["chain_complete"],
            )
        )
    lines.extend(["", "## 模型调用状态", "", "```json",
                  json.dumps(report["model_call_status_counts"], ensure_ascii=False), "```", ""])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="diagnose formal gate from frozen results")
    parser.add_argument("--per-question", default="v2_pipeline/eval/reports/formal/per_question_results.jsonl")
    parser.add_argument("--model-calls", default="v2_pipeline/eval/reports/formal/model_calls.jsonl")
    parser.add_argument("--questions", default="v2_pipeline/eval/formal/questions/formal_questions.jsonl")
    parser.add_argument("--out-dir", default="v2_pipeline/eval/reports/formal_diagnosis")
    args = parser.parse_args(argv)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    per = _load(args.per_question)
    calls = _load(args.model_calls)
    questions = _load(args.questions)
    report = diagnose(per, calls, questions)
    report["inputs"]["per_question"] = args.per_question
    report["inputs"]["per_question_sha256"] = sha256_file(args.per_question)
    report["inputs"]["model_calls_sha256"] = sha256_file(args.model_calls)
    report["inputs"]["questions_sha256"] = sha256_file(args.questions)
    (out / "gate_diagnosis.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out / "gate_diagnosis.md").write_text(_markdown(report), encoding="utf-8")
    print(json.dumps({route: {
        "complete": "%d/%d" % (row["complete_answerable"], row["answerable_n"]),
        "coverage": row["coverage"],
        "decision": row["decision"]["status_counts"],
        "two_hop": row["two_hop"],
        "refusals": row["refusals"],
        "pollution": row["pollution"],
    } for route, row in report["routes"].items()}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())