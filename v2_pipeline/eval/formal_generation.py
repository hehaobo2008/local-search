"""正式评测造数：模型 A 生成、模型 B 删条必要性；禁止模板回退与替代模型。

正式性条件（任一不满足即抛 FormalGenerationBlocked，不写正式题集）：
  * 目标模型 qwen2.5:1.5b-instruct 精确可用；
  * 每条题面由模型 A 生成（no_answer 亦由模型 A 从题面种子改写）；
  * 每条多跳链的两个必需条款都被模型 B 判为 necessary=true；
  * 隐性多跳题只有一个现场问句，且不泄露链的桥接术语；
  * 题面无条号/文件名/引用桥接词；第一条目词面可检索；
  * 纯 BM25 Top-3 硬过滤：不得两条必需条款同时进入 Top-3；
  * 与微调/历史题 3-gram Jaccard < 0.5。
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .chain_planner import question_overlap
from .contract import content_terms, sha256_canonical
from .db_corpus import DbCorpusBundle, TokenBM25
from .formal_model import build_formal_model_identity, require_target_model
from .local_model import ModelCall, OllamaClient, parse_json_loose
from .question_generation import MAX_OVERLAP, load_isolation_questions

MIN_COUNTS = {"single": 2, "implicit_multihop": 2, "broken_chain": 2, "no_answer": 2}

FORMAL_BRIDGE_PATTERNS = [
    (re.compile(r"第[0-9一二三四五六七八九十百零]+[条章节]"), "article_or_chapter_number"),
    (re.compile(r"《[^》]+》"), "document_title"),
    (re.compile(r"铁路建设工程质量监督管理规定"), "rail_doc_title"),
    (re.compile(r"建设工程质量管理条例"), "construction_doc_title"),
    (re.compile(r"(相关条款|上述规定|该规定第|条文号|条号)"), "bridge_meta_word"),
]


def _formal_bridge_violations(question: str, bridge_term: str = "") -> list[dict]:
    violations = []
    for pattern, code in FORMAL_BRIDGE_PATTERNS:
        for match in pattern.finditer(question):
            violations.append({"code": code, "match": match.group(0)})
    if bridge_term:
        normalized_term = "".join(unicodedata.normalize("NFKC", bridge_term).casefold().split())
        normalized_question = "".join(unicodedata.normalize("NFKC", question).casefold().split())
        if normalized_term and normalized_term in normalized_question:
            violations.append({"code": "chain_bridge_term", "match": bridge_term})
    return violations

GENERATION_SCHEMA = {
    "type": "object",
    "properties": {
        "question": {"type": "string"},
        "aspect_a": {"type": "string"},
        "aspect_b": {"type": "string"},
    },
    "required": ["question", "aspect_a", "aspect_b"],
}

NECESSITY_SCHEMA = {
    "type": "object",
    "properties": {
        "necessary": {"type": "boolean"},
        "evidence_quote": {"type": "string"},
        "reason": {"type": "string"},
        "missing_aspect": {"type": "string"},
    },
    "required": ["necessary", "reason"],
}


class FormalGenerationBlocked(RuntimeError):
    def __init__(self, detail: dict):
        super().__init__("formal generation blocked: %s" % json.dumps(detail, ensure_ascii=False))
        self.detail = detail


def _clean_prompt_text(text: str) -> str:
    """去掉首条号，并把正文内条号替换为“相关条款”，避免模型照抄。"""
    body = re.sub(r"^第[一二三四五六七八九十百零0-9]+[条章节][\s　]*", "", text)
    body = re.sub(r"第[一二三四五六七八九十百零0-9]+[条章节]", "相关条款", body)
    return body


def _lexical_hit(question: str, clause_text: str) -> bool:
    return any(term in question for term in content_terms(clause_text) if len(term) >= 2)


def _aspect_hit(question: str, aspect_text: str) -> bool:
    terms = [term for term in content_terms(aspect_text) if len(term) >= 2]
    return bool(terms) and any(term in question for term in terms)


def _has_long_copy(question: str, clause_texts: list[str], size: int = 12) -> bool:
    cleaned_question = re.sub(r"\s+", "", question)
    for text in clause_texts:
        cleaned = re.sub(r"\s+", "", text)
        if len(cleaned) < size:
            continue
        for index in range(0, len(cleaned) - size + 1):
            if cleaned[index:index + size] in cleaned_question:
                return True
    return False


def _build_prompt(chain: dict, bundle: DbCorpusBundle) -> str:
    category = chain["category"]
    if category == "implicit_multihop":
        left, right = bundle.clause(chain["required_ids"][0]), bundle.clause(chain["required_ids"][1])
        bridge_term = chain.get("provenance", {}).get("bridge_term", "")
        return "\n".join(
            [
                "你是规范检索评测题作者。给定两条条文（答题者看不到条号与文件名），写一个中文口语问题，"
                "必须同时需要这两条才能完整回答。",
                "硬约束：",
                "1. 不出现任何条号、章节号、文件名、书名号；",
                "2. 不出现“依据/参照/引用某规定”等桥接提示。禁止在题面出现的桥接术语："
                + (bridge_term or "以两条规定衔接的术语为准"),
                "3. 不得复述第二条中任意连续4字的原文短语，请换现场口语；",
                "4. 40-120字，只输出 JSON：{\"question\":\"...\",\"aspect_a\":\"...\",\"aspect_b\":\"...\"}。",
                "5. 只问一个现场问题。需先用第一条判断情形，再用第二条找规则才能回答。"
                "aspect_a 和 aspect_b 记录这两步，不在题面追加第二个独立问句。",
                "",
                "要点A（必须问）：" + chain.get("focus_a", ""),
                "要点B（必须问）：" + chain.get("focus_b", ""),
                "必须输出问句并以“？”结尾；禁止复述条文原句。",
                "第一条（角色：%s）：%s"
                % (chain["roles"][left["article_id"]], _clean_prompt_text(left["text"])),
                "第二条（角色：%s）：%s"
                % (chain["roles"][right["article_id"]], _clean_prompt_text(right["text"])),
            ]
        )
    if category == "single":
        clause = bundle.clause(chain["required_ids"][0])
        return "\n".join(
            [
                "你是规范检索评测题作者。根据下面一条条文写一个中文口语问题，只需这一条即可完整回答。",
                "硬约束：不出现条号/章节号/文件名/书名号；40-100字；"
                "只输出 JSON：{\"question\":\"...\",\"aspect_a\":\"...\",\"aspect_b\":\"\"}。",
                "条文（角色：%s）：%s"
                % (chain["roles"][clause["article_id"]], _clean_prompt_text(clause["text"])),
            ]
        )
    if category == "broken_chain":
        clause = bundle.clause(chain["required_ids"][0])
        external = chain["external_requirement"]["title"]
        return "\n".join(
            [
                "你是规范检索评测题作者。根据下面一条条文写一个中文口语问题，题面包含两个要点："
                "本条已说明的适用对象/程序，以及该条指向的外部规定中的具体等级或时限。",
                "硬约束：不出现条号/章节号/文件名/书名号；不得直呼外部规定名称；"
                "40-120字；只输出 JSON：{\"question\":\"...\",\"aspect_a\":\"...\",\"aspect_b\":\"...\"}。",
                "条文（角色：%s）：%s"
                % (chain["roles"][clause["article_id"]], _clean_prompt_text(clause["text"])),
                "外部规定主题提示（不得原样写入题面）：%s" % external,
            ]
        )
    if category == "no_answer":
        return "\n".join(
            [
                "你是检索评测题作者。基于下面这个不在目标规范库范围内的现场主题，写一个中文口语问题。",
                "硬约束：不出现条号/文件名/书名号；40-80字；只输出 JSON："
                "{\"question\":\"...\",\"aspect_a\":\"\",\"aspect_b\":\"\"}。",
                "主题：" + chain["seed_question"],
            ]
        )
    raise ValueError(category)


def _necessity_prompt(question: str, clause: dict, other: dict | None,
                      target_aspect: str = "", other_aspect: str = "") -> str:
    lines = [
        "你是删条必要性审查员。判断：若从证据库删除待删条款，题面是否仍能完整回答？",
        "标准：只有另一条原文明确写出同一内容（同义改写也算）时才判 false；"
        "仅主题相近、需要推断、或只覆盖另一个要点时必须判 true。",
        "注意：必须检查‘另一条’原文本身；题面里复述了该要点不算另一条覆盖。",
        "问题：" + question,
        "要判断的要点：" + target_aspect,
        "待删条款：" + clause["text"],
    ]
    if other is not None:
        lines.append("另一条：" + other["text"])
    lines.append(
        "若另一条原文能明确回答该要点，necessary=false，并必须原样摘录另一条中不少于20字的证据；"
        "若另一条不能回答或只能推断，necessary=true，evidence_quote 留空。"
    )
    lines.append("只输出一行 JSON：{\"necessary\":true/false,\"evidence_quote\":\"...\",\"reason\":\"不超过60字\"}")
    return "\n".join(lines)


INTERROGATIVE = re.compile(r"哪些|什么|怎么|如何|多少|哪几|几(?:个|步|类)|多久|谁|哪一|何种|哪家|哪个|何时|何处|为何|哪儿|哪边")


def _check_question(question: str, chain: dict, bundle: DbCorpusBundle,
                    isolation_questions: list[str], aspect_a: str, aspect_b: str) -> dict:
    reasons = []
    implicit = chain["category"] == "implicit_multihop"
    bridge_term = chain.get("provenance", {}).get("bridge_term", "") if implicit else ""
    violations = _formal_bridge_violations(question, bridge_term)
    if violations:
        reasons.append("bridge_word_violation")
    if not (8 <= len(question) <= 180):
        reasons.append("length_out_of_range")
    if "？" not in question and "?" not in question:
        reasons.append("not_a_question")
    if implicit and len(re.findall(r"[？?]", question)) > 1:
        reasons.append("multiple_question_sentences")
    elif implicit and sum(bool(INTERROGATIVE.search(part)) for part in re.split(r"[，,；;]|以及", question)) > 1:
        reasons.append("parallel_question_clauses")
    if not INTERROGATIVE.search(question):
        reasons.append("missing_explicit_interrogative")
    if implicit and _has_long_copy(
        question,
        [clause["text"] for clause in
         (bundle.clause(article_id) for article_id in chain["required_ids"])],
    ):
        reasons.append("verbatim_clause_copy")
    if chain["category"] in ("implicit_multihop", "broken_chain", "single"):
        first = bundle.clause(chain["required_ids"][0])
        if not _lexical_hit(question, first["text"]):
            reasons.append("first_required_not_lexically_covered")
    if implicit:
        if not _aspect_hit(question, aspect_a):
            reasons.append("first_aspect_not_covered")
        if not _aspect_hit(question, aspect_b):
            reasons.append("second_aspect_not_covered")
        screen = __import__("v2_pipeline.eval.chain_planner", fromlist=["bm25_pseudo_screen"]).bm25_pseudo_screen(
            question, chain["required_ids"], bundle.bm25, top_n=3
        )
        if chain["required_ids"][0] not in screen["top_ids"]:
            reasons.append("first_required_not_in_bm25_top3")
        if screen["pseudo_multihop"]:
            reasons.append("pure_bm25_top3_pseudo_multihop")
    if chain["category"] == "no_answer":
        terms = [term for term in content_terms(question) if len(term) >= 2]
        unknown = [term for term in terms if term not in bundle.bm25.vocabulary]
        if not unknown:
            reasons.append("no_answer_has_no_unknown_domain_term")
    overlap = question_overlap(question, isolation_questions)
    if overlap["similarity"] >= MAX_OVERLAP or overlap["exact"]:
        reasons.append("finetune_or_history_overlap")
    return {
        "accepted": not reasons,
        "reject_reasons": reasons,
        "bridge_words": violations,
        "overlap": overlap,
        "aspect_a": aspect_a,
        "aspect_b": aspect_b,
    }


def generate_formal_questions(
    out_dir: str | Path,
    bundle: DbCorpusBundle,
    candidates: dict,
    model_name: str,
    model_timeout: float = 240.0,
    attempts: int = 3,
    isolation_asset_root: str | None = None,
) -> dict:
    out = Path(out_dir)
    target = require_target_model(model_name, stage="generation")
    candidate_counts = Counter(chain["category"] for chain in candidates["chains"])
    missing = {
        category: {"required": minimum, "actual": candidate_counts[category]}
        for category, minimum in MIN_COUNTS.items()
        if candidate_counts[category] < minimum
    }
    if missing:
        raise FormalGenerationBlocked({
            "code": "FORMAL_CHAIN_COUNT_INSUFFICIENT",
            "missing": missing,
            "multihop_diagnostics": candidates.get("multihop_diagnostics", {}),
        })
    generator = OllamaClient("model_a_generation", model_name, timeout=model_timeout)
    reviewer = OllamaClient("model_b_necessity", model_name, timeout=model_timeout)
    isolation = load_isolation_questions(isolation_asset_root)
    questions = []
    calls: list[ModelCall] = []
    rejections = []
    counts = {"single": 0, "implicit_multihop": 0, "broken_chain": 0, "no_answer": 0}

    for chain in candidates["chains"]:
        category = chain["category"]
        prompt = _build_prompt(chain, bundle)
        accepted = None
        attempt_log = []
        for attempt in range(1, attempts + 1):
            call = generator.generate(
                prompt, format_schema=GENERATION_SCHEMA, max_tokens=260, temperature=0.3
            )
            calls.append(call)
            parsed = call.parsed or parse_json_loose(call.response)
            if call.error or not isinstance(parsed, dict) or not isinstance(parsed.get("question"), str):
                attempt_log.append({"attempt": attempt, "error": call.error or call.invalid_reason or "invalid_json"})
                continue
            question = parsed["question"].strip()
            checks = _check_question(
                question, chain, bundle, isolation["questions"],
                parsed.get("aspect_a", ""), parsed.get("aspect_b", ""),
            )
            attempt_log.append({"attempt": attempt, "question": question, **checks})
            if any(row["question"] == question for row in questions):
                attempt_log.append({"attempt": attempt, "question": question,
                                    "accepted": False, "reject_reasons": ["duplicate_question"]})
                continue
            if checks["accepted"]:
                accepted = (question, parsed, checks)
                break
        if accepted is None:
            rejections.append(
                {"chain_id": chain["chain_id"], "category": category,
                 "reason": "model_a_no_acceptable_question", "attempts": attempt_log}
            )
            continue

        question, parsed, checks = accepted
        necessity = []
        if category == "implicit_multihop":
            left = bundle.clause(chain["required_ids"][0])
            right = bundle.clause(chain["required_ids"][1])
            for clause, other, target_aspect, other_aspect in (
                (left, right, parsed.get("aspect_a", ""), parsed.get("aspect_b", "")),
                (right, left, parsed.get("aspect_b", ""), parsed.get("aspect_a", "")),
            ):
                call = reviewer.generate(
                    _necessity_prompt(question, clause, other, target_aspect, other_aspect),
                    format_schema=NECESSITY_SCHEMA,
                    max_tokens=320,
                )
                calls.append(call)
                parsed_n = call.parsed or parse_json_loose(call.response)
                if call.error or not isinstance(parsed_n, dict) or not isinstance(parsed_n.get("necessary"), bool):
                    rejections.append(
                        {"chain_id": chain["chain_id"], "category": category,
                         "reason": "model_b_invalid_output",
                         "article_id": clause["article_id"],
                         "error": call.error or call.invalid_reason or "invalid_json"}
                    )
                    break
                necessary_value = bool(parsed_n["necessary"])
                evidence = str(parsed_n.get("evidence_quote", "")).strip()
                other_norm = re.sub(r"\s+", "", other["text"])
                evidence_norm = re.sub(r"\s+", "", evidence)
                if not necessary_value and (len(evidence_norm) < 20 or evidence_norm not in other_norm):
                    rejections.append({
                        "chain_id": chain["chain_id"],
                        "category": category,
                        "reason": "model_b_invalid_negative_evidence",
                        "article_id": clause["article_id"],
                        "evidence_quote": evidence,
                    })
                    break
                necessity.append(
                    {
                        "article_id": clause["article_id"],
                        "necessary": necessary_value,
                        "evidence_quote": evidence,
                        "reason": parsed_n.get("reason", ""),
                        "missing_aspect": parsed_n.get("missing_aspect", ""),
                        "backend": "model_b",
                        "model": model_name,
                    }
                )
            if len(necessity) != len(chain["required_ids"]):
                continue
            if not all(item["necessary"] for item in necessity):
                rejections.append(
                    {"chain_id": chain["chain_id"], "category": category,
                     "reason": "model_b_not_necessary", "question": question,
                     "aspect_a": parsed.get("aspect_a", ""), "aspect_b": parsed.get("aspect_b", ""),
                     "necessity": necessity}
                )
                continue

        counts[category] += 1
        questions.append(
            {
                "qid": chain["chain_id"],
                "category": category,
                "split": "eval",
                "question": question,
                "required_ids": chain["required_ids"],
                "allowed_doc_ids": chain["allowed_doc_ids"],
                "allowed_chapters": chain["allowed_chapters"],
                "roles": chain["roles"],
                "pollution_ids": chain.get("pollution_ids", []),
                "provenance": chain["provenance"],
                "external_requirement": chain.get("external_requirement"),
                "expected_no_answer_reason": chain.get("expected_no_answer_reason"),
                "generator_model": model_name,
                "generator_role": "model_a",
                "necessity_model": model_name if category == "implicit_multihop" else None,
                "necessity": necessity,
                "checks": checks,
                "attempts": attempt_log,
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
            }
        )

    identity = build_formal_model_identity(
        model_name,
        generator_model=model_name,
        necessity_model=model_name,
        decision_model=model_name,
        template_fallback_used=False,
    )
    missing = {key: {"required": MIN_COUNTS[key], "actual": counts[key]}
               for key in MIN_COUNTS if counts[key] < MIN_COUNTS[key]}
    if missing:
        raise FormalGenerationBlocked(
            {
                "code": "FORMAL_QUESTION_COUNT_INSUFFICIENT",
                "counts": counts,
                "minimums": MIN_COUNTS,
                "missing": missing,
                "rejections": rejections,
                "model_identity": identity,
            }
        )

    questions_path = out / "formal_questions.jsonl"
    questions_path.parent.mkdir(parents=True, exist_ok=True)
    with open(questions_path, "w", encoding="utf-8") as handle:
        for row in questions:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    calls_path = out / "formal_model_calls.jsonl"
    with open(calls_path, "w", encoding="utf-8") as handle:
        for call in calls:
            handle.write(json.dumps(call.as_log(), ensure_ascii=False) + "\n")
    curation = {
        "schema_version": "sag2-formal-curation-1",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "target_model_status": target,
        "model_identity": identity,
        "counts_by_category": counts,
        "question_count": len(questions),
        "rejections": rejections,
        "template_fallback_used": False,
        "substitute_used": False,
        "questions_sha256": sha256_canonical(questions),
    }
    curation_path = out / "formal_curation.json"
    curation_path.write_text(json.dumps(curation, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "questions": questions,
        "counts": counts,
        "model_identity": identity,
        "target_model_status": target,
        "paths": {"questions": str(questions_path), "model_calls": str(calls_path),
                  "curation": str(curation_path)},
        "curation": curation,
    }
