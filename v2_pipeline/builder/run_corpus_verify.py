import argparse
import json
import os
import sys
from pathlib import Path

from .corpus_verifier import verify_corpus

ROOT = Path(__file__).resolve().parents[2]
ASSETS_ROOT = Path(os.environ.get("LS_ASSETS_ROOT", ROOT))
DEFAULT_REFERENCE_RECORDS = (ASSETS_ROOT / "work" / "local_search_20261109" / "fair_product_next" /
                              "ls20_profile" / "index_v1" / "records.jsonl")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Verify the LS v2 offline corpus database")
    parser.add_argument("--artifact-dir", type=Path, default=ROOT / "v2_pipeline" / "builder" / "artifacts")
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--vectors", type=Path, default=None)
    parser.add_argument("--expected-articles", type=int, default=1008)
    parser.add_argument("--expected-documents", type=int, default=20)
    parser.add_argument("--mobile-manifest", type=Path,
                        default=ROOT / "harmony_native" / "entry" / "src" / "main" / "resources" /
                        "rawfile" / "embedding" / "model-manifest.json")
    parser.add_argument("--term-bridge-max-df", type=int, default=5)
    parser.add_argument("--reference-records", type=Path, default=DEFAULT_REFERENCE_RECORDS)
    parser.add_argument("--strict", action="store_true", help="treat warnings as a nonzero exit")
    parser.add_argument("--json-out", type=Path, default=None)
    return parser.parse_args(argv)


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args(argv)
    db_path = args.db or args.artifact_dir / "ls_corpus.db"
    vectors_path = args.vectors or args.artifact_dir / "vectors.f32"
    result = verify_corpus(db_path, vectors_path, args.expected_articles, args.expected_documents,
                           args.mobile_manifest, args.term_bridge_max_df, args.reference_records)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                                 encoding="utf-8", newline="\n")
    summary = {
        "status": result["status"],
        "counts": result.get("counts"),
        "protected_token_match_samples": result.get("protected_token_match_samples"),
        "reference_records": result.get("reference_records"),
        "checks": {item["code"]: item["status"] for item in result["checks"]},
        "warnings": [item["detail"] for item in result["checks"] if item["status"] == "WARN"],
        "failures": [item["detail"] for item in result["checks"] if item["status"] == "FAIL"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if result["status"] == "FAILED":
        return 2
    if args.strict and result["status"] == "PASSED_WITH_WARNINGS":
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())