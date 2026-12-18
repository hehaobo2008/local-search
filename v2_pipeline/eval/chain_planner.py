"""条款链规划与题目结构校验（模型 A 的输入契约）。

评测链配置保存在 config/eval_chains.v1.json，每条链显式记录：
  * required_ids / roles / provenance；
  * split=eval，且所有条款必须落在 eval 章节（与 pool 章节物理隔离）；
  * pollution_ids（错对象/错版本的干扰条款）；
  * 断链题 external_requirement；无答案题不得携带任何必需条款。

本模块不读 gold 评测结果，只验证设计配置与语料的对应关系。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .contract import ContractError, content_terms, jaccard, char_ngrams
from .corpus_source import CorpusBundle

CONFIG_DIR = Path(__file__).resolve().parent / "config"
CHAINS_PATH = CONFIG_DIR / "eval_chains.v1.json"

CATEGORIES = ("single", "implicit_multihop", "broken_chain", "no_answer")

BRIDGE_PATTERNS = [
    (re.compile(r"第[0-9一二三四五六七八九十百零]+[条章节]"), "article_or_chapter_number"),
    (re.compile(r"《[^》]+》"), "document_title_brackets"),
    (re.compile(r"铁路建设工程质量监督管理规定"), "rail_doc_title"),
    (re.compile(r"建设工程质量管理条例"), "construction_doc_title"),
    (re.compile(r"(依据|根据|按照|参照|参见|引用)[^，。？?]{0,12}(条例|规定|第[0-9一二三四五六七八九十百零]+条)"), "explicit_citation_phrase"),
    (re.compile(r"(桥接|中间条款|条文号|条号)"), "bridge_meta_word"),
]


class ChainValidationError(ContractError):
    pass


def load_chain_config(path: Path | str | None = None) -> dict:
    config_path = Path(path) if path else CHAINS_PATH
    with open(config_path, encoding="utf-8") as handle:
        payload = json.load(handle)
    if payload.get("schema_version") != "sag2-eval-chains-1":
        raise ChainValidationError("unexpected chain config schema_version")
    return payload


def bridge_word_violations(question: str) -> list[dict]:
    violations = []
    for pattern, code in BRIDGE_PATTERNS:
        for match in pattern.finditer(question):
            violations.append({"code": code, "match": match.group(0)})
    return violations


def validate_chain_spec(chain: dict, bundle: CorpusBundle, links: list[dict]) -> list[dict]:
    """校验单条链并返回用于提示/评分的条款快照。"""
    errors: list[str] = []
    chain_id = chain.get("chain_id", "<missing>")
    category = chain.get("category")
    if category not in CATEGORIES:
        errors.append("category_invalid")
    required_ids = chain.get("required_ids", [])
    pollution_ids = chain.get("pollution_ids", [])
    if category == "no_answer":
        if required_ids:
            errors.append("no_answer_must_not_have_required_ids")
        if pollution_ids:
            errors.append("no_answer_pollution_ids_must_be_empty")
    else:
        if not required_ids:
            errors.append("required_ids_empty")
        if category == "single" and len(required_ids) != 1:
            errors.append("single_requires_one_required_id")
        if category == "implicit_multihop" and len(required_ids) < 2:
            errors.append("multihop_requires_at_least_two_ids")
    snapshot = []
    for article_id in required_ids + pollution_ids:
        if article_id not in bundle.by_id:
            errors.append("unknown_article:%s" % article_id)
            continue
        if bundle.split_of(article_id) != "eval":
            errors.append("non_eval_split:%s" % article_id)
    if set(required_ids) & set(pollution_ids):
        errors.append("required_pollution_overlap")
    if category in ("single", "implicit_multihop", "broken_chain"):
        for article_id in required_ids:
            if article_id not in bundle.by_id:
                continue
            clause = bundle.clause(article_id)
            snapshot.append(
                {
                    "article_id": article_id,
                    "doc_id": clause["doc_id"],
                    "doc_title": clause["doc_title"],
                    "version_id": clause["version_id"],
                    "article_no": clause["article_no"],
                    "chapter": clause["chapter"],
                    "text": clause["text"],
                    "role": (chain.get("roles") or {}).get(article_id, ""),
                }
            )
    if category == "implicit_multihop" and len(required_ids) == 2:
        left, right = required_ids
        linked = any(
            (link["from_id"] == left and link["to_id"] == right)
            or (link["from_id"] == right and link["to_id"] == left)
            for link in links
        )
        provenance = chain.get("provenance") or {}
        if not linked and provenance.get("type") not in ("topic_related", "curated_semantic"):
            errors.append("multihop_requires_link_or_curated_semantic_provenance")
        probes = chain.get("aspect_probes") or {}
        for article_id in required_ids:
            if not probes.get(article_id):
                errors.append("multihop_requires_aspect_probes:" + article_id)
    if category == "broken_chain":
        external = chain.get("external_requirement") or {}
        if not external.get("label"):
            errors.append("broken_chain_requires_external_requirement_label")
    if category == "no_answer":
        if not chain.get("expected_no_answer_reason"):
            errors.append("no_answer_requires_reason")
    if errors:
        raise ChainValidationError("%s: %s" % (chain_id, "; ".join(errors)))
    return snapshot


def validate_chain_config(config: dict, bundle: CorpusBundle, links: list[dict]) -> dict:
    chains = config.get("chains")
    if not isinstance(chains, list) or not chains:
        raise ChainValidationError("chains missing")
    seen: set[str] = set()
    validated = []
    for chain in chains:
        chain_id = chain.get("chain_id")
        if not chain_id or chain_id in seen:
            raise ChainValidationError("chain_id missing/duplicate: %r" % chain_id)
        seen.add(chain_id)
        snapshot = validate_chain_spec(chain, bundle, links)
        validated.append(
            {
                "chain": chain,
                "clauses": snapshot,
                "template_question": (chain.get("templates") or {}).get("question", ""),
            }
        )
    for item in validated:
        if not item["template_question"]:
            raise ChainValidationError(
                "%s: template question required for reproducible fallback"
                % item["chain"]["chain_id"]
            )
        violations = bridge_word_violations(item["template_question"])
        if violations:
            raise ChainValidationError(
                "%s: template contains bridge words: %s"
                % (item["chain"]["chain_id"], violations)
            )
    return {"schema_version": config["schema_version"], "chains": validated}


def bm25_pseudo_screen(
    question: str,
    required_ids: list[str],
    bm25,
    top_n: int = 3,
) -> dict:
    """纯 BM25 Top-N 硬过滤：必需条款全部落入 Top-N 即判伪多跳。"""
    ranking = bm25.ranking(question, top_k=top_n)
    top_ids = [row["article_id"] for row in ranking]
    covered = [article_id for article_id in required_ids if article_id in top_ids]
    pseudo = bool(required_ids) and all(
        article_id in top_ids for article_id in required_ids
    )
    return {
        "top_n": top_n,
        "top_ids": top_ids,
        "required_in_top_n": covered,
        "pseudo_multihop": pseudo,
        "rule": "all required ids present in pure BM25 Top-%d" % top_n,
    }


def aspect_term_coverage(
    question: str,
    clause_texts: list[str],
    probes: list[list[str]] | None = None,
    top_terms: int = 0,
) -> dict:
    """检查题面覆盖：第一条必须词面可检索；后续要点可用审定口语探针表示。"""
    question_grams = char_ngrams(question, size=2)
    per_clause = []
    for index, text in enumerate(clause_texts):
        terms = content_terms(text)
        terms.sort(key=lambda term: (-len(term), term))
        if top_terms > 0:
            terms = terms[:top_terms]
        hits = [term for term in terms if term in question or term in question_grams]
        clause_probes = probes[index] if probes and index < len(probes) else []
        probe_hits = [probe for probe in clause_probes if probe in question]
        if index == 0:
            covered = bool(hits)
        else:
            covered = bool(hits or probe_hits)
        per_clause.append(
            {
                "clause_terms": terms,
                "hits": hits,
                "probes": clause_probes,
                "probe_hits": probe_hits,
                "covered": covered,
            }
        )
    return {
        "per_clause": per_clause,
        "covered_all": all(item["covered"] for item in per_clause),
    }


def question_overlap(question: str, existing_questions: list[str], size: int = 3) -> dict:
    grams = char_ngrams(question, size=size)
    best = {"similarity": 0.0, "matched_question": None, "exact": False}
    for existing in existing_questions:
        if question.strip() == existing.strip():
            return {"similarity": 1.0, "matched_question": existing, "exact": True}
        similarity = jaccard(grams, char_ngrams(existing, size=size))
        if similarity > best["similarity"]:
            best = {
                "similarity": round(similarity, 6),
                "matched_question": existing,
                "exact": False,
            }
    return best