import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from .corpus_database_writer import logical_digest
from .corpus_verifier import verify_corpus
from .hash_utils import read_json, sha256_file, write_json

ROOT = Path(__file__).resolve().parents[2]


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Rebuild offline and compare against published artifacts")
    parser.add_argument("--artifact-dir", type=Path, default=ROOT / "v2_pipeline" / "builder" / "artifacts")
    parser.add_argument("--rebuild-dir", type=Path, default=None)
    parser.add_argument("--python", default=sys.executable)
    return parser.parse_args(argv)


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args(argv)
    artifact_dir = args.artifact_dir
    report_path = artifact_dir / "build_report.json"
    if not report_path.is_file():
        print(json.dumps({"status": "failed", "reason": "build_report.json missing"}, ensure_ascii=False))
        return 2
    report = read_json(report_path)
    rebuild_dir = args.rebuild_dir or artifact_dir / "_offline_rebuild_check"
    if rebuild_dir.exists():
        for child in sorted(rebuild_dir.rglob("*"), reverse=True):
            if child.is_file():
                child.unlink()
            elif child.is_dir():
                child.rmdir()
    rebuild_dir.mkdir(parents=True, exist_ok=True)

    document_dir = Path(report["assets"]["doc_checks"][0]["document_path"]).parent
    command = [
        args.python, "-m", "v2_pipeline.builder.run_corpus_build",
        "--articles", report["assets"]["articles_path"],
        "--documents-dir", str(document_dir),
        "--manifest", report["assets"]["manifest_path"],
        "--model-dir", report["pc_model"]["model_dir"],
        "--pc-model-manifest", report["pc_model"]["manifest_path"],
        "--mobile-dir", str(Path(report["mobile_model"]["manifest_path"]).parent),
        "--mobile-manifest", report["mobile_model"]["manifest_path"],
        "--output-dir", str(rebuild_dir),
        "--metadata-mode", "heuristic",
        "--no-cache",
        "--built-at-utc", report["built_at_utc"],
        "--term-bridge-max-df", str(report["links"]["term_bridge_max_df"]),
        "--overwrite",
    ]
    env = dict(os.environ)
    env["LS_OFFLINE"] = "1"
    env["PYTHONHASHSEED"] = "0"
    completed = subprocess.run(command, cwd=str(ROOT), env=env, capture_output=True, text=True,
                               encoding="utf-8", timeout=900)
    if completed.returncode != 0:
        print(json.dumps({
            "status": "failed",
            "reason": "offline rebuild subprocess failed",
            "returncode": completed.returncode,
            "stdout": completed.stdout[-4000:],
            "stderr": completed.stderr[-4000:],
        }, ensure_ascii=False, indent=2))
        return 2

    published_db = artifact_dir / "ls_corpus.db"
    published_vectors = artifact_dir / "vectors.f32"
    rebuilt_db = rebuild_dir / "ls_corpus.db"
    rebuilt_vectors = rebuild_dir / "vectors.f32"
    published_digest = logical_digest(published_db)
    rebuilt_digest = logical_digest(rebuilt_db)
    comparisons = {
        "db_file_sha256_match": sha256_file(published_db) == sha256_file(rebuilt_db),
        "vectors_sha256_match": sha256_file(published_vectors) == sha256_file(rebuilt_vectors),
        "logical_digest_match": published_digest == rebuilt_digest,
        "published": {
            "db_sha256": sha256_file(published_db),
            "vectors_sha256": sha256_file(published_vectors),
            "logical_digest": published_digest,
        },
        "rebuilt": {
            "db_sha256": sha256_file(rebuilt_db),
            "vectors_sha256": sha256_file(rebuilt_vectors),
            "logical_digest": rebuilt_digest,
        },
    }
    verification = verify_corpus(rebuilt_db, rebuilt_vectors, 1008, 20,
                                 Path(report["mobile_model"]["manifest_path"]),
                                 report["links"]["term_bridge_max_df"])
    result = {
        "status": "passed" if comparisons["vectors_sha256_match"] and comparisons["logical_digest_match"]
        and verification["status"] != "FAILED" else "failed",
        "offline": True,
        "command": command,
        "comparisons": comparisons,
        "rebuilt_verification_status": verification["status"],
        "rebuild_report_blockers": read_json(rebuild_dir / "build_report.json").get("blockers", []),
    }
    write_json(rebuild_dir / "offline_rebuild_check.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "passed" else 2


if __name__ == "__main__":
    sys.exit(main())