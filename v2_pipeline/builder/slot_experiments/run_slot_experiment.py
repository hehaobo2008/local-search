import argparse
import json
import socket
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

from ..clause_link_builder import usable_bridge_term
from ..clause_metadata_extractor import LocalOllamaExtractor, MetadataCache, MetadataResult
from ..corpus_verifier import parse_stripped_terms
from ..hash_utils import read_json, sha256_file, sha256_text, write_json

EXPERIMENT_DIR = Path(__file__).resolve().parent
ROOT = EXPERIMENT_DIR.parents[2]
CONFIG_PATH = EXPERIMENT_DIR / "config_verbatim_scope_v2.json"
SAMPLE_PATH = EXPERIMENT_DIR / "samples_pool_dev_fixed_20261129.json"
PLAN_REPORT_PATH = EXPERIMENT_DIR / "reports" / "slot_experiment_plan_20261129.json"
RUN_REPORT_PATH = EXPERIMENT_DIR / "reports" / "verbatim_scope_v2_20261129.json"
REFERENCE_PAIRS_QUERY = "SELECT from_id, to_id FROM clause_links WHERE link_type='reference'"


def normalize_slot(value) -> str:
    return str(value or "").strip().strip("“”\"'").strip()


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


def resolve_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def load_clauses(db_path: Path) -> list[dict]:
    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        return [{
            "article_id": item["article_id"],
            "doc_id": item["doc_id"],
            "doc_title": item["doc_title"],
            "version_id": item["version_id"],
            "article_no": item["article_no"],
            "text": item["text"],
            "scope_tag": item["scope_tag"] or "",
            "terms": parse_stripped_terms(item["defined_terms_json"]),
        } for item in connection.execute(
            "SELECT article_id, doc_id, doc_title, version_id, article_no, text, scope_tag, "
            "defined_terms_json FROM clauses ORDER BY rowid")]
    finally:
        connection.close()


def load_reference_pairs(db_path: Path) -> set:
    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        return {frozenset((row[0], row[1])) for row in connection.execute(REFERENCE_PAIRS_QUERY)}
    finally:
        connection.close()


def verify_isolation(config: dict) -> dict:
    split = read_json(resolve_path(config["isolation_manifest"]))
    eval_docs = set(split["eval_doc_ids"])
    pool_docs = set(split["pool_doc_ids"])
    sample_docs = set(config["sample_doc_ids"])
    verified = sample_docs <= pool_docs and not (sample_docs & eval_docs)
    if not verified:
        raise ValueError(f"sample documents are not document-isolated: {sorted(sample_docs)}")
    return {
        "verified": verified,
        "sample_doc_ids": sorted(sample_docs),
        "eval_doc_ids": sorted(eval_docs),
        "pool_doc_ids": sorted(pool_docs),
        "source_manifest": split["source_manifest"],
        "source_manifest_sha256": split["source_manifest_sha256"],
        "manifest_file_sha256": sha256_file(resolve_path(config["isolation_manifest"])),
        "physical": split["physical"],
        "formal_eval_usage": "document ids for isolation only; full-corpus DF counting; no questions read",
    }


def slot_statistics(slots: list[dict]) -> dict:
    scopes = Counter(slot["scope_tag"] for slot in slots if slot["scope_tag"])
    terms_by_slot = [slot.get("terms", slot.get("defined_terms", [])) for slot in slots]
    return {
        "articles": len(slots),
        "scope_placeholder": sum(1 for slot in slots if slot["scope_tag"] == "同版适用范围"),
        "scope_empty": sum(1 for slot in slots if not slot["scope_tag"]),
        "scope_distinct_nonempty": len(scopes),
        "scope_top": scopes.most_common(10),
        "defined_term_occurrences": sum(len(terms) for terms in terms_by_slot),
        "defined_term_unique": len({term for terms in terms_by_slot for term in terms}),
    }


def baseline_candidates(sample_slots: list[dict], all_clauses: list[dict],
                        reference_pairs: set, config: dict) -> dict:
    texts = [clause["text"] for clause in all_clauses]
    raw_pairs = []
    accepted = []
    rejected = []
    for source in sample_slots:
        for term in source["terms"]:
            if not term or term not in source["text"]:
                continue
            df_count = sum(1 for text in texts if term in text)
            for target in sample_slots:
                if target["article_id"] == source["article_id"]:
                    continue
                if target["scope_tag"].strip() != term:
                    continue
                reasons = []
                if not (config["min_scope_len"] <= len(term) <= config["max_scope_len"]):
                    reasons.append("scope_length_out_of_range")
                if df_count < config["df_min"] or df_count > config["df_max"]:
                    reasons.append("df_out_of_range")
                if frozenset((source["article_id"], target["article_id"])) in reference_pairs:
                    reasons.append("direct_reference")
                if source["doc_id"] == target["doc_id"] and source["version_id"] != target["version_id"]:
                    reasons.append("same_doc_cross_version")
                item = {
                    "from": source["article_id"], "to": target["article_id"], "term": term,
                    "df": df_count, "same_doc": source["doc_id"] == target["doc_id"],
                }
                raw_pairs.append(item)
                if reasons:
                    rejected.append({**item, "reject_reasons": reasons})
                else:
                    accepted.append({**item, "manual_review_required": True})
    return {
        "raw_exact_pairs": len(raw_pairs),
        "accepted_pairs": len(accepted),
        "accepted": accepted,
        "rejected": rejected,
        "rejected_reasons": dict(Counter(reason for item in rejected for reason in item["reject_reasons"])),
    }


def ecosystem_report(config: dict, corpus_db: Path, corpus_hash: str, prompt_hash: str) -> dict:
    import urllib.request
    bge_path = Path(config["bge_model_path"])
    bge_manifest_path = Path(config["bge_manifest_path"])
    bge = {"path": str(bge_path), "exists": bge_path.is_file()}
    if bge_path.is_file():
        bge["bytes"] = bge_path.stat().st_size
        bge["sha256"] = sha256_file(bge_path)
    if bge_manifest_path.is_file():
        manifest = read_json(bge_manifest_path)
        bge["manifest_sha256"] = sha256_file(bge_manifest_path)
        bge["manifest_model_sha256"] = manifest.get("modelSha256")
        bge["manifest_onnx_sha256"] = manifest.get("onnxSha256")
        bge["manifest_bytes"] = manifest.get("modelBytes")
    ollama = {"endpoint": f"http://{config['ollama_host']}:{config['ollama_port']}",
              "models": [], "models_detail": [], "version": ""}
    try:
        with urllib.request.urlopen(
                f"http://{config['ollama_host']}:{config['ollama_port']}/api/tags", timeout=3) as response:
            payload = json.loads(response.read().decode("utf-8"))
        ollama["models"] = [item.get("name") for item in payload.get("models", [])]
        ollama["models_detail"] = [{
            "name": item.get("name"),
            "digest": item.get("digest"),
            "size": item.get("size"),
            "modified_at": item.get("modified_at"),
        } for item in payload.get("models", [])]
    except Exception as error:
        ollama["error"] = f"{type(error).__name__}: {error}"
    try:
        with urllib.request.urlopen(
                f"http://{config['ollama_host']}:{config['ollama_port']}/api/version", timeout=3) as response:
            ollama["version"] = json.loads(response.read().decode("utf-8")).get("version", "")
    except Exception as error:
        ollama["version_error"] = f"{type(error).__name__}: {error}"
    model_digest = ""
    for item in ollama["models_detail"]:
        if item["name"] == config["model"]:
            model_digest = item["digest"] or ""
            break
    return {
        "corpus_db": str(corpus_db),
        "corpus_db_sha256": corpus_hash,
        "prompt_version": config["prompt_version"],
        "prompt_sha256": prompt_hash,
        "model": config["model"],
        "model_digest": model_digest,
        "ollama": ollama,
        "python_version": sys.version.split()[0],
        "code_base": config.get("code_base", ""),
        "dependencies": config.get("dependencies", []),
        "offline_guard": "loopback_only",
        "cloud_api_enabled": False,
        "bge": bge,
        "formal_snapshot_unchanged": True,
        "default_config_changed": False,
        "full_corpus_reextract": False,
    }


def sample_manifest(config: dict, sample_slots: list[dict], isolation: dict,
                    prompt_hash: str) -> dict:
    new_doc_ids = sorted(config.get("new_doc_ids", config["sample_doc_ids"]))
    reuse_doc_ids = sorted(config.get("reuse_doc_ids", []))
    new_slots = [slot for slot in sample_slots if slot["doc_id"] in set(new_doc_ids)]
    reuse_entries = []
    for value in config.get("reuse_cache_paths", []):
        path = resolve_path(value)
        if not path.is_file():
            raise FileNotFoundError(f"reuse cache missing: {path}")
        reuse_entries.append({"path": str(path), "sha256": sha256_file(path)})
    sample_manifest_path = resolve_path(config.get("sample_manifest_path", str(SAMPLE_PATH)))
    payload = {
        "sample_id": config["sample_id"],
        "selection_rule": config["sample_selection_rule"],
        "prompt_version": config["prompt_version"],
        "prompt_sha256": prompt_hash,
        "frozen_at_utc": config.get("frozen_at_utc", ""),
        "sample_doc_ids": sorted({slot["doc_id"] for slot in sample_slots}),
        "new_doc_ids": new_doc_ids,
        "reuse_doc_ids": reuse_doc_ids,
        "article_count": len(sample_slots),
        "new_article_count": len(new_slots),
        "article_ids": [slot["article_id"] for slot in sample_slots],
        "article_ids_sha256": sha256_text("\n".join(slot["article_id"] for slot in sample_slots)),
        "new_article_ids": [slot["article_id"] for slot in new_slots],
        "new_article_ids_sha256": sha256_text("\n".join(slot["article_id"] for slot in new_slots)),
        "reuse_cache_paths": reuse_entries,
        "isolation": isolation,
        "corpus_db": config["corpus_db"],
    }
    write_json(sample_manifest_path, payload)
    payload["manifest_path"] = str(sample_manifest_path)
    payload["manifest_sha256"] = sha256_file(sample_manifest_path)
    return payload


def plan_report(config: dict, prompt_hash: str, sample: dict, baseline: dict,
                ecosystem: dict, corpus_hash: str, plan_path: Path) -> dict:
    report = {
        "status": "plan_ready",
        "experiment_id": config["experiment_id"],
        "prompt": {
            "version": config["prompt_version"],
            "sha256": prompt_hash,
            "template": config["prompt_template"],
        },
        "model": {
            "name": config["model"],
            "endpoint": f"http://{config['ollama_host']}:{config['ollama_port']}",
            "temperature": config["temperature"],
            "num_predict": config["num_predict"],
        },
        "sample": sample,
        "baseline": baseline,
        "ecosystem": ecosystem,
        "previous_round": config.get("previous_round", {}),
        "candidate_rule": {
            "strong_definition_cues": config.get("strong_definition_cues", []),
            "require_source_definition_cue": config.get("require_source_definition_cue", True),
            "reject_target_definition_clause": config.get("reject_target_definition_clause", True),
        },
        "constraints": {
            "default_config_changed": False,
            "full_corpus_reextract": False,
            "formal_snapshot_write": False,
            "cloud_api": False,
            "experiment_cache_namespace": f"llm:{config['prompt_version']}:{prompt_hash[:16]}",
            "old_cache_path": "v2_pipeline/builder/artifacts_llm_20261129/metadata_cache.jsonl",
            "experiment_cache_path": config["cache_path"],
        },
    }
    write_json(plan_path, report)
    return report


class VerbatimScopeExtractor(LocalOllamaExtractor):
    provenance = "experimental_verbatim_scope_v2"

    def __init__(self, config: dict):
        super().__init__(config["model"], host=config["ollama_host"],
                         port=config["ollama_port"], timeout_seconds=config["timeout_seconds"])
        self.prompt_template = config["prompt_template"]

    def _prompt(self, article_text: str) -> str:
        return self.prompt_template.replace("{article_text}", article_text)


def validate_slot(article: dict, result, config: dict) -> dict:
    text = article["text"]
    raw_scope = result.scope_tag or ""
    scope = normalize_slot(raw_scope)
    blocked = scope in set(config["blocked_scope_tags"]) or ":snapshot:" in scope
    scope_in_text = bool(scope) and scope in text
    scope_length_ok = config["min_scope_len"] <= len(scope) <= config["max_scope_len"]
    scope_valid = scope_in_text and scope_length_ok and not blocked
    terms = []
    invalid_terms = []
    for raw_term in result.defined_terms:
        term = normalize_slot(raw_term)
        if not term:
            continue
        term_in_text = term in text
        usable = (usable_bridge_term(term) and config["min_term_len"] <= len(term)
                  <= config["max_term_len"])
        if usable and term_in_text:
            if term not in terms:
                terms.append(term)
        else:
            invalid_terms.append({
                "raw": raw_term, "term": term, "in_text": term_in_text, "usable": usable,
            })
    return {
        "article_id": article["article_id"],
        "doc_id": article["doc_id"],
        "version_id": article["version_id"],
        "article_no": article["article_no"],
        "text": text,
        "raw_scope_tag": raw_scope,
        "scope_tag": scope,
        "scope_in_text": scope_in_text,
        "scope_length_ok": scope_length_ok,
        "scope_valid": scope_valid,
        "scope_blocked": blocked,
        "defined_terms": terms,
        "invalid_terms": invalid_terms,
        "actions": [normalize_slot(value) for value in result.actions if normalize_slot(value)],
    }


def evidence_segment(text: str, needle: str, width: int = 60) -> dict:
    index = text.find(needle)
    if index < 0:
        return {"found": False, "segment": ""}
    start = max(0, index - width)
    end = min(len(text), index + len(needle) + width)
    return {"found": True, "offset": index, "segment": text[start:end]}


def definition_cues(text: str, term: str, cues: list[str]) -> list[str]:
    index = text.find(term)
    if index < 0:
        return []
    window = text[max(0, index - 40): index + len(term) + 40]
    return [cue for cue in cues if cue in window]


def extract_slots(config: dict, sample_clauses: list[dict], prompt_hash: str,
                  new_doc_ids: set[str] | None = None) -> tuple[list[dict], dict]:
    new_doc_ids = set(new_doc_ids or config.get("new_doc_ids", config["sample_doc_ids"]))
    extractor = VerbatimScopeExtractor(config)
    cache_path = resolve_path(config["cache_path"])
    cache = MetadataCache(cache_path)
    reuse_caches = []
    reuse_before = {}
    for value in config.get("reuse_cache_paths", []):
        path = resolve_path(value)
        if not path.is_file():
            raise FileNotFoundError(f"reuse cache missing: {path}")
        reuse_before[str(path)] = sha256_file(path)
        reuse_caches.append((path, MetadataCache(path)))
    mode = f"llm:{config['prompt_version']}:{prompt_hash[:16]}"
    slots = []
    errors = []
    new_cache_hits = 0
    reuse_cache_hits = 0
    model_calls = 0
    started = time.perf_counter()
    for index, article in enumerate(sample_clauses, start=1):
        input_sha = sha256_text(article["text"])
        result = None
        attempts = 0
        cache_source = ""
        if article["doc_id"] in new_doc_ids:
            cached = cache.get(article["article_id"], input_sha, mode, config["model"])
            if cached is not None and cached.model == config["model"]:
                result = cached
                cache_source = "new_cache"
                new_cache_hits += 1
        else:
            for reuse_path, reuse_cache in reuse_caches:
                cached = reuse_cache.get(article["article_id"], input_sha, mode, config["model"])
                if cached is not None and cached.model == config["model"]:
                    result = cached
                    cache_source = f"reuse_cache:{reuse_path.name}"
                    reuse_cache_hits += 1
                    break
            if result is None:
                raise RuntimeError(
                    f"reuse cache miss for old document article {article['article_id']}")
        if result is None:
            attempts = 0
            last_error = ""
            for attempt in range(1, 3):
                attempts = attempt
                try:
                    result = extractor.extract(article["text"])
                    break
                except Exception as error:
                    last_error = f"{type(error).__name__}: {error}"
            if result is None:
                errors.append({"article_id": article["article_id"], "error": last_error})
                slots.append({
                    "article_id": article["article_id"], "doc_id": article["doc_id"],
                    "version_id": article["version_id"], "article_no": article["article_no"],
                    "text": article["text"], "raw_scope_tag": "", "scope_tag": "",
                    "scope_in_text": False, "scope_length_ok": False, "scope_valid": False,
                    "scope_blocked": False, "defined_terms": [], "invalid_terms": [],
                    "actions": [], "extraction_error": last_error,
                    "cache_source": cache_source, "from_new_doc": True,
                })
                continue
            cache.put(article["article_id"], input_sha, mode, result)
            cache_source = "model"
            model_calls += 1
        slots.append({
            **validate_slot(article, result, config),
            "attempts": attempts,
            "cache_source": cache_source,
            "from_new_doc": article["doc_id"] in new_doc_ids,
        })
        if index % 25 == 0:
            cache.save()
    cache.save()
    reuse_after = {str(path): sha256_file(path) for path, _ in reuse_caches}
    reuse_unchanged = reuse_before == reuse_after
    if not reuse_unchanged:
        raise RuntimeError(f"reuse cache changed during read-only reuse: {reuse_before} != {reuse_after}")
    seconds = time.perf_counter() - started
    return slots, {
        "calls_requested": len(sample_clauses),
        "new_doc_articles": sum(1 for article in sample_clauses if article["doc_id"] in new_doc_ids),
        "reuse_doc_articles": sum(1 for article in sample_clauses if article["doc_id"] not in new_doc_ids),
        "model_calls": model_calls,
        "new_cache_hits": new_cache_hits,
        "reuse_cache_hits": reuse_cache_hits,
        "cache_hits": new_cache_hits + reuse_cache_hits,
        "errors": errors,
        "seconds": round(seconds, 3),
        "cache_path": str(cache_path),
        "cache_sha256": sha256_file(cache_path) if cache_path.is_file() else "",
        "cache_entries": len(cache.entries),
        "cache_mode": mode,
        "old_cache_reused": bool(reuse_caches),
        "reuse_cache_paths": [{
            "path": str(path),
            "sha256_before": reuse_before[str(path)],
            "sha256_after": reuse_after[str(path)],
        } for path, _ in reuse_caches],
        "reuse_cache_unchanged": reuse_unchanged,
    }


def build_candidates(slots: list[dict], all_clauses: list[dict], reference_pairs: set,
                     config: dict) -> dict:
    texts = [clause["text"] for clause in all_clauses]
    new_docs = set(config.get("new_doc_ids", []))
    by_id = {slot["article_id"]: slot for slot in slots}
    raw_pairs = []
    accepted = []
    rejected = []
    for source in slots:
        for term in source["defined_terms"]:
            df_count = sum(1 for text in texts if term in text)
            for target in slots:
                if target["article_id"] == source["article_id"]:
                    continue
                if target["scope_tag"] != term:
                    continue
                source_evidence = evidence_segment(source["text"], term)
                target_evidence = evidence_segment(target["text"], target["scope_tag"])
                source_cues = definition_cues(source["text"], term,
                                              config.get("strong_definition_cues", []))
                source_is_new = source["doc_id"] in new_docs
                target_is_new = target["doc_id"] in new_docs
                pair_batch = ("new" if source_is_new else "reuse") + "-" + \
                             ("new" if target_is_new else "reuse")
                reasons = []
                if not source_evidence["found"]:
                    reasons.append("source_term_not_in_text")
                if not target_evidence["found"]:
                    reasons.append("target_scope_not_in_text")
                if not target["scope_valid"]:
                    reasons.append("target_scope_invalid")
                if config.get("require_source_definition_cue", True) and not source_cues:
                    reasons.append("source_not_definition")
                if config.get("reject_target_definition_clause", True) \
                        and target["scope_tag"] in target["defined_terms"]:
                    reasons.append("target_is_definition_clause")
                if df_count < config["df_min"] or df_count > config["df_max"]:
                    reasons.append("df_out_of_range")
                if frozenset((source["article_id"], target["article_id"])) in reference_pairs:
                    reasons.append("direct_reference")
                if source["doc_id"] == target["doc_id"] and source["version_id"] != target["version_id"]:
                    reasons.append("same_doc_cross_version")
                pair = {
                    "source_article_id": source["article_id"],
                    "source_doc_id": source["doc_id"],
                    "source_term": term,
                    "source_definition_text": source["text"],
                    "source_evidence": source_evidence,
                    "source_definition_cues": source_cues,
                    "target_article_id": target["article_id"],
                    "target_doc_id": target["doc_id"],
                    "target_scope_tag": target["scope_tag"],
                    "target_scope_text": target["text"],
                    "target_defined_terms": target["defined_terms"],
                    "target_evidence": target_evidence,
                    "exact_equal": target["scope_tag"] == term,
                    "df_count": df_count,
                    "same_doc": source["doc_id"] == target["doc_id"],
                    "same_version": source["version_id"] == target["version_id"],
                    "direct_reference": frozenset((source["article_id"], target["article_id"]))
                    in reference_pairs,
                    "source_is_new": source_is_new,
                    "target_is_new": target_is_new,
                    "pair_batch": pair_batch,
                    "cross_batch": source_is_new != target_is_new,
                    "both_new_docs": source_is_new and target_is_new,
                }
                raw_pairs.append(pair)
                if reasons:
                    rejected.append({**pair, "reject_reasons": reasons})
                else:
                    accepted.append({**pair, "manual_review_required": True,
                                     "review_status": "pending_human_review"})
    return {
        "raw_exact_pairs": len(raw_pairs),
        "accepted_pairs": len(accepted),
        "accepted": accepted,
        "rejected_pairs": len(rejected),
        "rejected": rejected,
        "rejected_reasons": dict(Counter(reason for item in rejected for reason in item["reject_reasons"])),
        "candidate_rule": {
            "exact_equality": "source defined_terms == target scope_tag after strip",
            "df_min": config["df_min"],
            "df_max": config["df_max"],
            "df_scope": "all 1008 clauses",
            "direct_reference": "forbidden in either direction",
            "same_doc_cross_version": "forbidden",
            "target_scope_in_text": config["require_scope_in_target_text"],
            "term_in_source_text": config["require_term_in_source_text"],
            "new_doc_ids": sorted(new_docs),
        },
    }


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Run the non-default verbatim scope slot experiment")
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--ollama-port", type=int, default=None)
    parser.add_argument("--plan-only", action="store_true")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args(argv)
    config = read_json(args.config)
    if args.ollama_port is not None:
        config["ollama_port"] = args.ollama_port
    prompt_hash = sha256_text(config["prompt_template"])
    corpus_db = resolve_path(config["corpus_db"])
    if not corpus_db.is_file():
        print(json.dumps({"status": "failed", "reason": "corpus db missing", "path": str(corpus_db)},
                         ensure_ascii=False, indent=2))
        return 2
    corpus_hash_before = sha256_file(corpus_db)
    all_clauses = load_clauses(corpus_db)
    sample_docs = set(config["sample_doc_ids"])
    new_doc_ids = set(config.get("new_doc_ids", config["sample_doc_ids"]))
    reuse_doc_ids = set(config.get("reuse_doc_ids", []))
    if not new_doc_ids <= sample_docs:
        raise ValueError(f"new_doc_ids not in sample: {sorted(new_doc_ids - sample_docs)}")
    if not reuse_doc_ids <= sample_docs:
        raise ValueError(f"reuse_doc_ids not in sample: {sorted(reuse_doc_ids - sample_docs)}")
    if new_doc_ids & reuse_doc_ids:
        raise ValueError(f"new/reuse docs overlap: {sorted(new_doc_ids & reuse_doc_ids)}")
    if new_doc_ids | reuse_doc_ids != sample_docs:
        raise ValueError("sample_doc_ids must equal new_doc_ids union reuse_doc_ids")
    sample_clauses = [clause for clause in all_clauses if clause["doc_id"] in sample_docs]
    isolation = verify_isolation(config)
    sample_slots = [{
        "article_id": clause["article_id"], "doc_id": clause["doc_id"],
        "version_id": clause["version_id"], "article_no": clause["article_no"],
        "text": clause["text"], "scope_tag": clause["scope_tag"], "terms": clause["terms"],
    } for clause in sample_clauses]
    sample = sample_manifest(config, sample_slots, isolation, prompt_hash)
    baseline = {
        "old_slot_statistics": slot_statistics(sample_slots),
        "old_strict_candidates": baseline_candidates(sample_slots, all_clauses, load_reference_pairs(corpus_db),
                                                     config),
        "production_strict_term_bridge_links": 0,
        "production_strict_basis": "4af23d8 candidate artifacts_term_scope_candidate_20261129",
    }
    ecosystem = ecosystem_report(config, corpus_db, corpus_hash_before, prompt_hash)
    plan_path = resolve_path(config.get("plan_report_path", str(PLAN_REPORT_PATH)))
    run_path = resolve_path(config.get("report_path", str(RUN_REPORT_PATH)))
    plan = plan_report(config, prompt_hash, sample, baseline, ecosystem, corpus_hash_before, plan_path)
    if args.plan_only:
        print(json.dumps({
            "status": plan["status"],
            "sample": {key: sample[key] for key in ("sample_id", "sample_doc_ids", "article_count",
                                                    "article_ids_sha256", "manifest_sha256")},
            "isolation": {"verified": isolation["verified"], "sample_doc_ids": isolation["sample_doc_ids"]},
            "baseline": baseline["old_slot_statistics"],
            "old_strict_candidate_pairs": baseline["old_strict_candidates"]["raw_exact_pairs"],
            "prompt_sha256": prompt_hash,
            "plan_report": str(plan_path),
        }, ensure_ascii=False, indent=2))
        return 0

    install_offline_guard()
    slots, extraction = extract_slots(config, sample_clauses, prompt_hash, new_doc_ids)
    candidates = build_candidates(slots, all_clauses, load_reference_pairs(corpus_db), config)
    corpus_hash_after = sha256_file(corpus_db)
    new_slots = [slot for slot in slots if slot["doc_id"] in new_doc_ids]
    reuse_slots = [slot for slot in slots if slot["doc_id"] in reuse_doc_ids]
    new_stats = slot_statistics(new_slots)
    reuse_stats = slot_statistics(reuse_slots)
    expanded_stats = slot_statistics(slots)
    status = "completed_with_candidate" if candidates["accepted_pairs"] else "completed_no_candidate"
    report = {
        **plan,
        "status": status,
        "corpus": {
            "db": str(corpus_db),
            "sha256_before": corpus_hash_before,
            "sha256_after": corpus_hash_after,
            "unchanged": corpus_hash_before == corpus_hash_after,
            "articles": len(all_clauses),
        },
        "extraction": extraction,
        "round_scope": {
            "new_doc_ids": sorted(new_doc_ids),
            "new_article_count": len(new_slots),
            "new_slot_statistics": new_stats,
        },
        "reuse_batch": {
            "reuse_doc_ids": sorted(reuse_doc_ids),
            "reuse_article_count": len(reuse_slots),
            "reuse_slot_statistics": reuse_stats,
            "reuse_cache_paths": extraction["reuse_cache_paths"],
            "reuse_cache_unchanged": extraction["reuse_cache_unchanged"],
        },
        "expanded_pool": {
            "sample_doc_ids": sorted(sample_docs),
            "article_count": len(slots),
            "expanded_slot_statistics": expanded_stats,
        },
        "new_slot_statistics": new_stats,
        "candidates": candidates,
        "slots": {slot["article_id"]: {
            "doc_id": slot["doc_id"], "scope_tag": slot["scope_tag"],
            "scope_in_text": slot["scope_in_text"], "scope_valid": slot["scope_valid"],
            "defined_terms": slot["defined_terms"], "invalid_terms": slot["invalid_terms"],
            "actions": slot["actions"], "attempts": slot.get("attempts", 0),
            "cache_source": slot.get("cache_source", ""),
            "from_new_doc": slot.get("from_new_doc", False),
            "extraction_error": slot.get("extraction_error", ""),
        } for slot in slots},
    }
    write_json(run_path, report)
    print(json.dumps({
        "status": status,
        "sample_articles": len(sample_clauses),
        "sample_docs": sorted(sample_docs),
        "new_doc_ids": sorted(new_doc_ids),
        "reuse_doc_ids": sorted(reuse_doc_ids),
        "prompt_sha256": prompt_hash,
        "extraction": {key: extraction[key] for key in (
            "new_doc_articles", "reuse_doc_articles", "model_calls", "new_cache_hits",
            "reuse_cache_hits", "errors", "seconds")},
        "new_slot_statistics": new_stats,
        "expanded_slot_statistics": expanded_stats,
        "candidate_raw_exact_pairs": candidates["raw_exact_pairs"],
        "accepted_pairs": candidates["accepted_pairs"],
        "rejected_pairs": candidates["rejected_pairs"],
        "rejected_reasons": candidates["rejected_reasons"],
        "report": str(run_path),
    }, ensure_ascii=False, indent=2))
    if corpus_hash_before != corpus_hash_after:
        print(json.dumps({"status": "failed", "reason": "corpus db changed during read-only experiment"},
                         ensure_ascii=False))
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())