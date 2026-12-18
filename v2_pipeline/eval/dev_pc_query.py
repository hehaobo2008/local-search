"""Local query entry for the clause library and individual manuals."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .db_corpus import load_db_bundle
from .dev_definition_bridge_probe import predict_definition_bridge
from .dev_manual_corpus import load_manual_retriever
from .dev_manual_qa import answer_manual
from .dev_qualification_age_probe import (
    load_qualification_profiles,
    predict_qualification_age,
)
from .dev_structured_bridge_probe import predict_stage_chain
from .formal_retrieval import DbRetriever
from .local_model import OllamaClient, detect_models


MANUAL_DEFAULT_MODEL = "qwen2.5:7b"
STATUS_TEXT = {
    "COMPLETE": "已找到完整依据",
    "PARTIAL": "依据不足",
    "UNHANDLED": "请查阅候选条文",
    "ERROR": "查询失败",
}
REASON_TEXT = {
    "scope_missing": "题面缺少判断适用范围的条件。",
    "scope_excluded": "题面包含排除条件或不确定的前提。",
    "category_ambiguous": "题面符合多个类别，仍需确认具体情形。",
    "category_unresolved": "现有描述还不足以判断类别。",
    "same_version_rule_unresolved": "尚未找到同一版本中可核对的后续条文。",
    "no_grounded_answer": "目前找不到能直接回答的原文。",
    "support_unverified": "找到了一些相关内容，依据还不完整。",
    "support_conflict": "找到互相冲突的条文，需要先核对适用规则。",
}


def _timing(start: float) -> float:
    return round((time.perf_counter() - start) * 1000.0, 3)


def _clause_evidence(retriever, article_id: str, quote: str) -> dict:
    clause = retriever.bundle.clause(article_id)
    return {
        "article_id": article_id,
        "article_no": clause.get("article_no"),
        "page": clause.get("pdf_page_start"),
        "quote": quote,
        "doc_id": clause.get("doc_id"),
        "doc_title": clause.get("doc_title"),
        "version_id": clause.get("version_id"),
    }


def _candidates(retriever, first: list[dict], limit: int = 10) -> list[dict]:
    rows = []
    for index, hit in enumerate(first[:limit], start=1):
        clause = retriever.bundle.clause(hit["article_id"])
        rows.append(
            {
                "candidate": True,
                "rank": hit.get("rank", index),
                "article_id": clause.get("article_id"),
                "article_no": clause.get("article_no"),
                "page": clause.get("pdf_page_start"),
                "chapter": clause.get("chapter"),
                "doc_title": clause.get("doc_title"),
                "snippet": " ".join(clause["text"].split())[:150],
            }
        )
    return rows


def _query_once(question: str, retriever, profiles: list[dict] | None) -> dict:
    timings = {}
    start = time.perf_counter()
    first = retriever.ranking_rrf(question, top_k=10)
    timings["first_hop"] = _timing(start)

    start = time.perf_counter()
    prediction = predict_stage_chain(question, retriever, first)
    timings["stage"] = _timing(start)

    timings["definition"] = 0.0
    if prediction["status"] == "UNHANDLED":
        start = time.perf_counter()
        definition = predict_definition_bridge(question, retriever, first, None)
        timings["definition"] = _timing(start)
        if definition["status"] != "UNHANDLED":
            prediction = definition

    timings["qualification"] = 0.0
    if prediction["status"] == "UNHANDLED" and profiles:
        start = time.perf_counter()
        qualification = predict_qualification_age(question, retriever, first, profiles)
        timings["qualification"] = _timing(start)
        if qualification["status"] != "UNHANDLED":
            prediction = qualification

    timings["total"] = round(sum(timings.values()), 3)
    output = {
        "question": question,
        "status": prediction.get("status"),
        "reason": prediction.get("reason", ""),
        "bridge": prediction.get("bridge", ""),
        "bridge_query": prediction.get("bridge_query", ""),
        "outside_first_hop": prediction.get("outside_first_hop", False),
        "age_min": prediction.get("age_min"),
        "age_max": prediction.get("age_max"),
        "exception_applied": prediction.get("exception_applied", False),
        "timings_ms": timings,
    }
    if prediction.get("status") == "COMPLETE":
        output["answer"] = prediction.get("answer", "")
        evidence = []
        premise = prediction.get("premise")
        if premise:
            evidence.append(_clause_evidence(retriever, premise["article_id"], premise.get("quote", "")))
        rule = prediction.get("rule")
        if rule:
            evidence.append(_clause_evidence(retriever, rule["article_id"], rule.get("quote", "")))
        output["evidence"] = evidence
    else:
        output["answer"] = ""
        output["evidence"] = []
        output["candidates"] = _candidates(retriever, first)
    return output


def _process_question(question: str, retriever, profiles: list[dict] | None, manual_client=None) -> dict:
    try:
        if manual_client is not None:
            start = time.perf_counter()
            result = answer_manual(question, retriever, manual_client)
            result["question"] = question
            result["model"] = manual_client.model
            result["timings_ms"] = {"first_hop": result.pop("retrieval_ms"), "total": _timing(start)}
            if result["status"] != "COMPLETE":
                result["candidates"] = _candidates(
                    retriever, [{"article_id": key} for key in result["considered_ids"]]
                )
            return result
        return _query_once(question, retriever, profiles)
    except Exception as exc:  # per-request failure must not kill stdin loop
        return {
            "question": question,
            "status": "ERROR",
            "reason": "request_failed",
            "error": str(exc),
        }


def _render_text(result: dict) -> str:
    lines = [
        f"问题　{result['question']}",
        f"状态　{STATUS_TEXT[result['status']]}",
    ]
    if result.get("answer"):
        lines.append(f"结论　{result['answer']}")
    if reason := REASON_TEXT.get(result.get("reason")):
        lines.append(reason)
    if result.get("error"):
        lines.append(result["error"])
    for item in result.get("evidence") or []:
        page = f" · 第 {item['page']} 页" if item.get("page") and item["page"] > 0 else ""
        if item.get("line_start"):
            page = f" · 第 {item['line_start']} 行起"
        title = item.get("doc_title") or item["doc_id"]
        lines.extend([f"原文依据　{title} {item['article_no']}{page}", item["quote"]])
    if timings := result.get("timings_ms"):
        lines.append(f"用时　总计 {timings['total']:.1f} ms，首轮检索 {timings['first_hop']:.1f} ms")
    candidates = result.get("candidates") or []
    if candidates:
        lines.append("可查阅的候选条文")
        for item in candidates:
            title = item.get("doc_title") or item["article_id"]
            lines.append(f"  {item['rank']}. {title} {item['article_no']}　{item['snippet']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--builder-artifacts")
    sources.add_argument("--manual", type=Path, help="Run the local model on one UTF-8 text or Markdown manual")
    parser.add_argument("--qa-model", help=f"Installed local Ollama model for --manual (default: {MANUAL_DEFAULT_MODEL})")
    parser.add_argument("--qualification-profile", type=Path)
    parser.add_argument("--query")
    parser.add_argument("--text", action="store_true")
    args = parser.parse_args(argv)
    if args.query is not None and not args.query.strip():
        parser.error("--query must contain a question")
    if args.qa_model is not None and args.manual is None:
        parser.error("--qa-model requires --manual")
    if args.manual is not None and args.qualification_profile is not None:
        parser.error("--manual cannot be combined with --qualification-profile")
    profiles = None
    if args.qualification_profile is not None:
        try:
            profiles = load_qualification_profiles(args.qualification_profile)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    manual_client = None
    try:
        if args.manual is not None:
            model = args.qa_model or MANUAL_DEFAULT_MODEL
            status = detect_models()
            if not status["local_only"] or not status["reachable"]:
                raise ValueError(status["error"] or "local Ollama is unavailable")
            if not any(item["name"] == model and item["digest"] for item in status["models"]):
                raise ValueError(f"local model is not installed: {model}")
            retriever = load_manual_retriever(args.manual)
            manual_client = OllamaClient("manual_qa", model, timeout=60, num_ctx=4096)
        else:
            retriever = DbRetriever(load_db_bundle(args.builder_artifacts))
    except Exception as exc:
        print("failed to initialize query: %s" % exc, file=sys.stderr)
        return 2

    questions = [args.query.strip()] if args.query is not None else (line.strip() for line in sys.stdin)
    for question in questions:
        if not question:
            continue
        result = _process_question(question, retriever, profiles, manual_client)
        if args.text:
            print(_render_text(result), end="\n\n", flush=True)
        else:
            print(json.dumps(result, ensure_ascii=False), flush=True)
        if args.query is not None and result["status"] == "ERROR":
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
