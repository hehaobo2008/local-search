"""评测集冻结与校验：系统运行前锁定 SHA-256。

冻结对象：
  * eval_questions.jsonl（原始字节 + 规范化行）；
  * corpus_fingerprint.json 及其 clauses/links/split/external_refs 哈希；
  * 共享分词契约 spec SHA-256；
  * 管线配置指纹（top-k、RRF、BM25、组排序预算、模型/后端）；
  * 微调集隔离检查结果（逐题最大 3-gram Jaccard < 0.5）。

运行阶段必须先调用 verify_frozen_manifest；任一哈希不一致即拒绝运行。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .contract import char_ngrams, jaccard, sha256_canonical, sha256_file, tokenizer_fingerprint
from .question_generation import MAX_OVERLAP, load_isolation_questions


class FreezeMismatch(RuntimeError):
    pass


def _load_questions(path: Path) -> list[dict]:
    rows = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _isolation_evidence(questions: list[dict], asset_root: str | None = None) -> dict:
    isolation = load_isolation_questions(asset_root)
    per_question = []
    worst = {"qid": None, "similarity": 0.0, "matched_question": None}
    for row in questions:
        grams = char_ngrams(row["question"], size=3)
        best = {"similarity": 0.0, "matched_question": None}
        for existing in isolation["questions"]:
            similarity = jaccard(grams, char_ngrams(existing, size=3))
            if similarity > best["similarity"]:
                best = {"similarity": round(similarity, 6), "matched_question": existing}
        per_question.append(
            {
                "qid": row["qid"],
                "max_similarity": best["similarity"],
                "matched_question": best["matched_question"],
            }
        )
        if best["similarity"] > worst["similarity"]:
            worst = {"qid": row["qid"], "similarity": best["similarity"], "matched_question": best["matched_question"]}
    if worst["similarity"] >= MAX_OVERLAP:
        raise FreezeMismatch(
            "isolation threshold exceeded: %s similarity=%s" % (worst["qid"], worst["similarity"])
        )
    return {
        "threshold": MAX_OVERLAP,
        "metric": "character_3gram_jaccard",
        "sources": [
            {key: value for key, value in entry.items() if key != "questions"}
            for entry in isolation["entries"]
        ],
        "total_reference_questions": isolation["count"],
        "worst": worst,
        "per_question": per_question,
    }


def freeze_eval_set(
    artifacts_dir: str | Path,
    manifest_path: str | Path,
    pipeline_config: dict,
    asset_root: str | None = None,
    model_status: dict | None = None,
) -> dict:
    artifacts = Path(artifacts_dir)
    questions_path = artifacts / "questions" / "eval_questions.jsonl"
    corpus_fingerprint_path = artifacts / "corpus" / "corpus_fingerprint.json"
    if not questions_path.exists():
        raise FreezeMismatch("questions file missing: %s" % questions_path)
    if not corpus_fingerprint_path.exists():
        raise FreezeMismatch("corpus fingerprint missing: %s" % corpus_fingerprint_path)
    questions = _load_questions(questions_path)
    if not questions:
        raise FreezeMismatch("questions file empty")
    qids = [row["qid"] for row in questions]
    if len(qids) != len(set(qids)):
        raise FreezeMismatch("duplicate qids")
    categories = {}
    for row in questions:
        if row.get("split") != "eval":
            raise FreezeMismatch("question not in eval split: %s" % row["qid"])
        categories[row["category"]] = categories.get(row["category"], 0) + 1
    for required in ("single", "implicit_multihop", "broken_chain", "no_answer"):
        if not categories.get(required):
            raise FreezeMismatch("missing category: %s" % required)

    corpus_fingerprint = json.loads(corpus_fingerprint_path.read_text(encoding="utf-8"))
    artifacts_sha = corpus_fingerprint.get("artifact_sha256", {})
    for name in ("clauses.jsonl", "links.jsonl", "split_manifest.json", "external_refs.json"):
        path = artifacts / "corpus" / name
        if not path.exists():
            raise FreezeMismatch("missing corpus artifact: %s" % name)
        actual = sha256_file(path)
        if artifacts_sha.get(name) != actual:
            raise FreezeMismatch(
                "corpus artifact hash mismatch: %s %s != %s"
                % (name, actual, artifacts_sha.get(name))
            )

    isolation = _isolation_evidence(questions, asset_root)
    tokenizer = tokenizer_fingerprint()
    manifest = {
        "schema_version": "sag2-eval-freeze-1",
        "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
        "phase": "frozen_before_system_run",
        "questions": {
            "file": str(questions_path),
            "file_sha256": sha256_file(questions_path),
            "canonical_sha256": sha256_canonical(questions),
            "count": len(questions),
            "counts_by_category": categories,
            "qids": qids,
        },
        "corpus": {
            "fingerprint_file": str(corpus_fingerprint_path),
            "fingerprint_sha256": sha256_file(corpus_fingerprint_path),
            "corpus": corpus_fingerprint.get("corpus", {}),
            "artifact_sha256": artifacts_sha,
        },
        "tokenizer": tokenizer,
        "pipeline_config": pipeline_config,
        "pipeline_config_sha256": sha256_canonical(pipeline_config),
        "isolation": isolation,
        "model_status": model_status or {},
    }
    manifest["freeze_sha256"] = sha256_canonical(manifest)
    destination = Path(manifest_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


def verify_frozen_manifest(manifest_path: str | Path) -> dict:
    path = Path(manifest_path)
    if not path.exists():
        raise FreezeMismatch("freeze manifest missing: %s" % path)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    recorded = manifest.get("freeze_sha256")
    recomputed = sha256_canonical({key: value for key, value in manifest.items() if key != "freeze_sha256"})
    if recorded != recomputed:
        raise FreezeMismatch("freeze manifest self hash mismatch")
    questions_path = Path(manifest["questions"]["file"])
    if not questions_path.exists():
        raise FreezeMismatch("questions file missing")
    actual_file = sha256_file(questions_path)
    if actual_file != manifest["questions"]["file_sha256"]:
        raise FreezeMismatch(
            "questions file hash mismatch: %s != %s"
            % (actual_file, manifest["questions"]["file_sha256"])
        )
    questions = _load_questions(questions_path)
    actual_canonical = sha256_canonical(questions)
    if actual_canonical != manifest["questions"]["canonical_sha256"]:
        raise FreezeMismatch("questions canonical hash mismatch")
    corpus_pointer = Path(manifest["corpus"]["fingerprint_file"])
    if not corpus_pointer.exists():
        raise FreezeMismatch("corpus fingerprint missing at verify time")
    if sha256_file(corpus_pointer) != manifest["corpus"]["fingerprint_sha256"]:
        raise FreezeMismatch("corpus fingerprint hash mismatch")
    tokenizer = tokenizer_fingerprint()
    if tokenizer["spec_sha256"] != manifest["tokenizer"]["spec_sha256"]:
        raise FreezeMismatch("tokenizer contract changed after freeze")
    return manifest