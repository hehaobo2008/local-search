"""Retrieve missing evidence from one handbook version; retrieval does not authorize a claim."""
from __future__ import annotations

from collections import defaultdict
import re
import unicodedata
from itertools import combinations, zip_longest

from ..builder.token_flow import chinese_number_body_to_ascii
from .rule_numbers import compact_rule_label, compact_rule_references
from .sources import ARTICLE_START, CN_NUM, LIST_ITEM, MD_ITEM


_MARGINS = {"page_header", "page_footer"}
_STEP = re.compile(rf"^(?:第({CN_NUM})步|步骤\s*({CN_NUM}))")
_SENTENCES = re.compile(r"[。！？；;]")
_EXPLICIT_DEFINITION = re.compile(r"^(?:本[^，,。]{1,16}所称)?([\w·-]{2,24})[，,]?(?:是指|指的是)[^。！？；;]{3,}")
_DUTY = re.compile(r"应当|必须|不得|可以|仅限|须")
_SCOPE_PREFIX = re.compile(r"^(?:在|对)([^，,]{2,35}?)(?:中|内|时|的情况下)[，,]")
_DOCUMENT_SCOPE = re.compile(
    r"^(?:在[^，,。；;]{2,24}内)?(?:从事|开展|进行)([\u3400-\u9fff]{2,32}?)"
    r"(?:相关活动|活动|工作)?(?:及其(?:监督)?管理)?[，,]适用本(?:办法|条例|规定|细则|规则|规范|手册|规程|法)[。.]?$"
)


def _interleave(tracks):
    return [item for turn in zip_longest(*tracks) for item in turn if item is not None]


def _fold(value):
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())


def _marker(row):
    if row.get("kind") not in (None, "passage"):
        return None
    text = unicodedata.normalize("NFKC", row["text"]).lstrip()
    numbered = _STEP.match(text) or LIST_ITEM.match(text)
    if numbered:
        label = numbered.group()
        match = re.search(CN_NUM, label)
        try:
            ordinal = int(chinese_number_body_to_ascii(match.group()))
        except ValueError:
            ordinal = None
        return (re.sub(CN_NUM, "#", label), ordinal)
    if MD_ITEM.match(text):
        return (text[0], None)
    return None


def _continuous(left, right):
    return (left and right and left[0] == right[0]
            and (left[1] is None or right[1] is None or right[1] == left[1] + 1))


def headed_enumeration(catalog, initial):
    """Recall a short headed list and its closing paragraph, if present."""
    headings = [r for r in initial[:4] if r.get("kind") == "heading" and r["text"].rstrip().endswith(("：", ":"))]
    if not headings:
        return [], []
    outline = catalog.passage_outline(headings[0]["article_id"])
    positions = {r["article_id"]: i for i, r in enumerate(outline)}
    for head in headings:
        if head["article_id"] not in positions or not head.get("chapter"):
            continue
        start = positions[head["article_id"]] + 1
        member_ids = []
        closing_id = None
        for offset, row in enumerate(outline[start:start + 8], start):
            if row.get("chapter") != head["chapter"] or row.get("kind") == "heading":
                break
            text = row["text"].strip()
            later = outline[offset + 1] if offset + 1 < len(outline) else {}
            closes_section = later.get("chapter") != head["chapter"] or later.get("kind") == "heading"
            if (row.get("kind") == "passage" and closes_section and len(member_ids) >= 2
                    and not _marker(row) and len(text) >= 32 and re.search(r"[。！？.!?]$", text)):
                # A separate closing paragraph can carry an exception. Keep it in the review packet.
                closing_id = row["article_id"]
                break
            if row.get("kind") != "passage" or not 1 <= len(text) <= 72 or re.search(r"[。！？；!?;\r\n]", text):
                member_ids = []
                break
            member_ids.append(row["article_id"])
            if len(member_ids) > 7:
                break
        if 2 <= len(member_ids) <= 7:
            members = [catalog.get(aid) for aid in member_ids]
            closing = [catalog.get(closing_id)] if closing_id else []
            if all(m and all(m.get(k) == head.get(k) for k in ("doc_key", "version_id", "snapshot_id")) for m in members + closing):
                return [head, *members], closing
    return [], []


def _family(rows, position):
    """Find an article head, its children or a contiguous list with an actual marker."""
    seed = rows[position]
    aid = seed["article_id"]
    parent = seed.get("parent_article_id") or aid
    heads = [parent] if parent != aid else []
    siblings = [i for i, r in enumerate(rows) if r.get("parent_article_id") == parent]
    by_distance = lambda i: (abs(i - position), i)
    members = [rows[i]["article_id"] for i in sorted(siblings, key=by_distance)]
    start = position
    if not _marker(seed):
        if seed.get("kind") != "heading" and not seed["text"].rstrip().endswith((":", "：")):
            return heads, members
        start += 1
    chapter = seed.get("chapter")
    if start >= len(rows) or rows[start].get("chapter") != chapter or not _marker(rows[start]):
        return heads, members
    left = right = start
    while left and rows[left - 1].get("chapter") == chapter and _continuous(
            _marker(rows[left - 1]), _marker(rows[left])):
        left -= 1
    while right + 1 < len(rows) and rows[right + 1].get("chapter") == chapter and _continuous(
            _marker(rows[right]), _marker(rows[right + 1])):
        right += 1
    if left and rows[left - 1].get("chapter") == chapter:
        intro = rows[left - 1]
        if intro.get("kind") == "heading" or intro["text"].rstrip().endswith((":", "：")):
            heads.append(intro["article_id"])
    sequence = [rows[i]["article_id"] for i in sorted(range(left, right + 1), key=by_distance)]
    return heads, _interleave([sequence, members])


def _terms(rule):
    values = [rule.get(k) for k in ("target", "action", "scope", "condition")]
    values.extend(rule.get("defines") or ())
    values.extend(rule.get("uses") or ())
    for value in values:
        if isinstance(value, str):
            term = _fold(value)
            if 2 <= len(term) <= 48 and any(c.isalnum() for c in term):
                yield term


def _rare_links(outline, anchors):
    """Shared verbatim rule slots find remote definitions, qualifications and parallel cases."""
    keys = {}
    for seed in anchors:
        for rule in seed.get("rules") or ():
            terms = list(dict.fromkeys(_terms(rule)))
            for term in terms:
                keys[(term,)] = None
            # Two individually common slots can jointly identify a single operation.
            for a, b in combinations(terms[:4], 2):
                if a not in b and b not in a:
                    keys[tuple(sorted((a, b)))] = None
    max_df = min(20, max(3, len(outline) // 10))
    bodies = [_fold(r["text"]) for r in outline]
    postings = {term: {i for i, body in enumerate(bodies) if term in body}
                for term in dict.fromkeys(t for key in keys for t in key)}
    tracks = []
    for key in keys:
        matches = set.intersection(*(postings[term] for term in key))
        if 2 <= len(matches) <= max_df:
            tracks.append((len(matches), -sum(map(len, key)), [outline[i]["article_id"] for i in sorted(matches)]))
    tracks.sort(key=lambda track: track[:2])
    return _interleave([track[2] for track in tracks])


def definition_term(sentence):
    body = LIST_ITEM.sub("", ARTICLE_START.sub("", _fold(sentence), count=1), count=1)
    match = _EXPLICIT_DEFINITION.match(body)
    return match[1] if match else ""


def document_scope_term(sentence):
    """Return the activity in an explicit document-wide scope declaration."""
    match = _DOCUMENT_SCOPE.fullmatch(ARTICLE_START.sub("", _fold(sentence), count=1))
    return match[1] if match else ""


def _definition_dependencies(outline, anchors):
    """Find unique definitions used by retrieved rules, giving priority to their express scope."""
    definitions = defaultdict(set)
    for row in outline:
        if row.get("kind") not in (None, "passage"):
            continue
        for sentence in _SENTENCES.split(_fold(row["text"])):
            if term := definition_term(sentence):
                definitions[term].add(row["article_id"])
    if not definitions:
        return []
    candidates = []
    for i, anchor in enumerate(anchors):
        for sentence in _SENTENCES.split(_fold(anchor["text"])):
            duty = _DUTY.search(sentence)
            if not duty:
                continue
            prefix = _SCOPE_PREFIX.match(ARTICLE_START.sub("", sentence, count=1))
            for term, choices in definitions.items():
                if term not in sentence[:duty.start()] or len(choices) != 1:
                    continue
                aid, = choices
                if aid != anchor["article_id"]:
                    candidates.append((not (prefix and term in prefix[1]), i, -len(term), term, anchor["article_id"], aid))
    result, used = [], set()
    for _, _, _, _, anchor_id, definition_id in sorted(candidates):
        if definition_id not in used:
            used.add(definition_id)
            result.append((anchor_id, definition_id))
            if len(result) == 2:
                break
    return result


def definition_unit(catalog, rows, excluded=(), *, include_document_scope=False):
    """Keep a source rule with its strongest applicability definition in the same packet."""
    if not rows or not hasattr(catalog, "passage_outline"):
        return []
    first = rows[0]
    scope = tuple(first.get(field) for field in ("doc_key", "version_id", "snapshot_id"))
    keys = {row["article_id"]: row for row in rows}
    outline = catalog.passage_outline(first["article_id"])
    units = []
    if include_document_scope:
        # A document can contain later exemptions or extensions. Use a single express
        # opening declaration, and leave ambiguous or unstructured cases to the reader.
        opening = [row for row in outline[:24] if row.get("kind") == "passage"]
        declarations = [(row["article_id"], term) for row in opening
                        if (term := document_scope_term(row["text"]))]
        if len(declarations) == 1:
            aid, term = declarations[0]
            definitions = [row["article_id"] for row in opening if definition_term(row["text"]) == term]
            units.append((aid, *definitions) if len(definitions) == 1 else (aid,))
    units.extend(_definition_dependencies(outline, rows))
    for ids in units:
        if any(aid in excluded for aid in ids):
            continue
        unit = [keys.get(aid) or catalog.get(aid) for aid in ids]
        if all(row and tuple(row.get(field) for field in ("doc_key", "version_id", "snapshot_id")) == scope
               for row in unit):
            return unit
    return []


def numbered_reference_units(catalog, initial):
    """Keep a numbered rule and its named prerequisite together in the evidence window."""
    anchors = [(row, compact_rule_label(row["text"])[0]) for row in initial]
    anchors = [(row, number) for row, number in anchors if number and row.get("article_no") == number]
    if not anchors:
        return []
    def clause_group(number):
        return re.match(r"(?:[A-Z]{1,2})?\d+[a-z]?", number)[0]

    matching_rules = defaultdict(set)
    for _, number in anchors:
        matching_rules[clause_group(number)].add(number.rstrip("+"))
    anchors.sort(key=lambda pair: -len(matching_rules[clause_group(pair[1])]))
    outline = catalog.passage_outline(anchors[0][0]["article_id"])
    positions = {r["article_id"]: i for i, r in enumerate(outline)}
    scope = tuple(anchors[0][0].get(k) for k in ("doc_key", "version_id", "snapshot_id"))
    used, units = set(), []

    def family(number):
        return re.sub(r"(?:\+{1,4}|[a-z]|\d+)$", "", number)

    for anchor, number in anchors:
        where = positions.get(anchor["article_id"])
        if where is None:
            continue
        nearby = sorted(range(max(0, where - 3), min(len(outline), where + 4)), key=lambda i: (abs(i - where), i))
        for i in nearby:
            row = outline[i]
            aid = row["article_id"]
            references = set(compact_rule_references(row["text"]))
            label = compact_rule_label(row["text"])[0]
            if (aid in used or not references or not label or row.get("chapter") != anchor.get("chapter")
                    or (label != number and (len(family(number)) < 2 or family(label) != family(number)))):
                continue
            item = catalog.get(aid)
            if not item or item.get("article_no") != label:
                continue
            for other in catalog.related(aid, limit=12):
                if (other.get("link_type") == "reference" and other.get("article_no") in references
                        and other["article_id"] not in used
                        and tuple(other.get(k) for k in ("doc_key", "version_id", "snapshot_id")) == scope):
                    units.append([item, other])
                    used.update((aid, other["article_id"]))
                    break
            if len(units) == 2:
                return units
    return units


def gather(catalog, question, intent, first_rows, selected_ids, *, include_definitions=False) -> list[dict]:
    """Return at most ten additional passages. selected_ids are persistent article IDs."""
    if not first_rows:
        return []
    first = first_rows[0]
    doc, version, snap = first["doc_key"], first["version_id"], first.get("snapshot_id")
    seen = {r["article_id"] for r in first_rows}
    selected = set(selected_ids or ())
    seeds = [r for r in first_rows if r["article_id"] in selected] or first_rows[:2]
    by_id = {}

    def remember(row):
        if (row["doc_key"] == doc and row["version_id"] == version
                and (not snap or row.get("snapshot_id") == snap) and row.get("kind") not in _MARGINS):
            by_id[row["article_id"]] = row
            return row["article_id"]
        return None

    outline = [r for r in catalog.passage_outline(first["article_id"])
               if r.get("kind") not in _MARGINS] if hasattr(catalog, "passage_outline") else []
    positions = {r["article_id"]: i for i, r in enumerate(outline)}
    facts = intent.get("facts") or []
    needs = intent.get("needs") or []
    queries = dict.fromkeys(q.strip() for q in [intent.get("bridge_query"), *facts, *needs,
                                                *(intent.get("queries") or []), question]
                            if isinstance(q, str) and q.strip())
    searches = {}
    for query in queries:
        if (query != question and query in facts and len(outline) >= 4 and
                sum(query in row["text"] for row in outline) > .65 * len(outline)):
            continue
        matches = catalog.search(query, limit=12, doc_key=doc)
        searches[query] = [aid for row in matches if (aid := remember(row)) and aid not in seen]
        if len(searches) == 8:
            break

    # A newly retrieved condition can itself be a subitem with its qualifier in the parent.
    anchors = list(seeds[:5])
    for fact in facts:
        track = searches.get(fact, [])
        if track and len(anchors) < 7:
            hit = by_id[track[0]]
            if hit.get("lexical_rank") and hit["article_id"] not in {a["article_id"] for a in anchors}:
                anchors.append(hit)

    heads, families, strong_links = [], [], []
    for anchor in anchors:
        aid = anchor["article_id"]
        if aid in positions:
            parents, members = _family(outline, positions[aid])
            heads.append(parents)
            families.append(members)
        links = []
        for row in catalog.related(aid, limit=12):
            if row.get("relation") == "article_parent" or row.get("link_type") in ("reference", "term_bridge"):
                if linked := remember(row):
                    links.append(linked)
        strong_links.append(links)

    # Balance independent ways of finding evidence so a long list or one broad query
    # cannot consume every slot. Remove first-pass hits before traversing the tracks.
    definitions = [aid for _, aid in _definition_dependencies(outline, anchors)] if include_definitions else []
    lanes = [_interleave(heads), _interleave(strong_links), definitions, _rare_links(outline, anchors),
             _interleave(families), _interleave(searches.values())]
    clean_lanes = [list(dict.fromkeys(aid for aid in lane if aid not in seen)) for lane in lanes]
    result = []
    for aid in _interleave(clean_lanes):
        if aid in seen:
            continue
        row = by_id.get(aid) or catalog.get(aid)
        if row and remember(row):
            result.append(row)
            seen.add(aid)
            if len(result) == 10:
                break
    return result
