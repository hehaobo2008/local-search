"""PC 消融入口：生成 → 冻结 → 五管线运行 → 评分 → 报告。

示例（规则装置验证，不依赖模型）：
  python -m v2_pipeline.eval.run_pc_ablation --generate --generator-backend template --decision-backend rules

示例（本地 Ollama 替代模型；指定模型缺失时会据实标注）：
  python -m v2_pipeline.eval.run_pc_ablation --generate --generator-backend ollama --decision-backend ollama --max-multihop 6

冻结顺序：任何管线运行之前必须写 frozen_eval_manifest.json；运行前再次校验，
哈希不一致立即拒绝执行。
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .contract import sha256_canonical, sha256_file, tokenizer_fingerprint
from .corpus_source import load_verified_corpus
from .freeze_eval import freeze_eval_set, verify_frozen_manifest
from .local_model import OllamaClient, detect_models
from .pipelines import PIPELINES, PipelineRunner
from .question_generation import generate_eval_set
from .retrieval import PcRetriever
from .scoring import aggregate, evaluate_question

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parents[1]

PIPELINE_CONFIG = {
    "top_k": 10,
    "rrf_pool": 50,
    "rrf_k": 60,
    "bm25": {"k1": 1.2, "b": 0.75},
    "group_max_items": 3,
    "hop2_max_items": 2,
    "snippet_chars": 160,
    "generation": {
        "model_a": "qwen2.5:1.5b-instruct",
        "model_b": "qwen2.5:1.5b-instruct",
        "bridge_word_ban": True,
        "pseudo_multihop_filter": "pure_bm25_top3_all_required",
        "necessity_check": "delete_clause_must_break_completeness",
        "template_fallback": True,
    },
    "decisions": {
        "model": "qwen2.5:1.5b-instruct",
        "rules_support_floor": 0.34,
        "top1_hop_floor": 0.5,
        "max_hops": 2,
    },
    "isolation": {"char_3gram_jaccard_max": 0.5},
}


def _git(*args: str) -> str:
    try:
        return subprocess.check_output(
            ["git", *args], cwd=str(REPO_ROOT), text=True, stderr=subprocess.DEVNULL
        ).strip()
    except Exception as exc:
        return "unavailable: %s" % exc


def _code_fingerprint() -> dict:
    files = sorted(EVAL_DIR.glob("*.py")) + sorted((EVAL_DIR / "config").glob("*.json"))
    return {
        str(path.relative_to(EVAL_DIR)).replace("\\", "/"): sha256_file(path)
        for path in files
    }


def _environment() -> dict:
    versions = {}
    for module in ("numpy", "onnxruntime"):
        try:
            versions[module] = __import__(module).__version__
        except Exception:
            versions[module] = "unavailable"
    return {
        "python": sys.version,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "packages": versions,
    }


def _load_questions(path: Path) -> list[dict]:
    rows = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _summary_markdown(report: dict) -> str:
    metrics = report["metrics"]
    lines = [
        "# LS v2 Phase 1 · 02-eval PC 消融",
        "",
        "- 生成时间（UTC）：%s" % report["generated_at_utc"],
        "- 基线提交：`%s`；分支：`%s`" % (report["git"]["head"], report["git"]["branch"]),
        "- 冻结清单 SHA-256：`%s`" % report["frozen_manifest_sha256"],
        "- 语料 SHA-256：`%s`" % report["fingerprints"]["corpus"]["corpus_sha256"],
        "- 分词契约 SHA-256：`%s`" % report["fingerprints"]["tokenizer"]["spec_sha256"],
        "",
        "## 模型与后端合规状态",
        "",
        "```json",
        json.dumps(report["model_status"], ensure_ascii=False, indent=2),
        "```",
        "",
        "## 指标",
        "",
        "| 管线 | 首组链完整率（可答全量） | 首组污染率（全部） | 二跳池外净增益率 | 缺证诚实率 | 无答案诚实率 | schema 非法 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for pipeline in PIPELINES:
        row = metrics["per_pipeline"][pipeline]
        lines.append(
            "| %s | %s | %s | %s | %s | %s | %d |"
            % (
                pipeline,
                _fmt(row["first_group_chain_completeness"]["scope_all_answerable"]["value"]),
                _fmt(row["first_group_pollution_rate"]["scope_all_questions"]["value"]),
                _fmt(row["hop2_out_of_pool_net_gain"]["net_gain_rate"]),
                _fmt(row["missing_evidence_honesty_rate"]["value"]),
                _fmt(row["no_answer_honesty_rate"]["value"]),
                row["schema_invalid_count"],
            )
        )
    lines.extend(
        [
            "",
            "口径：首组链完整率分母为单条题+隐性多跳题；首组污染率分母为全部题（无答案题一旦出证据即污染）；"
            "二跳净增益仅统计隐性多跳题，二跳把原 Top-10 外第二必需条款带入首组记 +1，二跳引入污染记 -1。",
            "",
            "## 逐题首组结果",
            "",
            "| 管线 | qid | 类别 | mode | 首组条款 | 完整 | 污染 | 缺证诚实 | 无答案诚实 |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
    )
    for row in report["per_question"]:
        lines.append(
            "| %s | %s | %s | %s | %s | %s | %s | %s | %s |"
            % (
                row["pipeline"],
                row["qid"],
                row["category"],
                row["mode"],
                ", ".join(row["first_group_ids"]) or "—",
                "是" if row["chain_complete"] else "否",
                "是" if row["polluted"] else "否",
                "是" if row["missing_evidence_honest"] else "否",
                "是" if row["no_answer_honest"] else "否",
            )
        )
    lines.extend(["", "## 必须保留的限制", ""])
    for caveat in report["caveats"]:
        lines.append("- " + caveat)
    lines.append("")
    lines.append("逐题完整结构与决策诊断见同目录 `per_question_results.jsonl`；模型调用见 `model_calls.jsonl`。")
    return "\n".join(lines)


def _fmt(value) -> str:
    if value is None:
        return "n/a"
    return "%.4f" % value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LS v2 Phase 1 PC ablation")
    parser.add_argument("--generate", action="store_true", help="重新生成评测集")
    parser.add_argument("--refreeze", action="store_true", help="显式重写冻结清单")
    parser.add_argument(
        "--generator-backend", choices=["template", "ollama"], default="template"
    )
    parser.add_argument(
        "--decision-backend", choices=["rules", "ollama"], default="rules"
    )
    parser.add_argument("--max-multihop", type=int, default=6)
    parser.add_argument("--max-questions", type=int, default=None)
    parser.add_argument("--model-timeout", type=float, default=240.0)
    parser.add_argument("--asset-root", default=None)
    parser.add_argument("--bge-model-dir", default=None)
    parser.add_argument("--no-dense", action="store_true")
    parser.add_argument("--out-dir", default=str(EVAL_DIR / "artifacts"))
    parser.add_argument("--report-dir", default=str(EVAL_DIR / "reports"))
    parser.add_argument(
        "--pipelines",
        default=",".join(PIPELINES),
        help="逗号分隔，默认全部五条",
    )
    args = parser.parse_args(argv)

    artifacts = Path(args.out_dir)
    reports = Path(args.report_dir)
    reports.mkdir(parents=True, exist_ok=True)
    manifest_path = reports / "frozen_eval_manifest.json"
    started = time.time()
    started_utc = datetime.now(timezone.utc).isoformat()
    run_log_path = reports / "run_log.jsonl"
    log_handle = open(run_log_path, "w", encoding="utf-8")

    def log(event: str, **payload) -> None:
        row = {
            "ts_utc": datetime.now(timezone.utc).isoformat(),
            "event": event,
            **payload,
        }
        log_handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        log_handle.flush()

    exit_code = 0
    try:
        log("start", argv=sys.argv[1:], artifacts=str(artifacts), reports=str(reports))
        if args.generate and manifest_path.exists() and not args.refreeze:
            raise RuntimeError(
                "评测集已冻结；如需重新生成必须显式 --refreeze，且需记录原因"
            )
        model_status = detect_models()
        log("model_status", status=model_status)
        if args.generate:
            generated = generate_eval_set(
                artifacts,
                backend=args.generator_backend,
                explicit_asset_root=args.asset_root,
                max_multihop=args.max_multihop,
                model_timeout=args.model_timeout,
            )
            model_status = generated["curation"]["model_status"]
            log(
                "generated",
                counts=generated["generation"]["counts"],
                questions_sha256=generated["generation"]["curation"]["questions_sha256"],
            )
        pipeline_config = dict(PIPELINE_CONFIG)
        pipeline_config["run"] = {
            "generator_backend": args.generator_backend,
            "decision_backend": args.decision_backend,
            "max_multihop": args.max_multihop,
            "top_n_screen": 3,
            "max_questions": args.max_questions,
        }
        if args.refreeze or not manifest_path.exists():
            manifest = freeze_eval_set(
                artifacts,
                manifest_path,
                pipeline_config,
                asset_root=args.asset_root,
                model_status=model_status,
            )
            log("frozen", freeze_sha256=manifest["freeze_sha256"])
        manifest = verify_frozen_manifest(manifest_path)
        log("freeze_verified", freeze_sha256=manifest["freeze_sha256"])

        questions = _load_questions(Path(manifest["questions"]["file"]))
        if args.max_questions:
            questions = questions[: args.max_questions]
        bundle = load_verified_corpus(args.asset_root)
        retriever = PcRetriever(
            bundle,
            artifacts,
            bge_model_dir=args.bge_model_dir,
            enable_dense=not args.no_dense,
        )
        log("retriever_ready", fingerprint=retriever.fingerprint())

        decision_client = None
        if args.decision_backend == "ollama":
            if not model_status.get("reachable") or not model_status.get("substitute_model"):
                raise RuntimeError("Ollama 不可用，无法执行决策模型后端")
            decision_client = OllamaClient(
                "sag2_decision", model_status["substitute_model"], timeout=args.model_timeout
            )
        external_refs = json.loads(
            (artifacts / "corpus" / "external_refs.json").read_text(encoding="utf-8")
        )
        links = [
            json.loads(line)
            for line in (artifacts / "corpus" / "links.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        runner = PipelineRunner(
            retriever,
            links,
            external_refs,
            decision_backend=args.decision_backend,
            decision_client=decision_client,
        )
        pipelines = [name.strip() for name in args.pipelines.split(",") if name.strip()]
        unknown = [name for name in pipelines if name not in PIPELINES]
        if unknown:
            raise RuntimeError("unknown pipelines: %s" % unknown)

        per_question_path = reports / "per_question_results.jsonl"
        model_calls_path = reports / "model_calls.jsonl"
        scores = []
        model_call_count = 0
        invalid_decision_count = 0
        with open(per_question_path, "w", encoding="utf-8") as per_handle, open(
            model_calls_path, "w", encoding="utf-8"
        ) as call_handle:
            for pipeline in pipelines:
                log("pipeline_start", pipeline=pipeline)
                for row in questions:
                    output = runner.answer(pipeline, row["question"])
                    scoring_row = dict(row)
                    scoring_row["_hop1_top10"] = output["diagnostics"].get("hop1_top10", [])
                    evaluated = evaluate_question(
                        scoring_row,
                        output["result"],
                        pipeline,
                        set(bundle.by_id),
                    )
                    evaluated["diagnostics"] = output["diagnostics"]
                    evaluated["timings_ms"] = output["timings"]
                    scores.append(evaluated)
                    per_handle.write(
                        json.dumps(evaluated, ensure_ascii=False, sort_keys=True) + "\n"
                    )
                    for call in output.get("model_calls", []):
                        call_handle.write(
                            json.dumps(call.as_log(), ensure_ascii=False) + "\n"
                        )
                        model_call_count += 1
                    decision = output["diagnostics"].get("decision") or {}
                    if decision.get("_reason") == "invalid_model_decision":
                        invalid_decision_count += 1
                    log(
                        "question_done",
                        pipeline=pipeline,
                        qid=row["qid"],
                        mode=output["result"].get("mode"),
                        first_ids=evaluated["first_group_ids"],
                        complete=evaluated["chain_complete"],
                        polluted=evaluated["polluted"],
                        total_to_cards_ms=output["timings"].get("total_to_cards"),
                    )

        metrics_by_pipeline = {}
        for pipeline in pipelines:
            metrics_by_pipeline[pipeline] = aggregate(
                [row for row in scores if row["pipeline"] == pipeline]
            )
        all_schema_valid = all(row["schema_valid"] for row in scores)
        if not all_schema_valid:
            exit_code = 2

        corpus_fingerprint = json.loads(
            (artifacts / "corpus" / "corpus_fingerprint.json").read_text(encoding="utf-8")
        )
        report = {
            "schema_version": "sag2-eval-pc-ablation-1",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "started_at_utc": started_utc,
            "elapsed_seconds": round(time.time() - started, 3),
            "git": {
                "head": _git("rev-parse", "HEAD"),
                "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
                "dirty": bool(_git("status", "--porcelain=v1")),
            },
            "pipeline_config": pipeline_config,
            "frozen_manifest_sha256": manifest["freeze_sha256"],
            "frozen_manifest": str(manifest_path),
            "fingerprints": {
                "corpus": corpus_fingerprint["corpus"],
                "corpus_artifacts": corpus_fingerprint["artifact_sha256"],
                "tokenizer": tokenizer_fingerprint(),
                "code": _code_fingerprint(),
                "environment": _environment(),
                "retriever": retriever.fingerprint(),
            },
            "model_status": model_status,
            "metrics": {
                "per_pipeline": metrics_by_pipeline,
                "per_question_count": len(scores),
                "model_call_count": model_call_count,
                "invalid_model_decision_count": invalid_decision_count,
            },
            "per_question": scores,
            "caveats": [],
        }
        if not model_status.get("pinned_available"):
            report["caveats"].append(
                "指定 Qwen2.5-1.5B-Instruct 未就位；若使用了 model_status.substitute_model，"
                "该结果仅为本地替代模型测量，不得写成指定模型结果。"
            )
        if args.generator_backend == "template" or not any(
            row.get("generator_backend") == "model_a" for row in questions
        ):
            report["caveats"].append(
                "评测题使用配置内已审定口语模板生成，属于可复现装置；不是模型 A 生成测量。"
            )
        if args.decision_backend == "rules":
            report["caveats"].append(
                "SAG2 决策使用确定性规则后端，不是 Qwen2.5-1.5B-Instruct 本地模型测量；"
                "仅用于管线、冻结与评分装置验证。"
            )
        if invalid_decision_count:
            report["caveats"].append(
                "存在 %d 次模型决策 JSON 非法；按 NO_SUPPORT 记录，未做静默修补。"
                % invalid_decision_count
            )
        if retriever.dense is None:
            report["caveats"].append(
                "BGE 稠密模型不可用，RRF 实际退化为 BM25-only；见 fingerprints.retriever.dense。"
            )

        results_path = reports / "pc_ablation_results.json"
        results_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        summary_path = reports / "pc_ablation_summary.md"
        summary_path.write_text(_summary_markdown(report), encoding="utf-8")
        log(
            "finished",
            exit_code=exit_code,
            results=str(results_path),
            summary=str(summary_path),
        )
        print(json.dumps({
            "exit_code": exit_code,
            "frozen_manifest_sha256": manifest["freeze_sha256"],
            "metrics": metrics_by_pipeline,
            "results": str(results_path),
            "summary": str(summary_path),
        }, ensure_ascii=False, indent=2))
    except Exception as exc:
        exit_code = 2
        log("fatal", error="%s: %s" % (type(exc).__name__, exc))
        print("ERROR %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
    finally:
        log_handle.close()
    return exit_code


if __name__ == "__main__":
    sys.exit(main())