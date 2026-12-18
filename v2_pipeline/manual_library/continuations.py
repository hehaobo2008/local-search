"""Recall small original-source units split in the middle of a sentence by document layout."""
from __future__ import annotations

import re
from collections import Counter
from math import log1p

from ..builder.token_flow import tokenize
from .sources import ARTICLE_START, CHAPTER, END_OF_PARAGRAPH, LIST_ITEM, MARKDOWN_HEADING, MD_ITEM, NUMBER


# A separate item, qualifier or exception is evidence in its own right. Retain its source boundary.
_BRANCH = re.compile(r"^(?:但|然而|否则|反之|另一方面|例外|除非|除外|除.{1,24}[外以]|如遇|"
                     r"如果|若|当(?=.{1,35}时)|对于|仅当|注意[：:]|警告[：:]|"
                     r"(?:if|unless|otherwise|except|however)\b)", re.I)
_NEW_ITEM = re.compile(r"^(?:[●•▪◆]|步骤\s*[一二三四五六七八九十\d]|第[一二三四五六七八九十\d]+步)")
_SCOPE_KEYS = ("doc_key", "version_id", "snapshot_id")


def _unfinished(left, right):
    """Fast checks on the immutable ordered outline, before loading physical locations."""
    if left.get("kind", "passage") != "passage" or right.get("kind", "passage") != "passage":
        return False
    if left.get("chapter") != right.get("chapter"):
        return False
    head, tail = left["text"].rstrip(), right["text"].lstrip()
    return (bool(head and tail) and not END_OF_PARAGRAPH.search(head)
            and not any(p.match(tail) for p in (ARTICLE_START, CHAPTER, LIST_ITEM, MD_ITEM, NUMBER,
                                                 MARKDOWN_HEADING, _NEW_ITEM, _BRANCH)))


def _adjacent(left, right):
    """Verify the physical seam against the original locations; both rows retain their own locators."""
    if not _unfinished(left, right) or (left.get("article_no") or "") != (right.get("article_no") or ""):
        return False
    lparent, rparent = left.get("parent_article_id"), right.get("parent_article_id")
    if lparent != rparent and rparent != left["article_id"]:
        return False
    page = (left.get("pages") or [left.get("page", -1)])[-1]
    next_page = right.get("page", -1)
    end, start = left.get("line_end"), right.get("line_start")
    if not isinstance(end, int) or not isinstance(start, int) or min(end, start) < 1:
        return False
    if page == next_page:
        return 0 <= start - end <= 1
    return page > 0 and next_page == page + 1 and start <= 3


def _query_terms(question, intent):
    phrases = [question, *(intent.get("queries") or []), *(intent.get("needs") or []),
               *(intent.get("facts") or [])]
    return {t for q in phrases if isinstance(q, str) for t in tokenize(q) if len(t) > 1}


def _units(rows):
    # Consider both sizes. A visually adjacent unpunctuated title could precede or follow
    # a real two-row sentence; a longer candidate must earn its extra context separately.
    edges = [_unfinished(a, b) for a, b in zip(rows, rows[1:])]
    for pos, seam in enumerate(edges):
        if seam:
            yield (pos, pos + 1)
            if pos + 1 < len(edges) and edges[pos + 1]:
                yield (pos, pos + 1, pos + 2)


def recall_continuations(catalog, question, intent, anchors, *, limit=3):
    """Return bounded groups of original rows. A whole pair can be nominated even when neither half ranked.

    Each inner list is indivisible for candidate packing. Relevance nominates a group for reading;
    applicability and completeness still require review against each original citation.
    """
    if not anchors or limit <= 0:
        return []
    first = anchors[0]
    scope = tuple(first.get(k) for k in _SCOPE_KEYS)
    if not all(scope):
        return []
    ranked = {r["article_id"]: i for i, r in enumerate(anchors) if tuple(r.get(k) for k in _SCOPE_KEYS) == scope}
    rows = catalog.passage_outline(first["article_id"])
    if not rows:
        return []
    terms = _query_terms(question, intent)
    matches = [terms.intersection(tokenize(r["text"])) if r.get("kind", "passage") == "passage" else set()
               for r in rows]
    counts = Counter(t for vocab in matches for t in vocab)
    weights = {t: log1p(len(rows) / (counts[t] + 1)) for t in terms}
    proposals = []
    for indexes in _units(rows):
        member_hits = [matches[i] for i in indexes]
        individual = set.union(*member_hits)
        # Chinese bigrams and complete identifiers broken by a layout split are visible only across a seam.
        rebuilt = "".join(rows[i]["text"].strip() for i in indexes)
        across = terms.intersection(tokenize(rebuilt)) - individual
        seed_rank = min((ranked[rows[i]["article_id"]] for i in indexes if rows[i]["article_id"] in ranked),
                        default=None)
        # For an unseen unit require evidence distributed over the fragment boundaries,
        # or a literal token created at the join. One topical mention cannot nominate its neighbors.
        useful = {t for t in individual if counts[t] <= max(2, len(rows) // 4)}
        split_hit = all((m - set.union(*(other for j, other in enumerate(member_hits) if j != pos))) & useful
                        for pos, m in enumerate(member_hits))
        if seed_rank is None and not across and not split_hit:
            continue
        if len(indexes) == 3 and not across and not split_hit and not all((member_hits[0], member_hits[-1])):
            continue
        joint = sum(weights[t] for t in individual)
        # Reward a completed sentence; a third row with no lexical or structural gain costs budget.
        terminal = bool(END_OF_PARAGRAPH.search(rows[indexes[-1]]["text"].rstrip()))
        score = joint + 2 * sum(weights[t] for t in across) + 1.5 * split_hit + .8 * terminal
        if seed_rank is not None:
            score += 2 / (1 + seed_rank)
        proposals.append((score - .6 * (len(indexes) - 2), indexes))
    proposals.sort(key=lambda entry: (-entry[0], len(entry[1]), entry[1][0]))
    hydrated, selected, used = {}, [], set()
    for _, indexes in proposals[:max(12, min(limit, 6) * 8)]:
        if used.intersection(indexes):
            continue
        group = []
        for i in indexes:
            aid = rows[i]["article_id"]
            if aid not in hydrated:
                hydrated[aid] = catalog.get(aid)
            row = hydrated[aid]
            if (not row or row["article_id"] != aid or tuple(row.get(k) for k in _SCOPE_KEYS) != scope
                    or (group and not _adjacent(group[-1], row))):
                break
            group.append(row)
        if len(group) == len(indexes):
            selected.append(group)
            used.update(indexes)
        if len(selected) == min(limit, 6):
            break
    return selected


def boundary_pairs(spans, joined):
    """Map a physical continuation to the last and first addressable sentences at its seam."""
    by_source = {}
    for key, (sid, *_) in spans.items():
        by_source.setdefault(sid, []).append(key)
    return [(by_source[a][-1], by_source[b][0]) for chain in joined for a, b in zip(chain, chain[1:])
            if a in by_source and b in by_source]


def complete_source_keys(keys, boundaries):
    selected = dict.fromkeys(keys)
    while True:
        size = len(selected)
        for a, b in boundaries:
            if a in selected or b in selected:
                selected.update(dict.fromkeys((a, b)))
        if len(selected) == size:
            return list(selected)
