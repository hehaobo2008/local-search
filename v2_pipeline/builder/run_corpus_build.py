import argparse
import json
import os
import socket
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .bge_onnx_embedder import BgeOnnxEmbedder, document_embedding_text
from .clause_link_builder import (build_neighbor_links, build_reference_links,
                                  build_term_bridge_links, link_counts)
from .clause_metadata_extractor import ClauseMetadataExtractor, auto_extractor
from .corpus_assets import load_article_assets, load_reference_records
from .corpus_database_writer import build_corpus_database, logical_digest, write_vectors_f32
from .hash_utils import read_json, sha256_file, write_json
from .model_manifests import verify_mobile_model, verify_pc_model

ROOT = Path(__file__).resolve().parents[2]
ASSETS_ROOT = Path(os.environ.get("LS_ASSETS_ROOT", ROOT))
DEFAULT_ARTICLES = ASSETS_ROOT / "work" / "corpus_check_20261104" / "rail_corpus_draft" / "articles.jsonl"
DEFAULT_DOCUMENTS = ASSETS_ROOT / "work" / "local_search_20261109" / "fair_benchmark_inputs" / "documents"
DEFAULT_MANIFEST = ASSETS_ROOT / "work" / "local_search_20261109" / "fair_benchmark_inputs" / "manifest.json"
DEFAULT_AUDIT = ASSETS_ROOT / "work" / "local_search_20261109" / "fair_product_next" / "ls20_profile" / "audit_report.json"
DEFAULT_RECORDS = ASSETS_ROOT / "work" / "local_search_20261109" / "fair_product_next" / "ls20_profile" / "index_v1" / "records.jsonl"
DEFAULT_REFERENCE_VECTORS = ASSETS_ROOT / "work" / "local_search_20261109" / "fair_product_next" / "ls20_profile" / "index_v1" / "vectors.f32"
DEFAULT_REFERENCE_IDS = ASSETS_ROOT / "work" / "local_search_20261109" / "fair_product_next" / "ls20_profile" / "index_v1" / "ids.json"
DEFAULT_MODEL_DIR = ASSETS_ROOT / "work" / "models" / "bge-small-zh-v1.5"
DEFAULT_PC_MANIFEST = ROOT / "docs" / "bge-small-zh-v1.5-MODEL_MANIFEST.json"
DEFAULT_MOBILE_DIR = ROOT / "harmony_native" / "entry" / "src" / "main" / "resources" / "rawfile" / "embedding"
DEFAULT_MOBILE_MANIFEST = DEFAULT_MOBILE_DIR / "model-manifest.json"
DEFAULT_OUTPUT_DIR = ROOT / "v2_pipeline" / "builder" / "artifacts"

TERM_BRIDGE_MAX_DF = 5


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def install_offline_guard() -> None:
    original_connect = socket.socket.connect
    original_create = socket.create_connection

    def is_loopback(address) -> bool:
        host = address[0] if isinstance(address, tuple) else address
        return str(host) in ("127.0.0.1", "::1", "localhost")

    def guarded_connect(self, address):
        if not is_loopback(address):
            raise OSError(f"offline guard blocked connection to {address}")
        return original_connect(self, address)

    def guarded_create(address, *args, **kwargs):
        if not is_loopback(address):
            raise OSError(f"offline guard blocked connection to {address}")
        return original_create(address, *args, **kwargs)

    socket.socket.connect = guarded_connect
    socket.create_connection = guarded_create


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Build the LS v2 offline corpus database and vector sidecar")
    parser.add_argument("--articles", type=Path, default=DEFAULT_ARTICLES)
    parser.add_argument("--documents-dir", type=Path, default=DEFAULT_DOCUMENTS)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--audit-report", type=Path, default=DEFAULT_AUDIT)
    parser.add_argument("--model-dir", type=Path, default=DEFAULT_MODEL_DIR)
    parser.add_argument("--pc-model-manifest", type=Path, default=DEFAULT_PC_MANIFEST)
    parser.add_argument("--mobile-dir", type=Path, default=DEFAULT_MOBILE_DIR)
    parser.add_argument("--mobile-manifest", type=Path, default=DEFAULT_MOBILE_MANIFEST)
    parser.add_argument("--reference-records", type=Path, default=DEFAULT_RECORDS)
    parser.add_argument("--reference-vectors", type=Path, default=DEFAULT_REFERENCE_VECTORS)
    parser.add_argument("--reference-ids", type=Path, default=DEFAULT_REFERENCE_IDS)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--metadata-mode", choices=["auto", "llm", "heuristic"], default="auto")
    parser.add_argument("--ollama-model", default="qwen2.5:7b")
    parser.add_argument("--ollama-host", default="127.0.0.1")
    parser.add_argument("--ollama-port", type=int, default=11434)
    parser.add_argument("--use-cache", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--no-cache", dest="use_cache", action="store_false")
    parser.add_argument("--expected-articles", type=int, default=1008)
    parser.add_argument("--expected-documents", type=int, default=20)
    parser.add_argument("--term-bridge-max-df", type=int, default=TERM_BRIDGE_MAX_DF)
    parser.add_argument("--built-at-utc", default="")
    parser.add_argument("--overwrite", action="store_true")
    return parser.parse_args(argv)


def compare_reference_vectors(vectors: np.ndarray, reference_path: Path, reference_ids_path: Path,
                              article_ids: list[str]) -> dict:
    if not reference_path.is_file() or not reference_ids_path.is_file():
        return {"status": "not_available"}
    reference = np.fromfile(reference_path, dtype="<f4")
    ids = read_json(reference_ids_path)
    if reference.size % 512 != 0:
        return {"status": "invalid_reference_shape", "elements": int(reference.size)}
    reference = reference.reshape(-1, 512)
    result = {
        "status": "compared" if ids == article_ids else "id_order_mismatch",
        "reference_rows": int(reference.shape[0]),
        "article_rows": int(vectors.shape[0]),
        "ids_match": ids == article_ids,
    }
    if ids != article_ids or reference.shape[0] != vectors.shape[0]:
        return result
    dot = np.sum(vectors.astype(np.float64) * reference.astype(np.float64), axis=1)
    result.update({
        "min_cosine": float(dot.min()),
        "max_abs_component_diff": float(np.abs(vectors - reference).max()),
        "cosine_ge_0_9999": int((dot >= 0.9999).sum()),
        "rows": int(vectors.shape[0]),
    })
    return result


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args(argv)
    started = time.perf_counter()
    if os.environ.get("LS_OFFLINE") == "1":
        install_offline_guard()

    output_dir = args.output_dir
    db_path = output_dir / "ls_corpus.db"
    vectors_path = output_dir / "vectors.f32"
    cache_path = output_dir / "metadata_cache.jsonl"
    if output_dir.exists() and any(output_dir.iterdir()) and not args.overwrite:
        print(json.dumps({"status": "refused", "reason": "output dir not empty; pass --overwrite", "output_dir": str(output_dir)},
                         ensure_ascii=False))
        return 3
    output_dir.mkdir(parents=True, exist_ok=True)

    pc_model = verify_pc_model(args.model_dir, args.pc_model_manifest)
    if not pc_model["onnx_matches"] or not pc_model["tokenizer_matches"]:
        print(json.dumps({"status": "failed", "reason": "PC ONNX/tokenizer hash mismatch", "pc_model": pc_model},
                         ensure_ascii=False, indent=2))
        return 2
    mobile_model = verify_mobile_model(args.mobile_dir, args.mobile_manifest)

    assets = load_article_assets(args.articles, args.documents_dir, args.manifest, args.audit_report)
    if assets["counts"]["articles"] != args.expected_articles:
        print(json.dumps({"status": "failed", "reason": "article count mismatch",
                          "actual": assets["counts"]["articles"], "expected": args.expected_articles},
                         ensure_ascii=False))
        return 2
    if assets["counts"]["documents"] != args.expected_documents:
        print(json.dumps({"status": "failed", "reason": "document count mismatch",
                          "actual": assets["counts"]["documents"], "expected": args.expected_documents},
                         ensure_ascii=False))
        return 2

    if args.metadata_mode == "auto":
        extractor = auto_extractor(cache_path, args.use_cache, args.ollama_model,
                                   args.ollama_host, args.ollama_port)
    else:
        extractor = ClauseMetadataExtractor(args.metadata_mode, cache_path, use_cache=args.use_cache,
                                           ollama_model=args.ollama_model, host=args.ollama_host,
                                           port=args.ollama_port)
    metadata_started = time.perf_counter()
    metadata_counts = extractor.fill(assets["articles"])
    metadata_seconds = time.perf_counter() - metadata_started
    empty_scope = sum(1 for item in extractor.records if not item["scope_tag"])

    texts = [document_embedding_text(article.doc_title, article.article_no, article.text)
             for article in assets["articles"]]
    embedder = BgeOnnxEmbedder(args.model_dir)
    encode_started = time.perf_counter()
    vectors = embedder.encode_documents(texts)
    encode_seconds = time.perf_counter() - encode_started
    token_lengths = embedder.token_lengths(texts)
    vector_stats = write_vectors_f32(vectors, vectors_path)
    reference_comparison = compare_reference_vectors(
        vectors, args.reference_vectors, args.reference_ids,
        [article.article_id for article in assets["articles"]])

    links = build_neighbor_links(assets["articles"])
    links += build_reference_links(assets["articles"])
    links += build_term_bridge_links(assets["articles"], max_df=args.term_bridge_max_df)
    counts = link_counts(links)

    built_at = args.built_at_utc or utc_now()
    bge_model_sha256 = mobile_model["actual_sha256"] or mobile_model["expected_sha256"]
    meta = {
        "schema_version": "ls-v2-1",
        "article_count": len(assets["articles"]),
        "vector_dim": "512",
        "bge_model_sha256": bge_model_sha256,
        "vectors_f32_sha256": sha256_file(vectors_path),
        "built_at_utc": built_at,
        "doc_count": str(assets["counts"]["documents"]),
        "chapter_count": str(assets["counts"]["chapters"]),
        "metadata_mode": extractor.mode,
        "metadata_provenance": "heuristic_rules_v1" if metadata_counts.get("heuristic") else "local_llm_json_v1",
        "metadata_model": extractor.local.model if extractor.mode == "llm" else "deterministic_rules",
        "pc_onnx_sha256": pc_model["onnx_sha256"],
        "pc_onnx_sha256_verified": "true",
        "pc_tokenizer_sha256": pc_model["tokenizer_sha256"],
        "pc_tokenizer_sha256_verified": "true",
        "mobile_model_sha256_status": mobile_model["status"],
        "mobile_model_sha256_verified": str(mobile_model["sha256_matches"]).lower(),
        "mobile_model_expected_bytes": mobile_model["expected_bytes"],
        "source_articles_sha256": assets["articles_sha256"],
        "source_manifest_sha256": assets["manifest_sha256"],
        "fts_tokenizer": "unicode61 tokenchars '.-'",
        "token_flow": "ascii_cjk_uni_bigram_plus_decimal_protected",
        "vector_batch_size": "4",
        "term_bridge_max_df": str(args.term_bridge_max_df),
    }
    db_info = build_corpus_database(assets["articles"], links, db_path, meta)
    digest = logical_digest(db_path)

    blockers = []
    if mobile_model["status"] == "missing_model_bytes":
        blockers.append({
            "code": "MOBILE_MODEL_BYTES_MISSING",
            "detail": "harmony_native/.../rawfile/embedding/bge-small-zh.ms is absent; "
                      "declared SHA-256 cannot be verified against device-loaded bytes",
            "expected_sha256": mobile_model["expected_sha256"],
            "expected_bytes": mobile_model["expected_bytes"],
        })
    if metadata_counts.get("heuristic"):
        blockers.append({
            "code": "LOCAL_LLM_UNAVAILABLE",
            "detail": "no local 7B/14B model was available; scope_tag/defined_terms/actions were "
                      "extracted by deterministic heuristic rules, not a local LLM",
            "fallback_reason": extractor.fallback_reason or "metadata mode explicitly set to heuristic",
        })
    if reference_comparison.get("status") == "compared" and reference_comparison.get("min_cosine", 0) < 0.999:
        blockers.append({
            "code": "REFERENCE_VECTOR_DIVERGENCE",
            "detail": "re-encoded vectors diverge from pc_reference ls20 vectors",
            "min_cosine": reference_comparison.get("min_cosine"),
        })

    sums = {
        "generated_at_utc": utc_now(),
        "files": {
            "ls_corpus.db": db_info["sha256"],
            "vectors.f32": sha256_file(vectors_path),
            "metadata_cache.jsonl": sha256_file(cache_path) if cache_path.is_file() else "",
        },
        "source_assets": {
            "articles.jsonl": assets["articles_sha256"],
            "manifest.json": assets["manifest_sha256"],
        },
        "models": {
            "pc_onnx": {
                "expected_sha256": pc_model["pinned_onnx_sha256"],
                "actual_sha256": pc_model["onnx_sha256"],
                "verified": pc_model["onnx_matches"],
            },
            "pc_tokenizer": {
                "expected_sha256": pc_model["pinned_tokenizer_sha256"],
                "actual_sha256": pc_model["tokenizer_sha256"],
                "verified": pc_model["tokenizer_matches"],
            },
            "mobile_mindspore_lite": {
                "expected_sha256": mobile_model["expected_sha256"],
                "actual_sha256": mobile_model["actual_sha256"],
                "bytes": mobile_model["actual_bytes"],
                "status": mobile_model["status"],
                "verified": mobile_model["sha256_matches"],
            },
        },
        "build": {
            "article_count": len(assets["articles"]),
            "document_count": assets["counts"]["documents"],
            "vector_dim": 512,
            "vector_rows": vector_stats["rows"],
            "link_counts": counts,
            "built_at_utc": built_at,
        },
    }
    write_json(output_dir / "SHA256SUMS.json", sums)

    truncated = sum(1 for length in token_lengths if length >= 512)
    report = {
        "task": "LS_V2_PHASE1_PC_OFFLINE_CORPUS_BUILD",
        "status": "built_with_blockers" if blockers else "built",
        "generated_at_utc": utc_now(),
        "built_at_utc": built_at,
        "output_dir": str(output_dir),
        "assets": {
            "articles_path": assets["articles_path"],
            "articles_sha256": assets["articles_sha256"],
            "manifest_path": assets["manifest_path"],
            "manifest_sha256": assets["manifest_sha256"],
            "counts": assets["counts"],
            "doc_checks": assets["doc_checks"],
            "audit_checks": assets["audit_checks"],
        },
        "pc_model": pc_model,
        "mobile_model": mobile_model,
        "metadata": {
            "requested_mode": args.metadata_mode,
            "effective_mode": extractor.mode,
            "model": extractor.local.model if extractor.mode == "llm" else "deterministic_rules",
            "provenance_counts": metadata_counts,
            "defaulted_scope_tag_count": empty_scope,
            "cache_path": str(cache_path),
            "cache_sha256": sha256_file(cache_path) if cache_path.is_file() else "",
            "fallback_reason": extractor.fallback_reason,
            "seconds": metadata_seconds,
        },
        "vectors": {
            **vector_stats,
            "sha256": sha256_file(vectors_path),
            "truncated_at_512_tokens": truncated,
            "max_tokens": max(token_lengths) if token_lengths else 0,
            "reference_comparison": reference_comparison,
        },
        "links": {"counts": counts, "total": len(links), "term_bridge_max_df": args.term_bridge_max_df},
        "artifacts": {
            "ls_corpus.db": db_info,
            "vectors.f32": {"path": str(vectors_path), "sha256": sha256_file(vectors_path)},
            "logical_digest": digest,
            "SHA256SUMS.json": str(output_dir / "SHA256SUMS.json"),
        },
        "blockers": blockers,
        "timings": {
            "metadata_seconds": metadata_seconds,
            "encode_seconds": encode_seconds,
            "total_seconds": time.perf_counter() - started,
        },
    }
    write_json(output_dir / "build_report.json", report)
    print(json.dumps({
        "status": report["status"],
        "output_dir": str(output_dir),
        "articles": len(assets["articles"]),
        "documents": assets["counts"]["documents"],
        "vectors": vector_stats,
        "links": counts,
        "db_sha256": db_info["sha256"],
        "vectors_sha256": report["vectors"]["sha256"],
        "reference_comparison": reference_comparison,
        "blockers": [item["code"] for item in blockers],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())