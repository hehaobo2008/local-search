"""正式 PC 消融入口（01-builder 真实库 → 严格造数 → 冻结 → 四路评测）。

用法：
  # 只做库/向量/词流/链候选核验（不需要 Qwen2.5）
  python -m v2_pipeline.eval.run_formal_ablation --verify-only

  # 正式造数 + 冻结 + 四路消融（必须 qwen2.5:1.5b-instruct）
  python -m v2_pipeline.eval.run_formal_ablation --generate

正式指标禁止：
  * 模板回退题面；
  * 替代模型生成/裁决；
  * 非 qwen2.5:1.5b-instruct 的决策模型。
任何缺失都以结构化 blocker 退出，不写正式指标。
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

from .contract import sha256_file, sha256_canonical, tokenizer_fingerprint
from .db_corpus import (
    DEFAULT_BUILDER_ARTIFACTS,
    BuilderVerificationError,
    load_db_bundle,
    verify_builder_artifacts,
    write_db_corpus_artifacts,
)
from .formal_chains import build_chain_candidates
from .formal_freeze import (
    FormalFreezeError,
    freeze_formal_set,
    verify_formal_manifest,
)
from .formal_generation import (
    FormalGenerationBlocked,
    MIN_COUNTS,
    generate_formal_questions,
)
from .formal_model import (
    TargetModelUnavailable,
    build_formal_model_identity,
    require_target_model,
    target_model_status,
)
from .formal_retrieval import DbRetriever, FormalRetrievalError
from .local_model import OllamaClient, PINNED_MODEL
from .pipelines import PipelineRunner
from .scoring import aggregate, evaluate_question

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parents[1]
FORMAL_ROUTES = ("single_rrf", "group_same_pool", "group_plus_sag2", "sag2_local_original")

FORMAL_PIPELINE_CONFIG = {
    "top_k": 10,
    "rrf_pool": 50,
    "rrf_k": 60,
    "bm25": {"k1": 1.2, "b": 0.75, "token_source": "clauses_fts.tokens"},
    "group_max_items": 3,
    "hop2_max_items": 2,
    "snippet_chars": 160,
    "routes": list(FORMAL_ROUTES),
    "model": PINNED_MODEL,
    "generation": {"model_a": PINNED_MODEL, "model_b": PINNED_MODEL},
    "decisions": {"model": PINNED_MODEL, "max_hops": 2},
}


def _git(*args: str) -> str:
    try:
        return subprocess.check_output(
            ["git", *args], cwd=str(REPO_ROOT), text=True, stderr=subprocess.DEVNULL
        ).strip()
    except Exception as exc:
        return "unavailable: %s" % exc


def _environment() -> dict:
    versions = {}
    for module in ("numpy", "onnxruntime"):
        try:
            versions[module] = __import__(module).__version__
        except Exception:
            versions[module] = "unavailable"
    return {"python": sys.version, "platform": platform.platform(),
            "machine": platform.machine(), "packages": versions}


def _write_blocker(path: Path, stage: str, code: str, detail: dict) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    blocker = {
        "schema_version": "sag2-formal-blocker-1",
        "stage": stage,
        "code": code,
        "detail": detail,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    path.write_text(json.dumps(blocker, ensure_ascii=False, indent=2), encoding="utf-8")
    return blocker


def _evaluate_formal(row: dict, result: dict, route: str, allowed_ids: set[str]) -> dict:
    evaluated = evaluate_question(row, result, route, allowed_ids)
    allowed_chapters = set((row.get("allowed_chapters") or {}).values())
    wrong_chapter = []
    if allowed_chapters:
        for group in result.get("groups") or []:
            for item in group.get("items", []):
                if item.get("chapter") not in allowed_chapters:
                    wrong_chapter.append(item.get("article_id"))
    evaluated["wrong_chapter_hits"] = wrong_chapter
    if wrong_chapter:
        evaluated["polluted"] = True
    return evaluated


def _summary_markdown(report: dict) -> str:
    lines = [
        "# LS v2 Phase 1 · 02-eval 正式 PC 消融（01-builder DB）",
        "",
        "- 生成时间（UTC）：%s" % report["generated_at_utc"],
        "- 基线提交：`%s`；分支：`%s`" % (report["git"]["head"], report["git"]["branch"]),
        "- 正式冻结 SHA-256：`%s`" % report["frozen_manifest_sha256"],
        "- 语料 DB SHA-256：`%s`" % report["corpus_identity"]["db_sha256"],
        "- vectors.f32 SHA-256：`%s`" % report["corpus_identity"]["vectors_sha256"],
        "- 文章数/文档数：%s / %s" % (report["corpus_identity"]["article_count"], report["corpus_identity"]["document_count"]),
        "",
        "## 指标（四路，qwen2.5:1.5b-instruct）",
        "",
        "| 路线 | 首组链完整率 | 首组污染率（全部） | 二跳池外净增益率 | 缺证诚实率 | 无答案诚实率 | schema 非法 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for route in report["routes"]:
        row = report["metrics"]["per_route"][route]
        lines.append(
            "| %s | %.4f | %.4f | %s | %.4f | %.4f | %d |"
            % (
                route,
                row["first_group_chain_completeness"]["scope_all_answerable"]["value"] or 0.0,
                row["first_group_pollution_rate"]["scope_all_questions"]["value"] or 0.0,
                ("%.4f" % row["hop2_out_of_pool_net_gain"]["net_gain_rate"])
                if row["hop2_out_of_pool_net_gain"]["net_gain_rate"] is not None else "n/a",
                row["missing_evidence_honesty_rate"]["value"] or 0.0,
                row["no_answer_honesty_rate"]["value"] or 0.0,
                row["schema_invalid_count"],
            )
        )
    lines.extend(["", "## 模型身份", "", "```json",
                  json.dumps(report["model_identity"], ensure_ascii=False, indent=2), "```", ""])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LS v2 formal PC ablation on builder DB")
    parser.add_argument("--builder-artifacts", default=str(DEFAULT_BUILDER_ARTIFACTS))
    parser.add_argument("--out-dir", default=str(EVAL_DIR / "formal"))
    parser.add_argument("--report-dir", default=str(EVAL_DIR / "reports" / "formal"))
    parser.add_argument("--model", default=PINNED_MODEL)
    parser.add_argument("--bge-model-dir", default=None)
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--generate", action="store_true")
    parser.add_argument("--refreeze", action="store_true")
    parser.add_argument("--routes", default=",".join(FORMAL_ROUTES))
    parser.add_argument("--max-multihop", type=int, default=8)
    parser.add_argument("--max-single", type=int, default=4)
    parser.add_argument("--max-broken", type=int, default=3)
    parser.add_argument("--model-timeout", type=float, default=240.0)
    args = parser.parse_args(argv)

    out = Path(args.out_dir)
    reports = Path(args.report_dir)
    reports.mkdir(parents=True, exist_ok=True)
    blocker_path = reports / "blocker.json"
    run_log_path = reports / "run_log.jsonl"
    log_handle = open(run_log_path, "w", encoding="utf-8")

    def log(event: str, **payload):
        row = {"ts_utc": datetime.now(timezone.utc).isoformat(), "event": event, **payload}
        log_handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        log_handle.flush()

    try:
        log("start", argv=sys.argv[1:], builder=args.builder_artifacts)
        try:
            identity = verify_builder_artifacts(args.builder_artifacts)
        except BuilderVerificationError as exc:
            blocker = _write_blocker(blocker_path, "corpus_verification", "BUILDER_ARTIFACTS_INVALID",
                                     {"error": str(exc)})
            log("blocked", stage="corpus_verification", code=blocker["code"])
            print(json.dumps(blocker, ensure_ascii=False, indent=2))
            return 3

        corpus = write_db_corpus_artifacts(out / "corpus", args.builder_artifacts)
        bundle = corpus["bundle"]
        candidates = build_chain_candidates(
            bundle,
            limit_multihop=args.max_multihop,
            limit_single=args.max_single,
            limit_broken=args.max_broken,
        )
        chain_path = out / "chain_candidates.json"
        chain_path.write_text(json.dumps(candidates, ensure_ascii=False, indent=2), encoding="utf-8")
        log("corpus_verified", identity_sha256=identity["identity_sha256"],
            counts=candidates["counts"], split_eval_docs=candidates["split_eval_docs"])
        print(json.dumps({"stage": "corpus_verified", "identity": identity,
                          "counts": candidates["counts"],
                          "split_eval_docs": candidates["split_eval_docs"],
                          "chain_candidates": str(chain_path)}, ensure_ascii=False, indent=2))

        if args.verify_only:
            if candidates["counts"]["implicit_multihop"] < MIN_COUNTS["implicit_multihop"]:
                blocker = _write_blocker(
                    blocker_path, "chain_preview", "MULTIHOP_CANDIDATES_INSUFFICIENT",
                    {"counts": candidates["counts"], "minimums": MIN_COUNTS},
                )
                print(json.dumps(blocker, ensure_ascii=False, indent=2))
                return 3
            verify_report = {
                "schema_version": "sag2-formal-verify-1",
                "status": "OK",
                "corpus_identity": identity,
                "chain_counts": candidates["counts"],
                "split_eval_docs": candidates["split_eval_docs"],
                "split_pool_docs": candidates["split_pool_docs"],
                "target_model_status": target_model_status(args.model),
                "formal_run_blocked_until": "exact qwen2.5:1.5b-instruct available",
            }
            (reports / "verify_report.json").write_text(
                json.dumps(verify_report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            log("verify_only_done", counts=candidates["counts"])
            return 0

        if not args.generate:
            print("ERROR: formal run requires --generate (or use --verify-only)", file=sys.stderr)
            return 2

        manifest_path = reports / "formal_freeze_manifest.json"
        if manifest_path.exists() and not args.refreeze:
            raise FormalFreezeError("formal freeze exists; --refreeze required to regenerate")

        try:
            target_status = require_target_model(args.model, stage="generation")
        except TargetModelUnavailable as exc:
            blocker = _write_blocker(blocker_path, "model", exc.detail["code"], exc.detail)
            log("blocked", stage="model", code=exc.detail["code"])
            print(json.dumps(blocker, ensure_ascii=False, indent=2))
            return 4

        try:
            generated = generate_formal_questions(
                out / "questions", bundle, candidates, args.model,
                model_timeout=args.model_timeout,
                isolation_asset_root=None,
            )
        except FormalGenerationBlocked as exc:
            blocker = _write_blocker(blocker_path, "generation", exc.detail.get("code", "FORMAL_GENERATION_BLOCKED"), exc.detail)
            log("blocked", stage="generation", code=blocker["code"])
            print(json.dumps(blocker, ensure_ascii=False, indent=2))
            return 5

        model_identity = generated["model_identity"]
        manifest = freeze_formal_set(
            manifest_path,
            generated["paths"]["questions"],
            identity,
            model_identity,
            FORMAL_PIPELINE_CONFIG,
        )
        manifest = verify_formal_manifest(manifest_path, args.builder_artifacts)
        log("formal_frozen", freeze_sha256=manifest["freeze_sha256"])

        # 正式决策模型必须是目标模型；生成已成功意味着目标可用，这里再校验一次。
        try:
            require_target_model(args.model, stage="decision")
        except TargetModelUnavailable as exc:
            blocker = _write_blocker(blocker_path, "model", exc.detail["code"], exc.detail)
            print(json.dumps(blocker, ensure_ascii=False, indent=2))
            return 4

        try:
            retriever = DbRetriever(bundle, bge_model_dir=args.bge_model_dir)
        except FormalRetrievalError as exc:
            blocker = _write_blocker(blocker_path, "retrieval", "FORMAL_RETRIEVAL_INVALID", {"error": str(exc)})
            print(json.dumps(blocker, ensure_ascii=False, indent=2))
            return 6

        decision_client = OllamaClient("sag2_decision", args.model, timeout=args.model_timeout)
        external_refs = {}
        for chain in candidates["chains"]:
            if chain["category"] == "broken_chain":
                external_refs[chain["required_ids"][0]] = [
                    {"label": chain["external_requirement"]["label"],
                     "relation_id": chain["provenance"].get("type")}
                ]
        runner = PipelineRunner(
            retriever,
            bundle.links,
            external_refs,
            decision_backend="ollama",
            decision_client=decision_client,
        )
        routes = [name.strip() for name in args.routes.split(",") if name.strip()]
        unknown = [name for name in routes if name not in FORMAL_ROUTES]
        if unknown:
            raise ValueError("unknown formal routes: %s" % unknown)

        questions = generated["questions"]
        per_path = reports / "per_question_results.jsonl"
        calls_path = reports / "model_calls.jsonl"
        scores = []
        model_call_count = 0
        invalid_decisions = 0
        with open(per_path, "w", encoding="utf-8") as per_handle, open(calls_path, "w", encoding="utf-8") as call_handle:
            for route in routes:
                for row in questions:
                    output = runner.answer(route, row["question"])
                    scoring_row = dict(row)
                    scoring_row["_hop1_top10"] = output["diagnostics"].get("hop1_top10", [])
                    evaluated = _evaluate_formal(scoring_row, output["result"], route, set(bundle.by_id))
                    evaluated["diagnostics"] = output["diagnostics"]
                    evaluated["timings_ms"] = output["timings"]
                    scores.append(evaluated)
                    per_handle.write(json.dumps(evaluated, ensure_ascii=False, sort_keys=True) + "\n")
                    for call in output.get("model_calls", []):
                        call_handle.write(json.dumps(call.as_log(), ensure_ascii=False) + "\n")
                        model_call_count += 1
                    if output["diagnostics"].get("decision", {}).get("_reason") == "invalid_model_decision":
                        invalid_decisions += 1

        metrics = {route: aggregate([row for row in scores if row["pipeline"] == route]) for route in routes}
        report = {
            "schema_version": "sag2-formal-ablation-1",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "git": {"head": _git("rev-parse", "HEAD"), "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
                    "dirty": bool(_git("status", "--porcelain=v1"))},
            "corpus_identity": identity,
            "frozen_manifest_sha256": manifest["freeze_sha256"],
            "model_identity": model_identity,
            "routes": routes,
            "pipeline_config": FORMAL_PIPELINE_CONFIG,
            "fingerprints": {
                "tokenizer": tokenizer_fingerprint(),
                "retriever": retriever.fingerprint(),
                "environment": _environment(),
                "build_report_sha256": identity["build_report_sha256"],
                "verification_report_sha256": identity["verification_report_sha256"],
            },
            "metrics": {
                "per_route": metrics,
                "per_question_count": len(scores),
                "model_call_count": model_call_count,
                "invalid_model_decision_count": invalid_decisions,
            },
            "per_question": scores,
        }
        results_path = reports / "formal_ablation_results.json"
        results_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        summary_path = reports / "formal_ablation_summary.md"
        summary_path.write_text(_summary_markdown(report), encoding="utf-8")
        if blocker_path.exists():
            blocker_path.unlink()
        log("finished", results=str(results_path), summary=str(summary_path))
        print(json.dumps({"exit_code": 0, "frozen_manifest_sha256": manifest["freeze_sha256"],
                          "metrics": metrics, "results": str(results_path)}, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        blocker = _write_blocker(blocker_path, "unhandled", type(exc).__name__, {"error": str(exc)})
        log("fatal", error="%s: %s" % (type(exc).__name__, exc))
        print(json.dumps(blocker, ensure_ascii=False, indent=2))
        return 6
    finally:
        log_handle.close()


if __name__ == "__main__":
    sys.exit(main())