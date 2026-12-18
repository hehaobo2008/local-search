"""DEV-only 无 oracle 覆盖门 + 证据二跳 + 拒答策略。

运行期只允许三类输入：
  1. 问题字符串；
  2. 真实首跳候选及其元数据（doc_id/version_id/chapter/article_no/text）；
  3. 冻结关联边（clause_links，来自 01-builder 库）；
  4. 实际模型决策结果（Ollama 本地模型，原样传入）。

本模块不读取 gold：category、required_ids、pollution_ids、bridge_query、
目标文档/目标条款、expected_no_answer_reason 都不参与任何运行时判断。
评分与 gold 读取只发生在 run_dev_no_oracle_hop.py 的运行结束之后。

策略要点：
  * 覆盖门按题面“问到的方面”（后果/阶段/程序）与已选证据比对；
    首组只找到一条且问到的方面未被覆盖时，不得直接记为 COMPLETE。
  * 桥接词只由首跳证据生成：命中缺口的桥接词、首跳条款的 term_bridge 边、
    首跳条款的高 IDF 词、章节/文档标题、以及模型自己给出的 bridge_query。
  * 锁定策略只合并同文档、同版本、具体适用范围相同的条款；占位值不能用于拼证。
    “未锁定”变体只作为对照实验，用于暴露越界风险。
  * 拒答：题面主体落在 20 份铁路规范之外的领域（库内候选文本无该领域词）时
    直接 NO_SUPPORT；题面明确问“哪部法律/什么规定”而证据只给出外部法规名称时
    记 PARTIAL 并写明外部规定未入库。
"""

from __future__ import annotations

import re
from typing import Iterable

from .contract import content_terms
from .formal_chains import scope_verified_equal

POLICY_VERSION = "sag2-dev-no-oracle-policy-2"

ASPECT_SPECS = {
    "consequence": {
        "cues": ("后果", "处理", "处罚", "罚", "责任", "追究", "制裁", "处分"),
        "anchors": (
            "罚款",
            "处罚",
            "责令",
            "没收",
            "治安管理处罚",
            "追究刑事责任",
            "停止使用",
            "停止生产",
            "停止销售",
            "处分",
        ),
    },
    "stage": {
        "cues": ("阶段", "步骤"),
        "anchors": ("阶段",),
    },
    "procedure": {
        "cues": ("才能", "之后", "以后", "之前"),
        "anchors": ("审批", "验收", "批复", "同意"),
    },
}

EXTERNAL_REFERENCE_CUES = (
    "哪部法律",
    "什么法律",
    "哪个法律",
    "哪部法规",
    "哪部规章",
    "依据什么",
    "按什么规定",
    "什么规定",
    "哪部规定",
)

# 系统声明适用范围：01-builder 的 20 份文档全部为铁路规范。
# 该词表是预登记的领域守卫，不是从具体题目或 gold 反推出来的。
OUT_OF_SCOPE_DOMAINS = (
    "高速公路",
    "城市轨道交通",
    "管道运输",
    "公路",
    "水运",
    "水利",
    "民航",
    "航空",
    "港口",
    "地铁",
)

STOP_TERMS = {
    "什么",
    "怎么",
    "怎样",
    "哪个",
    "哪些",
    "哪里",
    "多少",
    "如何",
    "是否",
    "可以",
    "能否",
    "还要",
    "又要",
    "之后",
    "以后",
    "才能",
    "问题",
    "情况",
    "时候",
    "行为",
    "规定",
}

MAX_SEGMENT_TERMS = 8
MAX_SALIENT_TERMS = 6
MAX_META_TERMS = 3
MAX_GAP_ANCHORS = 4
MAX_BRIDGE_TERMS = 16
BRIDGE_CANDIDATE_LIMIT = 30
MIN_TERM_IDF = 1.0
SALIENT_TERM_IDF = 2.0
HOP2_MAX_ITEMS = 1


def _segments(question: str) -> list[str]:
    return [part.strip() for part in re.split(r"[？?，,；;。！!]", question) if part.strip()]


def detect_question_aspects(question: str) -> list[str]:
    return [
        name
        for name, spec in ASPECT_SPECS.items()
        if any(cue in question for cue in spec["cues"])
    ]


def _clean_terms(
    text: str, idf: dict | None = None, df_counts: dict | None = None, min_df: int = 1
) -> list[str]:
    terms: list[str] = []
    for term in content_terms(text):
        if len(term) < 2 or term in STOP_TERMS or term in terms:
            continue
        if idf is not None and term not in idf:
            continue
        if df_counts is not None and df_counts.get(term, 0) < min_df:
            continue
        terms.append(term)
    return terms


def gap_report(
    question: str,
    clauses: Iterable[dict],
    idf: dict | None = None,
    df_counts: dict | None = None,
) -> list[dict]:
    """返回题面问到、但已选证据没有覆盖的方面。"""
    clauses = list(clauses)
    evidence = "".join(clause.get("text", "") for clause in clauses)
    segments = _segments(question)
    gaps: list[dict] = []
    for aspect in detect_question_aspects(question):
        spec = ASPECT_SPECS[aspect]
        if any(anchor in evidence for anchor in spec["anchors"]):
            continue
        aspect_segments = [
            segment
            for segment in segments
            if any(cue in segment for cue in spec["cues"])
        ] or [question]
        segment_terms: list[str] = []
        for segment in aspect_segments:
            for term in _clean_terms(segment, idf, df_counts, min_df=2):
                if term not in segment_terms:
                    segment_terms.append(term)
        gaps.append(
            {
                "aspect": aspect,
                "segments": aspect_segments,
                "segment_terms": segment_terms[:MAX_SEGMENT_TERMS],
                "missing_anchors": list(spec["anchors"]),
            }
        )
    return gaps


def out_of_scope_term(question: str, candidate_texts: Iterable[str]) -> str | None:
    joined = "".join(candidate_texts)
    for domain in OUT_OF_SCOPE_DOMAINS:
        if domain in question and domain not in joined:
            return domain
    return None


def detect_external_reference(
    question: str, clauses: Iterable[dict], known_titles: Iterable[str] = ()
) -> dict | None:
    """题面问“哪部法律/什么规定”时，区分库内法规与库外法规。

    库内法规（标题与本库 doc_title 对应）不算断链；只有引用了库外法规才记缺证。
    """
    cue = next((item for item in EXTERNAL_REFERENCE_CUES if item in question), None)
    if cue is None:
        return None
    titles = [title for title in known_titles if title]
    question_terms = {term for term in content_terms(question) if len(term) >= 2 and term not in STOP_TERMS}
    for clause in clauses:
        clause_terms = set(content_terms(clause.get("text", "")))
        if len(question_terms & clause_terms) < 2:
            continue
        for match in re.finditer(r"《([^》]{2,40})》", clause.get("text", "")):
            label = match.group(1)
            if any(label in title or title in label for title in titles):
                continue
            return {
                "cue": cue,
                "label": "《%s》" % label,
                "article_id": clause.get("article_id"),
            }
    return None


def build_bridge_terms(
    question: str,
    seed_clauses: list[dict],
    links: Iterable[dict],
    gaps: list[dict],
    idf: dict,
    model_bridge_query: str = "",
    df_counts: dict | None = None,
) -> tuple[list[str], dict]:
    """桥接词只来自首跳证据：关联边、首跳条号、缺口、章节/标题、模型输出。

    优先使用冻结 term_bridge 的完整短语与首跳条号，避免 Bigram 碎片稀释查询。
    """
    terms: list[str] = []
    sources: dict[str, str] = {}

    def add(term: str, source: str) -> None:
        term = (term or "").strip()
        if not term or len(term) > 24 or term in terms:
            return
        terms.append(term)
        sources[term] = source

    def add_phrase(phrase: str, source: str) -> None:
        phrase = (phrase or "").strip()
        if not phrase:
            return
        if len(phrase) <= 24:
            add(phrase, source)
            return
        for part in re.split(r"[\s、，,/]+", phrase):
            add(part, source)

    question_terms = set(content_terms(question))
    seed_ids = {seed.get("article_id", "") for seed in seed_clauses}
    links = list(links)
    outgoing = [
        link
        for link in links
        if link.get("from_id") in seed_ids and link.get("link_type") == "term_bridge"
    ]
    incoming = [
        link
        for link in links
        if link.get("to_id") in seed_ids and link.get("link_type") == "term_bridge"
    ]
    for link in outgoing[:4]:
        add_phrase(link.get("bridge_term", ""), "term_bridge")
    for link in incoming[:3]:
        add_phrase(link.get("bridge_term", ""), "incoming_term_bridge")
    for seed in seed_clauses:
        if seed.get("article_no"):
            add(seed["article_no"], "seed_article_no")
    for term in (model_bridge_query or "").split():
        if term.endswith(("？", "?")) or len(term) > 12:
            continue
        add(term, "model_bridge_query")
    for gap in gaps:
        for anchor in gap.get("missing_anchors", [])[:MAX_GAP_ANCHORS]:
            add(anchor, "gap_anchor")
        for term in gap.get("segment_terms", [])[:MAX_SEGMENT_TERMS]:
            add(term, "gap_segment")
    for seed in seed_clauses:
        chapter_title = re.sub(r"^rail_[0-9]+_ch[0-9]+\s*", "", seed.get("chapter", ""))
        for term in _clean_terms(chapter_title, idf, df_counts, min_df=2)[:MAX_META_TERMS]:
            add(term, "seed_chapter")
        for term in _clean_terms(seed.get("doc_title", ""), idf, df_counts, min_df=2)[:MAX_META_TERMS]:
            add(term, "seed_doc_title")
        salient = [
            term
            for term in _clean_terms(seed.get("text", ""), idf, df_counts, min_df=3)
            if term not in question_terms and idf.get(term, 0.0) >= SALIENT_TERM_IDF
        ]
        salient.sort(key=lambda term: (-idf.get(term, 0.0), term))
        for term in salient[:2]:
            add(term, "seed_salient")
    return terms[:MAX_BRIDGE_TERMS], sources


def matches_verified_scope(clause: dict, seed: dict) -> bool:
    return (
        bool(seed.get("doc_id") and seed.get("version_id"))
        and clause.get("doc_id") == seed["doc_id"]
        and clause.get("version_id") == seed["version_id"]
        and scope_verified_equal(clause, seed)
    )


def collect_hop_candidates(
    retriever,
    bridge_query: str,
    seed_clauses: list[dict],
    exclude_ids: set[str],
    scope_locked: bool,
    top_k: int = BRIDGE_CANDIDATE_LIMIT,
) -> list[dict]:
    if not bridge_query.strip():
        return []
    rows = retriever.ranking_bm25(bridge_query, top_k=top_k)
    seed = seed_clauses[0]
    candidates: list[dict] = []
    for row in rows:
        article_id = row["article_id"]
        if article_id in exclude_ids:
            continue
        clause = retriever.bundle.clause(article_id)
        if scope_locked and not matches_verified_scope(clause, seed):
            continue
        candidates.append(
            {
                "article_id": clause["article_id"],
                "doc_id": clause["doc_id"],
                "doc_title": clause["doc_title"],
                "version_id": clause["version_id"],
                "scope_tag": clause.get("scope_tag", ""),
                "article_no": clause["article_no"],
                "chapter": clause["chapter"],
                "text": clause["text"],
                "rank": int(row.get("rank", 0)),
                "score": float(row.get("score", 0.0)),
                "source": "evidence_bridge",
            }
        )
    return candidates


def rank_hop_candidates(
    candidates: list[dict],
    seed_clauses: list[dict],
    gaps: list[dict],
) -> list[dict]:
    """按“引用首跳条号 > 命中缺口锚点 > 缺口片段覆盖 > 检索名次”排序。"""
    anchors: list[str] = []
    segment_terms: list[str] = []
    for gap in gaps:
        for anchor in gap.get("missing_anchors", []):
            if anchor not in anchors:
                anchors.append(anchor)
        for term in gap.get("segment_terms", []):
            if term not in segment_terms:
                segment_terms.append(term)
    seed_numbers = [seed.get("article_no", "") for seed in seed_clauses if seed.get("article_no")]
    ranked: list[dict] = []
    for clause in candidates:
        text = clause.get("text", "")
        cited = any(number in text for number in seed_numbers)
        anchor_hit = any(anchor in text for anchor in anchors)
        coverage = (
            sum(1 for term in segment_terms if term in text) / len(segment_terms)
            if segment_terms
            else 0.0
        )
        row = dict(clause)
        row["cited_seed_article"] = cited
        row["anchor_hit"] = anchor_hit
        row["segment_coverage"] = round(coverage, 4)
        row["selection_key"] = (
            1 if cited else 0,
            1 if anchor_hit else 0,
            round(coverage, 6),
            -int(clause.get("rank", 0)),
        )
        ranked.append(row)
    ranked.sort(
        key=lambda row: (row["selection_key"], row.get("article_id", "")),
        reverse=True,
    )
    return ranked


def candidate_is_supported(row: dict, min_segment_coverage: float = 0.5) -> bool:
    """补证候选必须有引用首跳条号或覆盖被问子问，不能只命中一个处罚锚点。"""
    return bool(row.get("cited_seed_article")) or float(row.get("segment_coverage", 0.0)) >= min_segment_coverage


def unresolved_gap_notes(gaps: list[dict]) -> list[str]:
    return ["%s:%s" % (gap["aspect"], "|".join(gap["missing_anchors"][:3])) for gap in gaps]


def completeness_from_gaps(
    question: str,
    clauses: list[dict],
    idf: dict | None = None,
    df_counts: dict | None = None,
) -> tuple[str, str, list[dict]]:
    gaps = gap_report(question, clauses, idf, df_counts)
    if gaps:
        return "PARTIAL", "覆盖不足：%s" % "; ".join(unresolved_gap_notes(gaps)), gaps
    return "COMPLETE", "", []
