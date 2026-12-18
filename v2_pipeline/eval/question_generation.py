"""评测数据生成：模型 A 生成口语隐性多跳题，模型 B 做删条必要性校验。

流程（逐链）：
  1. 只把条款文本与角色交给模型 A，不暴露条号/文件名；
  2. 题面硬校验：桥接词禁用、长度、两个要点词覆盖、与微调/历史题隔离；
  3. 纯 BM25 Top-3 硬过滤：两个必需条款都在 Top-3 即判伪多跳并拒收；
  4. 模型 B 对每个必需条款做“删除后是否仍可完整回答”的必要性判定；
  5. 模型不可用或输出不合格时，使用配置内已审定的口语模板，并显式标注
     generator_backend=template_fallback，绝不冒充模型产物。

单条题与无答案题直接使用已审定模板，以节省本地模型调用；多跳题优先模型 A。
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from .chain_planner import (
    aspect_term_coverage,
    bm25_pseudo_screen,
    bridge_word_violations,
    load_chain_config,
    question_overlap,
    validate_chain_config,
)
from .contract import BM25, content_terms, sha256_canonical
from .corpus_source import (
    REPO_ROOT,
    asset_root,
    load_verified_corpus,
    write_corpus_artifacts,
)
from .local_model import (
    InvalidModelOutput,
    ModelCall,
    OllamaClient,
    detect_models,
    parse_json_loose,
    write_model_call_log,
)

EVAL_DIR = Path(__file__).resolve().parent
FIXED_TRAINING_RELATIVE = Path(
    r"fixed_training_validation\data\questions_only.jsonl"
)
ISOLATION_FILES = [
    (REPO_ROOT / "data" / "task_b_dev_questions.jsonl", "dev_questions"),
    (REPO_ROOT / "data" / "task_b_rewrite_candidates.jsonl", "rewrite_candidates"),
    (REPO_ROOT / "data" / "task_b_module_questions.jsonl", "module_questions"),
    (REPO_ROOT / "data" / "task_b_eval30_questions.jsonl", "historical_eval30"),
]

MAX_OVERLAP = 0.5
MIN_QUESTION_CHARS = 12
MAX_QUESTION_CHARS = 160


def load_isolation_questions(explicit_asset_root: str | None = None) -> dict:
    entries = []
    files = list(ISOLATION_FILES)
    files.append((asset_root(explicit_asset_root) / FIXED_TRAINING_RELATIVE, "fixed_training_questions"))
    for path, label in files:
        if not Path(path).exists():
            entries.append({"label": label, "path": str(path), "exists": False, "count": 0})
            continue
        questions = []
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                question = row.get("question")
                if isinstance(question, str) and question.strip():
                    questions.append(question.strip())
        entries.append(
            {
                "label": label,
                "path": str(path),
                "exists": True,
                "count": len(questions),
                "questions": questions,
            }
        )
    all_questions = []
    for entry in entries:
        all_questions.extend(entry.get("questions", []))
    return {"entries": entries, "questions": all_questions, "count": len(all_questions)}


def _model_generation_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "question": {"type": "string"},
            "aspect_a": {"type": "string"},
            "aspect_b": {"type": "string"},
        },
        "required": ["question", "aspect_a", "aspect_b"],
    }


def _necessity_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "necessary": {"type": "boolean"},
            "reason": {"type": "string"},
            "missing_aspect": {"type": "string"},
        },
        "required": ["necessary", "reason"],
    }


def build_model_a_prompt(chain: dict, clauses: list[dict]) -> str:
    lines = [
        "你是规范检索评测题作者。给定两条条文（答题者看不到条号与文件名），写一个中文口语问题，"
        "必须同时需要这两条才能完整回答，缺任一条都不完整。",
        "硬约束：",
        "1. 不得出现任何条号、章节号、文件名或书名号；",
        "2. 不得出现“依据/参照/引用某规定/第X条”等桥接提示；",
        "3. 用现场人员口吻，40-120字，把两个要点自然连在一个问题里；",
        "4. 第二条的术语不要原样照抄；题面不得出现第二条中连续4字以上的原样短语，请换成现场口语；",
        "5. 只输出 JSON：{\"question\":\"...\",\"aspect_a\":\"...\",\"aspect_b\":\"...\"}。",
    ]
    for index, clause in enumerate(clauses):
        label = "第一条" if index == 0 else "第二条"
        lines.append("")
        lines.append("%s（角色：%s）：%s" % (label, clause["role"], clause["text"]))
    return "\n".join(lines)


def build_model_b_prompt(question: str, clause: dict, other: dict) -> str:
    return "\n".join(
        [
            "你是删条必要性审查员。判断：如果证据库删除待删条款，只保留另一条及库内其他条款，"
            "题面的两个要点是否仍能完整回答？",
            "判定标准（严格执行）：",
            "1. 先找出待删条款独有、且题面确实在问的回答内容；",
            "2. 只有当另一条原文明确写出同一内容（同义改写也算）时，才判 necessary=false；",
            "3. 另一条仅主题相近、需要推断、或只覆盖另一个要点时，必须判 necessary=true；",
            "问题：" + question,
            "待删条款：" + clause["text"],
            "另一条：" + other["text"],
            "只输出一行 JSON：{\"necessary\":true/false,\"reason\":\"不超过60字\",\"missing_aspect\":\"...\"}。",
            "不要输出推理过程。",
        ]
    )


def _unique_terms(clause_text: str, other_text: str) -> list[str]:
    other = set(content_terms(other_text))
    terms = [term for term in content_terms(clause_text) if term not in other and len(term) >= 2]
    terms.sort(key=lambda term: (-len(term), term))
    return terms


def rules_necessity(
    question: str,
    clause_text: str,
    other_text: str,
    probes: list[str] | None = None,
) -> dict:
    unique = _unique_terms(clause_text, other_text)
    hits = [term for term in unique if term in question]
    probe_hits = [probe for probe in (probes or []) if probe in question]
    necessary = bool(hits or probe_hits)
    return {
        "necessary": necessary,
        "reason": "题面命中该条独有内容词: %s；审定口语探针: %s"
        % (hits[:6] if hits else "无", probe_hits if probe_hits else "无"),
        "missing_aspect": "" if necessary else "题面未体现该条要点",
        "backend": "rules",
        "unique_terms": unique[:12],
        "hits": hits[:6],
        "probe_hits": probe_hits,
    }


def _check_question(
    question: str,
    chain: dict,
    clauses: list[dict],
    bm25: BM25,
    isolation_questions: list[str],
) -> dict:
    violations = bridge_word_violations(question)
    required_ids = chain["required_ids"]
    probe_map = chain.get("aspect_probes") or {}
    coverage = aspect_term_coverage(
        question,
        [clause["text"] for clause in clauses],
        probes=[probe_map.get(article_id, []) for article_id in required_ids],
    )
    pseudo = (
        bm25_pseudo_screen(question, required_ids, bm25, top_n=3)
        if chain["category"] == "implicit_multihop"
        else {"pseudo_multihop": False, "top_n": 3, "top_ids": [], "required_in_top_n": []}
    )
    first_hop_ok = True
    if chain["category"] == "implicit_multihop" and required_ids:
        first_hop_ok = required_ids[0] in pseudo["top_ids"]
    overlap = question_overlap(question, isolation_questions)
    checks = {
        "length_ok": MIN_QUESTION_CHARS <= len(question) <= MAX_QUESTION_CHARS,
        "bridge_words": violations,
        "coverage": coverage,
        "pseudo_screen": pseudo,
        "first_hop_retrievable": first_hop_ok,
        "overlap": overlap,
    }
    reasons = []
    if not checks["length_ok"]:
        reasons.append("length_out_of_range")
    if violations:
        reasons.append("bridge_word_violation")
    if not coverage["covered_all"]:
        reasons.append("aspect_term_not_covered")
    if chain["category"] == "implicit_multihop" and not first_hop_ok:
        reasons.append("first_hop_required_not_in_bm25_top3")
    if chain["category"] == "implicit_multihop" and pseudo["pseudo_multihop"]:
        reasons.append("pure_bm25_top3_pseudo_multihop")
    if overlap["similarity"] >= MAX_OVERLAP or overlap["exact"]:
        reasons.append("finetune_or_history_overlap")
    checks["accepted"] = not reasons
    checks["reject_reasons"] = reasons
    return checks


def _generate_with_model_a(
    client: OllamaClient,
    chain: dict,
    clauses: list[dict],
    bm25: BM25,
    isolation_questions: list[str],
    attempts: int = 2,
) -> tuple[str | None, list[ModelCall], list[dict]]:
    calls: list[ModelCall] = []
    attempt_log = []
    prompt_base = build_model_a_prompt(chain, clauses)
    for attempt in range(1, attempts + 1):
        prompt = prompt_base
        if attempt > 1 and attempt_log:
            prompt += "\n上一版不合格：" + "; ".join(attempt_log[-1]["reject_reasons"])
        call = client.generate(prompt, format_schema=_model_generation_schema(), max_tokens=220)
        calls.append(call)
        if call.error:
            attempt_log.append({"attempt": attempt, "error": call.error})
            continue
        parsed = call.parsed or parse_json_loose(call.response)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("question"), str):
            call.invalid_reason = call.invalid_reason or "missing_question_field"
            attempt_log.append({"attempt": attempt, "error": call.invalid_reason})
            continue
        question = parsed["question"].strip()
        checks = _check_question(question, chain, clauses, bm25, isolation_questions)
        attempt_log.append(
            {
                "attempt": attempt,
                "question": question,
                "accepted": checks["accepted"],
                "reject_reasons": checks["reject_reasons"],
            }
        )
        if checks["accepted"]:
            call.parsed = parsed
            return question, calls, attempt_log
    return None, calls, attempt_log


def _generate_necessity(
    client: OllamaClient | None,
    question: str,
    clauses: list[dict],
    backend: str,
    probes: dict | None = None,
) -> tuple[list[dict], list[ModelCall]]:
    calls: list[ModelCall] = []
    results = []
    probes = probes or {}
    for index, clause in enumerate(clauses):
        other = clauses[1 - index]
        clause_probes = probes.get(clause["article_id"], [])
        if backend == "ollama" and client is not None:
            prompt = build_model_b_prompt(question, clause, other)
            call = client.generate(prompt, format_schema=_necessity_schema(), max_tokens=320)
            calls.append(call)
            parsed = call.parsed or parse_json_loose(call.response)
            if (
                call.error
                or not isinstance(parsed, dict)
                or not isinstance(parsed.get("necessary"), bool)
            ):
                fallback = rules_necessity(
                    question, clause["text"], other["text"], clause_probes
                )
                fallback["backend"] = "rules_after_model_failure"
                fallback["model_error"] = call.error or call.invalid_reason or "invalid_json"
                results.append(
                    {"article_id": clause["article_id"], "role": clause["role"], **fallback}
                )
                continue
            results.append(
                {
                    "article_id": clause["article_id"],
                    "role": clause["role"],
                    "necessary": parsed["necessary"],
                    "reason": parsed.get("reason", ""),
                    "missing_aspect": parsed.get("missing_aspect", ""),
                    "backend": "model_b",
                    "model": client.model,
                    "elapsed_ms": round(call.elapsed_ms, 2),
                }
            )
        else:
            result = rules_necessity(
                question, clause["text"], other["text"], clause_probes
            )
            results.append({"article_id": clause["article_id"], "role": clause["role"], **result})
    return results, calls


def generate_eval_set(
    out_dir: str | Path,
    backend: str = "template",
    explicit_asset_root: str | None = None,
    max_multihop: int | None = None,
    model_timeout: float = 240.0,
) -> dict:
    """生成评测集；backend=template 仅用审定模板，backend=ollama 优先模型 A/B。"""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    corpus_result = write_corpus_artifacts(out / "corpus", explicit_asset_root)
    bundle = corpus_result["bundle"]
    links = corpus_result["links"]
    config = load_chain_config()
    validated = validate_chain_config(config, bundle, links)
    bm25 = BM25(bundle.clauses)
    isolation = load_isolation_questions(explicit_asset_root)

    model_status = detect_models()
    use_model = backend == "ollama" and model_status.get("reachable") and model_status.get("substitute_model")
    model_client = (
        OllamaClient("model_a_generation", model_status["substitute_model"], timeout=model_timeout)
        if use_model
        else None
    )
    model_client_b = (
        OllamaClient("model_b_necessity", model_status["substitute_model"], timeout=model_timeout)
        if use_model
        else None
    )

    questions: list[dict] = []
    generation_log: list[dict] = []
    model_calls: list[ModelCall] = []
    rejections: list[dict] = []
    counts = {"single": 0, "implicit_multihop": 0, "broken_chain": 0, "no_answer": 0}

    for item in validated["chains"]:
        chain = item["chain"]
        category = chain["category"]
        clauses = item["clauses"]
        template = item["template_question"]
        entry = {
            "chain_id": chain["chain_id"],
            "category": category,
            "split": "eval",
            "template": template,
            "required_ids": chain["required_ids"],
            "allowed_doc_ids": chain["allowed_doc_ids"],
            "focal_object": chain.get("focal_object", ""),
            "pollution_ids": chain.get("pollution_ids", []),
            "provenance": chain.get("provenance", {}),
            "template_check": _check_question(template, chain, clauses, bm25, isolation["questions"])
            if category in ("single", "implicit_multihop", "broken_chain")
            else {"accepted": True, "reject_reasons": []},
        }
        generator_backend = "template_fallback"
        question = template
        model_attempts: list[dict] = []

        should_use_model = (
            use_model
            and category in ("implicit_multihop", "broken_chain")
            and (max_multihop is None or counts["implicit_multihop"] < max_multihop)
        )
        if should_use_model and category in ("implicit_multihop",):
            question_model, calls, attempts = _generate_with_model_a(
                model_client, chain, clauses, bm25, isolation["questions"]
            )
            model_calls.extend(calls)
            model_attempts = attempts
            if question_model:
                question = question_model
                generator_backend = "model_a"
            else:
                entry["model_a_failure"] = attempts
        elif should_use_model and category == "broken_chain":
            entry["model_a_skipped"] = "broken_chain uses audited template to avoid inventing external content"

        # 模板也必须通过硬校验；若模板本身伪多跳/桥接，则拒收该链。
        template_check = entry["template_check"]
        if category in ("single", "implicit_multihop", "broken_chain") and not template_check["accepted"]:
            rejections.append(
                {
                    "chain_id": chain["chain_id"],
                    "category": category,
                    "reason": "template_failed_checks",
                    "reject_reasons": template_check["reject_reasons"],
                }
            )
            generation_log.append(
                {
                    "chain_id": chain["chain_id"],
                    "question": None,
                    "generator_backend": generator_backend,
                    "rejected": True,
                    "checks": template_check,
                }
            )
            continue

        checks = _check_question(question, chain, clauses, bm25, isolation["questions"])
        if not checks["accepted"]:
            rejections.append(
                {
                    "chain_id": chain["chain_id"],
                    "category": category,
                    "reason": "final_question_failed_checks",
                    "reject_reasons": checks["reject_reasons"],
                }
            )
            continue

        necessity = []
        if category == "implicit_multihop":
            necessity, necessity_calls = _generate_necessity(
                model_client_b,
                question,
                clauses,
                "ollama" if use_model else "rules",
                probes=chain.get("aspect_probes") or {},
            )
            model_calls.extend(necessity_calls)
            if not all(item_["necessary"] for item_ in necessity):
                rejections.append(
                    {
                        "chain_id": chain["chain_id"],
                        "category": category,
                        "reason": "necessity_check_failed",
                        "necessity": necessity,
                    }
                )
                generation_log.append(
                    {
                        "chain_id": chain["chain_id"],
                        "question": question,
                        "generator_backend": generator_backend,
                        "rejected": True,
                        "necessity": necessity,
                    }
                )
                continue

        qid = chain["chain_id"]
        counts[category] += 1
        row = {
            "qid": qid,
            "chain_id": chain["chain_id"],
            "category": category,
            "split": "eval",
            "question": question,
            "required_ids": chain["required_ids"],
            "roles": chain.get("roles", {}),
            "allowed_doc_ids": chain["allowed_doc_ids"],
            "focal_object": chain.get("focal_object", ""),
            "pollution_ids": chain.get("pollution_ids", []),
            "provenance": chain.get("provenance", {}),
            "external_requirement": chain.get("external_requirement"),
            "expected_no_answer_reason": chain.get("expected_no_answer_reason"),
            "generator_backend": generator_backend,
            "model_a": {
                "model": model_client.model if generator_backend == "model_a" and model_client else None,
                "status": generator_backend,
                "actual_model_used": generator_backend == "model_a",
            },
            "model_b_necessity": necessity,
            "checks": checks,
            "template_used": template if generator_backend != "model_a" else None,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        questions.append(row)
        generation_log.append(
            {
                "chain_id": chain["chain_id"],
                "qid": qid,
                "question": question,
                "generator_backend": generator_backend,
                "checks": checks,
                "necessity": necessity,
                "model_attempts": model_attempts,
                "rejected": False,
            }
        )

    questions_path = out / "questions" / "eval_questions.jsonl"
    questions_path.parent.mkdir(parents=True, exist_ok=True)
    with open(questions_path, "w", encoding="utf-8") as handle:
        for row in questions:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")

    generation_log_path = out / "questions" / "generation_log.jsonl"
    with open(generation_log_path, "w", encoding="utf-8") as handle:
        for row in generation_log:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")

    model_log_path = out / "questions" / "model_calls.jsonl"
    write_model_call_log(model_log_path, model_calls)

    curation = {
        "schema_version": "sag2-eval-curation-1",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "backend_requested": backend,
        "model_status": model_status,
        "model_status_note": "raw detector output; actual role usage is in model_identity_separated",
        "models_used": {
            "generation": model_client.model if model_client else None,
            "necessity": model_client_b.model if model_client_b else None,
            "pinned_target": "qwen2.5:1.5b-instruct",
            "note": (
                "pinned model unavailable; substitute local Ollama model used"
                if use_model and not model_status.get("pinned_available")
                else "no model used"
                if not use_model
                else "pinned model used"
            ),
        },
        "model_identity_separated": {
            "requested_generator": "qwen2.5:1.5b-instruct",
            "requested_necessity": "qwen2.5:1.5b-instruct",
            "actual_generator_model": model_client.model if use_model else None,
            "actual_necessity_model": model_client_b.model if use_model else None,
            "pinned_available": bool(model_status.get("pinned_available")),
            "substitute_used": bool(use_model and not model_status.get("pinned_available")),
            "template_fallback_used": any(
                row["generator_backend"] == "template_fallback" for row in questions
            ),
            "model_a_questions": sum(
                1 for row in questions if row["generator_backend"] == "model_a"
            ),
            "model_b_necessity_rows": sum(
                1
                for row in questions
                for item in row.get("model_b_necessity", [])
                if item.get("backend") == "model_b"
            ),
            "formal_eligible": False,
            "formal_ineligible_reason": (
                "legacy generator path is for device/fixture; formal run must use "
                "formal_generation with pinned qwen2.5:1.5b-instruct and no fallback"
            ),
        },
        "question_count": len(questions),
        "counts_by_category": counts,
        "rejections": rejections,
        "isolation": {
            "sources": [
                {key: value for key, value in entry.items() if key != "questions"}
                for entry in isolation["entries"]
            ],
            "total_questions": isolation["count"],
            "max_similarity_threshold": MAX_OVERLAP,
        },
        "template_questions_accepted": sum(
            1 for row in questions if row["generator_backend"] == "template_fallback"
        ),
        "model_generated_questions": sum(
            1 for row in questions if row["generator_backend"] == "model_a"
        ),
        "questions_sha256": sha256_canonical(questions),
    }
    curation_path = out / "questions" / "curation.json"
    with open(curation_path, "w", encoding="utf-8") as handle:
        json.dump(curation, handle, ensure_ascii=False, indent=2)

    corpus_result["generation"] = {
        "questions_path": str(questions_path),
        "generation_log_path": str(generation_log_path),
        "model_calls_path": str(model_log_path),
        "curation_path": str(curation_path),
        "counts": counts,
        "questions": questions,
        "curation": curation,
    }
    return corpus_result