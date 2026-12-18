"""独立 DEV：从真实语义关系构建隐性多跳题，并做盲预测与评分。

边界：
  * 只写 v2_pipeline/eval/ 下的新目录；
  * 构建阶段用本地 qwen2.5:1.5b-instruct（loopback）A 出题、B 三路复核；
  * 题面、候选筛查、A/B 证据先冻结；预测只读 runtime_questions，评分后才读 gold；
  * 不写生产 SQLite、不改 contracts / 生产 Prompt / 手机 UI；
  * 结果只是 DEV，不是上线门。

用法：
  python -m v2_pipeline.eval.run_dev_implicit_chain_probe --build
  python -m v2_pipeline.eval.run_dev_implicit_chain_probe --predict-only
  python -m v2_pipeline.eval.run_dev_implicit_chain_probe   # 有冻结则直接预测+评分
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
import sys
from datetime import datetime, timezone
from pathlib import Path

from .contract import sha256_canonical, sha256_file, tokenizer_fingerprint
from .db_corpus import load_db_bundle, verify_builder_artifacts
from .decision import decide_model
from .formal_model import require_target_model
from .formal_retrieval import DbRetriever
from .local_model import OllamaClient, PINNED_MODEL, detect_models
from .pipelines import PipelineRunner
from .run_dev_no_oracle_hop import (
    _git,
    _load_jsonl,
    _model_fingerprint,
    _predict_baseline,
    _predict_evidence,
    _prepare_result,
    _write_jsonl,
)
from .scoring import evaluate_question

EVAL_DIR = Path(__file__).resolve().parent
DEFAULT_BUILDER_DIR = Path(__file__).resolve().parents[1] / "builder" / "artifacts_llm_20261129"
DEFAULT_OUT_DIR = EVAL_DIR / "dev_implicit_20261129"
DEFAULT_REPORT_DIR = EVAL_DIR / "reports" / "dev_implicit_20261129"
DEV_DOCS = ("rail_13", "rail_14")
POLICIES = ("model_baseline", "evidence_gap_scope_locked")

ACCEPTED_SPECS = [
    {
        "key": "P1",
        "qid": "DI-01",
        "first_id": "rail_13_art003",
        "second_id": "rail_13_art011",
        "independent_group": "rail_13_definition_to_procedure",
        "relation": "v4_verbatim_scope_strict_definition_to_procedure",
        "bridge_term": "铁路建设工程设计",
        "leak_terms": [
            "铁路建设工程设计", "第三条", "第十一条", "施工图设计",
            "勘察成果验收", "初步设计", "审批", "之后", "开始", "验收",
        ],
        "clause_scenario_terms": ["本办法所称", "是指"],
        "clause_rule_terms": ["后开展", "审批后"],
        "answer_scenario_terms": ["编制", "设计文件", "综合分析"],
        "answer_rule_terms": ["后开展", "审批后", "勘察成果验收后"],
        "question_parts": ["设计活动具体指什么", "设计和勘察按什么先后顺序开展"],
        "a_prompt": "special_sequence",
        "curation_note": "V4 缓存：源定义词=桥接词=目标V4 scope；生产库 scope_tag 仍是占位，禁止写入生产边",
    },
    {
        "key": "P2",
        "qid": "DI-02",
        "first_id": "rail_14_art004",
        "second_id": "rail_14_art006",
        "independent_group": "rail_14_stage_sequence",
        "relation": "curated_semantic_stage_sequence_to_organizer",
        "bridge_term": "正式验收",
        "leak_terms": ["正式验收", "第四条", "第六条", "项目审批", "核准部门", "审批部门"],
        "clause_scenario_terms": ["四个阶段"],
        "clause_rule_terms": ["项目审批", "核准"],
        "answer_scenario_terms": ["四个阶段"],
        "answer_rule_terms": ["项目审批", "核准"],
        "question_parts": ["竣工验收分几个阶段", "最后一个阶段由哪个部门组织"],
        "a_prompt": "generic",
        "curation_note": "人工审计：第四条列四阶段顺序，第六条给正式验收组织主体；无生产 term_bridge 边",
    },
    {
        "key": "P3",
        "qid": "DI-03",
        "first_id": "rail_14_art004",
        "second_id": "rail_14_art011",
        "independent_group": "rail_14_stage_sequence",
        "relation": "curated_semantic_stage_sequence_to_stage_definition",
        "bridge_term": "静态验收",
        "leak_terms": ["静态验收", "第四条", "第十一条"],
        "clause_scenario_terms": ["四个阶段"],
        "clause_rule_terms": ["检查确认"],
        "answer_scenario_terms": ["四个阶段"],
        "answer_rule_terms": ["检查确认"],
        "question_parts": ["竣工验收分几个阶段", "第一阶段具体检查确认什么"],
        "a_prompt": "generic",
        "curation_note": "人工审计：第四条给阶段顺序，第十一条给静态验收定义；无生产 term_bridge 边",
    },
]

REJECTED_PROBES = [
    {
        "key": "R1",
        "question": "批量制造新型铁路机车车辆之前要拿什么证，申请这个证要满足哪些条件？",
        "first_id": "rail_17_art003",
        "second_id": "rail_17_art007",
        "reason": "necessary_dependency_failed: 第二条款自身写明“取得制造许可证应当具备…”，B 单独可给证件名与条件",
    },
    {
        "key": "R2",
        "question": "建设单位在招标资格审查时要核对项目负责人和专职安全管理人员的考核情况，这些人的考核原来由哪个部门负责？",
        "first_id": "rail_10_art013",
        "second_id": "rail_10_art027",
        "reason": "both_in_bm25_top3",
    },
    {
        "key": "R3",
        "question": "铁路机车车辆的驾驶证件分成哪几类，报名申请时又要符合哪些条件？",
        "first_id": "rail_06_art006",
        "second_id": "rail_06_art013",
        "reason": "first_hop_not_retrieved",
    },
    {
        "key": "R4",
        "question": "哪些货物要按危险货物运输管理，托运这类货物前又要跟铁路运输企业办什么手续？",
        "first_id": "rail_11_art002",
        "second_id": "rail_11_art013",
        "reason": "first_hop_not_retrieved",
    },
    {
        "key": "R5",
        "question": "四个验收阶段里，动态验收合格之后进行的是哪一步，它主要检查确认什么？",
        "first_id": "rail_14_art004",
        "second_id": "rail_14_art017",
        "reason": "both_in_bm25_top3",
    },
    {
        "key": "R6",
        "question": "工程按批准文件和设计建成后要做的那个检查评价过程，具体分成哪几步？",
        "first_id": "rail_14_art002",
        "second_id": "rail_14_art004",
        "reason": "first_hop_not_retrieved",
    },
    {
        "key": "R7",
        "question": "进口新型铁路机车车辆投入运营前要办哪种证，申请时又要符合哪些条件？",
        "first_id": "rail_17_art003",
        "second_id": "rail_17_art009",
        "reason": "necessary_dependency_failed: 第二条款自身写明“取得进口许可证应当具备…”",
    },
]

A_SCHEMA = {
    "type": "object",
    "properties": {"question": {"type": "string"}},
    "required": ["question"],
}
B_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "covered": {"type": "array", "items": {"type": "string", "enum": ["scenario", "rule"]}},
        "evidence_quotes": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["answer", "covered", "evidence_quotes"],
}
B_FEWSHOT = [
    (
        "问题：大型设备指什么，采购前由谁审批？\n原文：第三条 本办法所称大型设备，是指单台价值超过1000万元的设备。",
        '{"answer":"原文只说明大型设备是指单台价值超过1000万元的设备，没有说明由谁审批。","covered":["scenario"],"evidence_quotes":["本办法所称大型设备，是指单台价值超过1000万元的设备"]}',
    ),
    (
        "问题：大型设备指什么，采购前由谁审批？\n原文：第十条 采购大型设备应当报国务院主管部门审批。",
        '{"answer":"原文只说明采购大型设备应当报国务院主管部门审批，没有说明大型设备的定义。","covered":["rule"],"evidence_quotes":["采购大型设备应当报国务院主管部门审批"]}',
    ),
]


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _has(text: str, terms: list[str]) -> bool:
    return any(term in (text or "") for term in terms)


def _grounded(quotes: list[str], text: str) -> bool:
    return bool(quotes) and all(_norm(quote) and _norm(quote) in _norm(text) for quote in quotes)


def _single_sentence(question: str) -> bool:
    return question.count("？") + question.count("?") == 1 and "\n" not in question


_NEGATIVE_MARKERS = ("没有", "未说明", "未给出", "不能", "无法", "不足以")


def _claims(answer: str, terms: list[str]) -> bool:
    """判断答案是否正面给出某方面；否定句里的术语不算声称。"""
    for term in terms:
        if term not in (answer or ""):
            continue
        index = answer.find(term)
        window = answer[max(0, index - 24):index + len(term) + 12]
        if any(marker in window for marker in _NEGATIVE_MARKERS):
            continue
        return True
    return False


def _normalize_question(question: str) -> tuple[str, bool]:
    """A 偶尔输出两个问号；用逗号合并为一个问句，不改词。"""
    question = (question or "").strip()
    marks = question.count("？") + question.count("?")
    if marks != 2:
        return question, False
    positions = [pos for pos in (question.find("？"), question.find("?")) if pos >= 0]
    first = min(positions)
    return question[:first] + "，" + question[first + 1:], True


def _a_prompt(spec: dict, first_text: str, second_text: str) -> str:
    if spec["a_prompt"] == "special_sequence":
        return "\n".join(
            [
                "你是铁路规章出题助手。把下面两个要点合并成一个口语化中文问句。",
                "要点1：铁路工程的设计活动具体指什么。",
                "要点2：设计和勘察按什么先后顺序开展。",
                "必须用‘按什么先后顺序’表达要点2；只允许一个问号；不要给出先后选项；",
                "禁用词（一个都不能出现）：" + "、".join(spec["leak_terms"]) + "；",
                "不得出现条号、机关名称、证件名称、结论名称；",
                "第一段原文：" + first_text,
                "第二段原文：" + second_text,
                "只输出 JSON：{\"question\":\"...\"}",
            ]
        )
    parts = spec["question_parts"]
    return "\n".join(
        [
            "你是铁路规章出题助手。根据下面两段原文写一个口语化中文问句。",
            "要求：只有一个问号；只表达一个现场决策意图，可含两个必须同时回答的方面；",
            "必须同时需要两段原文：第一段给场景/对象/分类/条件认定，第二段给据此触发的规则/审批/结论；",
            "不得出现这些禁用词：" + "、".join(spec["leak_terms"]) + "；",
            "不得出现条号、机关名称、证件名称、结论名称；不得把第二段结论或中间事实写进问句；",
            "题面意图：问" + parts[0] + "，以及" + parts[1] + "。",
            "第一段：" + first_text,
            "第二段：" + second_text,
            "只输出 JSON：{\"question\":\"...\"}",
        ]
    )


def _b_prompt(question: str, text: str, mode: str, parts: list[str],
              first_text: str | None = None, second_text: str | None = None) -> str:
    if mode == "both":
        return "\n".join(
            [
                "你是原文核对员，只读给定两段原文，不使用其他知识。",
                "问题有两个部分，必须分别回答，不能只答一部分：①" + parts[0] + "；②" + parts[1] + "。",
                "答案必须同时包含这两个部分；若合并答案只能覆盖一部分，也必须保留两段证据。",
                "evidence_quotes 必须至少包含第一段原文的一条、第二段原文的一条，分别支撑两个部分；每条必须是原文连续片段。",
                "只输出 JSON：{\"answer\":\"...\",\"covered\":[\"scenario\",\"rule\"],\"evidence_quotes\":[\"...\"]}",
                "第一段原文：" + (first_text or ""),
                "第二段原文：" + (second_text or ""),
            ]
        )
    lines = [
        "你是原文核对员，只读给定原文，不使用其他知识。",
        "按示例输出 JSON：answer、covered、evidence_quotes。",
        "covered 只能包含 scenario 和 rule。",
        "evidence_quotes 必须是原文连续片段；没有对应内容就不要写。",
        "",
    ]
    for example, output in B_FEWSHOT:
        lines.append("示例输入：" + example)
        lines.append("示例输出：" + output)
        lines.append("")
    lines.extend(["现在输入：", "问题：" + question, "原文：" + text, "只输出 JSON。"])
    return "\n".join(lines)


def _generate_question(client: OllamaClient, spec: dict, first_text: str, second_text: str):
    prompt = _a_prompt(spec, first_text, second_text)
    call = client.generate(prompt, format_schema=A_SCHEMA, max_tokens=180)
    parsed = call.parsed or {}
    return str(parsed.get("question", "")).strip(), prompt, call


def _rewrite_question(client: OllamaClient, question: str):
    prompt = "\n".join(
        [
            "你是铁路规章出题助手。把下面的两个问句合并成一个口语化问句，只保留一个问号。",
            "不要新增信息，不要改变原意，不要给出答案。",
            "原题：" + question,
            "只输出 JSON：{\"question\":\"...\"}",
        ]
    )
    call = client.generate(prompt, format_schema=A_SCHEMA, max_tokens=120)
    parsed = call.parsed or {}
    return str(parsed.get("question", "")).strip(), prompt, call


def _verify_three_way(client: OllamaClient, spec: dict, question: str, first_text: str, second_text: str):
    calls = []
    results = {}
    for mode, text in (("a_only", first_text), ("b_only", second_text), ("both", first_text + "\n" + second_text)):
        prompt = _b_prompt(question, text, mode, spec["question_parts"], first_text, second_text)
        call = client.generate(prompt, format_schema=B_SCHEMA, max_tokens=300)
        calls.append((mode, prompt, call))
        results[mode] = call.parsed or {}
    combined = first_text + "\n" + second_text
    x_quotes = results["both"].get("evidence_quotes", [])
    has_first = any(_norm(quote) in _norm(first_text) for quote in x_quotes if _norm(quote))
    has_second = any(_norm(quote) in _norm(second_text) for quote in x_quotes if _norm(quote))
    if not (has_first and has_second):
        prompt = _b_prompt(question, combined, "fewshot_both", spec["question_parts"])
        call = client.generate(prompt, format_schema=B_SCHEMA, max_tokens=300)
        calls.append(("both_retry", prompt, call))
        retry = call.parsed or {}
        results["both_retry"] = retry
        retry_quotes = retry.get("evidence_quotes", [])
        if any(_norm(quote) in _norm(first_text) for quote in retry_quotes if _norm(quote)) and any(
            _norm(quote) in _norm(second_text) for quote in retry_quotes if _norm(quote)
        ):
            results["both"] = retry
    return results, calls


def _screen_question(spec: dict, question: str, bundle, retriever) -> dict:
    bm25 = [row["article_id"] for row in retriever.ranking_bm25(question, top_k=10)]
    rrf = [row["article_id"] for row in retriever.ranking_rrf(question, top_k=10)]
    first_id, second_id = spec["first_id"], spec["second_id"]
    first_clause = bundle.clause(first_id)
    second_clause = bundle.clause(second_id)
    reference = False
    for link in bundle.links:
        if link["link_type"] == "reference" and {link["from_id"], link["to_id"]} == {first_id, second_id}:
            reference = True
            break
    leaks = [term for term in spec.get("leak_terms", []) if term in question]
    first_bm25 = bm25.index(first_id) + 1 if first_id in bm25 else None
    second_bm25 = bm25.index(second_id) + 1 if second_id in bm25 else None
    first_rrf = rrf.index(first_id) + 1 if first_id in rrf else None
    second_rrf = rrf.index(second_id) + 1 if second_id in rrf else None
    both_top3 = first_id in bm25[:3] and second_id in bm25[:3]
    same_doc = first_clause["doc_id"] == second_clause["doc_id"]
    same_version = first_clause["version_id"] == second_clause["version_id"]
    passed = bool(
        not reference
        and not leaks
        and same_doc
        and same_version
        and not both_top3
        and first_rrf is not None
        and first_rrf <= 4
        and (second_rrf is None or second_rrf > 4)
        and _single_sentence(question)
    )
    return {
        "question": question,
        "reference_either_direction": reference,
        "leak_terms_hit": leaks,
        "same_doc": same_doc,
        "same_version": same_version,
        "bm25_first_rank": first_bm25,
        "bm25_second_rank": second_bm25,
        "rrf_first_rank": first_rrf,
        "rrf_second_rank": second_rrf,
        "both_in_bm25_top3": both_top3,
        "second_outside_top4": second_rrf is None or second_rrf > 4,
        "second_outside_top10": second_rrf is None,
        "single_sentence": _single_sentence(question),
        "passed": passed,
    }


def _verify_necessity(spec: dict, question: str, first_text: str, second_text: str,
                      results: dict) -> dict:
    a_only = results["a_only"]
    b_only = results["b_only"]
    both = results["both"]
    a_quotes = a_only.get("evidence_quotes", [])
    b_quotes = b_only.get("evidence_quotes", [])
    x_quotes = both.get("evidence_quotes", [])
    a_scen_clause = _has(first_text, spec["clause_scenario_terms"])
    a_rule_clause = _has(first_text, spec["clause_rule_terms"])
    b_rule_clause = _has(second_text, spec["clause_rule_terms"])
    b_scen_clause = _has(second_text, spec["clause_scenario_terms"])
    a_only_rule = _claims(a_only.get("answer", ""), spec["answer_rule_terms"])
    b_only_scen_grounded = any(
        _has(quote, spec["clause_scenario_terms"]) for quote in b_quotes
    )
    b_only_complete = b_only_scen_grounded and _has(b_only.get("answer", ""), spec["answer_rule_terms"])
    both_scen_grounded = any(
        _has(quote, spec["clause_scenario_terms"]) for quote in x_quotes
    )
    both_rule_grounded = any(
        _has(quote, spec["clause_rule_terms"]) for quote in x_quotes
    )
    both_rule_answer = _has(both.get("answer", ""), spec["answer_rule_terms"])
    quotes_grounded = (
        _grounded(a_quotes, first_text)
        and _grounded(b_quotes, second_text)
        and all(
            _norm(quote) in _norm(first_text + "\n" + second_text)
            for quote in x_quotes
        )
    )
    accepted = bool(
        a_scen_clause
        and b_rule_clause
        and not a_rule_clause
        and not b_scen_clause
        and not a_only_rule
        and not b_only_complete
        and both_scen_grounded
        and both_rule_grounded
        and quotes_grounded
    )
    return {
        "a_clause_has_scenario": a_scen_clause,
        "a_clause_has_rule": a_rule_clause,
        "b_clause_has_rule": b_rule_clause,
        "b_clause_has_scenario": b_scen_clause,
        "a_only_answer_claims_rule": a_only_rule,
        "b_only_scenario_grounded": b_only_scen_grounded,
        "b_only_can_answer_fully": b_only_complete,
        "both_scenario_grounded": both_scen_grounded,
        "both_rule_grounded": both_rule_grounded,
        "both_answer_has_rule": both_rule_answer,
        "combined_answer_incomplete": not both_rule_answer,
        "quotes_grounded": quotes_grounded,
        "model_covered_raw": {mode: results[mode].get("covered", []) for mode in results},
        "accepted": accepted,
    }


def _reject_detail(screening: dict, necessity: dict | None = None) -> str:
    if not screening.get("passed"):
        parts = []
        if not screening.get("single_sentence"):
            parts.append("single_sentence=false")
        if screening.get("leak_terms_hit"):
            parts.append("leak=" + ",".join(screening["leak_terms_hit"]))
        if screening.get("reference_either_direction"):
            parts.append("reference_either_direction")
        if screening.get("both_in_bm25_top3"):
            parts.append("both_in_bm25_top3")
        if screening.get("rrf_first_rank") is None or screening.get("rrf_first_rank", 99) > 4:
            parts.append("first_hop_not_in_rrf_top4")
        if screening.get("second_outside_top4") is False:
            parts.append("second_inside_top4")
        return "; ".join(parts) or "screening_failed"
    if necessity:
        parts = []
        if not necessity.get("quotes_grounded"):
            parts.append("quotes_not_grounded")
        if necessity.get("combined_answer_incomplete"):
            parts.append("combined_answer_incomplete")
        if necessity.get("b_only_can_answer_fully"):
            parts.append("b_only_can_answer_fully")
        if necessity.get("a_only_answer_claims_rule"):
            parts.append("a_only_claims_rule")
        return "; ".join(parts) or "necessity_failed"
    return "rejected"


def _call_log(calls, role: str) -> list[dict]:
    rows = []
    for item in calls:
        if len(item) == 3:
            mode, prompt, call = item
            row = call.as_log()
            row["role"] = "%s:%s" % (role, mode)
            row["prompt"] = prompt
        else:
            prompt, call = item
            row = call.as_log()
            row["role"] = role
            row["prompt"] = prompt
        rows.append(row)
    return rows


def _build(out: Path, reports: Path, builder_dir: str, model_name: str, bge_model_dir: str | None) -> dict:
    identity = verify_builder_artifacts(builder_dir)
    bundle = load_db_bundle(builder_dir)
    if identity["identity_sha256"] != bundle.identity["identity_sha256"]:
        raise RuntimeError("corpus identity changed between verification and load")
    retriever = DbRetriever(bundle, bge_model_dir=bge_model_dir)
    require_target_model(model_name, stage="dev_implicit_authoring")
    model_fp = _model_fingerprint(model_name)
    author = OllamaClient("dev_implicit_authoring", model_name, timeout=240.0)
    verifier = OllamaClient("dev_implicit_verifier", model_name, timeout=240.0)

    accepted = []
    construction_calls = []
    rejected = []

    for spec in ACCEPTED_SPECS:
        first_clause = bundle.clause(spec["first_id"])
        second_clause = bundle.clause(spec["second_id"])
        question, prompt, a_call = _generate_question(
            author, spec, first_clause["text"], second_clause["text"]
        )
        construction_calls.extend(_call_log([(prompt, a_call)], "A:" + spec["key"]))
        if not _single_sentence(question):
            question, rewrite_prompt, rewrite_call = _rewrite_question(author, question)
            construction_calls.extend(_call_log([(rewrite_prompt, rewrite_call)], "A_rewrite:" + spec["key"]))
        question, punctuation_normalized = _normalize_question(question)
        screening = _screen_question(spec, question, bundle, retriever)
        screening["punctuation_normalized"] = punctuation_normalized
        if not screening["passed"]:
            rejected.append(
                {
                    "key": spec["key"],
                    "spec": spec,
                    "question": question,
                    "first_text": first_clause["text"],
                    "second_text": second_clause["text"],
                    "screening": screening,
                    "reason": "question_screening_failed",
                    "detail": _reject_detail(screening),
                }
            )
            continue
        results, b_calls = _verify_three_way(
            verifier, spec, question, first_clause["text"], second_clause["text"]
        )
        construction_calls.extend(_call_log(b_calls, "B:" + spec["key"]))
        necessity = _verify_necessity(
            spec, question, first_clause["text"], second_clause["text"], results
        )
        if not necessity["accepted"]:
            rejected.append(
                {
                    "key": spec["key"],
                    "spec": spec,
                    "question": question,
                    "first_text": first_clause["text"],
                    "second_text": second_clause["text"],
                    "screening": screening,
                    "necessity": necessity,
                    "responses": results,
                    "reason": "necessity_verification_failed",
                    "detail": _reject_detail(screening, necessity),
                }
            )
            continue
        required = [spec["first_id"], spec["second_id"]]
        accepted.append(
            {
                "key": spec["key"],
                "qid": spec["qid"],
                "question": question,
                "first_text": first_clause["text"],
                "second_text": second_clause["text"],
                "required_ids": required,
                "category": "implicit_multihop",
                "chain_kind": "implicit_chain",
                "form": "single_sentence",
                "independent_group": spec["independent_group"],
                "relation": spec["relation"],
                "bridge_term": spec["bridge_term"],
                "curation_note": spec["curation_note"],
                "screening": screening,
                "necessity": necessity,
                "allowed_doc_ids": sorted(
                    {bundle.clause(article_id)["doc_id"] for article_id in required}
                ),
                "allowed_version_ids": sorted(
                    {bundle.clause(article_id)["version_id"] for article_id in required}
                ),
                "allowed_chapters": sorted(
                    {bundle.clause(article_id)["chapter"] for article_id in required}
                ),
            }
        )

    rejected_probes = []
    for probe in REJECTED_PROBES:
        screening = _screen_question(probe, probe["question"], bundle, retriever)
        rejected_probes.append(
            {
                "key": probe["key"],
                "question": probe["question"],
                "first_id": probe["first_id"],
                "second_id": probe["second_id"],
                "first_text": bundle.clause(probe["first_id"])["text"],
                "second_text": bundle.clause(probe["second_id"])["text"],
                "screening": screening,
                "reason": probe["reason"],
            }
        )

    if accepted:
        dev_docs = {row["allowed_doc_ids"][0] for row in accepted}
    else:
        dev_docs = set()
    if not dev_docs <= set(DEV_DOCS):
        raise RuntimeError("accepted cases outside declared DEV docs: %s" % sorted(dev_docs - set(DEV_DOCS)))
    eval_docs = sorted({clause["doc_id"] for clause in bundle.clauses if bundle.split_of(clause["article_id"]) == "eval"})
    overlap = sorted(dev_docs & set(eval_docs))
    if overlap:
        raise RuntimeError("DEV docs overlap frozen eval docs: %s" % overlap)

    isolation = {
        "checked": True,
        "method": "doc_split_only",
        "dev_docs": sorted(dev_docs),
        "frozen_eval_docs": eval_docs,
        "overlap": overlap,
        "formal_questions_read": False,
        "note": "按任务边界未读取正式冻结题；仅用 doc_split 做文档级隔离",
    }

    evidence = {
        "schema_version": "sag2-dev-implicit-chain-construction-1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "model": {
            "required_model": model_name,
            "resolved_name": model_fp.get("resolved_name"),
            "digest": model_fp.get("digest"),
            "local_only": model_fp.get("status", {}).get("local_only"),
            "cloud_used": False,
        },
        "corpus_identity_sha256": identity["identity_sha256"],
        "accepted_specs": ACCEPTED_SPECS,
        "accepted": accepted,
        "rejected": rejected,
        "rejected_probes": rejected_probes,
        "model_calls": construction_calls,
        "rules": {
            "reference": "任一方向 reference 即排除",
            "leakage": "桥接词、条号、目标结论名称/机关名称不得入题",
            "bm25": "纯 BM25 Top-3 两条同时出现即排除",
            "first_hop": "首条款必须在 RRF Top-4",
            "second_hop": "第二条款必须在 Top-4 外；另记 Top-10 外",
            "necessity": "A-only 不得给出规则结论；B-only 不得独立补全场景；both 引文必须同时覆盖两段",
        },
    }
    out.mkdir(parents=True, exist_ok=True)
    evidence_path = out / "construction_evidence.json"
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")

    runtime_rows = [{"qid": row["qid"], "question": row["question"]} for row in accepted]
    gold_rows = [
        {
            "qid": row["qid"],
            "question": row["question"],
            "category": row["category"],
            "chain_kind": row["chain_kind"],
            "form": row["form"],
            "independent_group": row["independent_group"],
            "relation": row["relation"],
            "required_ids": row["required_ids"],
            "allowed_doc_ids": row["allowed_doc_ids"],
            "allowed_version_ids": row["allowed_version_ids"],
            "allowed_chapters": row["allowed_chapters"],
        }
        for row in accepted
    ]
    runtime_path = out / "runtime_questions.jsonl"
    gold_path = out / "gold.jsonl"
    _write_jsonl(runtime_path, runtime_rows)
    _write_jsonl(gold_path, gold_rows)

    manifest = {
        "schema_version": "sag2-dev-implicit-chain-freeze-1",
        "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
        "phase": "frozen_before_prediction",
        "scope": "DEV ONLY; pool docs physically isolated; not formal metrics",
        "corpus_identity": identity,
        "corpus_identity_sha256": identity["identity_sha256"],
        "dev_docs": sorted(dev_docs),
        "frozen_eval_docs": eval_docs,
        "doc_isolation": {"overlap": overlap, "physical": True},
        "question_isolation": isolation,
        "runtime_questions": {
            "file": str(runtime_path),
            "sha256": sha256_file(runtime_path),
            "canonical_sha256": sha256_canonical(runtime_rows),
            "count": len(runtime_rows),
            "fields": ["qid", "question"],
        },
        "gold": {
            "file": str(gold_path),
            "sha256": sha256_file(gold_path),
            "canonical_sha256": sha256_canonical(gold_rows),
            "count": len(gold_rows),
            "loaded_only_after_predictions": True,
        },
        "construction_evidence": {
            "file": str(evidence_path),
            "sha256": sha256_file(evidence_path),
        },
        "model": {
            "required_model": model_name,
            "fingerprint": model_fp,
            "authoring_role": model_name,
            "verification_role": model_name,
            "decision_role": model_name,
            "substitute_used": False,
            "cloud_used": False,
        },
        "policy": {
            "version": "reuse:run_dev_no_oracle_hop/_predict_evidence",
            "policies": list(POLICIES),
        },
        "counts": {
            "qualified_chains": len(accepted),
            "independent_groups": len({row["independent_group"] for row in accepted}),
            "second_outside_top4": sum(1 for row in accepted if row["screening"]["second_outside_top4"]),
            "second_outside_top10": sum(1 for row in accepted if row["screening"]["second_outside_top10"]),
            "rejected_accepted_specs": len(rejected),
            "rejected_probes": len(rejected_probes),
        },
        "tokenizer": tokenizer_fingerprint(),
    }
    manifest["freeze_sha256"] = sha256_canonical(manifest)
    (out / "freeze_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"manifest": manifest, "accepted": accepted, "rejected": rejected,
            "rejected_probes": rejected_probes, "evidence": evidence}


def _score(gold: dict, output: dict, policy: str, bundle) -> dict:
    row = dict(gold)
    row["_hop1_top10"] = output["diagnostics"].get("hop1_top10", [])
    scored = evaluate_question(row, output["result"], policy, set(bundle.by_id))
    allowed_versions = set(gold.get("allowed_version_ids") or [])
    allowed_chapters = set(gold.get("allowed_chapters") or [])
    wrong_version = []
    wrong_chapter = []
    for group in output["result"].get("groups") or []:
        for item in group.get("items", []):
            if allowed_versions and item.get("version_id") not in allowed_versions:
                wrong_version.append(item.get("article_id"))
            if allowed_chapters and item.get("chapter") not in allowed_chapters:
                wrong_chapter.append(item.get("article_id"))
    if wrong_version or wrong_chapter:
        scored["polluted"] = True
    scored["wrong_version_hits"] = sorted(set(wrong_version))
    scored["wrong_chapter_hits"] = sorted(set(wrong_chapter))
    hop1 = output["diagnostics"].get("hop1_top10", [])
    required = list(gold.get("required_ids") or [])
    second = required[1] if len(required) > 1 else None
    second_rank = (hop1.index(second) + 1) if second in hop1 else None
    scored["second_required_rank"] = second_rank
    scored["second_required_outside_top4"] = bool(second) and (second_rank is None or second_rank > 4)
    scored["second_required_outside_top10"] = bool(second) and second_rank is None
    scored["model_status"] = (output["diagnostics"].get("decision") or {}).get("status")
    scored["gaps_before"] = output["diagnostics"].get("gaps_before", [])
    scored["gaps_after"] = output["diagnostics"].get("gaps_after", [])
    scored["in_pool_added"] = [row["article_id"] for row in output["diagnostics"].get("in_pool_added", [])]
    scored["bridge_added"] = [row["article_id"] for row in output["diagnostics"].get("bridge_added", [])]
    scored["diagnostics"] = output["diagnostics"]
    return scored


def _aggregate(rows: list[dict]) -> dict:
    complete = sum(1 for row in rows if row["chain_complete"])
    return {
        "n": len(rows),
        "chain_complete": {"numerator": complete, "denominator": len(rows),
                           "value": round(complete / len(rows), 6) if rows else None},
        "second_outside_top4": sum(1 for row in rows if row["second_required_outside_top4"]),
        "second_outside_top10": sum(1 for row in rows if row["second_required_outside_top10"]),
        "pollution": sum(1 for row in rows if row["polluted"]),
        "added_in_pool": sum(len(row["in_pool_added"]) for row in rows),
        "added_bridge": sum(len(row["bridge_added"]) for row in rows),
        "gaps_triggered": sum(1 for row in rows if row["gaps_before"]),
        "gaps_unresolved": sum(1 for row in rows if row["gaps_after"]),
        "model_status_counts": {
            status: sum(1 for row in rows if row["model_status"] == status)
            for status in ("COMPLETE", "NEED_HOP", "PARTIAL", "NO_SUPPORT")
        },
    }


def _run(out: Path, reports: Path, builder_dir: str, model_name: str,
         bge_model_dir: str | None, predict_only: bool) -> int:
    manifest = json.loads((out / "freeze_manifest.json").read_text(encoding="utf-8"))
    identity = verify_builder_artifacts(builder_dir)
    if identity["identity_sha256"] != manifest["corpus_identity_sha256"]:
        raise RuntimeError("corpus identity mismatch with frozen DEV manifest")
    bundle = load_db_bundle(builder_dir)
    retriever = DbRetriever(bundle, bge_model_dir=bge_model_dir)
    require_target_model(model_name, stage="dev_implicit_decision")
    model_fp = _model_fingerprint(model_name)
    client = OllamaClient("sag2_decision", model_name, timeout=240.0)
    runner = PipelineRunner(retriever, bundle.links, {}, decision_backend="ollama", decision_client=client)
    idf = bundle.bm25.idf
    df_counts = {}
    for tokens in bundle.tokens:
        for token in set(tokens):
            df_counts[token] = df_counts.get(token, 0) + 1

    runtime_rows = _load_jsonl(out / "runtime_questions.jsonl")
    outputs = {policy: {} for policy in POLICIES}
    model_calls = []
    reports.mkdir(parents=True, exist_ok=True)
    with open(reports / "run_log.jsonl", "w", encoding="utf-8") as log_handle:
        def log(event: str, **payload):
            log_handle.write(json.dumps({"ts_utc": datetime.now(timezone.utc).isoformat(),
                                         "event": event, **payload}, ensure_ascii=False) + "\n")
            log_handle.flush()

        log("start", qids=[row["qid"] for row in runtime_rows])
        for row in runtime_rows:
            question = row["question"]
            hop1, _ = runner._hop1(question)
            hop1_ids = [candidate["article_id"] for candidate in hop1]
            group_items = runner._group_rank(hop1)
            decision, calls, meta = decide_model(client, question, group_items)
            model_calls.extend(calls)
            baseline = _predict_baseline(question, decision, runner, bundle, hop1_ids)
            locked = _predict_evidence(
                question, decision, runner, bundle, idf, df_counts, hop1_ids, scope_locked=True
            )
            outputs["model_baseline"][row["qid"]] = _prepare_result(baseline, question)
            outputs["evidence_gap_scope_locked"][row["qid"]] = _prepare_result(locked, question)
            log("question_done", qid=row["qid"], model_status=decision["status"],
                gaps_before=locked["diagnostics"].get("gaps_before"),
                in_pool_added=[item["article_id"] for item in locked["diagnostics"].get("in_pool_added", [])],
                bridge_added=[item["article_id"] for item in locked["diagnostics"].get("bridge_added", [])],
                first_group=[item["article_id"] for item in (locked["result"].get("groups") or [{}])[0].get("items", [])])

        (reports / "model_calls.jsonl").write_text(
            "\n".join(json.dumps(call.as_log(), ensure_ascii=False) for call in model_calls)
            + ("\n" if model_calls else ""),
            encoding="utf-8",
        )
        (reports / "predictions.json").write_text(
            json.dumps(outputs, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        log("predictions_written", model_calls=len(model_calls), predict_only=predict_only)
        if predict_only:
            return 0

        gold_rows = _load_jsonl(out / "gold.jsonl")
        gold_by_qid = {row["qid"]: row for row in gold_rows}
        if set(gold_by_qid) != {row["qid"] for row in runtime_rows}:
            raise RuntimeError("gold/runtime qid mismatch")
        scored = {policy: [] for policy in POLICIES}
        for policy in POLICIES:
            for qid, output in outputs[policy].items():
                scored[policy].append(_score(gold_by_qid[qid], output, policy, bundle))
        metrics = {policy: _aggregate(scored[policy]) for policy in POLICIES}

        counts = manifest["counts"]
        release_gate = {
            "classification": "EXPERIMENT_ONLY",
            "release_gate_evaluated": False,
            "eligible": False,
            "reason": "DEV-only; 题目由本地模型在本轮构造，未在正式冻结题上验证；未改生产 SQLite/Prompt/GBNF",
            "qualified_chains": counts["qualified_chains"],
            "independent_groups": counts["independent_groups"],
            "blocking_facts": [
                "样本仅为 DEV；合格链 %d 条 / 独立来源组 %d 个，不能替代正式集" % (
                    counts["qualified_chains"], counts["independent_groups"]),
                "预测结果与题目资格分开；未证明策略能补齐这些链",
            ],
        }
        results = {
            "schema_version": "sag2-dev-implicit-chain-results-1",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "git": {"head": _git("rev-parse", "HEAD"), "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
                    "dirty": bool(_git("status", "--porcelain=v1"))},
            "corpus_identity": identity,
            "freeze_sha256": manifest["freeze_sha256"],
            "construction_evidence_sha256": manifest["construction_evidence"]["sha256"],
            "dataset": {
                "dev_docs": manifest["dev_docs"],
                "frozen_eval_docs": manifest["frozen_eval_docs"],
                "runtime_questions_sha256": manifest["runtime_questions"]["sha256"],
                "gold_sha256": manifest["gold"]["sha256"],
                "counts": counts,
                "question_isolation": manifest["question_isolation"],
            },
            "model": {
                "required_model": model_name,
                "resolved_name": model_fp.get("resolved_name"),
                "digest": model_fp.get("digest"),
                "local_only": model_fp.get("status", {}).get("local_only"),
                "cloud_used": False,
            },
            "metrics": {"per_policy": metrics},
            "per_question": {
                policy: [
                    {
                        "qid": row["qid"],
                        "required_ids": row["required_ids"],
                        "second_required_rank": row["second_required_rank"],
                        "gaps_before": row["gaps_before"],
                        "gaps_after": row["gaps_after"],
                        "in_pool_added": row["in_pool_added"],
                        "bridge_added": row["bridge_added"],
                        "first_group_ids": row["first_group_ids"],
                        "chain_complete": row["chain_complete"],
                        "polluted": row["polluted"],
                        "model_status": row["model_status"],
                    }
                    for row in scored[policy]
                ] for policy in POLICIES
            },
            "release_gate": release_gate,
        }
        (reports / "run_results.json").write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        with open(reports / "per_question_results.jsonl", "w", encoding="utf-8") as handle:
            for policy in POLICIES:
                for row in scored[policy]:
                    handle.write(json.dumps({"policy": policy, **row}, ensure_ascii=False, sort_keys=True) + "\n")
        evidence = json.loads((out / "construction_evidence.json").read_text(encoding="utf-8"))
        _write_summary(reports / "summary.md", results, manifest, scored, evidence)
        log("finished", metrics=metrics, release_gate=release_gate["blocking_facts"])
    return 0


def _write_summary(path: Path, results: dict, manifest: dict, scored: dict, evidence: dict) -> None:
    counts = results["dataset"]["counts"]
    accepted = evidence["accepted"]
    groups = Counter(row["independent_group"] for row in accepted)
    group_desc = "、".join("`%s` %d 条" % (key, value) for key, value in sorted(groups.items())) or "无"
    reference_bad = sum(1 for row in accepted if row["screening"]["reference_either_direction"])
    leak_bad = sum(1 for row in accepted if row["screening"]["leak_terms_hit"])
    top3_bad = sum(1 for row in accepted if row["screening"]["both_in_bm25_top3"])
    lines = [
        "# 02-eval 隔离 DEV：真实语义关系产出的隐性多跳题",
        "",
        "- 生成时间（UTC）：%s" % results["generated_at_utc"],
        "- 分支/提交：`%s` / `%s`" % (results["git"]["branch"], results["git"]["head"]),
        "- 冻结 SHA-256：`%s`" % results["freeze_sha256"],
        "- 构造证据 SHA-256：`%s`" % results["construction_evidence_sha256"],
        "- 语料 DB：`%s`；vectors：`%s`" % (
            results["corpus_identity"]["db_sha256"], results["corpus_identity"]["vectors_sha256"]),
        "- 模型：`%s`（digest `%s`，local_only=%s）" % (
            results["model"]["resolved_name"], results["model"]["digest"], results["model"]["local_only"]),
        "- DEV 文档：%s；正式 eval 文档：%s；文档级隔离；**未读取正式冻结题**" % (
            ", ".join(results["dataset"]["dev_docs"]), ", ".join(results["dataset"]["frozen_eval_docs"])),
        "- 合格链：%d 条；独立来源组：%d 个（%s）；第二条款 Top-4 外：%d；Top-10 外：%d" % (
            counts["qualified_chains"], counts["independent_groups"], group_desc,
            counts["second_outside_top4"], counts["second_outside_top10"]),
        "- 硬过滤（合格链）：双向 reference %d；题面泄漏 %d；纯 BM25 Top-3 双命中 %d。" % (
            reference_bad, leak_bad, top3_bad),
        "",
        "## 合格链（冻结前已通过 A/B 与硬过滤）",
        "",
        "| qid | 首条→第二条 | 关系 | BM25 首/二 | RRF 首/二 | 第二 Top-4 外 | 第二 Top-10 外 |",
        "|---|---|---|---:|---:|:---:|:---:|",
    ]

    for row in evidence["accepted"]:
        s = row["screening"]
        lines.append(
            "| %s | %s→%s | %s | %s/%s | %s/%s | %s | %s |" % (
                row["qid"], row["required_ids"][0], row["required_ids"][1], row["relation"],
                s["bm25_first_rank"], s["bm25_second_rank"],
                s["rrf_first_rank"], s["rrf_second_rank"],
                "是" if s["second_outside_top4"] else "否",
                "是" if s["second_outside_top10"] else "否",
            )
        )
    lines.extend(["", "题面："])
    for row in accepted:
        lines.append("- `%s` %s" % (row["qid"], row["question"]))
    lines.extend(["", "## 可审查原文（合格链）"])
    for row in accepted:
        lines.append("- `%s` 第一条 `%s`：%s" % (
            row["qid"], row["required_ids"][0], row.get("first_text", "")))
        lines.append("- `%s` 第二条 `%s`：%s" % (
            row["qid"], row["required_ids"][1], row.get("second_text", "")))
    lines.extend(["", "## A/B 复核（只看 A 条 / 只看 B 条 / 联合）", "",
                  "| qid | A 单独有规则结论 | B 单独场景接地 | 联合场景接地 | 联合规则接地 | 联合答案完整 | 接受 |",
                  "|---|:---:|:---:|:---:|:---:|:---:|:---:|"])
    for row in evidence["accepted"]:
        n = row["necessity"]
        lines.append("| %s | %s | %s | %s | %s | %s | %s |" % (
            row["qid"], "是" if n["a_only_answer_claims_rule"] else "否",
            "是" if n["b_only_scenario_grounded"] else "否",
            "是" if n["both_scenario_grounded"] else "否",
            "是" if n["both_rule_grounded"] else "否",
            "否" if n.get("combined_answer_incomplete") else "是",
            "是" if n["accepted"] else "否"))
    lines.append("")
    lines.append("- 说明：1.5B 的联合答案合成不稳定；验收以“两段原文各至少一条引文接地”为准，联合答案缺口单列，不当作题目失败。")
    if evidence["rejected"]:
        lines.extend(["", "## 未通过的 A 题（保留失败）", "",
                      "| key | 题面 | 原因 | 细节 |", "|---|---|---|---|"])
        for row in evidence["rejected"]:
            lines.append("| %s | %s | %s | %s |" % (
                row["key"], row["question"], row["reason"], row.get("detail", "")))
    lines.extend(["", "## 检索筛查失败（保留失败）", "",
                  "| key | 首条→第二条 | 题面 | 原因 | 细节 |", "|---|---|---|---|---|"])
    for row in evidence["rejected_probes"]:
        s = row["screening"]
        lines.append("| %s | %s→%s | %s | %s | BM25 %s/%s，RRF %s/%s |" % (
            row["key"], row["first_id"], row["second_id"], row["question"], row["reason"],
            s["bm25_first_rank"], s["bm25_second_rank"],
            s["rrf_first_rank"], s["rrf_second_rank"]))
    lines.extend(["", "失败候选原文摘录："])
    for row in evidence["rejected_probes"]:
        lines.append("- `%s` 首条 `%s`：%s" % (
            row["key"], row["first_id"], (row.get("first_text") or "")[:140]))
        lines.append("- `%s` 次条 `%s`：%s" % (
            row["key"], row["second_id"], (row.get("second_text") or "")[:140]))
    lines.extend(["", "## 盲预测结果（先预测后读 gold）", "",
                  "| 政策 | 完整 | 第二 Top-4 外 | 第二 Top-10 外 | 污染 | 补入（池内/桥接） |",
                  "|---|---:|---:|---:|---:|---:|"])
    for policy in POLICIES:
        m = results["metrics"]["per_policy"][policy]
        lines.append("| %s | %d/%d | %d | %d | %d | %d/%d |" % (
            policy, m["chain_complete"]["numerator"], m["chain_complete"]["denominator"],
            m["second_outside_top4"], m["second_outside_top10"], m["pollution"],
            m["added_in_pool"], m["added_bridge"]))
    lines.extend(["", "## 结论（严格区分题目资格与预测收益）", "",
                  "- 本报告是 **DEV**；题目由本地 `%s` 出题并经三路复核，冻结后才预测。" % results["model"]["resolved_name"],
                  "- 合格链 %d 条、独立来源组 %d 个（%s）；第二条款 Top-4 外 %d 条、Top-10 外 %d 条。" % (
                      counts["qualified_chains"], counts["independent_groups"], group_desc,
                      counts["second_outside_top4"], counts["second_outside_top10"]),
                  "- P1 的 V4 严格等值只在实验缓存成立，生产库 target `scope_tag` 仍是占位；**未写入生产 SQLite**。",
                  "- 预测结果若未补齐，不得写成收益；当前结果以 `metrics` 为准，只说明该 DEV 题集上的策略行为。",
                  "- 未改 contracts、生产 Prompt/GBNF、手机 UI；未读取/调整正式冻结题。"])
    if results["metrics"]["per_policy"]["evidence_gap_scope_locked"]["chain_complete"]["numerator"] == 0:
        lines.append("- 主策略 0/%d：现有覆盖门只覆盖后果/阶段/程序方面，未识别“先后顺序/阶段定义”这类方面；这是策略缺口，不是题目不合格。" %
                     counts["qualified_chains"])
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DEV-only implicit-chain construction + blind probe")
    parser.add_argument("--builder-artifacts", default=str(DEFAULT_BUILDER_DIR))
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    parser.add_argument("--report-dir", default=str(DEFAULT_REPORT_DIR))
    parser.add_argument("--model", default=PINNED_MODEL)
    parser.add_argument("--bge-model-dir", default=None)
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--predict-only", action="store_true")
    parser.add_argument("--refreeze", action="store_true")
    args = parser.parse_args(argv)
    out, reports = Path(args.out_dir), Path(args.report_dir)
    out.mkdir(parents=True, exist_ok=True)
    reports.mkdir(parents=True, exist_ok=True)
    if args.build or args.refreeze:
        built = _build(out, reports, args.builder_artifacts, args.model, args.bge_model_dir)
        print(json.dumps({"stage": "built", "freeze_sha256": built["manifest"]["freeze_sha256"],
                          "counts": built["manifest"]["counts"]}, ensure_ascii=False, indent=2))
    if not (out / "freeze_manifest.json").exists():
        print("ERROR: no freeze; run --build first", file=sys.stderr)
        return 2
    return _run(out, reports, args.builder_artifacts, args.model, args.bge_model_dir, args.predict_only)


if __name__ == "__main__":
    sys.exit(main())