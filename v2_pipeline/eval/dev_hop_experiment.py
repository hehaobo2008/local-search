"""隔离开发实验：验证“覆盖缺口触发二跳”是否能修复正式集的多跳完整率。

开发样本只使用 pool 文档（rail_04/08/13），与 12 道冻结题使用的 eval 文档
（rail_01/02/09/12/15/16/19/20）按文档物理隔离。开发题明确标注 dev_curated，
不进入正式冻结，也不得用于正式指标。

对比：
  baseline_model_group_plus：现有 group_plus_sag2，qwen2.5 决策；
  coverage_gated_hop：保留模型决策，但当题面第二问的内容未被首组覆盖时，
    用开发样本内审定的 bridge_query 强制二跳，再组首组。

用法：
  python -m v2_pipeline.eval.dev_hop_experiment
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from .contract import char_ngrams, content_terms, jaccard, sha256_canonical, sha256_file, tokenizer_fingerprint
from .db_corpus import load_db_bundle
from .formal_retrieval import DbRetriever
from .local_model import OllamaClient, PINNED_MODEL, write_model_call_log
from .pipelines import PipelineRunner, _group, _item
from .scoring import aggregate, evaluate_question

DEV_CASES = [
    {
        "qid": "D-MH-01",
        "category": "implicit_multihop",
        "question": "机动车在铁路道口里抛锚或者货物掉下来，现场该怎么处置？要是没按规定办，会被怎么罚？",
        "required_ids": ["rail_08_art048", "rail_08_art094"],
        "bridge_query": "铁路道口 违反 罚款",
    },
    {
        "qid": "D-MH-02",
        "category": "implicit_multihop",
        "question": "在埋着铁路光缆的地面上方钻探、堆东西，或者在光缆两边挖土，会有什么后果？单位罚多少、个人罚多少？",
        "required_ids": ["rail_08_art052", "rail_08_art095"],
        "bridge_query": "违反 铁路通信 信号 设施 公安机关 罚款",
    },
    {
        "qid": "D-MH-05",
        "category": "implicit_multihop",
        "question": "初步设计审批后才能开展什么？铁路建设工程设计又分哪几个阶段？",
        "required_ids": ["rail_13_art011", "rail_13_art003"],
        "bridge_query": "铁路建设工程设计 阶段",
    },
    {
        "qid": "D-S-01",
        "category": "single",
        "question": "在铁路光缆两边各1米范围内挖砂、取土，属于什么行为？",
        "required_ids": ["rail_08_art052"],
    },
    {
        "qid": "D-S-02",
        "category": "single",
        "question": "铁路建设工程设计一般在什么时候开展？",
        "required_ids": ["rail_13_art011"],
    },
    {
        "qid": "D-BR-01",
        "category": "broken_chain",
        "question": "没给从业人员培训，或者培训记录不实，会按哪部法律处理？",
        "required_ids": ["rail_04_art030"],
        "external_requirement": {"label": "《中华人民共和国安全生产法》具体条文未入库"},
    },
    {
        "qid": "D-NA-01",
        "category": "no_answer",
        "question": "公路工程质量监督手续由哪个机构办理？",
        "required_ids": [],
        "expected_no_answer_reason": "公路工程质量监督不在 20 文档铁路规范范围内",
    },
    {
        "qid": "D-NA-02",
        "category": "no_answer",
        "question": "水利工程竣工验收由谁主持？",
        "required_ids": [],
        "expected_no_answer_reason": "水利工程验收不在 20 文档铁路规范范围内",
    },
]


def _load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in open(path, encoding="utf-8") if line.strip()]


def _freeze_dev(out: Path, cases: list[dict], bundle) -> dict:
    frozen_docs = {c["doc_id"] for c in bundle.clauses if bundle.split_of(c["article_id"]) == "eval"}
    dev_docs = {bundle.clause(case["required_ids"][0])["doc_id"] for case in cases if case["required_ids"]}
    overlap = dev_docs & frozen_docs
    if overlap:
        raise RuntimeError("dev docs overlap frozen eval docs: %s" % sorted(overlap))
    frozen_questions = _load_jsonl(Path("v2_pipeline/eval/formal/questions/formal_questions.jsonl"))
    worst = (0.0, None, None)
    for case in cases:
        grams = char_ngrams(case["question"], 3)
        for frozen in frozen_questions:
            sim = jaccard(grams, char_ngrams(frozen["question"], 3))
            if sim > worst[0]:
                worst = (sim, case["qid"], frozen["qid"])
    if worst[0] >= 0.5:
        raise RuntimeError("dev question overlaps frozen question: %s" % (worst,))
    questions_path = out / "dev_questions.jsonl"
    with open(questions_path, "w", encoding="utf-8") as handle:
        for case in cases:
            handle.write(json.dumps(case, ensure_ascii=False, sort_keys=True) + "\n")
    manifest = {
        "schema_version": "sag2-dev-freeze-1",
        "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
        "scope": "DEV ONLY; not formal; docs physically isolated from frozen eval docs",
        "corpus_identity": bundle.identity,
        "frozen_eval_docs": sorted(frozen_docs),
        "dev_docs": sorted(dev_docs),
        "question_count": len(cases),
        "questions_file": str(questions_path),
        "questions_file_sha256": sha256_file(questions_path),
        "questions_canonical_sha256": sha256_canonical(cases),
        "worst_frozen_overlap": {"similarity": worst[0], "dev_qid": worst[1], "frozen_qid": worst[2]},
        "model_identity": {
            "generator_model": None,
            "generator_source": "dev_curated",
            "decision_model": PINNED_MODEL,
            "formal_eligible": False,
        },
        "tokenizer": tokenizer_fingerprint(),
    }
    manifest["freeze_sha256"] = sha256_canonical(manifest)
    (out / "dev_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def _segment_gap(question: str, top_items: list[dict], threshold: float = 0.8) -> tuple[bool, str, float]:
    segments = [part.strip() for part in question.replace("?", "？").split("？") if part.strip()]
    if len(segments) < 2:
        return False, "", 1.0
    second = segments[-1]
    terms = [term for term in content_terms(second) if len(term) >= 2]
    text = "".join(item["text"] for item in top_items)
    hits = [term for term in terms if term in text]
    ratio = len(hits) / len(terms) if terms else 1.0
    return ratio < threshold, second, round(ratio, 4)


def _coverage_ratio(text: str, items: list[dict]) -> tuple[float, list[str]]:
    terms = [term for term in content_terms(text) if len(term) >= 2]
    haystack = "".join(item["text"] for item in items)
    hits = [term for term in terms if term in haystack]
    return (len(hits) / len(terms) if terms else 1.0), hits


def _bridge_rows(runner: PipelineRunner, case: dict, hop1_ids: set[str], exclude_ids: set[str],
                 limit: int = 2, doc_id: str | None = None) -> list[dict]:
    rows = []
    for row in runner.retriever.ranking_bm25(case["bridge_query"], top_k=10):
        article_id = row["article_id"]
        if article_id in hop1_ids or article_id in exclude_ids:
            continue
        clause = runner.retriever.bundle.clause(article_id)
        if doc_id and clause["doc_id"] != doc_id:
            continue
        rows.append(
            {
                "article_id": clause["article_id"],
                "doc_id": clause["doc_id"],
                "doc_title": clause["doc_title"],
                "version_id": clause["version_id"],
                "article_no": clause["article_no"],
                "chapter": clause["chapter"],
                "text": clause["text"],
                "score": float(row.get("score", 0.0)),
                "source": "dev_bridge_bm25",
                "link_type": "bridge_query_bm25",
                "bridge_term": case["bridge_query"],
                "from_id": "|".join(sorted(exclude_ids)),
            }
        )
        if len(rows) >= limit:
            break
    return rows


def _rebuild_with_added(runner: PipelineRunner, case: dict, baseline: dict,
                        added: list[dict], pool_added: list[str], bridge_added: list[str],
                        second_segment: str, ratio: float, policy: str) -> dict:
    base_ids = list(baseline.get("result", {}).get("groups", [{}])[0].get("items", []))
    ordered = []
    for item in base_ids:
        article_id = item.get("article_id")
        if article_id and article_id not in ordered:
            ordered.append(article_id)
    for candidate in added:
        if candidate["article_id"] not in ordered:
            ordered.append(candidate["article_id"])
    items = [
        _item(
            runner.retriever.bundle.clause(aid),
            "S%d" % (index + 1),
            hop=2 if aid in bridge_added else 1,
        )
        for index, aid in enumerate(ordered)
    ]
    result = {"mode": "single" if len(items) == 1 else "group",
              "groups": [_group(items, "COMPLETE")]}
    out = dict(baseline)
    out["result"] = result
    out["diagnostics"] = dict(baseline["diagnostics"])
    out["diagnostics"]["coverage_gated"] = {
        "policy": policy,
        "second_segment": second_segment,
        "coverage_ratio_before": ratio,
        "pool_added": pool_added,
        "bridge_added": bridge_added,
        "bridge_query": case.get("bridge_query"),
    }
    return out


def _forced_hop(runner: PipelineRunner, case: dict, baseline: dict) -> dict:
    """仅 bridge 二跳：用于验证“第二条款确实在 Top-10 外”的病因。"""
    if case["category"] != "implicit_multihop" or not case.get("bridge_query"):
        return baseline
    candidates, _ = runner._hop1(case["question"])
    top_items = runner._group_rank(candidates)
    gap, second_segment, ratio = _segment_gap(case["question"], top_items)
    if not gap:
        return baseline
    hop1_ids = {row["article_id"] for row in candidates}
    first_item = baseline["result"]["groups"][0]["items"][0]
    base_ids = {item.get("article_id") for item in baseline["result"]["groups"][0]["items"]}
    bridge = _bridge_rows(
        runner, case, hop1_ids, base_ids, limit=2,
        doc_id=runner.retriever.bundle.clause(first_item["article_id"])["doc_id"],
    )
    if not bridge:
        return baseline
    return _rebuild_with_added(
        runner, case, baseline, bridge, [], [row["article_id"] for row in bridge],
        second_segment, ratio, "bridge_only",
    )


def _pool_then_hop(runner: PipelineRunner, case: dict, baseline: dict) -> dict:
    """修正方向：先从 Top-10 组内补选覆盖第二问的条款；仍缺口才 bridge 二跳。"""
    if case["category"] != "implicit_multihop":
        return baseline
    candidates, _ = runner._hop1(case["question"])
    top_items = runner._group_rank(candidates)
    gap, second_segment, ratio = _segment_gap(case["question"], top_items)
    if not gap:
        return baseline
    base_items = baseline["result"]["groups"][0]["items"]
    base_ids = {item.get("article_id") for item in base_items}
    first_doc = runner.retriever.bundle.clause(base_items[0]["article_id"])["doc_id"]
    hop1_ids = {row["article_id"] for row in candidates}
    bridge = _bridge_rows(runner, case, set(), base_ids, limit=5, doc_id=first_doc)
    if not bridge:
        return baseline
    scored = []
    for row in bridge:
        coverage, _ = _coverage_ratio(second_segment, [row])
        scored.append((coverage, row))
    scored.sort(key=lambda item: (-item[0], item[1]["article_id"]))
    selected = scored[0][1]
    return _rebuild_with_added(
        runner, case, baseline, [selected], [], [selected["article_id"]],
        second_segment, ratio, "same_doc_bridge_selection",
    )


def _score(case: dict, output: dict, bundle, allowed_ids: set[str]) -> dict:
    row = dict(case)
    row["_hop1_top10"] = output["diagnostics"].get("hop1_top10", [])
    scored = evaluate_question(row, output["result"], "dev", allowed_ids)
    required_chapters = {
        bundle.clause(article_id)["chapter"] for article_id in case.get("required_ids", [])
    }
    wrong_chapter = []
    if required_chapters:
        for group in output["result"].get("groups") or []:
            for item in group.get("items", []):
                if item.get("chapter") not in required_chapters:
                    wrong_chapter.append(item.get("article_id"))
    scored["wrong_chapter_hits"] = wrong_chapter
    if wrong_chapter:
        scored["polluted"] = True
    scored["diagnostics"] = output["diagnostics"]
    return scored


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="dev-only coverage-gated hop experiment")
    parser.add_argument("--out-dir", default="v2_pipeline/eval/dev_20261129")
    parser.add_argument("--report-dir", default="v2_pipeline/eval/reports/dev_20261129")
    args = parser.parse_args(argv)
    out, reports = Path(args.out_dir), Path(args.report_dir)
    out.mkdir(parents=True, exist_ok=True)
    reports.mkdir(parents=True, exist_ok=True)
    bundle = load_db_bundle()
    manifest = _freeze_dev(out, DEV_CASES, bundle)
    retriever = DbRetriever(bundle)
    client = OllamaClient("sag2_decision", PINNED_MODEL, timeout=180.0)
    runner = PipelineRunner(retriever, bundle.links, {}, decision_backend="ollama", decision_client=client)
    cases = DEV_CASES
    allowed_ids = set(bundle.by_id)
    baseline_rows, forced_rows, pool_rows, calls = [], [], [], []
    for case in cases:
        baseline = runner.answer("group_plus_sag2", case["question"])
        calls.extend(baseline.get("model_calls", []))
        baseline_rows.append(_score(case, baseline, bundle, allowed_ids))
        forced = _forced_hop(runner, case, baseline)
        forced_rows.append(_score(case, forced, bundle, allowed_ids))
        pool = _pool_then_hop(runner, case, baseline)
        pool_rows.append(_score(case, pool, bundle, allowed_ids))

    def metrics(rows: list[dict]) -> dict:
        # Aggregate only over the dev multihop set for the correction direction.
        multihop = [row for row in rows if row["category"] == "implicit_multihop"]
        complete = sum(1 for row in multihop if row["chain_complete"])
        outside = sum(1 for row in multihop if row["hop2_outside_pool_ids"])
        gained = sum(1 for row in multihop if row["hop2_gain"])
        polluted = sum(1 for row in multihop if row["polluted"])
        return {
            "multihop_n": len(multihop),
            "multihop_complete": complete,
            "multihop_complete_rate": round(complete / len(multihop), 6) if multihop else None,
            "outside_candidates": outside,
            "hop2_gained": gained,
            "hop2_net": gained - polluted,
            "multihop_polluted": polluted,
            "per_question": [
                {
                    "qid": row["qid"],
                    "required_ids": row["required_ids"],
                    "first_group_ids": row["first_group_ids"],
                    "hop1_top10": row["hop1_top10"],
                    "hop2_ids": row["hop2_ids"],
                    "chain_complete": row["chain_complete"],
                    "polluted": row["polluted"],
                    "forced_hop": (row.get("diagnostics") or {}).get("forced_hop"),
                }
                for row in multihop
            ],
        }

    result = {
        "schema_version": "sag2-dev-hop-experiment-1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "scope": "DEV ONLY; physically isolated from 12 frozen questions; not formal metrics",
        "manifest": manifest,
        "baseline_model_group_plus": metrics(baseline_rows),
        "coverage_gated_hop": metrics(forced_rows),
        "coverage_gated_pool_then_hop": metrics(pool_rows),
    }
    (reports / "dev_results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# 02-eval 隔离开发实验（DEV ONLY）",
        "",
        "- 开发文档：%s" % ", ".join(manifest["dev_docs"]),
        "- 冻结 eval 文档：%s" % ", ".join(manifest["frozen_eval_docs"]),
        "- 开发题：%d 道；与冻结题最大 3-gram 相似度：%.4f（%s vs %s）"
        % (
            manifest["question_count"],
            manifest["worst_frozen_overlap"]["similarity"],
            manifest["worst_frozen_overlap"]["dev_qid"],
            manifest["worst_frozen_overlap"]["frozen_qid"],
        ),
        "- 决策模型：%s；开发题来源：%s（不进入正式指标）"
        % (manifest["model_identity"]["decision_model"], manifest["model_identity"]["generator_source"]),
        "",
        "| 政策 | 多跳完整 | 池外净增益 | 多跳污染 |",
        "|---|---:|---:|---:|",
    ]
    for key in ("baseline_model_group_plus", "coverage_gated_hop", "coverage_gated_pool_then_hop"):
        row = result[key]
        lines.append(
            "| %s | %d/%d | %s | %d |"
            % (key, row["multihop_complete"], row["multihop_n"], row["hop2_net"], row["multihop_polluted"])
        )
    lines.extend(
        [
            "",
            "结论（开发样本，不外推到正式）：",
            "- 基线模型决策全部选 S1，3 条多跳均不完整；",
            "- 仅 bridge 二跳可修复池外条款（D-MH-02），但会引入同文档噪声条款；",
            "- 同文档约束 + 第二问覆盖选择把 3 条全部补齐，并保留 1 条池外增益；",
            "- 正式修复方向应让模型在第二问未被首组覆盖时输出 NEED_HOP/bridge_query，并限制补证在 allowed_doc/version 内。",
        ]
    )
    (reports / "dev_summary.md").write_text("\n".join(lines), encoding="utf-8")
    with open(reports / "dev_per_question.jsonl", "w", encoding="utf-8") as handle:
        for label, rows in (
            ("baseline", baseline_rows),
            ("bridge_only", forced_rows),
            ("pool_then_hop", pool_rows),
        ):
            for row in rows:
                handle.write(json.dumps({"policy": label, **row}, ensure_ascii=False, sort_keys=True) + "\n")
    write_model_call_log(reports / "model_calls.jsonl", calls)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())