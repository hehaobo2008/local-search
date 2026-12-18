"""正式评测冻结：语料身份、向量哈希、模型身份、题集哈希一起锁定。

与旧冻结清单分离：正式清单在 v2_pipeline/eval/reports/formal/ 下，旧 reports 保留不动。
运行前 verify_formal_manifest 会重新校验 01-builder 的 DB/vectors 哈希；
语料或向量任一变化即拒绝运行。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .contract import char_ngrams, jaccard, sha256_canonical, sha256_file, tokenizer_fingerprint
from .db_corpus import verify_builder_artifacts
from .formal_generation import MIN_COUNTS
from .question_generation import MAX_OVERLAP, load_isolation_questions


class FormalFreezeError(RuntimeError):
    pass


def _load_questions(path: Path) -> list[dict]:
    rows = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _isolation(questions: list[dict], asset_root: str | None = None) -> dict:
    reference = load_isolation_questions(asset_root)
    per_question = []
    worst = {"qid": None, "similarity": 0.0, "matched_question": None}
    for row in questions:
        grams = char_ngrams(row["question"], size=3)
        best = {"similarity": 0.0, "matched_question": None}
        for existing in reference["questions"]:
            similarity = jaccard(grams, char_ngrams(existing, size=3))
            if similarity > best["similarity"]:
                best = {"similarity": round(similarity, 6), "matched_question": existing}
        per_question.append({"qid": row["qid"], **best})
        if best["similarity"] > worst["similarity"]:
            worst = {"qid": row["qid"], **best}
    if worst["similarity"] >= MAX_OVERLAP:
        raise FormalFreezeError("isolation threshold exceeded: %s" % worst["qid"])
    return {
        "threshold": MAX_OVERLAP,
        "metric": "character_3gram_jaccard",
        "total_reference_questions": reference["count"],
        "sources": [
            {key: value for key, value in entry.items() if key != "questions"}
            for entry in reference["entries"]
        ],
        "worst": worst,
        "per_question": per_question,
    }


def freeze_formal_set(
    manifest_path: str | Path,
    questions_path: str | Path,
    corpus_identity: dict,
    model_identity: dict,
    pipeline_config: dict,
    asset_root: str | None = None,
) -> dict:
    if not model_identity.get("formal_eligible"):
        raise FormalFreezeError(
            "model identity not formal_eligible: %s"
            % model_identity.get("formal_ineligible_reasons")
        )
    questions_file = Path(questions_path)
    if not questions_file.exists():
        raise FormalFreezeError("formal questions missing: %s" % questions_file)
    questions = _load_questions(questions_file)
    categories = {}
    for row in questions:
        if row.get("split") != "eval":
            raise FormalFreezeError("question not eval: %s" % row.get("qid"))
        if row.get("generator_model") != model_identity.get("generator_model"):
            raise FormalFreezeError("question generator model mismatch: %s" % row.get("qid"))
        categories[row["category"]] = categories.get(row["category"], 0) + 1
    missing = {key: {"required": MIN_COUNTS[key], "actual": categories.get(key, 0)}
               for key in MIN_COUNTS if categories.get(key, 0) < MIN_COUNTS[key]}
    if missing:
        raise FormalFreezeError("category minimum not met: %s" % missing)

    isolation = _isolation(questions, asset_root)
    manifest = {
        "schema_version": "sag2-formal-freeze-1",
        "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
        "phase": "formal_frozen_before_run",
        "corpus_identity": corpus_identity,
        "corpus_identity_sha256": corpus_identity.get("identity_sha256"),
        "questions": {
            "file": str(questions_file),
            "file_sha256": sha256_file(questions_file),
            "canonical_sha256": sha256_canonical(questions),
            "count": len(questions),
            "counts_by_category": categories,
            "qids": [row["qid"] for row in questions],
        },
        "tokenizer": tokenizer_fingerprint(),
        "model_identity": model_identity,
        "pipeline_config": pipeline_config,
        "pipeline_config_sha256": sha256_canonical(pipeline_config),
        "isolation": isolation,
    }
    manifest["freeze_sha256"] = sha256_canonical(manifest)
    destination = Path(manifest_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def verify_formal_manifest(manifest_path: str | Path, builder_dir: str | Path | None = None) -> dict:
    path = Path(manifest_path)
    if not path.exists():
        raise FormalFreezeError("formal freeze manifest missing: %s" % path)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    recorded = manifest.get("freeze_sha256")
    recomputed = sha256_canonical({key: value for key, value in manifest.items() if key != "freeze_sha256"})
    if recorded != recomputed:
        raise FormalFreezeError("formal freeze self hash mismatch")
    current_identity = verify_builder_artifacts(builder_dir)
    frozen_identity = manifest["corpus_identity"]
    fields = ("db_sha256", "vectors_sha256", "article_count", "vector_rows", "vector_dim",
              "source_articles_sha256", "source_manifest_sha256", "identity_sha256")
    mismatch = {
        field: {"current": current_identity.get(field), "frozen": frozen_identity.get(field)}
        for field in fields
        if current_identity.get(field) != frozen_identity.get(field)
    }
    if mismatch:
        raise FormalFreezeError("builder corpus identity changed: %s" % mismatch)
    questions_file = Path(manifest["questions"]["file"])
    if not questions_file.exists():
        raise FormalFreezeError("formal questions missing at verify time")
    if sha256_file(questions_file) != manifest["questions"]["file_sha256"]:
        raise FormalFreezeError("formal questions file hash mismatch")
    questions = _load_questions(questions_file)
    if sha256_canonical(questions) != manifest["questions"]["canonical_sha256"]:
        raise FormalFreezeError("formal questions canonical hash mismatch")
    if tokenizer_fingerprint()["spec_sha256"] != manifest["tokenizer"]["spec_sha256"]:
        raise FormalFreezeError("tokenizer contract changed after freeze")
    if not manifest["model_identity"].get("formal_eligible"):
        raise FormalFreezeError("frozen model identity not formal_eligible")
    return manifest