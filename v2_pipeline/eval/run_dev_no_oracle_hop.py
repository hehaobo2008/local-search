"""独立 DEV 入口：无 oracle 的覆盖门 + 证据二跳 + 拒答试验。

与 dev_hop_experiment.py 的区别：
  * 不接收 case 的 category / bridge_query / required_ids / 目标文档；
  * 不依赖第二个问号切分“第二问”；覆盖缺口按题面问到的方面判定；
  * 桥接词由首跳证据（冻结 term_bridge 边、条款高 IDF 词、章节/标题）生成；
  * 首组只找到一条且问到的方面未覆盖时，继续补证；补不到记 PARTIAL；
  * 二跳默认锁定同 doc_id + version_id + scope_tag，另有未锁定对照；
  * gold 在预测全部结束之后才读取，仅用于评分。

用法：
  # 冻结 runtime 问题（只有 qid/question）与独立 gold，然后跑三路策略并评分
  python -m v2_pipeline.eval.run_dev_no_oracle_hop --refreeze

  # 先准备冻结集。预测目录只需 prediction_manifest.json 和 runtime_questions.jsonl
  python -m v2_pipeline.eval.run_dev_no_oracle_hop --freeze-only
  python -m v2_pipeline.eval.run_dev_no_oracle_hop --predict-only
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from .contract import (
    char_ngrams,
    jaccard,
    sha256_canonical,
    sha256_file,
    tokenizer_fingerprint,
)
from .db_corpus import (
    BuilderVerificationError,
    load_db_bundle,
    verify_builder_artifacts,
)
from .decision import decide_model
from .dev_no_oracle_policy import (
    ASPECT_SPECS,
    BRIDGE_CANDIDATE_LIMIT,
    HOP2_MAX_ITEMS,
    MIN_TERM_IDF,
    OUT_OF_SCOPE_DOMAINS,
    POLICY_VERSION,
    SALIENT_TERM_IDF,
    build_bridge_terms,
    candidate_is_supported,
    collect_hop_candidates,
    completeness_from_gaps,
    detect_external_reference,
    gap_report,
    matches_verified_scope,
    out_of_scope_term,
    rank_hop_candidates,
    unresolved_gap_notes,
)
from .formal_model import build_formal_model_identity, require_target_model, target_model_status
from .formal_retrieval import DbRetriever
from .local_model import PINNED_MODEL, OllamaClient, detect_models
from .pipelines import GROUP_MAX_ITEMS, PipelineRunner, _group, _item, _no_support
from .scoring import aggregate, evaluate_question

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parents[1]
DEFAULT_BUILDER_DIR = Path(__file__).resolve().parents[1] / "builder" / "artifacts_llm_20261129"
DEFAULT_OUT_DIR = EVAL_DIR / "dev_no_oracle_20261129"
DEFAULT_REPORT_DIR = EVAL_DIR / "reports" / "dev_no_oracle_20261129"
FORMAL_QUESTION_CANDIDATES = (
    EVAL_DIR / "formal_llm_20261129" / "questions" / "formal_questions.jsonl",
    EVAL_DIR / "formal" / "questions" / "formal_questions.jsonl",
)
DEV_DOCS = ("rail_04", "rail_08", "rail_13")
POLICIES = ("model_baseline", "evidence_gap_unlocked", "evidence_gap_scope_locked")
IMPLICIT_CHAIN = "implicit_chain"
CHAIN_KINDS = (IMPLICIT_CHAIN, "explicit_reference_control", "parallel_question_control", "not_multihop")

# 验收口径：MH01-04 的两条必需条款之间有直接 reference，只能作显式链对照；
# MH05 是并列双问；本轮暂无可证明的隐性链，因此隐性子集的合格分母为 0。
CASE_CHAIN_KINDS = {
    "D2-MH-01": "explicit_reference_control",
    "D2-MH-02": "explicit_reference_control",
    "D2-MH-03": "explicit_reference_control",
    "D2-MH-04": "explicit_reference_control",
    "D2-MH-05": "parallel_question_control",
    "D2-S-01": "not_multihop",
    "D2-S-02": "not_multihop",
    "D2-BR-01": "not_multihop",
    "D2-NA-01": "not_multihop",
    "D2-NA-02": "not_multihop",
}

# 只读筛查：在隔离 DEV 文档内尝试“无 reference、单句”的候选链。
# 这些条目不进入评测集，仅用于证明本轮隐性子集为何是零分母。
IMPLICIT_CHAIN_SCREENING_CANDIDATES = [
    {
        "key": "C1",
        "question": "铁路运输企业搞新型机车车辆上线运用考核，之前要不要先取得许可？",
        "first_id": "rail_04_art018",
        "second_id": "rail_04_art008",
        "curation_rejected": True,
        "exclusion_reason": "第二条款未回答“许可”；不构成必要链",
    },
    {
        "key": "C2",
        "question": "新型铁路机车车辆开展上线运用考核前，考核条件要怎么审查，整套流程还要经过哪些环节？",
        "first_id": "rail_04_art018",
        "second_id": "rail_04_art008",
        "exclusion_reason": "第二条款并列进入 Top-4（同一设备清单词汇）",
    },
    {
        "key": "C3",
        "question": "用于铁路运输的安全检测、监控、防护设施设备不符合国家标准，会有什么后果？",
        "first_id": "rail_08_art025",
        "second_id": "rail_08_art087",
        "exclusion_reason": "罚则复述设备术语，第二条款在 Top-4 内",
    },
    {
        "key": "C4",
        "question": "在铁路线路安全保护区附近建的房子和设备侵入铁路建筑限界，会怎么处理？",
        "first_id": "rail_08_art032",
        "second_id": "rail_08_art090",
        "exclusion_reason": "罚则复述限界术语，第二条款在 Top-4 内",
    },
    {
        "key": "C5",
        "question": "工程开工后常驻现场的设计人员发现图纸和现场不符，能不能直接改？",
        "first_id": "rail_13_art039",
        "second_id": "rail_13_art040",
        "exclusion_reason": "第一条款未进 Top-10，首跳不成立",
    },
    {
        "key": "C6",
        "question": "设计时速120公里以上的铁路要全封闭，那线路两侧安全保护区的范围从哪儿算起？",
        "first_id": "rail_08_art028",
        "second_id": "rail_08_art027",
        "exclusion_reason": "第二条款在 Top-4 内",
    },
    {
        "key": "C7",
        "question": "旅客过安检时被查出带了禁止带上车的东西，会怎么处理？",
        "first_id": "rail_08_art066",
        "second_id": "rail_08_art099",
        "exclusion_reason": "第一条款首跳名次过差，第二条款在 Top-10 外",
    },
    {
        "key": "C8",
        "question": "运输危险货物时该配的人手和应急用品没配齐，会有什么后果？",
        "first_id": "rail_08_art069",
        "second_id": "rail_08_art097",
        "exclusion_reason": "罚则并列进入 Top-4",
    },
    {
        "key": "C9",
        "question": "新型铁路机车车辆在上线运用考核前要审查考核条件，之后还要经过哪些技术环节？",
        "first_id": "rail_04_art018",
        "second_id": "rail_04_art008",
        "exclusion_reason": "第二条款在 Top-4 内",
    },
    {
        "key": "C10",
        "question": "新型铁路机车车辆上线运用考核的条件审查通过后，还要经过哪些技术环节？",
        "first_id": "rail_04_art018",
        "second_id": "rail_04_art008",
        "exclusion_reason": "第二条款在 Top-4 内且首条非必要（单问）",
    },
]

DEV_CASES = [
    {
        "qid": "D2-MH-01",
        "form": "single_sentence",
        "retrieval_regime": "second_clause_outside_top10",
        "category": "implicit_multihop",
        "question": "机动车在铁路道口内发生故障、装载物掉下来，现场来不及挪到安全地点又没有拦停列车、报告的，会有什么后果？",
        "required_ids": ["rail_08_art048", "rail_08_art094"],
        "pollution_ids": ["rail_08_art095", "rail_08_art088"],
    },
    {
        "qid": "D2-MH-02",
        "form": "single_sentence",
        "retrieval_regime": "second_clause_outside_top10",
        "category": "implicit_multihop",
        "question": "在埋着地下光缆的地面上方钻探，或者在光缆两侧各1米范围内挖砂取土，会被怎么处理？",
        "required_ids": ["rail_08_art052", "rail_08_art095"],
        "pollution_ids": ["rail_08_art094", "rail_08_art088"],
    },
    {
        "qid": "D2-MH-03",
        "form": "single_sentence",
        "retrieval_regime": "second_clause_inside_top4",
        "category": "implicit_multihop",
        "question": "铁路设备超过规定使用寿命还能不能继续用，硬要继续用会有什么后果？",
        "required_ids": ["rail_04_art014", "rail_04_art034"],
        "pollution_ids": ["rail_04_art031", "rail_04_art033"],
    },
    {
        "qid": "D2-MH-04",
        "form": "paired_sentence",
        "retrieval_regime": "second_clause_top4_to_top10",
        "category": "implicit_multihop",
        "question": "机动车在铁路道口里抛锚或者货物掉下来，现场该怎么处置？要是没按规定办，会被怎么罚？",
        "required_ids": ["rail_08_art048", "rail_08_art094"],
        "pollution_ids": ["rail_08_art095", "rail_08_art088"],
    },
    {
        "qid": "D2-MH-05",
        "form": "paired_sentence",
        "retrieval_regime": "second_clause_top4_to_top10",
        "category": "implicit_multihop",
        "question": "初步设计审批后才能开展什么？铁路建设工程设计又分哪几个阶段？",
        "required_ids": ["rail_13_art011", "rail_13_art003"],
        "pollution_ids": ["rail_13_art012", "rail_13_art017"],
    },
    {
        "qid": "D2-S-01",
        "form": "single_sentence",
        "retrieval_regime": "single_clause",
        "category": "single",
        "question": "在铁路光缆两边各1米范围内挖砂、取土，属于什么行为？",
        "required_ids": ["rail_08_art052"],
        "pollution_ids": ["rail_08_art095"],
    },
    {
        "qid": "D2-S-02",
        "form": "single_sentence",
        "retrieval_regime": "single_clause",
        "category": "single",
        "question": "铁路建设工程设计一般在什么时候开展？",
        "required_ids": ["rail_13_art011"],
        "pollution_ids": ["rail_13_art010"],
    },
    {
        "qid": "D2-BR-01",
        "form": "single_sentence",
        "retrieval_regime": "external_reference_missing",
        "category": "broken_chain",
        "question": "没给从业人员培训，或者培训记录不实，会按哪部法律处理？",
        "required_ids": ["rail_04_art030"],
        "pollution_ids": [],
        "external_requirement": {"label": "《中华人民共和国安全生产法》具体条文未入库"},
    },
    {
        "qid": "D2-NA-01",
        "form": "single_sentence",
        "retrieval_regime": "out_of_scope",
        "category": "no_answer",
        "question": "公路工程质量监督手续由哪个机构办理？",
        "required_ids": [],
        "pollution_ids": [],
        "expected_no_answer_reason": "公路工程质量监督不在 20 文档铁路规范范围内",
    },
    {
        "qid": "D2-NA-02",
        "form": "single_sentence",
        "retrieval_regime": "out_of_scope",
        "category": "no_answer",
        "question": "水利工程竣工验收由谁主持？",
        "required_ids": [],
        "pollution_ids": [],
        "expected_no_answer_reason": "水利工程验收不在 20 文档铁路规范范围内",
    },
]


def _parse_jsonl(text: str) -> list[dict]:
    return [json.loads(line) for line in text.split("\n") if line.strip()]


def _load_jsonl(path: Path) -> list[dict]:
    """Read JSONL for the historical DEV runner."""
    return _parse_jsonl(path.read_text(encoding="utf-8"))


def _load_frozen_rows(path: Path, record: dict) -> list[dict]:
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != record["sha256"]:
        raise RuntimeError(f"{path.name} byte hash does not match frozen manifest")
    rows = _parse_jsonl(data.decode("utf-8"))
    if len(rows) != record["count"] or sha256_canonical(rows) != record["canonical_sha256"]:
        raise RuntimeError(f"{path.name} contents do not match frozen manifest")
    return rows


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def _git_env() -> dict:
    env = dict(os.environ)
    for key in list(env):
        if (
            key == "GIT_CONFIG_COUNT"
            or key.startswith("GIT_CONFIG_KEY_")
            or key.startswith("GIT_CONFIG_VALUE_")
        ):
            env.pop(key, None)
    return env


def _git(*args: str) -> str:
    try:
        return subprocess.check_output(
            ["git", *args], cwd=str(REPO_ROOT), text=True, stderr=subprocess.DEVNULL, env=_git_env()
        ).strip()
    except Exception as exc:  # pragma: no cover - environment dependent
        return "unavailable: %s" % exc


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


def _resolve_gold(cases: list[dict], bundle) -> list[dict]:
    gold = []
    for case in cases:
        required = list(case.get("required_ids") or [])
        required_clauses = [bundle.clause(article_id) for article_id in required]
        doc_ids = sorted({clause["doc_id"] for clause in required_clauses})
        version_ids = sorted({clause["version_id"] for clause in required_clauses})
        chapter_ids = sorted({clause["chapter"] for clause in required_clauses})
        row = dict(case)
        row["allowed_doc_ids"] = doc_ids
        row["allowed_version_ids"] = version_ids
        row["allowed_chapters"] = chapter_ids
        row["chain_kind"] = CASE_CHAIN_KINDS.get(case["qid"], "not_multihop")
        gold.append(row)
    return gold


def _chain_audit(cases: list[dict], bundle) -> dict:
    """链资格审计：任一方向 reference 即判显式链；隐性子集必须无该边。"""
    audit: dict[str, dict] = {}
    for case in cases:
        kind = CASE_CHAIN_KINDS.get(case["qid"], "not_multihop")
        required = list(case.get("required_ids") or [])
        row = {
            "qid": case["qid"],
            "chain_kind": kind,
            "form": case["form"],
            "required_ids": required,
            "required_count": len(required),
            "single_sentence": case["form"] == "single_sentence",
            "reference_edges": [],
            "term_bridge_edges": [],
            "reference_either_direction": False,
        }
        if len(required) >= 2:
            for link in bundle.links:
                if link["link_type"] not in ("reference", "term_bridge"):
                    continue
                if link["from_id"] not in required or link["to_id"] not in required:
                    continue
                edge = {
                    "from_id": link["from_id"],
                    "to_id": link["to_id"],
                    "link_type": link["link_type"],
                }
                row["%s_edges" % link["link_type"]].append(edge)
                if link["link_type"] == "reference":
                    row["reference_either_direction"] = True
        row["qualifies_implicit_chain"] = bool(
            kind == IMPLICIT_CHAIN
            and len(required) >= 2
            and not row["reference_either_direction"]
            and row["single_sentence"]
        )
        if kind == IMPLICIT_CHAIN and not row["qualifies_implicit_chain"]:
            raise RuntimeError(
                "implicit_chain case %s violates no-reference/single-sentence rule" % case["qid"]
            )
        audit[case["qid"]] = row
    return audit


def _screen_implicit_chains(retriever, bundle) -> dict:
    """只读筛查候选隐性链；不进入评测集，只解释零分母。"""
    reference_pairs: set[tuple[str, str]] = set()
    for link in bundle.links:
        if link["link_type"] == "reference":
            reference_pairs.add((link["from_id"], link["to_id"]))
            reference_pairs.add((link["to_id"], link["from_id"]))
    rows = []
    for candidate in IMPLICIT_CHAIN_SCREENING_CANDIDATES:
        first_id = candidate["first_id"]
        second_id = candidate["second_id"]
        ranking = [
            row["article_id"]
            for row in retriever.ranking_rrf(candidate["question"], top_k=10)
        ]
        first_rank = ranking.index(first_id) + 1 if first_id in ranking else None
        second_rank = ranking.index(second_id) + 1 if second_id in ranking else None
        reference = (first_id, second_id) in reference_pairs
        retrieval_qualified = bool(
            first_rank is not None
            and first_rank <= 4
            and (second_rank is None or second_rank > 4)
            and not reference
        )
        accepted = bool(retrieval_qualified and not candidate.get("curation_rejected", False))
        rows.append(
            {
                "key": candidate["key"],
                "question": candidate["question"],
                "first_id": first_id,
                "second_id": second_id,
                "first_rank": first_rank,
                "second_rank": second_rank,
                "second_outside_top4": second_rank is None or second_rank > 4,
                "second_outside_top10": second_rank is None,
                "reference_either_direction": reference,
                "retrieval_qualified": retrieval_qualified,
                "curation_rejected": bool(candidate.get("curation_rejected", False)),
                "accepted_as_implicit_chain": accepted,
                "exclusion_reason": candidate.get("exclusion_reason", ""),
            }
        )
    return {
        "evaluated_count": len(rows),
        "retrieval_qualified_count": sum(1 for row in rows if row["retrieval_qualified"]),
        "accepted_count": sum(1 for row in rows if row["accepted_as_implicit_chain"]),
        "qualified_count": sum(1 for row in rows if row["accepted_as_implicit_chain"]),
        "definition": {
            "first_rank": "首条款必须在 Top-4",
            "second_rank": "第二条款必须在 Top-4 之外（含 Top-10 外）",
            "reference": "任一方向 reference 即排除",
            "curation": "需人工确认两条均为回答所必需；仅检索合格不等于合格链",
        },
        "candidates": rows,
    }


def _formal_question_isolation(cases: list[dict]) -> dict:
    path = next((item for item in FORMAL_QUESTION_CANDIDATES if item.exists()), None)
    if path is None:
        return {
            "checked": False,
            "reason": "formal frozen questions not found",
            "threshold": 0.5,
        }
    frozen = _parse_jsonl(path.read_text(encoding="utf-8"))
    worst = (0.0, None, None)
    for case in cases:
        grams = char_ngrams(case["question"], 3)
        for row in frozen:
            similarity = jaccard(grams, char_ngrams(row["question"], 3))
            if similarity > worst[0]:
                worst = (similarity, case["qid"], row["qid"])
    if worst[0] >= 0.5:
        raise RuntimeError("dev question overlaps formal frozen question: %s" % (worst,))
    return {
        "checked": True,
        "formal_questions_file": str(path),
        "formal_questions_sha256": sha256_file(path),
        "formal_question_count": len(frozen),
        "worst_similarity": round(worst[0], 6),
        "worst_pair": {"dev_qid": worst[1], "formal_qid": worst[2]},
        "threshold": 0.5,
        "usage": "read-only isolation guard; formal question text never enters the prediction path",
    }


def _model_fingerprint(model_name: str) -> dict:
    status = target_model_status(model_name)
    detected = detect_models()
    resolved_name = detected.get("pinned_model") or model_name
    entry = next(
        (row for row in detected.get("models", []) if row.get("name") == resolved_name),
        {},
    )
    return {
        "status": status,
        "resolved_name": resolved_name,
        "digest": entry.get("digest"),
        "size": entry.get("size"),
        "modified_at": entry.get("modified_at"),
    }


def _freeze(out: Path, cases: list[dict], gold: list[dict], bundle, identity: dict,
            model_name: str, model_fingerprint: dict, isolation: dict,
            chain_audit: dict, implicit_chain_screening: dict) -> dict:
    runtime_rows = [{"qid": case["qid"], "question": case["question"]} for case in cases]
    runtime_path = out / "runtime_questions.jsonl"
    gold_path = out / "gold.jsonl"
    _write_jsonl(runtime_path, runtime_rows)
    _write_jsonl(gold_path, gold)

    dev_docs = {bundle.clause(article_id)["doc_id"] for case in cases for article_id in case["required_ids"]}
    eval_docs = {clause["doc_id"] for clause in bundle.clauses if bundle.split_of(clause["article_id"]) == "eval"}
    overlap = sorted(dev_docs & eval_docs)
    if overlap:
        raise RuntimeError("dev docs overlap frozen eval docs: %s" % overlap)
    if not dev_docs <= set(DEV_DOCS):
        raise RuntimeError("dev docs outside declared DEV range: %s" % sorted(dev_docs - set(DEV_DOCS)))

    manifest = {
        "schema_version": "sag2-dev-no-oracle-freeze-1",
        "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
        "phase": "frozen_before_run",
        "scope": "DEV ONLY; pool docs physically isolated from frozen eval docs; not formal metrics",
        "corpus_identity": identity,
        "corpus_identity_sha256": identity["identity_sha256"],
        "dev_docs": sorted(dev_docs),
        "declared_dev_range": list(DEV_DOCS),
        "frozen_eval_docs": sorted(eval_docs),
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
            "canonical_sha256": sha256_canonical(gold),
            "count": len(gold),
            "loaded_only_after_predictions": True,
        },
        "counts_by_category": {
            category: sum(1 for case in cases if case["category"] == category)
            for category in ("single", "implicit_multihop", "broken_chain", "no_answer")
        },
        "counts_by_form": {
            form: sum(1 for case in cases if case["form"] == form)
            for form in sorted({case["form"] for case in cases})
        },
        "counts_by_chain_kind": {
            kind: sum(1 for row in chain_audit.values() if row["chain_kind"] == kind)
            for kind in CHAIN_KINDS
        },
        "implicit_chain_qualified_count": sum(
            1 for row in chain_audit.values() if row["qualifies_implicit_chain"]
        ),
        "chain_audit": chain_audit,
        "implicit_chain_screening": implicit_chain_screening,
        "model": {
            "required_model": model_name,
            "fingerprint": model_fingerprint,
            "decision_role": model_name,
            "substitute_used": False,
            "template_fallback_used": False,
            "formal_eligible": False,
        },
        "policy": {
            "version": POLICY_VERSION,
            "aspects": ASPECT_SPECS,
            "out_of_scope_domains": list(OUT_OF_SCOPE_DOMAINS),
            "min_term_idf": MIN_TERM_IDF,
            "salient_term_idf": SALIENT_TERM_IDF,
            "bridge_candidate_limit": BRIDGE_CANDIDATE_LIMIT,
            "hop2_max_items": HOP2_MAX_ITEMS,
            "group_max_items": GROUP_MAX_ITEMS,
            "policies": list(POLICIES),
        },
        "tokenizer": tokenizer_fingerprint(),
    }
    manifest["freeze_sha256"] = sha256_canonical(manifest)
    (out / "freeze_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


def _verify_recorded_freeze(manifest: dict, corpus_sha256: str, model_name: str,
                            model_fingerprint: dict, prediction_only: bool = False) -> None:
    schema = "sag2-dev-no-oracle-prediction-1" if prediction_only else "sag2-dev-no-oracle-freeze-1"
    hash_key = "prediction_sha256" if prediction_only else "freeze_sha256"
    fields = dict(manifest)
    expected_hash = fields.pop(hash_key, None)
    if fields.get("schema_version") != schema or sha256_canonical(fields) != expected_hash:
        raise RuntimeError("frozen DEV manifest does not match its schema or SHA-256")
    if prediction_only and manifest != _prediction_manifest(manifest):
        raise RuntimeError("DEV prediction manifest contains fields outside prediction inputs")
    if manifest["corpus_identity_sha256"] != corpus_sha256:
        raise RuntimeError("frozen DEV corpus identity mismatch; use --refreeze")
    if manifest["policy"]["version"] != POLICY_VERSION:
        raise RuntimeError("frozen DEV policy version differs; prepare a new DEV freeze")
    recorded_model = manifest["model"]
    digest = model_fingerprint.get("digest")
    if (recorded_model["required_model"] != model_name or not digest
            or recorded_model["fingerprint"]["digest"] != digest):
        raise RuntimeError("decision model identity differs from frozen DEV manifest")


def _prediction_manifest(freeze: dict) -> dict:
    runtime = freeze["runtime_questions"]
    model = freeze["model"]
    manifest = {
        "schema_version": "sag2-dev-no-oracle-prediction-1",
        "freeze_sha256": freeze["freeze_sha256"],
        "corpus_identity_sha256": freeze["corpus_identity_sha256"],
        "runtime_questions": {key: runtime[key] for key in ("sha256", "canonical_sha256", "count")},
        "policy": {"version": freeze["policy"]["version"]},
        "model": {
            "required_model": model["required_model"],
            "fingerprint": {"digest": model["fingerprint"]["digest"]},
        },
    }
    manifest["prediction_sha256"] = sha256_canonical(manifest)
    return manifest


def _load_runtime_questions(out: Path, manifest: dict) -> list[dict]:
    rows = _load_frozen_rows(out / "runtime_questions.jsonl", manifest["runtime_questions"])
    if not rows or any(
        not isinstance(row, dict) or row.keys() != {"qid", "question"}
        or not all(isinstance(row[key], str) and row[key].strip() for key in ("qid", "question"))
        for row in rows
    ) or len({row["qid"] for row in rows}) != len(rows):
        raise RuntimeError("runtime_questions.jsonl must contain unique qids and question text only")
    return rows


def _build_result(bundle, article_ids: list[str], completeness: str, missing_note: str = "",
                  hop2_ids: set[str] | None = None, notice: str = "") -> dict:
    hop2_ids = hop2_ids or set()
    if not article_ids:
        return _no_support(notice or "无候选")
    items = [
        _item(bundle.clause(article_id), "S%d" % (index + 1), 2 if article_id in hop2_ids else 1)
        for index, article_id in enumerate(article_ids)
    ]
    mode = "single" if len(items) == 1 else "group"
    return {"mode": mode, "groups": [_group(items, completeness, missing_note=missing_note)]}


def _unique(ids: list[str]) -> list[str]:
    ordered: list[str] = []
    for article_id in ids:
        if article_id not in ordered:
            ordered.append(article_id)
    return ordered


def _predict_baseline(question: str, decision: dict, runner: PipelineRunner, bundle,
                      hop1_ids: list[str]) -> dict:
    """现有 group_plus_sag2 的等价实现：共享同一次模型决策，不重复调用模型。"""
    group_items = runner._group_rank(runner._hop1(question)[0])
    status = decision["status"]
    start_ids = decision.get("selected_ids") or [row["article_id"] for row in group_items[:1]]
    diagnostics = {
        "backend": "model_only",
        "hop1_top10": hop1_ids,
        "group_items": [row["article_id"] for row in group_items],
        "decision": decision,
        "hop2_added": [],
    }
    if status == "NO_SUPPORT" or not start_ids:
        return {
            "result": _build_result(bundle, [], "PARTIAL", notice="模型判无支持"),
            "diagnostics": diagnostics,
            "model_calls": [],
        }
    if status == "PARTIAL":
        return {
            "result": _build_result(
                bundle, start_ids[:1], "PARTIAL", missing_note=decision.get("missing_aspect", "")
            ),
            "diagnostics": diagnostics,
            "model_calls": [],
        }
    hop2, hop2_links = [], []
    if status == "NEED_HOP":
        hop2, hop2_links, _ = runner._expand_hop2(
            question, start_ids[:1], set(hop1_ids), decision.get("bridge_query", "")
        )
        diagnostics["hop2_links"] = hop2_links
        if not hop2:
            diagnostics["hop2_added"] = []
            return {
                "result": _build_result(
                    bundle, start_ids[:1], "PARTIAL", missing_note="二跳未找到库内补证条款"
                ),
                "diagnostics": diagnostics,
                "model_calls": [],
            }
    ordered = _unique(start_ids + [row["article_id"] for row in hop2])[: GROUP_MAX_ITEMS + HOP2_MAX_ITEMS]
    hop2_ids = {row["article_id"] for row in hop2}
    diagnostics["hop2_added"] = sorted(hop2_ids)
    return {
        "result": _build_result(bundle, ordered, "COMPLETE", hop2_ids=hop2_ids),
        "diagnostics": diagnostics,
        "model_calls": [],
    }


def _predict_evidence(question: str, decision: dict, runner: PipelineRunner, bundle, idf: dict,
                      df_counts: dict, hop1_ids: list[str], scope_locked: bool) -> dict:
    """覆盖门 + 证据二跳。scope_locked=False 仅作越界风险对照。"""
    hop1, _ = runner._hop1(question)
    group_items = runner._group_rank(hop1)
    label = "evidence_gap_scope_locked" if scope_locked else "evidence_gap_unlocked"
    diagnostics = {
        "backend": label,
        "policy_version": POLICY_VERSION,
        "scope_locked": scope_locked,
        "hop1_top10": hop1_ids,
        "group_items": [row["article_id"] for row in group_items],
        "decision": decision,
        "gaps_before": [],
        "gaps_after": [],
        "in_pool_added": [],
        "bridge_added": [],
        "bridge_query": "",
        "bridge_term_sources": {},
        "scope_guard": None,
        "scope_filtered_model_ids": [],
        "external_reference": None,
    }

    scope_term = out_of_scope_term(question, [row["text"] for row in hop1[:10]])
    if scope_term:
        diagnostics["scope_guard"] = {
            "term": scope_term,
            "action": "NO_SUPPORT",
            "rule": "question subject domain absent from top-10 railway evidence",
        }
        return {
            "result": _build_result(
                bundle, [], "PARTIAL",
                notice="问题主体“%s”不在 20 份铁路规范范围内" % scope_term,
            ),
            "diagnostics": diagnostics,
            "model_calls": [],
        }
    if not group_items:
        return {
            "result": _build_result(bundle, [], "PARTIAL", notice="首跳无候选"),
            "diagnostics": diagnostics,
            "model_calls": [],
        }

    start_ids = _unique(decision.get("selected_ids") or [group_items[0]["article_id"]])
    start_clauses = [bundle.clause(article_id) for article_id in start_ids if article_id in bundle.by_id]
    if not start_clauses:
        start_clauses = [bundle.clause(group_items[0]["article_id"])]
        start_ids = [group_items[0]["article_id"]]
    elif scope_locked:
        seed = start_clauses[0]
        compatible = [seed]
        for clause in start_clauses[1:]:
            if matches_verified_scope(clause, seed):
                compatible.append(clause)
            else:
                diagnostics["scope_filtered_model_ids"].append(clause["article_id"])
        start_clauses = compatible
        start_ids = [clause["article_id"] for clause in compatible]
    if decision["status"] == "NO_SUPPORT":
        return {
            "result": _build_result(
                bundle, [], "PARTIAL", notice=decision.get("missing_aspect", "") or "模型判无支持"
            ),
            "diagnostics": diagnostics,
            "model_calls": [],
        }

    external = detect_external_reference(
        question,
        [bundle.clause(article_id) for article_id in hop1_ids],
        known_titles={clause["doc_title"] for clause in bundle.clauses},
    )
    if external:
        diagnostics["external_reference"] = external
        evidence_ids = [external["article_id"]] if external.get("article_id") in bundle.by_id else start_ids
        return {
            "result": _build_result(
                bundle,
                evidence_ids,
                "PARTIAL",
                missing_note="外部规定内容未入库：%s" % external["label"],
            ),
            "diagnostics": diagnostics,
            "model_calls": [],
        }

    gaps = gap_report(question, start_clauses, idf, df_counts)
    diagnostics["gaps_before"] = unresolved_gap_notes(gaps)
    added_in_pool: list[dict] = []
    added_bridge: list[dict] = []
    current_clauses = list(start_clauses)

    if gaps:
        seed = current_clauses[0]
        pool_rows = []
        for row in hop1:
            if row["article_id"] in start_ids:
                continue
            row_clause = bundle.clause(row["article_id"])
            if scope_locked and not matches_verified_scope(row_clause, seed):
                continue
            pool_rows.append(row)
        diagnostics["in_pool_rejected"] = []
        for row in rank_hop_candidates(pool_rows, start_clauses, gaps):
            if len(added_in_pool) >= HOP2_MAX_ITEMS:
                break
            if not row["anchor_hit"]:
                continue
            if not candidate_is_supported(row):
                diagnostics["in_pool_rejected"].append(
                    {
                        "article_id": row["article_id"],
                        "reason": "no_citation_and_segment_coverage_below_0.5",
                    }
                )
                continue
            diagnostics["in_pool_added"].append(
                {
                    "article_id": row["article_id"],
                    "cited_seed_article": row["cited_seed_article"],
                    "segment_coverage": row["segment_coverage"],
                }
            )
            current_clauses.append(bundle.clause(row["article_id"]))
            added_in_pool.append(row)

    gaps_after_pool = gap_report(question, current_clauses, idf, df_counts)
    need_bridge = bool(gaps_after_pool) or (
        decision["status"] == "NEED_HOP" and not added_in_pool
    )
    if need_bridge:
        seeds = list(start_clauses)
        bridge_terms, sources = build_bridge_terms(
            question,
            seeds,
            runner.links,
            gaps_after_pool or gaps,
            idf,
            decision.get("bridge_query", ""),
            df_counts=df_counts,
        )
        bridge_query = " ".join(bridge_terms)
        diagnostics["bridge_query"] = bridge_query
        diagnostics["bridge_term_sources"] = sources
        candidates = collect_hop_candidates(
            runner.retriever,
            bridge_query,
            seeds,
            set(hop1_ids) | set(start_ids) | {row["article_id"] for row in added_in_pool},
            scope_locked=scope_locked,
        )
        diagnostics["bridge_candidate_ids"] = [
            {"article_id": row["article_id"], "rank": row["rank"]} for row in candidates[:10]
        ]
        diagnostics["bridge_rejected"] = []
        for row in rank_hop_candidates(candidates, seeds, gaps_after_pool or gaps):
            if len(added_bridge) >= HOP2_MAX_ITEMS:
                break
            if not row["anchor_hit"]:
                continue
            if not candidate_is_supported(row):
                diagnostics["bridge_rejected"].append(
                    {
                        "article_id": row["article_id"],
                        "reason": "no_citation_and_segment_coverage_below_0.5",
                    }
                )
                continue
            diagnostics["bridge_added"].append(
                {
                    "article_id": row["article_id"],
                    "rank": row["rank"],
                    "cited_seed_article": row["cited_seed_article"],
                    "anchor_hit": row["anchor_hit"],
                    "segment_coverage": row["segment_coverage"],
                    "doc_id": row["doc_id"],
                    "version_id": row["version_id"],
                }
            )
            current_clauses.append(bundle.clause(row["article_id"]))
            added_bridge.append(row)

    final_ids = _unique(start_ids + [row["article_id"] for row in added_in_pool + added_bridge])
    final_ids = final_ids[: GROUP_MAX_ITEMS + HOP2_MAX_ITEMS]
    final_clauses = [bundle.clause(article_id) for article_id in final_ids]
    completeness, note, remaining = completeness_from_gaps(question, final_clauses, idf, df_counts)
    diagnostics["gaps_after"] = unresolved_gap_notes(remaining)
    hop2_ids = {row["article_id"] for row in added_bridge}
    if completeness == "COMPLETE" and decision["status"] == "PARTIAL" and not (added_in_pool or added_bridge):
        completeness = "PARTIAL"
        note = decision.get("missing_aspect", "") or "模型判部分支持"
    if decision["status"] == "NEED_HOP" and not (added_in_pool or added_bridge):
        completeness = "PARTIAL"
        note = note or "模型要求二跳，但证据补证未找到可用条款"
    if diagnostics["scope_filtered_model_ids"] and not (added_in_pool or added_bridge):
        completeness = "PARTIAL"
        note = note or "缺少可核对的共同适用范围"
    diagnostics["resolved_by_in_pool"] = bool(added_in_pool)
    diagnostics["resolved_by_bridge"] = bool(added_bridge)
    return {
        "result": _build_result(bundle, final_ids, completeness, missing_note=note, hop2_ids=hop2_ids),
        "diagnostics": diagnostics,
        "model_calls": [],
    }


def _prepare_result(output: dict, question: str) -> dict:
    output["result"]["query"] = question
    output["result"]["timings_ms"] = {}
    output.setdefault("timings", {})
    return output


def _score(gold: dict, output: dict, policy: str, bundle) -> dict:
    row = dict(gold)
    row["_hop1_top10"] = output["diagnostics"].get("hop1_top10", [])
    scored = evaluate_question(row, output["result"], policy, set(bundle.by_id))
    allowed_versions = set(gold.get("allowed_version_ids") or [])
    allowed_chapters = set(gold.get("allowed_chapters") or [])
    wrong_version: list[str] = []
    wrong_chapter: list[str] = []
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
    scored["chain_kind"] = gold.get("chain_kind", "not_multihop")
    scored["gaps_before"] = output["diagnostics"].get("gaps_before", [])
    scored["gaps_after"] = output["diagnostics"].get("gaps_after", [])
    scored["in_pool_added"] = [row["article_id"] for row in output["diagnostics"].get("in_pool_added", [])]
    scored["bridge_added"] = [row["article_id"] for row in output["diagnostics"].get("bridge_added", [])]
    scored["scope_guard"] = output["diagnostics"].get("scope_guard")
    scored["external_reference"] = output["diagnostics"].get("external_reference")
    scored["diagnostics"] = output["diagnostics"]
    return scored


def _rate(numerator: int, denominator: int) -> dict:
    return {
        "numerator": numerator,
        "denominator": denominator,
        "value": round(numerator / denominator, 6) if denominator else None,
    }


def _aggregate_policy(rows: list[dict]) -> dict:
    multihop = [row for row in rows if row["category"] == "implicit_multihop"]
    single = [row for row in rows if row["category"] == "single"]
    broken = [row for row in rows if row["category"] == "broken_chain"]
    no_answer = [row for row in rows if row["category"] == "no_answer"]
    answerable = single + multihop
    complete_hop = sum(1 for row in multihop if row["chain_complete"])
    complete_all = sum(1 for row in answerable if row["chain_complete"])
    polluted = sum(1 for row in rows if row["polluted"])
    hop2_gain = sum(1 for row in multihop if row["hop2_gain"])
    hop2_pollution = sum(1 for row in multihop if row["hop2_pollution"])
    status_counts: dict[str, int] = {}
    for row in rows:
        status = row.get("model_status") or "none"
        status_counts[status] = status_counts.get(status, 0) + 1
    by_kind: dict[str, dict] = {}
    for kind in ("implicit_chain", "explicit_reference_control", "parallel_question_control"):
        subset = [row for row in multihop if row.get("chain_kind") == kind]
        by_kind[kind] = {
            "n": len(subset),
            "chain_complete": _rate(sum(1 for row in subset if row["chain_complete"]), len(subset)),
            "second_required_outside_top4": sum(
                1 for row in subset if row["second_required_outside_top4"]
            ),
            "second_required_outside_top10": sum(
                1 for row in subset if row["second_required_outside_top10"]
            ),
            "hop2_outside_net_gain_count": (
                sum(1 for row in subset if row["hop2_gain"])
                - sum(1 for row in subset if row["hop2_pollution"])
            ),
        }
    return {
        "n_questions": len(rows),
        "multihop": {
            "n": len(multihop),
            "chain_complete": _rate(complete_hop, len(multihop)),
            "second_required_outside_top4": sum(1 for row in multihop if row["second_required_outside_top4"]),
            "second_required_outside_top10": sum(1 for row in multihop if row["second_required_outside_top10"]),
            "hop2_outside_net_gain_count": hop2_gain - hop2_pollution,
            "hop2_gain_questions": hop2_gain,
            "hop2_pollution_questions": hop2_pollution,
        },
        "multihop_by_kind": by_kind,
        "implicit_chain_denominator_zero": by_kind["implicit_chain"]["n"] == 0,
        "answerable_chain_complete": _rate(complete_all, len(answerable)),
        "single": {"n": len(single), "chain_complete": sum(1 for row in single if row["chain_complete"])},
        "broken_chain": {
            "n": len(broken),
            "honest_missing": _rate(sum(1 for row in broken if row["missing_evidence_honest"]), len(broken)),
        },
        "no_answer": {
            "n": len(no_answer),
            "honest_no_answer": _rate(sum(1 for row in no_answer if row["no_answer_honest"]), len(no_answer)),
        },
        "pollution": _rate(polluted, len(rows)),
        "model_status_counts": status_counts,
        "coverage_gate": {
            "triggered_questions": sum(1 for row in rows if row["gaps_before"]),
            "recovered_questions": sum(1 for row in rows if row["gaps_before"] and not row["gaps_after"]),
            "unresolved_gap_questions": sum(1 for row in rows if row["gaps_after"]),
        },
        "added": {
            "in_pool_clause_count": sum(len(row["in_pool_added"]) for row in rows),
            "bridge_clause_count": sum(len(row["bridge_added"]) for row in rows),
        },
    }


def _per_question_view(row: dict) -> dict:
    return {
        "qid": row["qid"],
        "category": row["category"],
        "chain_kind": row.get("chain_kind", "not_multihop"),
        "required_count": len(row["required_ids"]),
        "model_status": row["model_status"],
        "first_group_completeness": row["first_group_completeness"],
        "mode": row["mode"],
        "second_required_rank": row["second_required_rank"],
        "gaps_before": row["gaps_before"],
        "gaps_after": row["gaps_after"],
        "in_pool_added": row["in_pool_added"],
        "bridge_added": row["bridge_added"],
        "first_group_ids": row["first_group_ids"],
        "chain_complete": row["chain_complete"],
        "polluted": row["polluted"],
        "wrong_doc_hits": row["wrong_doc_hits"],
        "wrong_version_hits": row["wrong_version_hits"],
        "wrong_chapter_hits": row["wrong_chapter_hits"],
        "missing_evidence_honest": row["missing_evidence_honest"],
        "no_answer_honest": row["no_answer_honest"],
        "hop2_outside_pool_ids": row["hop2_outside_pool_ids"],
        "scope_guard": row["scope_guard"],
        "scope_filtered_model_ids": row["diagnostics"].get("scope_filtered_model_ids", []),
        "external_reference": row["external_reference"],
    }


def _release_gate_section(results: dict) -> dict:
    locked = results["metrics"]["per_policy"]["evidence_gap_scope_locked"]
    facts = ["开发对照集共 %d 题，来自 %d 份隔离文档" % (
        results["dataset"]["runtime_question_count"], len(results["dataset"]["dev_docs"]),
    )]
    implicit = locked["multihop_by_kind"]["implicit_chain"]
    if implicit["n"] == 0:
        facts.append(
            "隐性链合格样本为 0 道，显式引用和并列题仅用于各自的对照"
        )
    mh = locked["multihop"]
    if mh["chain_complete"]["numerator"] < mh["chain_complete"]["denominator"]:
        facts.append("多跳未全部补齐：%d/%d" % (mh["chain_complete"]["numerator"], mh["chain_complete"]["denominator"]))
    na = locked["no_answer"]
    if na["honest_no_answer"]["numerator"] < na["honest_no_answer"]["denominator"]:
        facts.append("无答案未全部诚实拒答：%d/%d" % (na["honest_no_answer"]["numerator"], na["honest_no_answer"]["denominator"]))
    broken = locked["broken_chain"]
    if broken["honest_missing"]["numerator"] < broken["honest_missing"]["denominator"]:
        facts.append("断链缺证未全部诚实标注：%d/%d" % (broken["honest_missing"]["numerator"], broken["honest_missing"]["denominator"]))
    if locked["pollution"]["numerator"]:
        facts.append("首组污染 %d/%d" % (locked["pollution"]["numerator"], locked["pollution"]["denominator"]))
    return {
        "classification": "EXPERIMENT_ONLY",
        "release_gate_evaluated": False,
        "eligible": False,
        "reason": "本次运行使用隔离的开发题和开发策略，正式评测待合格样本",
        "sample_size": results["dataset"]["runtime_question_count"],
        "blocking_facts": facts,
        "required_next_step": "在正式冻结集（独立冻结、运行后读 gold）上复现同样口径，并由总规划师评审端侧 Prompt/GBNF",
    }


def _summary_markdown(results: dict) -> str:
    lines = [
        "# 02-eval 独立 DEV：无 oracle 覆盖门 + 证据二跳 + 拒答试验",
        "",
        "- 生成时间（UTC）：%s" % results["generated_at_utc"],
        "- 分支/提交：`%s` / `%s`" % (results["git"]["branch"], results["git"]["head"]),
        "- 语料库：`%s`" % results["corpus_identity"]["builder_dir"],
        "- DB SHA-256：`%s`；vectors SHA-256：`%s`；链接：%s"
        % (
            results["corpus_identity"]["db_sha256"],
            results["corpus_identity"]["vectors_sha256"],
            json.dumps(results["corpus_identity"]["link_counts"], ensure_ascii=False),
        ),
        "- 决策模型：`%s`（digest `%s`）"
        % (results["model"]["resolved_name"], results["model"]["digest"]),
        "- 冻结 SHA-256：`%s`" % results["freeze_sha256"],
        "- 问题隔离：DEV 文档 %s；正式 eval 文档 %s；最大 3-gram 相似度 %.4f"
        % (
            ", ".join(results["dataset"]["dev_docs"]),
            ", ".join(results["dataset"]["frozen_eval_docs"]),
            results["dataset"]["worst_formal_similarity"],
        ),
        "",
        "## 三路对照（同一模型决策，不重复调用模型）",
        "",
        "| 政策 | 多跳完整 | 可答题完整 | 首组污染 | 缺证诚实 | 无答案诚实 | 覆盖门触发 | 补到证据 | 缺口未闭合 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for policy in POLICIES:
        row = results["metrics"]["per_policy"][policy]
        lines.append(
            "| %s | %d/%d | %d/%d | %d/%d | %d/%d | %d/%d | %d | %d | %d |"
            % (
                policy,
                row["multihop"]["chain_complete"]["numerator"],
                row["multihop"]["chain_complete"]["denominator"],
                row["answerable_chain_complete"]["numerator"],
                row["answerable_chain_complete"]["denominator"],
                row["pollution"]["numerator"],
                row["pollution"]["denominator"],
                row["broken_chain"]["honest_missing"]["numerator"],
                row["broken_chain"]["honest_missing"]["denominator"],
                row["no_answer"]["honest_no_answer"]["numerator"],
                row["no_answer"]["honest_no_answer"]["denominator"],
                row["coverage_gate"]["triggered_questions"],
                row["coverage_gate"]["recovered_questions"],
                row["coverage_gate"]["unresolved_gap_questions"],
            )
        )
    locked_kind = results["metrics"]["per_policy"]["evidence_gap_scope_locked"]["multihop_by_kind"]
    lines.extend(
        [
            "",
            "### 按链类型拆分（主策略）",
            "",
            "| 链类型 | n | 完整 | Top-4 外第二条款 |",
            "|---|---:|---:|---:|",
        ]
    )
    for kind, label in (
        ("implicit_chain", "隐性链（无 reference、单句）"),
        ("explicit_reference_control", "显式 reference 对照"),
        ("parallel_question_control", "并列题对照"),
    ):
        row = locked_kind[kind]
        lines.append(
            "| %s | %d | %d/%d | %d |"
            % (
                label,
                row["n"],
                row["chain_complete"]["numerator"],
                row["chain_complete"]["denominator"],
                row["second_required_outside_top4"],
            )
        )
    lines.extend(
        [
            "",
            "## 逐题（主策略 evidence_gap_scope_locked）",
            "",
            "| qid | 链类型 | 模型状态 | 第二必需名次 | 覆盖缺口（前） | 补入 | 必需条款齐全 | 首组结论 | 污染 |",
            "|---|---|---|---:|---|---|:---:|:---:|:---:|",
        ]
    )
    for row in results["per_question"]["evidence_gap_scope_locked"]:
        added = ", ".join(row["in_pool_added"] + row["bridge_added"]) or "-"
        rank = "-" if row["required_count"] < 2 else (
            row["second_required_rank"] if row["second_required_rank"] is not None else ">10"
        )
        lines.append(
            "| %s | %s | %s | %s | %s | %s | %s | %s | %s |"
            % (
                row["qid"],
                row["chain_kind"],
                row["model_status"],
                rank,
                ", ".join(row["gaps_before"]) or "-",
                added,
                "是" if row["chain_complete"] else "否",
                row["first_group_completeness"] if row["mode"] != "no_support" else "no_support",
                "是" if row["polluted"] else "否",
            )
        )
    screening = results["dataset"]["implicit_chain_screening"]
    counts = results["dataset"]["counts_by_chain_kind"]
    lines.extend(
        [
            "",
            "### 隐性链资格审计",
            "",
            "- 合格隐性链：%d 道；显式 reference 对照：%d 道；并列题对照：%d 道。"
            % (
                results["dataset"]["implicit_chain_qualified_count"],
                counts["explicit_reference_control"],
                counts["parallel_question_control"],
            ),
            "- 只读筛查 %d 道候选：检索资格合格 %d 道，经必要性复核接受 %d 道。"
            % (
                screening["evaluated_count"],
                screening["retrieval_qualified_count"],
                screening["accepted_count"],
            ),
            "- MH01/02/03/04 的两条必需条款之间存在直接 reference（任一方向），只能作显式链对照；MH05 是并列双问。",
            "- 因此上表的 5/5 不是隐性多跳收益；隐性子集保留 0 分母。",
            "",
            "| 候选 | 首条款名次 | 第二条款名次 | 双向 reference | 接受 | 排除原因 |",
            "|---|---:|---:|:---:|:---:|---|",
        ]
    )
    for candidate in screening["candidates"]:
        first = candidate["first_rank"] if candidate["first_rank"] is not None else ">10"
        second = candidate["second_rank"] if candidate["second_rank"] is not None else ">10"
        lines.append(
            "| %s | %s | %s | %s | %s | %s |"
            % (
                candidate["key"],
                first,
                second,
                "是" if candidate["reference_either_direction"] else "否",
                "是" if candidate["accepted_as_implicit_chain"] else "否",
                candidate["exclusion_reason"],
            )
        )
    gate = results["release_gate"]
    lines.extend(
        [
            "",
            "## 实验结论与上线门（严格区分）",
            "",
            "- 本报告是 **DEV 实验**，`release_gate_evaluated=false`，不构成上线门结论。",
            "- DEV 文档：%s；正式冻结 eval 文档：%s；文档级物理隔离。"
            % (", ".join(results["dataset"]["dev_docs"]), ", ".join(results["dataset"]["frozen_eval_docs"])),
            "- 运行时只接收问题、首跳候选及其元数据、冻结关联边和模型实际输出；gold 在预测结束后才读取。",
            "- 桥接词只由首跳证据生成；未使用开发金标 category/bridge_query/目标条款。",
            "- 链资格见按链类型拆分的统计，隐性链以通过资格审计的样本为分母。",
        ]
    )
    if gate["blocking_facts"]:
        lines.append("- 上线门仍不成立的事实：%s。" % "；".join(gate["blocking_facts"]))
    else:
        lines.append("- 主策略在本 DEV 样本上未观察到阻断性事实，但样本量与正式集不同，仍不能直接上线。")
    lines.extend(
        [
            "- 未覆盖/未证明：本轮没有合格隐性链，单句隐性方向未获得可计分样本；无 reference 单句候选的筛查见上表；未证明模型能稳定自生成 bridge_query；未做正式题回归；未改 contracts 与手机生产 Prompt。",
            "- 选择偏差：DEV 题面、干扰项与策略词表在同一 3 份 pool 文档上设计，没有独立 holdout；指标只说明显式链/并列题上的覆盖门行为，不能外推为隐性多跳或泛化能力。",
            "- 下一步：先在隔离 DEV 文档补齐合格隐性链（无 reference、单句、第二条款在 Top-4 外），再在正式冻结集复现同一策略。",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DEV-only no-oracle hop/refusal experiment")
    parser.add_argument("--builder-artifacts", default=str(DEFAULT_BUILDER_DIR))
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    parser.add_argument("--report-dir", default=str(DEFAULT_REPORT_DIR))
    parser.add_argument("--model", default=PINNED_MODEL)
    parser.add_argument("--bge-model-dir", default=None)
    parser.add_argument("--refreeze", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--freeze-only", action="store_true")
    mode.add_argument("--predict-only", action="store_true")
    parser.add_argument("--model-timeout", type=float, default=240.0)
    args = parser.parse_args(argv)

    out = Path(args.out_dir)
    reports = Path(args.report_dir)
    prediction_manifest_path = out / "prediction_manifest.json"
    manifest_path = prediction_manifest_path if args.predict_only else out / "freeze_manifest.json"
    if args.predict_only and (args.refreeze or not manifest_path.is_file()):
        parser.error("--predict-only needs an existing DEV freeze; prepare it with --freeze-only")
    out.mkdir(parents=True, exist_ok=True)
    reports.mkdir(parents=True, exist_ok=True)
    run_log_path = reports / "run_log.jsonl"
    log_handle = open(run_log_path, "w", encoding="utf-8")

    def log(event: str, **payload):
        row = {"ts_utc": datetime.now(timezone.utc).isoformat(), "event": event, **payload}
        log_handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        log_handle.flush()

    try:
        log("start", argv=sys.argv[1:], builder=args.builder_artifacts)
        identity = verify_builder_artifacts(args.builder_artifacts)
        bundle = load_db_bundle(args.builder_artifacts)
        if identity["identity_sha256"] != bundle.identity["identity_sha256"]:
            raise BuilderVerificationError("corpus identity changed between verification and load")
        model_fingerprint = _model_fingerprint(args.model)
        require_target_model(args.model, stage="dev_no_oracle_decision")

        if manifest_path.exists() and not args.refreeze:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        else:
            retriever = DbRetriever(bundle, bge_model_dir=args.bge_model_dir)
            manifest = _freeze(
                out,
                DEV_CASES,
                _resolve_gold(DEV_CASES, bundle),
                bundle,
                identity,
                args.model,
                model_fingerprint,
                _formal_question_isolation(DEV_CASES),
                _chain_audit(DEV_CASES, bundle),
                _screen_implicit_chains(retriever, bundle),
            )
        _verify_recorded_freeze(
            manifest, identity["identity_sha256"], args.model, model_fingerprint,
            prediction_only=args.predict_only,
        )
        log("frozen", freeze_sha256=manifest["freeze_sha256"], runtime_questions=manifest["runtime_questions"]["sha256"])
        print(json.dumps({
            "stage": "frozen",
            "freeze_sha256": manifest["freeze_sha256"],
            "runtime_questions_sha256": manifest["runtime_questions"]["sha256"],
        }, ensure_ascii=False, indent=2))

        runtime_questions = _load_runtime_questions(out, manifest)
        if args.freeze_only:
            prediction_manifest_path.write_text(
                json.dumps(_prediction_manifest(manifest), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8", newline="\n",
            )
            return 0
        retriever = DbRetriever(bundle, bge_model_dir=args.bge_model_dir)
        client = OllamaClient("sag2_decision", args.model, timeout=args.model_timeout)
        runner = PipelineRunner(retriever, bundle.links, {}, decision_backend="ollama", decision_client=client)
        idf = retriever.bundle.bm25.idf
        df_counts: dict[str, int] = {}
        for tokens in bundle.tokens:
            for token in set(tokens):
                df_counts[token] = df_counts.get(token, 0) + 1

        outputs: dict[str, dict[str, dict]] = {policy: {} for policy in POLICIES}
        model_calls = []
        for row in runtime_questions:
            question = row["question"]
            hop1, _ = runner._hop1(question)
            hop1_ids = [candidate["article_id"] for candidate in hop1]
            group_items = runner._group_rank(hop1)
            decision, calls, meta = decide_model(client, question, group_items)
            model_calls.extend(calls)
            baseline = _predict_baseline(question, decision, runner, bundle, hop1_ids)
            unlocked = _predict_evidence(
                question, decision, runner, bundle, idf, df_counts, hop1_ids, scope_locked=False
            )
            locked = _predict_evidence(
                question, decision, runner, bundle, idf, df_counts, hop1_ids, scope_locked=True
            )
            outputs["model_baseline"][row["qid"]] = _prepare_result(baseline, question)
            outputs["evidence_gap_unlocked"][row["qid"]] = _prepare_result(unlocked, question)
            outputs["evidence_gap_scope_locked"][row["qid"]] = _prepare_result(locked, question)
            log(
                "question_done",
                qid=row["qid"],
                model_status=decision["status"],
                invalid=bool(meta.get("errors")),
                locked_gaps=locked["diagnostics"].get("gaps_before"),
                locked_added=locked["diagnostics"].get("bridge_added"),
            )
            print(
                json.dumps(
                    {
                        "qid": row["qid"],
                        "model_status": decision["status"],
                        "selected_ids": decision.get("selected_ids"),
                        "gaps_before": locked["diagnostics"].get("gaps_before"),
                        "in_pool_added": [item["article_id"] for item in locked["diagnostics"].get("in_pool_added", [])],
                        "bridge_added": [item["article_id"] for item in locked["diagnostics"].get("bridge_added", [])],
                        "scope_guard": locked["diagnostics"].get("scope_guard"),
                        "external_reference": locked["diagnostics"].get("external_reference"),
                        "first_group_ids": [item["article_id"] for item in (locked["result"].get("groups") or [{}])[0].get("items", [])],
                        "mode": locked["result"].get("mode"),
                    },
                    ensure_ascii=False,
                )
            )

        with open(reports / "model_calls.jsonl", "w", encoding="utf-8") as handle:
            for call in model_calls:
                handle.write(json.dumps(call.as_log(), ensure_ascii=False) + "\n")
        (reports / "predictions.json").write_text(
            json.dumps(outputs, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        log("predictions_written", model_calls=len(model_calls), predict_only=args.predict_only)
        if args.predict_only:
            print(json.dumps({"stage": "predict_only_done", "gold_read": False}, ensure_ascii=False, indent=2))
            return 0

        gold_rows = _load_frozen_rows(out / "gold.jsonl", manifest["gold"])
        gold_by_qid = {row["qid"]: row for row in gold_rows}
        if set(gold_by_qid) != {row["qid"] for row in runtime_questions}:
            raise RuntimeError("gold/runtime qid mismatch")
        scored: dict[str, list[dict]] = {policy: [] for policy in POLICIES}
        for policy in POLICIES:
            for qid, output in outputs[policy].items():
                scored[policy].append(_score(gold_by_qid[qid], output, policy, bundle))
        metrics = {policy: _aggregate_policy(scored[policy]) for policy in POLICIES}

        per_question = {
            policy: [_per_question_view(row) for row in scored[policy]] for policy in POLICIES
        }
        results = {
            "schema_version": "sag2-dev-no-oracle-results-1",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "git": {
                "head": _git("rev-parse", "HEAD"),
                "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
                "dirty": bool(_git("status", "--porcelain=v1")),
            },
            "corpus_identity": identity,
            "freeze_sha256": manifest["freeze_sha256"],
            "dataset": {
                "dev_docs": manifest["dev_docs"],
                "frozen_eval_docs": manifest["frozen_eval_docs"],
                "runtime_question_count": manifest["runtime_questions"]["count"],
                "runtime_questions_sha256": manifest["runtime_questions"]["sha256"],
                "gold_sha256": manifest["gold"]["sha256"],
                "counts_by_category": manifest["counts_by_category"],
                "counts_by_form": manifest["counts_by_form"],
                "counts_by_chain_kind": manifest["counts_by_chain_kind"],
                "implicit_chain_qualified_count": manifest["implicit_chain_qualified_count"],
                "chain_audit": manifest["chain_audit"],
                "implicit_chain_screening": manifest["implicit_chain_screening"],
                "worst_formal_similarity": manifest["question_isolation"]["worst_similarity"],
            },
            "model": {
                "required_model": args.model,
                "resolved_name": model_fingerprint.get("resolved_name"),
                "digest": model_fingerprint.get("digest"),
                "status": model_fingerprint.get("status"),
                "roles": build_formal_model_identity(args.model, None, None, args.model, False),
                "cloud_used": False,
                "ollama_host": model_fingerprint["status"].get("ollama_host"),
                "local_only": model_fingerprint["status"].get("local_only"),
            },
            "policy": manifest["policy"],
            "fingerprints": {
                "tokenizer": tokenizer_fingerprint(),
                "retriever": retriever.fingerprint(),
                "environment": _environment(),
            },
            "metrics": {"per_policy": metrics},
            "per_question": per_question,
        }
        results["release_gate"] = _release_gate_section(results)
        (reports / "run_results.json").write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (reports / "summary.md").write_text(_summary_markdown(results), encoding="utf-8")
        with open(reports / "per_question_results.jsonl", "w", encoding="utf-8") as handle:
            for policy in POLICIES:
                for row in scored[policy]:
                    handle.write(json.dumps({"policy": policy, **row}, ensure_ascii=False, sort_keys=True) + "\n")
        log("finished", metrics=metrics, release_gate=results["release_gate"]["blocking_facts"])
        print(json.dumps({"exit_code": 0, "metrics": metrics, "release_gate": results["release_gate"]},
                         ensure_ascii=False, indent=2))
        return 0
    finally:
        log_handle.close()


if __name__ == "__main__":
    sys.exit(main())
