"""正式评测的链候选：全部来自 01-builder DB 的冻结边与 eval 文档。

隐性多跳候选资格（已修正）：
  * 只接受术语桥接 term_bridge 或可验证的无引用语义关联 curated_semantic；
  * 任意方向存在显式 reference 边的条款对一律排除（不因另一方向有 term_bridge 而放宽）；
  * 同一 doc_id 但 version_id 不同的条款对一律排除；
  * 两端条款的适用范围（scope_tag）必须可验证且严格等值；占位“同版适用范围”、
    版本快照标签或缺失 scope 均视为未验证，不计入正式候选；
  * 两端必须在 eval 文档且跨章。
  合格边不足时如实返回少量候选并在 multihop_diagnostics 记录剔除原因，不放松条件凑数。

其余来源：
  * 单条：eval 文档内确定性抽样条款；
  * 断链：eval 条款正文含《外部规定》，且该标题不在 20 文档标题内；
  * 无答案：明确不在 20 文档范围内的现场问题种子。

本模块只产出链候选与题面种子；真正题面由模型 A 生成，模型 B 删条校验；
BM25 Top-3 硬过滤、桥接词禁入题面、删条必要性等校验仍由 formal_generation 执行。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .db_corpus import DbCorpusBundle, db_split_manifest, write_db_corpus_artifacts

EXTERNAL_TITLE_RE = re.compile(r"《([^》]{2,60})》")
ALLOWED_MULTIHOP_LINK_TYPES = ("term_bridge", "curated_semantic")
EVALUATED_MULTIHOP_LINK_TYPES = ("term_bridge", "curated_semantic", "reference")
LINK_PRIORITY = {"term_bridge": 0, "curated_semantic": 1, "reference": 9}
SCOPE_PLACEHOLDER = "同版适用范围"
VERSION_SNAPSHOT_RE = re.compile(r"^[A-Za-z0-9_\-]+:snapshot:[0-9a-fA-F]{16,}$")

NO_ANSWER_SEEDS = [
    {
        "seed_id": "NA-01",
        "question": "公路工程监理单位的资质等级是怎么划分的？甲级能接多大的项目？",
        "reason": "公路工程监理资质等级不在 20 文档铁路规范范围内",
    },
    {
        "seed_id": "NA-02",
        "question": "城市轨道交通试运营基本条件评审由哪个部门组织？",
        "reason": "城市轨道交通试运营评审不在 20 文档范围内",
    },
    {
        "seed_id": "NA-03",
        "question": "铁路通信信号系统的联调联试报告要报哪个单位备案？",
        "reason": "铁路通信信号联调联试备案不在 20 文档质量/安全规范范围内",
    },
]


def _short_chapter(chapter: str) -> str:
    text = chapter.strip()
    parts = text.split()
    return parts[-1] if parts else text


def _focus(text: str, limit: int = 60) -> str:
    body = re.sub(r"^第[一二三四五六七八九十百零0-9]+[条章节][\s　]*", "", text)
    body = re.sub(r"\s+", " ", body).strip()
    first = body.split("。")[0]
    first = re.sub(r"第[一二三四五六七八九十百零0-9]+[条章节]", "相关规定", first)
    return first[:limit]


def _is_verified_scope_tag(tag: object) -> bool:
    """仅“具体的适用范围短语”才算已验证；占位/版本快照/空值一律不算。"""
    if not isinstance(tag, str):
        return False
    text = tag.strip()
    if not text:
        return False
    if text == SCOPE_PLACEHOLDER:
        return False
    if VERSION_SNAPSHOT_RE.match(text):
        return False
    return True


def scope_verified_equal(left_clause: dict, right_clause: dict) -> bool:
    """两端适用范围必须严格等值，且该 scope_tag 必须是已验证的具体范围。"""
    left_tag = left_clause.get("scope_tag", "")
    right_tag = right_clause.get("scope_tag", "")
    if left_tag != right_tag:
        return False
    return _is_verified_scope_tag(left_tag) and all(
        left_tag.strip() != f"{clause.get('doc_id')}:{clause.get('version_id')}"
        for clause in (left_clause, right_clause)
    )


def _reference_pairs(bundle: DbCorpusBundle) -> set:
    """收集全部显式 reference 边的无序端点对，用于任意方向排除。"""
    return {
        frozenset((link["from_id"], link["to_id"]))
        for link in bundle.links
        if link["link_type"] == "reference"
    }


def _defined_terms(clause: dict) -> set:
    """解析条款的 defined_terms_json（builder 列名），返回去空白后的术语集合。"""
    raw = clause.get("defined_terms_json") or "[]"
    if isinstance(raw, (list, tuple, set)):
        values = raw
    else:
        try:
            values = json.loads(raw)
        except (TypeError, ValueError):
            return set()
    return {str(item).strip() for item in values if str(item).strip()}


def term_bridge_rejection_reasons(link: dict, left_clause: dict, right_clause: dict) -> list:
    """term_bridge 严格等值：源 defined_terms 某项 = bridge_term = 目标 scope_tag。

    源 scope_tag 允许不同（定级条文的范围常为目标等级的上位对象）；
    目标 scope_tag 必须是已验证的具体范围且恰等于 bridge_term。
    """
    bridge = str(link.get("bridge_term", "")).strip()
    if not bridge:
        return ["missing_bridge_term"]
    reasons = []
    if bridge not in _defined_terms(left_clause):
        reasons.append("source_not_defining_bridge_term")
    target_scope = str(right_clause.get("scope_tag", "")).strip()
    if not _is_verified_scope_tag(target_scope):
        reasons.append("target_scope_not_verified")
    elif target_scope != bridge:
        reasons.append("target_scope_not_equal_bridge_term")
    return reasons


def curated_semantic_rejection_reasons(link: dict, left_clause: dict, right_clause: dict) -> list:
    """curated_semantic 按已验证适用范围处理：两端 scope_tag 必须具体且严格等值。"""
    reasons = []
    if not str(link.get("semantic_link", "") or link.get("bridge_term", "")).strip():
        reasons.append("missing_semantic_link")
    if not scope_verified_equal(left_clause, right_clause):
        reasons.append("scope_not_verified_equal")
    return reasons


def multihop_rejection_reasons(link: dict, left_clause: dict, right_clause: dict,
                               reference_pairs: set) -> list:
    """按产品规则返回该条款对不能作为隐性多跳候选的全部原因（空列表即可入候选）。

    方向约定：left_clause 必须是 link["from_id"] 对应条款，right_clause 是 link["to_id"]；
    term_bridge 的“定义方 → 目标 scope”是方向性的。
    """
    reasons = []
    if frozenset((link["from_id"], link["to_id"])) in reference_pairs:
        reasons.append("explicit_reference_either_direction")
    if (left_clause["doc_id"] == right_clause["doc_id"]
            and left_clause["version_id"] != right_clause["version_id"]):
        reasons.append("same_doc_different_version")
    if link["link_type"] not in ALLOWED_MULTIHOP_LINK_TYPES:
        reasons.append("disallowed_link_type")
    elif link["link_type"] == "term_bridge":
        reasons.extend(term_bridge_rejection_reasons(link, left_clause, right_clause))
    elif link["link_type"] == "curated_semantic":
        reasons.extend(curated_semantic_rejection_reasons(link, left_clause, right_clause))
    return reasons


def build_chain_candidates(bundle: DbCorpusBundle, limit_multihop: int = 8,
                           limit_single: int = 4, limit_broken: int = 3) -> dict:
    eval_ids = set(bundle.ids_by_split("eval"))
    reference_pairs = _reference_pairs(bundle)

    # 每个无序条款对收集全部待评估桥接边：不同方向/桥接词可能只有一条满足严格等值。
    candidate_links: dict = {}
    for link in bundle.links:
        if link["link_type"] not in EVALUATED_MULTIHOP_LINK_TYPES:
            continue
        left, right = link["from_id"], link["to_id"]
        if left not in eval_ids or right not in eval_ids:
            continue
        pair_key = tuple(sorted((left, right)))
        candidate_links.setdefault(pair_key, []).append(link)

    multihop = []
    rejection_counts: dict = {}
    considered_pairs = 0
    for pair_key in sorted(candidate_links):
        first_clause, second_clause = bundle.clause(pair_key[0]), bundle.clause(pair_key[1])
        if first_clause["chapter_key"] == second_clause["chapter_key"]:
            continue
        considered_pairs += 1
        pair_reasons: set = set()
        eligible_link = None
        for link in sorted(
            candidate_links[pair_key],
            key=lambda item: (
                LINK_PRIORITY.get(item["link_type"], 9),
                str(item.get("bridge_term", "")),
            ),
        ):
            left, right = link["from_id"], link["to_id"]
            reasons = multihop_rejection_reasons(
                link, bundle.clause(left), bundle.clause(right), reference_pairs
            )
            if not reasons:
                eligible_link = link
                break
            pair_reasons.update(reasons)
        if eligible_link is None:
            for reason in pair_reasons:
                rejection_counts[reason] = rejection_counts.get(reason, 0) + 1
            continue
        link = eligible_link
        left, right = link["from_id"], link["to_id"]
        clause_left, clause_right = bundle.clause(left), bundle.clause(right)
        multihop.append(
            {
                "chain_id": "F-MH-%02d" % (len(multihop) + 1),
                "category": "implicit_multihop",
                "required_ids": [left, right],
                "allowed_doc_ids": sorted({clause_left["doc_id"], clause_right["doc_id"]}),
                "allowed_chapters": {
                    left: clause_left["chapter"],
                    right: clause_right["chapter"],
                },
                "roles": {
                    left: _short_chapter(clause_left["chapter"]),
                    right: _short_chapter(clause_right["chapter"]),
                },
                "focus_a": _focus(clause_left["text"]),
                "focus_b": _focus(clause_right["text"]),
                "provenance": {
                    "type": link["link_type"],
                    "link_id": link.get("id"),
                    "bridge_term": link.get("bridge_term", ""),
                    "df_count": link.get("df_count", 0),
                },
                "pollution_ids": [],
            }
        )
        if len(multihop) >= limit_multihop:
            break

    multihop_diagnostics = {
        "considered_pairs": considered_pairs,
        "eligible": len(multihop),
        "rejected_by_reason": rejection_counts,
        "term_bridge_rule": "源 defined_terms 某项 = bridge_term = 目标 scope_tag；源 scope_tag 允许不同；目标 scope 必须是已验证的具体范围",
        "curated_semantic_rule": "按已验证适用范围处理：两端 scope_tag 必须具体且严格等值",
        "reference_rule": "两端条款任意方向存在显式 reference 边即排除",
        "version_rule": "同一 doc_id 但 version_id 不同的条款对排除",
        "note": "合格边不足时按实际数量返回，不放松 scope/reference 条件凑数",
    }

    used = {article_id for chain in multihop for article_id in chain["required_ids"]}
    eval_sorted = sorted(eval_ids)
    singles = []
    stride = max(1, len(eval_sorted) // max(limit_single * 6, 1))
    for offset in range(0, len(eval_sorted), stride):
        article_id = eval_sorted[offset]
        if article_id in used:
            continue
        clause = bundle.clause(article_id)
        singles.append(
            {
                "chain_id": "F-S-%02d" % (len(singles) + 1),
                "category": "single",
                "required_ids": [article_id],
                "allowed_doc_ids": [clause["doc_id"]],
                "allowed_chapters": {article_id: clause["chapter"]},
                "roles": {article_id: _short_chapter(clause["chapter"])},
                "focus_a": _focus(clause["text"]),
                "focus_b": "",
                "provenance": {"type": "deterministic_sample", "offset": offset},
                "pollution_ids": [],
            }
        )
        if len(singles) >= limit_single:
            break

    doc_titles = {doc["doc_title"] for doc in bundle.documents()}
    broken = []
    seen_broken = set()
    for article_id in eval_sorted:
        clause = bundle.clause(article_id)
        for match in EXTERNAL_TITLE_RE.finditer(clause["text"]):
            title = match.group(1)
            if any(title in doc_title or doc_title in title for doc_title in doc_titles):
                continue
            if title in seen_broken:
                continue
            if not title.endswith(("条例", "规定", "办法")):
                continue
            if not re.search(r"(执行|依照|按照|根据)《" + re.escape(title) + r"》", clause["text"]):
                continue
            if clause["text"].startswith("第一条") and "为了" in clause["text"][:80]:
                continue
            seen_broken.add(title)
            broken.append(
                {
                    "chain_id": "F-BR-%02d" % (len(broken) + 1),
                    "category": "broken_chain",
                    "required_ids": [article_id],
                    "allowed_doc_ids": [clause["doc_id"]],
                    "allowed_chapters": {article_id: clause["chapter"]},
                    "roles": {article_id: _short_chapter(clause["chapter"])},
                    "focus_a": _focus(clause["text"]),
                    "focus_b": "该条指向的外部规定中的具体等级或时限",
                    "provenance": {"type": "external_reference", "external_title": title},
                    "pollution_ids": [],
                    "external_requirement": {
                        "label": "《%s》具体条文未入库" % title,
                        "title": title,
                        "missing_scope": "external_document_article_content",
                    },
                }
            )
            break
        if len(broken) >= limit_broken:
            break

    no_answer = [
        {
            "chain_id": "F-" + seed["seed_id"],
            "category": "no_answer",
            "required_ids": [],
            "allowed_doc_ids": [],
            "allowed_chapters": {},
            "roles": {},
            "provenance": {"type": "off_domain_seed", "reason": seed["reason"]},
            "pollution_ids": [],
            "expected_no_answer_reason": seed["reason"],
            "seed_question": seed["question"],
        }
        for seed in NO_ANSWER_SEEDS
    ]

    split = db_split_manifest(bundle)
    return {
        "schema_version": "sag2-formal-chains-1",
        "builder_identity_sha256": bundle.identity["identity_sha256"],
        "split_eval_docs": split["eval_doc_ids"],
        "split_pool_docs": split["pool_doc_ids"],
        "chains": multihop + singles + broken + no_answer,
        "counts": {
            "implicit_multihop": len(multihop),
            "single": len(singles),
            "broken_chain": len(broken),
            "no_answer": len(no_answer),
        },
        "multihop_diagnostics": multihop_diagnostics,
    }


def preview_chains(out_dir: str | Path, builder_dir: str | Path | None = None,
                   limits: dict | None = None) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    corpus = write_db_corpus_artifacts(out / "corpus", builder_dir)
    limits = limits or {}
    candidates = build_chain_candidates(
        corpus["bundle"],
        limit_multihop=int(limits.get("multihop", 8)),
        limit_single=int(limits.get("single", 4)),
        limit_broken=int(limits.get("broken", 3)),
    )
    path = out / "chain_candidates.json"
    path.write_text(json.dumps(candidates, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "corpus": corpus,
        "candidates": candidates,
        "path": str(path),
    }
