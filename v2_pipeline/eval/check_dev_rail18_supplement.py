"""rail_18 D18-1B 附加压力/人工候选的只读验证。

不调用模型、不写生产库、不进入主流 scoring。
输入：
  * 正式底座 artifacts_llm_20261129（只读）
  * 总规划师提供的候选输入 / 原始必要性输出（临时目录，只读）

输出：
  * dev_implicit_rail18_supplement_20261129/verification.json
  * reports/dev_implicit_rail18_supplement_20261129/verification.md
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from .contract import sha256_file
from .db_corpus import load_db_bundle
from .formal_retrieval import DbRetriever

EVAL_DIR = Path(__file__).resolve().parent
BUILDER = Path(__file__).resolve().parents[1] / "builder" / "artifacts_llm_20261129"
TEMP_CAND = EVAL_DIR.parents[1] / "work" / "ls-rail18-dev-candidate-check.json"
TEMP_PY = EVAL_DIR.parents[1] / "work" / "ls-rail18-dev-candidate-check.py"
TEMP_NECESSITY = EVAL_DIR.parents[1] / "work" / "ls-rail18-dev-necessity.json"
OUT = EVAL_DIR / "dev_implicit_rail18_supplement_20261129"
REPORTS = EVAL_DIR / "reports" / "dev_implicit_rail18_supplement_20261129"

QID = "D18-1B"
QUESTION = "帮香港司机办内地驾驶资格，他要掌握的是牵引动力分布在几节客车上的电动车组，上车动手那部分由谁编考纲？"
FIRST_ID = "rail_18_art004"
SECOND_ID = "rail_18_art011"
BRIDGE_TERM = "J7"
LEAK_TERMS = ["J7", "J8", "J9", "第四条", "第十一条", "国家铁路局考试中心"]
A_ANCHOR = "J7类：准驾动力分散型电力动车组（含新能源动车组）"
B_ANCHOR = "申领J7或J8或J9类铁路机车车辆驾驶证的，理论考试和实作考试均由国家铁路局考试中心统一编写考试大纲"


def _manual_anchors(first_text: str, second_text: str) -> dict:
    a_has_vehicle_to_code = A_ANCHOR in first_text
    b_has_code_to_author = B_ANCHOR in second_text
    a_has_author = any(term in first_text for term in ("考试大纲", "考试中心", "编写"))
    b_has_vehicle_mapping = "动力分散型" in second_text
    question_leaks = [term for term in LEAK_TERMS if term in QUESTION]
    passed = bool(
        a_has_vehicle_to_code
        and b_has_code_to_author
        and not a_has_author
        and not b_has_vehicle_mapping
        and not question_leaks
    )
    return {
        "a_has_vehicle_to_code": a_has_vehicle_to_code,
        "b_has_code_to_author": b_has_code_to_author,
        "a_has_author_rule": a_has_author,
        "b_has_vehicle_mapping": b_has_vehicle_mapping,
        "question_leaks": question_leaks,
        "manual_semantic_mapping": "题面“牵引动力分布在多节客车上的电动车组”对应原文“动力分散型电力动车组”；人工审计，不依赖模型标签",
        "a_anchor_quote": A_ANCHOR if a_has_vehicle_to_code else None,
        "b_anchor_quote": B_ANCHOR if b_has_code_to_author else None,
        "passed": passed,
    }


def _extract_model(necessity: dict) -> dict:
    cond = necessity.get("conditions", {})
    class_only = cond.get("class_only", {}).get("call", {}).get("parsed", {})
    rule_only = cond.get("rule_only", {}).get("call", {}).get("parsed", {})
    joint = cond.get("joint", {}).get("call", {}).get("parsed", {})
    class_checks = cond.get("class_only", {}).get("quote_checks", {})
    rule_checks = cond.get("rule_only", {}).get("quote_checks", {})
    stepwise_passed = bool(
        class_only.get("status") == "MISSING_RULE"
        and rule_only.get("status") == "MISSING_CLASS"
        and joint.get("license_class") == "J7"
    )
    return {
        "class_only": class_only,
        "rule_only": rule_only,
        "joint": joint,
        "class_only_quote_checks": class_checks,
        "rule_only_quote_checks": rule_checks,
        "class_only_rule_quote_empty": not bool(class_only.get("rule_quote")),
        "rule_only_class_quote_has_vehicle": "动力分散型" in (rule_only.get("class_quote") or ""),
        "rule_only_rule_quote_has_outline": "编写考试大纲" in (rule_only.get("rule_quote") or ""),
        "joint_code_correct": joint.get("license_class") == "J7",
        "stepwise_model_passed": stepwise_passed,
        "observations": [
            "A-only（class_only）被判 SUPPORTED，但 outline_author 是“铁路机车车辆类型”、rule_quote 为空：A 不包含大纲编写规则。",
            "B-only（rule_only）被判 SUPPORTED，但 class_quote 是规则句，不含“动力分散型”，无法证明车辆→J7。",
            "联合（joint）把 license_class 判成 J8；用户原始输出同一现象，联合评审不可作为准入依据。",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="read-only verification for D18-1B supplement")
    parser.add_argument("--necessity-json", default=str(TEMP_NECESSITY))
    parser.add_argument("--candidate-json", default=str(TEMP_CAND))
    parser.add_argument("--candidate-py", default=str(TEMP_PY))
    parser.add_argument("--builder", default=str(BUILDER))
    args = parser.parse_args(argv)

    bundle = load_db_bundle(args.builder)
    first = bundle.clause(FIRST_ID)
    second = bundle.clause(SECOND_ID)
    retriever = DbRetriever(bundle)
    bm25 = [row["article_id"] for row in retriever.ranking_bm25(QUESTION, top_k=10)]
    rrf = [row["article_id"] for row in retriever.ranking_rrf(QUESTION, top_k=10)]
    reference = any(
        link["link_type"] == "reference"
        and {link["from_id"], link["to_id"]} == {FIRST_ID, SECOND_ID}
        for link in bundle.links
    )
    screening = {
        "same_doc": first["doc_id"] == second["doc_id"],
        "same_version": first["version_id"] == second["version_id"],
        "reference_either_direction": reference,
        "question_has_bridge_term": BRIDGE_TERM in QUESTION,
        "question_has_any_leak": [term for term in LEAK_TERMS if term in QUESTION],
        "single_sentence": QUESTION.count("？") + QUESTION.count("?") == 1,
        "bm25_first_rank": bm25.index(FIRST_ID) + 1 if FIRST_ID in bm25 else None,
        "bm25_second_rank": bm25.index(SECOND_ID) + 1 if SECOND_ID in bm25 else None,
        "rrf_first_rank": rrf.index(FIRST_ID) + 1 if FIRST_ID in rrf else None,
        "rrf_second_rank": rrf.index(SECOND_ID) + 1 if SECOND_ID in rrf else None,
        "both_in_bm25_top3": FIRST_ID in bm25[:3] and SECOND_ID in bm25[:3],
        "second_outside_top10": SECOND_ID not in rrf,
    }
    screening["passed"] = bool(
        screening["same_doc"]
        and screening["same_version"]
        and not screening["reference_either_direction"]
        and not screening["question_has_any_leak"]
        and screening["single_sentence"]
        and screening["bm25_first_rank"] == 1
        and screening["bm25_second_rank"] is None
        and screening["rrf_second_rank"] is None
        and not screening["both_in_bm25_top3"]
    )

    anchors = _manual_anchors(first["text"], second["text"])
    necessity = json.loads(Path(args.necessity_json).read_text(encoding="utf-8"))
    model = _extract_model(necessity)

    a_b_independence = {
        "a_clause_has_author_rule": anchors["a_has_author_rule"],
        "b_clause_has_vehicle_mapping": anchors["b_has_vehicle_mapping"],
        "a_only_cannot_answer_rule": not anchors["a_has_author_rule"],
        "b_only_cannot_answer_class": not anchors["b_has_vehicle_mapping"],
        "passed": (not anchors["a_has_author_rule"]) and (not anchors["b_has_vehicle_mapping"]),
        "note": "按条款层面判断独立性；1.5B 的 SUPPORTED 是过判，另记于 model_stepwise。",
    }

    stepwise_original_anchor_passed = bool(anchors["passed"] and model["stepwise_model_passed"])
    admitted = bool(
        screening["passed"]
        and stepwise_original_anchor_passed
        and a_b_independence["passed"]
    )
    verification = {
        "schema_version": "sag2-dev-rail18-supplement-verification-1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "candidate": {
            "qid": QID,
            "question": QUESTION,
            "first_id": FIRST_ID,
            "second_id": SECOND_ID,
            "bridge_term": BRIDGE_TERM,
            "relation": "curated_semantic_vehicle_type_to_license_code_to_syllabus_author",
        },
        "input_evidence": {
            "candidate_json": str(args.candidate_json),
            "candidate_json_sha256": sha256_file(args.candidate_json),
            "candidate_py": str(args.candidate_py),
            "candidate_py_sha256": sha256_file(args.candidate_py),
            "necessity_json": str(args.necessity_json),
            "necessity_json_sha256": sha256_file(args.necessity_json),
        },
        "corpus": {
            "builder_dir": str(BUILDER),
            "identity_sha256": bundle.identity["identity_sha256"],
            "db_sha256": bundle.identity["db_sha256"],
            "vectors_sha256": bundle.identity["vectors_sha256"],
        },
        "first_text": first["text"],
        "second_text": second["text"],
        "screening": screening,
        "manual_anchors": anchors,
        "a_b_independence": a_b_independence,
        "model_stepwise": model,
        "verdict": {
            "screening_passed": screening["passed"],
            "manual_anchor_passed": anchors["passed"],
            "model_stepwise_passed": model["stepwise_model_passed"],
            "stepwise_original_anchor_passed": stepwise_original_anchor_passed,
            "a_b_independence_passed": a_b_independence["passed"],
            "admitted_to_scoring": admitted,
            "reason": (
                "人工原文锚定与条款层面 A-B 独立通过，但 1.5B 分步标签/引文未通过；"
                "严格门要求分步原文锚定（人工锚定 AND 模型分步复核）与 A/B 独立均通过，"
                "因此本轮不进入计分，保留为附加压力/人工候选。"
            ),
            "main_batch_freeze_sha256": "26bb451eab250d31c5df311a8bf5212b8ea6a84e3759fc5ff77abf9a4cf1af46",
            "main_batch_modified": False,
            "scoring_run": False,
        },
    }
    OUT.mkdir(parents=True, exist_ok=True)
    REPORTS.mkdir(parents=True, exist_ok=True)
    (OUT / "verification.json").write_text(
        json.dumps(verification, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    lines = [
        "# rail_18 D18-1B 附加压力/人工候选（只读验证）",
        "",
        "- 生成时间（UTC）：%s" % verification["generated_at_utc"],
        "- 候选：`%s` %s" % (QID, QUESTION),
        "- 首条→次条：`%s→%s`；桥接词 `%s`" % (FIRST_ID, SECOND_ID, BRIDGE_TERM),
        "- 正式底座：`%s`（identity `%s`）" % (BUILDER, bundle.identity["identity_sha256"]),
        "- 输入证据 SHA-256：candidate.json `%s`；necessity.json `%s`"
        % (verification["input_evidence"]["candidate_json_sha256"],
           verification["input_evidence"]["necessity_json_sha256"]),
        "",
        "## 检索/硬过滤",
        "| 项 | 值 |",
        "|---|---|",
        "| 同文档/同版 | %s / %s |" % (screening["same_doc"], screening["same_version"]),
        "| 双向 reference | %s |" % screening["reference_either_direction"],
        "| 题面泄漏 | %s |" % (screening["question_has_any_leak"] or "无"),
        "| BM25 首/次 | %s / %s（>10 记 None） |" % (screening["bm25_first_rank"], screening["bm25_second_rank"]),
        "| RRF 首/次 | %s / %s（>10 记 None） |" % (screening["rrf_first_rank"], screening["rrf_second_rank"]),
        "| 纯 BM25 Top-3 双命中 | %s |" % screening["both_in_bm25_top3"],
        "| 筛查通过 | %s |" % screening["passed"],
        "",
        "## 人工原文锚定（语义关系，不是计分门）",
        "- A 锚定：`%s`" % anchors["a_anchor_quote"],
        "- B 锚定：`%s`" % anchors["b_anchor_quote"],
        "- 语义映射：%s" % anchors["manual_semantic_mapping"],
        "- A 是否含大纲作者规则：%s；B 是否含车辆→代码映射：%s"
        % (anchors["a_has_author_rule"], anchors["b_has_vehicle_mapping"]),
        "- 人工锚定：%s；1.5B 分步复核：%s；严格门分步原文锚定（人工 AND 模型）：%s"
        % (anchors["passed"], model["stepwise_model_passed"],
           anchors["passed"] and model["stepwise_model_passed"]),
        "",
        "## A/B 独立校验（条款层面）",
        "| 检查 | 结果 |",
        "|---|---|",
        "| A 单独能回答大纲作者 | %s |" % (not a_b_independence["a_only_cannot_answer_rule"]),
        "| B 单独能回答车辆→代码 | %s |" % (not a_b_independence["b_only_cannot_answer_class"]),
        "| 独立校验通过 | %s |" % a_b_independence["passed"],
        "",
        "## 1.5B 分步/联合输出（不可作准入依据）",
        "- A-only：status=%s，author=%r，rule_quote=%r"
        % (model["class_only"].get("status"), model["class_only"].get("outline_author"), model["class_only"].get("rule_quote")),
        "- B-only：status=%s，class=%r，class_quote=%r，rule_quote=%r"
        % (model["rule_only"].get("status"), model["rule_only"].get("license_class"),
           model["rule_only"].get("class_quote"), model["rule_only"].get("rule_quote")),
        "- 联合：code=%r，author=%r；用户原始输出同现象（J7→J8）"
        % (model["joint"].get("license_class"), model["joint"].get("outline_author")),
        "",
        "## 结论",
        "- 检索、人工锚定、A/B 条款独立：%s / %s / %s"
        % (screening["passed"], anchors["passed"], a_b_independence["passed"]),
        "- 严格门分步原文锚定：%s（人工 %s / 模型 %s）"
        % (anchors["passed"] and model["stepwise_model_passed"],
           anchors["passed"], model["stepwise_model_passed"]),
        "- **进入计分：%s**（%s）" % (admitted, verification["verdict"]["reason"]),
        "- 当前已冻结批次未改动，主冻结 SHA 仍为 `%s`。" % verification["verdict"]["main_batch_freeze_sha256"],
        "",
    ]
    (REPORTS / "verification.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"verdict": verification["verdict"], "screening": screening,
                      "manual_anchors_passed": anchors["passed"],
                      "a_b_independence_passed": a_b_independence["passed"],
                      "stepwise_model_passed": model["stepwise_model_passed"]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())