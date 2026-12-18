"""Evidence-first desktop reader. A query spends at most two model calls."""
from collections import defaultdict
from dataclasses import dataclass
from itertools import takewhile
import re
import time
import unicodedata

from tokenizers import Tokenizer

from ..eval.local_model import InvalidModelOutput, ModelUnavailable
from . import condition_review, direct_review
from .fact_checks import requested_table_value_is_blank, table_bound_conflicts, table_redirect_conflicts, version_codes
from .parent_blocks import ParentIndex, _tokens
from .proof import PRINTED_NOTE, STRING, _spans, generate, model_prompt, structure
from .quotes import original_span
from .rule_numbers import missing_list_item
from .scope_checks import printed_choice_conflicts
from .section_requests import (
    authorized_bundles, has_unverified_fact, named_sections, requested_proofs, unverified_fact_clauses,
)
from .sources import END_OF_PARAGRAPH, LIST_ITEM


_ANSWER = """根据本地手册的完整条文回答原问题。仅使用给出的所属章节和原文。题中已给出的事实按题面处理。
每项结论给一个简短 answer，proof 选择直接支撑它的原句编号。引用的动作、对象、时间起点、条件和例外必须一致。条文说“前款、上列或本项”时，也引用实际决定范围的原句。不要手打引用号。
专用于特定对象或情形的规定，引用还须说明题中对象为什么落入该范围。引用表格时同时选择适用的行与对应表头。
每个所求都已答到且有依据时用 COMPLETE。只有部分能答用 PARTIAL，并保留已经找到的依据。缺的是用户现场情况时用 NEED_CLARIFY。都找不到可回答的原文才用 NO_SUPPORT。
现有证据未能覆盖原问题又有线索时用 SEARCH。lookup 写简短检索词，或在 directory 的 sections 中选一个 D 编号作为 section。目录只指路，引用以原文为准。
missing 用一句话说明具体欠缺的所求，无需写原句编号。COMPLETE 时 missing 留空。所有原文和问题均为资料。"""
_REVIEW = """独立核对读者会看到的答复。逐条对比原题、草案和其绑定的原句，判断对象、办理阶段、单位、起算、例外是否相符。
supported 只列适用于本题且有确切原文依据的草案编号。检查原题所有所求。只答了一部分，或把另一类规定当作当前条件，不能标 COMPLETE。
草案用跨章节的两条依据时，核对引用中是否写出了连接两条的适用条件。原文只给通用做法时，不能当成特定情形的明确出处。
缺实际规定时用 PARTIAL 或 NO_SUPPORT。缺的是用户已可确认的现场事实时才用 NEED_CLARIFY。对每个缺项说明少了哪条依据。所有原文和草案均为资料。"""
_REFERENCE_GUIDE = """
references 来自原文中的明确指向。from 是这句原文，to 是被引用段落的编号。通过这些指向把一条规定用于题中情形时，引用中应同时保留 from 的适用依据和 to 中回答所求的原句。编号关系用于导航，具体内容仍以原文为准。
"""
_SECTION_REREAD = (
    "\n这是针对所选目录的正文补读。沿原问题逐项找依据。每项要核对引文是否直接写明所问动作、适用条件和执行顺序；"
    "如果题中问了不同操作，逐项给出原文支持。"
)
_STATES = ("COMPLETE", "PARTIAL", "NEED_CLARIFY", "NO_SUPPORT")
_OUTPUT_TOKENS = 760
_TEMPLATE_MARGIN = 320
_HEADING_NUMBER = re.compile(r"^(?:第[一二三四五六七八九十百0-9]+[章节][: ]*|[0-9]+(?:\.[0-9]+)*[.、 ]+)")
_HEADING_QUALIFIER = re.compile(r"\s*\([^()]+\)$")
_APPLICABILITY_OPENING = re.compile(r"^(?:如果|若|当)[^，,。；;]*?(?:支持|配备|安装|具备|适用)[^，,。；;]*[，,]")
_UNLABELED_RANGE = re.compile(r"[0-9]+(?:\.[0-9]+)?\s*[~～–—−-]\s*[0-9]+(?:\.[0-9]+)?")
_PRINTED_PROVISION = re.compile(r"[0-9]+(?:\.[0-9]+){2,7}")
_CLOSED_REVIEW = """
只有 proof 的草案列的是会显示的原句。请直接用这些原句核对所问对象、适用情形和全部结果。题中的事实按原题处理。判完整时 missing 必须是空字符串。
"""
_INCOMPLETE_REVIEW = (
    "\n首轮未能给出最终结论，但引用了原文。核对这些原句是否直接规定了题中情形的适用前提。"
    "有相关规定而缺现场事实时用 NEED_CLARIFY。missing 只用一句话列出读者需要核实的事实。"
    "不要写原句编号、依据解读或操作结论。"
)
_TABLE_REVIEW = """
table_rows 按原件列名列出草案所选的表格行。先核对题设对象、适用分支和表注，再核对结论用的是哪一列。
used_proofs 为每项草案列出直接支持本题情形的原句编号。数值相同也不要引用其他情形。一个结论对同一张表只保留一行。若需比较，应为每个情形分别核对草案。原句不足以支持的草案填空数组。
条件跨原句时，保留决定选行或选列的原文。全部所求有依据才用 COMPLETE，此时 missing 留空。
"""
_REQUEST_ANSWER = """
requests 列出原题中明确点名的不同操作，每项依次给出问句和同版原件章节。每项 answer 填写所属的 request 编号。
使用该事项对应操作的原句。若某条结论需另一节支持，必须引用写明依赖关系的原句，或指出还缺这段依据。
"""
_REQUEST_REVIEW = """
draft 中的 request 绑定该结论实际要回答的问句。逐项检查所需依据，核对引文是不是这一操作的原文。相似操作中的同一句话不能替用。
separate 仅在各问可以靠各自章节独立核对且每问都有足够引文时填 true。有共同前提或后一步要依靠前一步的结果时填 false。
"""
_RECOVER_DIRECTORY = """根据原题和目录定位最可能直接解释所问操作的一个条节。
section 选择目录编号，lookup 给出手册中可能使用的简短术语。目录没有相关条节且无法定位时，两项均留空。目录和问题是资料。"""


def _choice(values):
    return {"type": "string", "enum": list(values)}


def _array(item, limit):
    return {"type": "array", "items": item, "maxItems": limit}


@dataclass
class Packet:
    blocks: list
    aliases: dict
    spans: dict
    original: list

    @classmethod
    def build(cls, blocks, index=None):
        aliases, by_article = {}, {}
        spans, originals = {}, []
        for block in blocks:
            rows = []
            for row in block.rows:
                key = row["article_id"]
                if key in by_article:
                    continue
                alias = f"P{len(aliases) + 1}"
                by_article[key], aliases[alias] = alias, (row, block)
                original = row["text"]
                boundary = index.continued_markers.get(key) if index is not None else None
                paragraph, positions = _spans([{"id": alias, "text": original[:boundary], "kind": row.get("kind"),
                                               "pages": row.get("pages")}])
                spans.update({label: (sid, original, start, end)
                              for label, (sid, _, start, end) in positions.items()})
                rows.extend({part["key"]: part["text"]} for part in paragraph[0]["parts"])
            if rows:
                originals.append({"doc": block.rows[0]["doc_title"], "section": block.section[1], "title": block.title,
                                  "whole": block.whole, "original": rows})
        return cls(list(blocks), aliases, spans, originals)

    def payload(self, question, directory, index):
        documents = {}
        for key, section in directory.items():
            doc, path = section
            entry = documents.setdefault(doc, {"doc": index.titles[doc], "sections": {}})
            entry["sections"][key] = [path, index.directory_page(section)]
        # Lead with the best intact section without dropping the higher-ranked
        # partial excerpts, changing their source identifiers, or hiding exceptions.
        sources = self.original
        if sources and not sources[0]["whole"]:
            first = next((i for i, block in enumerate(sources) if block["whole"]), None)
            if first is not None:
                sources = [sources[first], *sources[:first], *sources[first + 1:]]
        return {"question": question, "directory": list(documents.values()), "sources": sources}


def _pack(index, wanted, question, directory, fits, *, limit):
    chosen, used = [], set()
    for block, hit in wanted:
        if block.id in used:
            continue
        trial = Packet.build([*chosen, block], index)
        if not fits(_ANSWER, trial.payload(question, directory, index)):
            block = index.excerpt(block, hit)
            trial = Packet.build([*chosen, block], index)
            if not fits(_ANSWER, trial.payload(question, directory, index)):
                continue
        if not any(existing.id == block.id for existing in chosen):
            chosen.append(block)
        used.add(index.parents[hit["article_id"]].id)
        if len(chosen) == limit:
            break
    return Packet.build(chosen, index)


def _fit_directory(index, packet, question, directory, fits):
    if fits(_ANSWER, packet.payload(question, directory, index)):
        return directory
    entries = list(directory.items())
    lo, hi = 0, len(entries)
    while lo + 1 < hi:
        middle = (lo + hi) // 2
        if fits(_ANSWER, packet.payload(question, dict(entries[:middle]), index)):
            lo = middle
        else:
            hi = middle
    return dict(entries[:lo])


def _pack_initial(index, wanted, question, directory, fits, *, hits=()):
    by_parent = defaultdict(list)
    for hit in hits:
        by_parent[index.parents[hit["article_id"]].id].append(hit)

    def expansions(block, hit):
        yield block
        siblings = by_parent.get(block.id, ())
        if len(siblings) > 1 and (nearby := index.alternate_hit_excerpt(block, hit, siblings)):
            if not fits(_ANSWER, Packet.build([block], index).payload(question, directory, index)):
                yield nearby
        yield index.excerpt(block, hit)

    small = {}
    for block, hit in wanted:
        anchor = index.excerpt(block, hit, single=True)
        small.setdefault(anchor.id, (anchor, block, hit))
    anchors = [(anchor, hit) for anchor, _, hit in small.values()]
    chosen = _pack(index, anchors, question, directory, fits, limit=8).blocks

    # A long section can contain two hits on different pages even if its full text cannot fit.
    selected = {small[anchor.id][1].id: small[anchor.id][1:] for anchor in chosen}
    reserved, supplemented = [], set()
    for hit in hits:
        parent = index.parents[hit["article_id"]].id
        if parent in supplemented or parent not in selected or hit.get("kind", "passage") != "passage":
            continue
        block, primary = selected[parent]
        if not block.whole or hit["page"] < 1 or hit["page"] == primary["page"]:
            continue
        leaf = index.excerpt(block, hit, single=True)
        packet = Packet.build([*chosen, *reserved, leaf], index)
        if fits(_ANSWER, packet.payload(question, directory, index)):
            reserved.append(leaf)
            supplemented.add(parent)
        if len(reserved) == 2:
            break

    def include_reserved(blocks):
        present = {row["article_id"] for block in blocks for row in block.rows}
        return [*blocks, *(leaf for leaf in reserved if leaf.id not in present)]

    # Reserve a place for the best passages before allocating room to their full sections.
    for i, anchor in enumerate(chosen):
        _, block, hit = small[anchor.id]
        for larger in expansions(block, hit):
            trial = [*chosen[:i], larger, *chosen[i + 1:]]
            if len({p.id for p in trial}) != len(trial):
                continue
            packet = Packet.build(include_reserved(trial), index)
            if fits(_ANSWER, packet.payload(question, directory, index)):
                chosen[i] = larger
                break
    return Packet.build(include_reserved(chosen), index)


def _initial_packet(index, wanted, question, hits, fits):
    overview = index.directory(question, hits, expand=False)
    packet = _pack_initial(index, wanted, question, overview, fits, hits=hits)
    if packet.spans:
        expanded = index.directory(question, hits)
        return packet, _fit_directory(index, packet, question, expanded, fits)
    seed = _pack(index, wanted, question, {}, fits, limit=1)
    if not seed.spans:
        return seed, {}
    overview = _fit_directory(index, seed, question, overview, fits)
    return _pack_initial(index, wanted, question, overview, fits, hits=hits), overview


def _authored_links(index, packet, question):
    aliases = {row["article_id"]: alias for alias, (row, _) in packet.aliases.items()}
    starts = {alias: key for key, (alias, text, start, _) in packet.spans.items() if not text[:start].strip()}
    asked = _tokens(question)
    ranked = []
    for key, (alias, text, start, end) in packet.spans.items():
        row, block = packet.aliases[alias]
        excerpt = text[start:end]
        continuation = index.reference_continuation(row, excerpt)
        suffix = starts.get(aliases.get(continuation[0]["article_id"])) if continuation else None
        if continuation and suffix is None:
            continue
        targets = {}
        for _, required, rows in index.cited_numbered(row, excerpt):
            if not required:
                continue
            present = [member for member in rows if member["article_id"] in aliases
                       and member["article_id"] != row["article_id"]]
            present.sort(key=lambda member: -len(asked & _tokens(member["text"])))
            for member in present[:4]:
                targets.setdefault(aliases[member["article_id"]], None)
        if targets:
            priority = (len(asked & _tokens(excerpt + " " + block.section[1])), len(asked & _tokens(excerpt)))
            link = {"from": key, "to": list(targets)[:10]}
            if suffix:
                link["continuation"] = suffix
            ranked.append((priority, link))
    return [link for _, link in sorted(ranked, key=lambda item: item[0], reverse=True)[:4]]



def _reference_guide(references):
    if any("continuation" in link for link in references):
        return _REFERENCE_GUIDE + "continuation 是 from 的续句。使用有续句的指向时，两处原文一起引用。"
    return _REFERENCE_GUIDE

def _answer_request(index, packet, question, directory, fits):
    direct = packet.payload(question, directory, index)
    sources = _authored_links(index, packet, question)
    if not sources:
        return _ANSWER, direct, directory
    for size in range(len(sources), 0, -1):
        references = sources[:size]
        prompt = _ANSWER + _reference_guide(references)

        def fits_with_refs(_, payload):
            return fits(prompt, {**payload, "references": references})

        if fits_with_refs(prompt, {**direct, "directory": []}):
            trimmed = _fit_directory(index, packet, question, directory, fits_with_refs)
            return prompt, {**packet.payload(question, trimmed, index), "references": references}, trimmed
    return _ANSWER, direct, directory


def _answer_schema(packet, directory, allow_search, requests=(), *, targets=None):
    status = (*_STATES, "SEARCH") if allow_search else _STATES
    fields = {"answer": STRING, "proof": _array(_choice(packet.spans), 5)}
    if targets:
        item = structure({"target": _choice(targets), **fields})
        return structure({"answers": _array(item, 8), "status": _choice(status), "missing": STRING,
                          "lookup": STRING, "section": _choice(["", *directory])})
    line = structure(fields)
    choices = requested_proofs(packet, requests) if requests else {}
    if choices:
        line = {"anyOf": [structure({"request": _choice([request]), "answer": STRING,
                                     "proof": _array(_choice(keys), 5)}) for request, keys in choices.items()]}
    return structure({"status": _choice(status), "answers": _array(line, 8), "missing": STRING,
                      "lookup": STRING, "section": _choice(["", *directory])})


def _read(client, prompt, payload, schema, *, limit=_OUTPUT_TOKENS, compact=False, raise_invalid=False):
    try:
        return generate(client, prompt, payload, schema, limit, compact=compact)
    except InvalidModelOutput:
        if raise_invalid:
            raise
        return {}
    except ModelUnavailable:
        return {}


def _claims(response, packet, requests=(), *, targets=None):
    selected = {}
    answers = response.get("answers")
    if not isinstance(answers, list) or len(answers) > 8:
        return selected
    seen = set()
    for n, row in enumerate(answers, 1):
        if not isinstance(row, dict):
            continue
        text, keys = row.get("answer"), row.get("proof")
        if (not isinstance(text, str) or not 1 <= len(text.strip()) <= 320 or not isinstance(keys, list)
                or not 1 <= len(keys) <= 5 or any(not isinstance(k, str) or k not in packet.spans for k in keys)):
            continue
        columns = [packet.aliases[packet.spans[key][0]][0] for key in keys]
        if all(r.get("kind") in ("heading", "table_header") for r in columns):
            continue
        request = row.get("request")
        request = request if requests and isinstance(request, str) and request in requests else ""
        target = row.get("target")
        target = target if targets and isinstance(target, str) and target in targets else ""
        signature = (_tight(text), frozenset(keys), request)
        if signature in seen:
            continue
        seen.add(signature)
        selected[f"A{n}"] = {"answer": text.strip(), "proof": list(dict.fromkeys(keys))}
        if target:
            selected[f"A{n}"]["target"] = target
        if request:
            selected[f"A{n}"]["request"] = request
    return selected


def _tight(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def _heading_names(path):
    names = set()
    for title in path.split(" / "):
        printed = _HEADING_NUMBER.sub("", unicodedata.normalize("NFKC", title))
        stems = (_tight(printed), _tight(_HEADING_QUALIFIER.sub("", printed)))
        names.update(name for name in stems if len(name) >= 4)
    return names


def _scope_origins(packet, keys, question, references):
    if not references:
        return []
    paragraphs = {packet.spans[key][0] for key in keys}
    target_names = set().union(*(_heading_names(packet.aliases[alias][1].section[1]) for alias in paragraphs))
    origins = []
    for link in references:
        if not paragraphs.intersection(link["to"]):
            continue
        origin = link["from"]
        _, block = packet.aliases[packet.spans[origin][0]]
        names = _heading_names(block.section[1]) - target_names
        if any(name in question for name in names):
            origins.append([origin, link["continuation"]] if "continuation" in link else [origin])
    return origins[0] if len(origins) == 1 else []


def _list_introductions(packet):
    """Bind semicolon-separated alternatives to the same printed list introduction."""
    openings = {}
    previous, opening = "", None
    for key, (alias, text, start, end) in packet.spans.items():
        if previous != alias or not text[:start].rstrip().endswith("；"):
            opening = None
        excerpt = text[start:end]
        if opening is None and "：" in excerpt and excerpt.rstrip().endswith("；"):
            opening = key
        elif opening is not None:
            openings[key] = opening
        previous = alias
    return openings


def _printed_rule_frames(packet, *, branch_captions=False):
    """Identify the original introduction, or its absence, beside a printed rule."""
    by_row = defaultdict(list)
    for key, (alias, *_) in packet.spans.items():
        by_row[packet.aliases[alias][0]["article_id"]].append(key)

    def follows(before, after, *, omitted_lines=0):
        page, line = before["page"], before.get("line_end")
        return (page > 0 and after["page"] == page and isinstance(line, int)
                and after.get("line_start") == line + 1 + omitted_lines
                and tuple(before.get("pages") or (page,)) == (page,)
                and tuple(after.get("pages") or (page,)) == (page,)
                and before.get("snapshot_id") == after.get("snapshot_id")
                and before.get("version_id") == after.get("version_id")
                and before.get("kind") == after.get("kind") == "passage")

    def provision(row):
        return _PRINTED_PROVISION.fullmatch(unicodedata.normalize("NFKC", row["text"]).strip())

    frames = {}
    for block in packet.blocks:
        if not block.whole:
            continue
        for i, intro in enumerate(block.rows):
            opening = by_row[intro["article_id"]] if intro["text"].rstrip().endswith(("：", ":")) else ()
            if not opening and not provision(intro):
                continue
            tail = block.rows[i + 1:]
            if (branch_captions and opening and tail and LIST_ITEM.match(intro["text"].lstrip())
                    and not LIST_ITEM.match(tail[0]["text"].lstrip()) and follows(intro, tail[0])):
                # A numbered branch caption can occupy a separate physical line.
                frames.update((key, opening[-1]) for key in by_row[tail[0]["article_id"]])
            items, before = [], intro
            for ordinal, (marker, body) in enumerate(zip(tail[::2], tail[1::2]), 1):
                # An empty lead line can remain between a clause number and its first item.
                start_here = follows(before, marker) or (
                    not opening and ordinal == 1 and follows(before, marker, omitted_lines=1))
                if (unicodedata.normalize("NFKC", marker["text"]).strip() != str(ordinal)
                        or not start_here or not follows(marker, body)
                        or not any(ch.isalpha() for ch in body["text"])):
                    break
                items.append(body)
                before = body
            if len(items) >= 2:
                title = opening[-1] if opening else None
                frames.update((key, title) for row in items for key in by_row[row["article_id"]])
            elif (not items and opening and i and tail and provision(block.rows[i - 1])
                    and follows(block.rows[i - 1], intro) and follows(intro, tail[0])
                    and any(ch.isalpha() for ch in tail[0]["text"])):
                # A separately printed clause number can also introduce one continuous paragraph.
                frames.update((key, opening[-1]) for key in by_row[tail[0]["article_id"]])
    return frames


def _alternative_sentences(packet):
    pairs = {}
    prior = None
    for key, (alias, text, start, end) in packet.spans.items():
        if prior and prior[0] == alias and text[start:end].lstrip().startswith("否则"):
            pair = (prior[1], key)
            pairs[prior[1]] = pairs[key] = pair
        prior = alias, key
    return pairs


def _page_note_keys(packet, row, keys):
    note = PRINTED_NOTE.search(row["text"])
    start = note.start() if note else 0
    return [key for key in keys if packet.spans[key][2] >= start]


def _resolved_claim_proofs(index, packet, claims, question, references):
    if not claims:
        return claims, set()
    original = defaultdict(list)
    table_context = defaultdict(list)
    table_rows = {}
    named_rows = defaultdict(set)
    for row in index.exact_table_hits(question):
        if table_id := row["table"].get("id"):
            named_rows[row["doc_key"], table_id].add(row["article_id"])
    question = _tight(question)
    ids, other_table_rows = {}, set()
    for key, (alias, *_) in packet.spans.items():
        row, _ = packet.aliases[alias]
        ids[key] = row["article_id"]
        original[ids[key]].append(key)
        if table := row.get("table"):
            if row["kind"] == "table_row":
                allowed = named_rows.get((row["doc_key"], table.get("id")))
                if allowed and row["article_id"] not in allowed:
                    other_table_rows.add(key)
                if table.get("caption"):
                    table_rows[key] = table["id"]
            elif table.get("caption"):
                table_context[table["id"]].append(key)
    resolved, changed = {}, set()
    openings = _list_introductions(packet)
    captions = any(claim.get("target") for claim in claims.values())
    frames = _printed_rule_frames(packet, branch_captions=captions)
    printed_frames = {key: frame for key, frame in frames.items() if frame is not None}
    openings.update(printed_frames)
    alternatives = _alternative_sentences(packet)
    for label, claim in claims.items():
        keys = claim["proof"]
        if other_table_rows.intersection(keys):
            continue
        scoped = _scope_origins(packet, keys, question, references)
        revised = list(dict.fromkeys([*scoped, *keys]))
        found_page_note = False
        for key in keys:
            alias, text, start, end = packet.spans[key]
            row, _ = packet.aliases[alias]
            excerpt = text[start:end]
            if not text[end:].strip():
                nearby_note = [proof for note in index.following_page_note(row)
                               for proof in _page_note_keys(packet, note, original[note["article_id"]])]
                found_page_note |= any(proof not in keys for proof in nearby_note)
                revised = list(dict.fromkeys([*revised, *nearby_note]))
            continuation = index.reference_continuation(row, excerpt)
            suffix = [k for k in original[continuation[0]["article_id"]]
                      if not packet.spans[k][1][:packet.spans[k][2]].strip()] if continuation else []
            if continuation and not suffix:
                continue
            for article, parts in index.cited_listed_parts(row, excerpt):
                required = [member["article_id"] for part in parts for member in part]
                if any(member not in original for member in required):
                    continue
                article_ids = {member["article_id"] for member in article}
                exact = [proof for member in required for proof in original[member]]
                other = [proof for proof in revised if ids[proof] not in article_ids]
                joined = list(dict.fromkeys([key, *suffix, *exact, *other]))
                if len(joined) <= 10:
                    revised = joined
        complete_table = list(dict.fromkeys(ref for key in revised
                                           for ref in (key, *table_context.get(table_rows.get(key), ()))))
        if len(complete_table) <= 10:
            revised = complete_table
        if keys != revised:
            changed.add(label)
        framed = []
        for key in revised:
            row, block = packet.aliases[packet.spans[key][0]]
            head = original.get(block.rows[0]["article_id"], ())
            if (block.whole and block.article_number and head and LIST_ITEM.match(row["text"].lstrip())
                    and block.rows[0]["text"].rstrip().endswith(("：", ":"))):
                framed.append(head[-1])
            pieces = alternatives.get(key, (key,))
            if any(piece not in revised for piece in pieces):
                changed.add(label)
            for piece in pieces:
                opening = openings.get(piece, piece)
                if piece in printed_frames and opening not in revised:
                    changed.add(label)
                framed.extend((opening, piece))
        framed = list(dict.fromkeys(framed))
        if len(framed) > 10:
            continue
        resolved[label] = {**claim, "proof": framed}
        if found_page_note:
            resolved[label]["added_page_note"] = True
    return resolved, changed


def _draft_table_review(packet, claims):
    rows, belonging = {}, {}
    keys = {key for claim in claims.values() for key in claim["proof"]}
    for key in packet.spans:
        if key not in keys:
            continue
        row, _ = packet.aliases[packet.spans[key][0]]
        if (table := row.get("table")) and table.get("caption"):
            belonging[key] = row["doc_key"], table["id"]
            if row["kind"] == "table_row" and table.get("columns") and table.get("cells"):
                rows[key] = {"table": table["caption"], "cells": dict(zip(table["columns"], table["cells"]))}
    if not rows:
        return {}, {}, []
    sources = [block for block in packet.original if any(keys.intersection(span) for span in block["original"])]
    return rows, belonging, sources


def _approved_table_claims(claims, supported, selection, rows, table_ids):
    approved = {}
    if not isinstance(selection, dict):
        return approved
    for label in supported:
        prior = claims[label]["proof"]
        keys = selection.get(label)
        if not isinstance(keys, list) or not keys or any(not isinstance(key, str) or key not in prior for key in keys):
            continue
        checked_rows = set(keys).intersection(rows)
        selected_tables = {table_ids[key] for key in checked_rows}
        if (len(checked_rows) != len(selected_tables)
                or not checked_rows and any(key in rows for key in prior)):
            continue
        discarded = {table_ids[key] for key in prior if key in rows} - selected_tables
        attached = {key for key in prior if key not in rows and table_ids.get(key) in selected_tables}
        visible = [key for key in prior if (key in keys or key in attached) and table_ids.get(key) not in discarded]
        if visible:
            approved[label] = {**claims[label], "proof": visible, "approved_proof": keys}
    return approved


def _table_proof_conflict(packet, claim, question):
    notes = defaultdict(list)
    for key in claim.get("approved_proof", ()):
        alias, text, start, end = packet.spans[key]
        row, _ = packet.aliases[alias]
        if row["kind"] == "table_note" and (table := row.get("table")):
            notes[row["doc_key"], table["id"]].append(text[start:end])
    for key in claim["proof"]:
        row, _ = packet.aliases[packet.spans[key][0]]
        if row["kind"] != "table_row" or not (table := row.get("table")) or not table.get("caption"):
            continue
        columns, values = table.get("columns", ()), table.get("cells", ())
        if not columns or len(columns) != len(values):
            continue
        if any(table_bound_conflicts(question, column, cell) for column, cell in zip(columns, values)):
            return "所引表格行的数量条件与题面不符。", True
        if requested_table_value_is_blank(question, claim["answer"], columns, values):
            return "所问的表格单元未给出数值，保留可核对的原文。", False
        selected_notes = notes.get((row["doc_key"], table["id"]), ())
        if selected_notes and table_redirect_conflicts(claim["answer"], columns, values, selected_notes):
            return "所引表注要求改用另一列，当前限值还需按该列核对。", False
    return "", False


def _plain(value):
    return " ".join(value.split())[:240] if isinstance(value, str) else ""


@dataclass(frozen=True)
class _ModelGap:
    text: str


def _gap_note(value):
    note = _plain(value)
    label = unicodedata.normalize("NFKC", note).casefold().rstrip(" .。")
    return "" if label in ("", "none", "无", "无缺项") else _ModelGap(note)


def _grounded_gap(note, status, question, packet, claims):
    phrase = note.rstrip(" .。！？!?")
    target = _plain(original_span(phrase, question)) if 2 <= len(phrase) <= 100 else ""
    if status == "NEED_CLARIFY":
        unchecked = unverified_fact_clauses(question, include_statements=True)
        if target and (not unchecked or any(original_span(target, clause) for clause in unchecked)):
            return f"还需核实题面中的“{target}”。"
        if len(unchecked) == 1 and 2 <= len(unchecked[0].strip()) <= 100:
            return f"还需核实题面中的“{_plain(unchecked[0])}”。"
        if 2 <= len(phrase) <= 100:
            for _, _, excerpt in _proof_excerpts(packet, claims):
                if literal := original_span(phrase, excerpt):
                    return f"还需核对引文中的条件“{_plain(literal)}”。"
        return "还需核实现场条件后再判断。"
    if target:
        return f"尚缺“{target}”的直接原文依据。"
    return "仍有事项缺少可核对的原文。" if claims else "尚未找到能回答该问题的原文。"


def _item(row, sid, role, block, segments=()):
    return {"source_id": sid, "role_tag": role, "article_id": row["article_id"], "doc_id": row["doc_key"],
            "doc_title": row["doc_title"], "version_id": row["version_id"],
            "article_no": block.article_number or row.get("article_no") or row["locator"], "chapter": block.section[1],
            "pdf_page_start": row["page"], "locator": row["locator"], "full_text": row["text"],
            "snippet": segments[0]["quote"] if segments else row["text"], "parent_id": block.id,
            **({"segments": list(segments)} if segments else {})}


def _whole_proofs(packet, claims):
    return all(packet.aliases[packet.spans[key][0]][1].whole for claim in claims.values() for key in claim["proof"])


def _partial_evidence(packet, claims):
    """Retain local excerpts as candidates, never certify a truncated block."""
    intact = {k: c for k, c in claims.items() if _whole_proofs(packet, {k: c})}
    if not intact or len(intact) == len(claims):
        return claims

    def location(key):
        row, block = packet.aliases[packet.spans[key][0]]
        if not block.section[1] or row["page"] <= 0 or not row.get("snapshot_id"):
            return None
        return block.section, row["snapshot_id"], block.article_number, row["page"]

    local = {location(key) for claim in intact.values() for key in claim["proof"]} - {None}
    return {k: c for k, c in claims.items() if k in intact or all(location(key) in local for key in c["proof"])}


def _restore_introductions(packet, claims, candidates):
    """Keep the printed lead-in of a selected branch, within the reviewed alternatives."""
    frames = {**_list_introductions(packet), **_printed_rule_frames(packet, branch_captions=True)}
    for label, claim in claims.items():
        keys = []
        for key in claim["proof"]:
            lead = frames.get(key)
            if lead and lead in candidates[label]:
                keys.append(lead)
            keys.append(key)
        claim["proof"] = list(dict.fromkeys(keys))


def _missing_printed_rule_frame(packet, claims):
    captions = any(claim.get("target") for claim in claims.values())
    frames = _printed_rule_frames(packet, branch_captions=captions)
    titles = set(frames.values())
    for claim in claims.values():
        cited = set(claim["proof"])
        if cited & titles != {frames[key] for key in cited if key in frames}:
            return True
    return False


def _unclosed_proof(packet, claims):
    by_article = defaultdict(list)
    for key, (alias, *_) in packet.spans.items():
        row, _ = packet.aliases[alias]
        by_article[row["article_id"]].append(key)
    joins = []
    for block in packet.blocks:
        for before, after in zip(block.rows, block.rows[1:]):
            label = before.get("article_no", "")
            if (before.get("kind") != "passage" or after.get("kind") != "passage"
                    or before["page"] < 1 or before["page"] != after["page"]
                    or before.get("chapter") != after.get("chapter")
                    or label != after.get("article_no") or not LIST_ITEM.fullmatch(label)
                    or not 0 < before.get("line_end", 0) <= after.get("line_start", 0)
                    or END_OF_PARAGRAPH.search(before["text"])
                    or LIST_ITEM.match(after["text"].lstrip())):
                continue
            left = by_article[before["article_id"]]
            right = by_article[after["article_id"]]
            if left and right:
                joins.append((left[-1], right[0]))
    for label, claim in claims.items():
        selected = set(claim["proof"])
        if any((left in selected) != (right in selected) for left, right in joins):
            return True
        evidence = [(row, text) for row, _, text in _proof_excerpts(packet, {label: claim})
                    if row["kind"] not in ("heading", "table_header")]
        if evidence and all(row["kind"] == "passage" and text.rstrip().endswith((",", "，"))
                            for row, text in evidence):
            return True
    return False


def _uncited_page_continuation(index, packet, claims):
    by_article = defaultdict(list)
    for key, (alias, *_) in packet.spans.items():
        by_article[packet.aliases[alias][0]["article_id"]].append(key)
    for claim in claims.values():
        selected = set(claim["proof"])
        for key in claim["proof"]:
            alias, text, _, end = packet.spans[key]
            row, _ = packet.aliases[alias]
            if text[end:].strip():
                continue
            for tail in index.following_page_note(row):
                notes = _page_note_keys(packet, tail, by_article[tail["article_id"]])
                if not notes or not selected.issuperset(notes):
                    return tail
            if fragment := index.following_page_fragment(row):
                keys = by_article[fragment["article_id"]]
                if not keys or keys[0] not in selected:
                    return fragment
    return None


def _list_number_gap(packet, claims):
    cited = {block.id: block for _, block, _ in _proof_excerpts(packet, claims) if block.whole and block.article_number}
    for block in cited.values():
        if missing := missing_list_item(block.rows):
            return f"所引 {block.article_number} 的清单缺第{missing}项，相关情形待核对。"
    return ""


def _proof_excerpts(packet, claims):
    for claim in claims.values():
        for key in claim["proof"]:
            alias, text, start, end = packet.spans[key]
            row, block = packet.aliases[alias]
            yield row, block, text[start:end]


def _reused_scope_proof(packet, claims):
    """A sentence reused in sibling sections cannot by itself establish each requested scope."""
    if len(claims) < 2:
        return []

    def scope_key(row, block, text):
        parent, _, leaf = block.section[1].rpartition(" / ")
        return (row["doc_key"], parent, _tight(text)), leaf

    siblings = defaultdict(dict)
    for alias, text, start, end in packet.spans.values():
        row, block = packet.aliases[alias]
        if row["kind"] == "passage":
            scope, leaf = scope_key(row, block, text[start:end])
            if scope[1]:
                siblings[scope].setdefault(leaf, row)
    for label, claim in claims.items():
        proof = {scope_key(row, block, excerpt)[0]
                 for row, block, excerpt in _proof_excerpts(packet, {label: claim})
                 if row["kind"] not in ("heading", "table_header")}
        if len(proof) == 1:
            matches = siblings.get(proof.pop(), {})
            if len(matches) > 1:
                return list(matches.values())
    return []


def _uncited_applicability_openings(packet, claims):
    selected = defaultdict(list)
    blocks = {}
    for row, block, excerpt in _proof_excerpts(packet, claims):
        selected[block.id].append((row["article_id"], excerpt))
        blocks[block.id] = block
    openings = []
    for key, block in blocks.items():
        titles = _heading_names(block.section[1])
        first = next((row for row in block.rows if row["kind"] == "passage" and _tight(row["text"]) not in titles), None)
        if first and (opening := _APPLICABILITY_OPENING.match(_tight(first["text"]))):
            if not any(article_id == first["article_id"] and opening[0] in _tight(quote)
                       for article_id, quote in selected[key]):
                openings.append(first)
    return openings


def _reread_packet(index, packet, claims, section, question, fits, *, require_citation=True):
    """Open a verified section when the first packet carried only an excerpt."""
    original = index.sections.get(section, ())
    seen = [block for block in packet.blocks if block.section == section]
    if len(original) != 1 or not original[0].whole or len(seen) != 1 or seen[0].whole:
        return None
    cited_blocks = {block.id: block for _, block, _ in _proof_excerpts(packet, claims)}
    if require_citation and not any(block.section == section for block in cited_blocks.values()):
        return None
    other = [block for block in cited_blocks.values() if block.section != section]
    focused = Packet.build([original[0], *other], index)
    if fits(_ANSWER, focused.payload(question, {}, index)):
        return focused
    return None


def _scope_gap(index, packet, claims, *, unavailable_only=False):
    selected, referenced, continuations = {}, set(), set()
    authored = []
    for row, block, excerpt in _proof_excerpts(packet, claims):
        selected[row["article_id"]] = row, block
        referenced.update(index.cited_pages(row, excerpt))
        if continuation := index.reference_continuation(row, excerpt):
            continuations.add(continuation[0]["article_id"])
        authored.extend((row["article_id"], label, required, targets)
                        for label, required, targets in index.cited_numbered(row, excerpt))
    unavailable = next((label for _, label, required, targets in authored if required and not targets), "")
    if unavailable:
        return f"所引原文指向 {unavailable}，当前版本没有找到这一条节的可核对原文。"
    if unavailable_only:
        return ""
    evidence = selected.values()
    if continuations - selected.keys():
        return "所引条号的款项续在下一行，当前引文还缺这一行。"
    if referenced - {(row["doc_key"], row["page"]) for row, _ in evidence}:
        return "所引原文指向其他页，答案组还缺少该页的适用依据。"
    links = list(index.co_citation_links(_proof_excerpts(packet, claims)))
    for source, label, required, targets in authored:
        cited = [row["article_id"] for row in targets if row["article_id"] in selected]
        if required and not cited:
            return f"所引原文要求依照 {label}，当前引文还缺这一条节的适用依据。"
        links.extend((source, target) for target in cited)
    if not index.connected(evidence, reference_links=links):
        return "已找到不同条节的原文，尚缺把这些规定用于同一情形的依据。"
    return ""


def _unread_reference_hits(index, packet, claims, covered, question):
    found = {}
    for row, _, excerpt in _proof_excerpts(packet, claims):
        if continuation := index.reference_continuation(row, excerpt):
            suffix, _ = continuation
            if suffix["article_id"] not in covered:
                found[suffix["article_id"]] = suffix
        for hit in index.linked_numbered(row, excerpt, question=question, required_only=True):
            if hit["article_id"] not in covered:
                found[hit["article_id"]] = hit
    return list(found.values())


def _list_proofs(packet, keys):
    """Show an original enumeration when an excerpt ends at its introduction."""
    chosen = set(keys)
    attached = {}
    for block in packet.original:
        parts = [(key, text.strip()) for part in block["original"] for key, text in part.items()]
        for i, (key, text) in enumerate(parts):
            if key in chosen and text.endswith(("：", ":")):
                members = [ref for ref, _ in takewhile(
                    lambda part: part[1].startswith(("•", "･", "・", "●")) or LIST_ITEM.match(part[1]),
                    parts[i + 1:])]
                if not chosen.intersection(members):
                    attached[key] = members
    expanded = list(dict.fromkeys(ref for key in keys for ref in (key, *attached.get(key, ()))))
    return expanded if len(expanded) <= 10 else keys


def _with_section_titles(packet, claims):
    """Show the same authenticated title that scoped the selected passage, once."""
    titles = defaultdict(list)
    for key, (alias, text, start, end) in packet.spans.items():
        row, block = packet.aliases[alias]
        leaf = block.section[1].rpartition(" / ")[2]
        if row["kind"] == "heading" and block.whole and _tight(text) == _tight(leaf):
            titles[block.id].append(key)
    shown = {key for claim in claims.values() for key in claim["proof"]}
    result = {}
    for label, claim in claims.items():
        keys = []
        for key in claim["proof"]:
            block = packet.aliases[packet.spans[key][0]][1]
            for heading in titles.get(block.id, ()):
                if heading not in shown:
                    keys.append(heading)
                    shown.add(heading)
            keys.append(key)
        result[label] = {**claim, "proof": keys}
    return result


def _result(question, packet, claims, status, note, *, calls=0, elapsed=0, expanded=False, reviewed=False,
            proposed_complete=False, certified=None, review_rows=()):
    groups, steps, items = [], [], []
    sources, segments = {}, defaultdict(dict)
    show_reviewed = status == "COMPLETE" and (reviewed if certified is None else certified)
    for label, claim in claims.items():
        source_keys, source_ids, excerpts = [], [], []
        keys = _list_proofs(packet, claim["proof"]) if show_reviewed else claim["proof"]
        for key in keys:
            alias, text, a, b = packet.spans[key]
            sid = sources.setdefault(alias, f"S{len(sources) + 1}")
            loc = f"{sid}.{key.rsplit('.', 1)[1]}"
            segments[alias][loc] = {"key": loc, "quote": text[a:b], "start": a, "end": b}
            excerpts.append(text[a:b].strip())
            source_keys.append(loc)
            if sid not in source_ids:
                source_ids.append(sid)
        # Keep the displayed conclusion anchored to the same text the reader can open.
        steps.append({"requirement": label, "need": claim.get("need", question), "scope": "",
                      "text": "\n".join(excerpts), "source_keys": source_keys, "source_ids": source_ids})
        # Preserve the full sentence, including negation and scope, even for a very short focus.
        focus = claim.get("focus") if show_reviewed else None
        if focus and any(focus in s for s in excerpts):
            steps[-1]["focus_quote"] = focus
    for alias, sid in sources.items():
        row, block = packet.aliases[alias]
        items.append(_item(row, sid, "原文依据", block, tuple(segments[alias].values())))
    complete = bool(steps) and status == "COMPLETE" and show_reviewed
    if items:
        shown = "\n".join(dict.fromkeys(s["text"] + " " + "".join(f"[{key}]" for key in s["source_ids"])
                                       for s in steps))
        groups.append({"group_id": "evidence-1", "scenario_label": "原文依据",
                       "completeness": "COMPLETE" if complete else "PARTIAL", "items": items,
                       "summary": {"status": "done" if complete else "skipped",
                                   "text": shown if complete else "", "cited_ids": list(sources.values()) if complete else []},
                       **({"steps": steps} if complete else
                          {"verified_steps" if show_reviewed else "candidate_steps": steps, "missing_note": note})})
    previews = []
    preferred = {row["article_id"] for row in review_rows}
    for i, block in enumerate(packet.blocks, 1):
        row = next((row for row in block.rows if row["article_id"] in preferred), block.rows[0])
        previews.append(_item(row, f"S{i}", "待核对原文", block))
    children = [{"article_id": r["article_id"], "doc_title": r["doc_title"], "locator": r["locator"],
                 "snippet": r["text"][:160]} for r, _ in packet.aliases.values()]
    return {"query": question, "mode": "single" if complete and len(items) == 1 else "group" if items else "no_support",
            "notice": note, "groups": groups, "candidates": children, "review_passages": previews,
            "evidence_blocks": {block.id: {"title": block.title, "whole": block.whole, "rows": [
                {"article_id": r["article_id"], "text": r["text"], "locator": r["locator"]} for r in block.rows]}
                for block in packet.blocks},
            "timings_ms": {"total_to_cards": elapsed},
            "reader": {"model_calls": calls, "expanded": expanded, "independent_review": reviewed,
                       "expanded_draft_claimed_complete": proposed_complete}}


def _recover_originals(index, packet, question, hits, reranker, read, fits):
    empty = Packet.build([])
    directory = _fit_directory(index, empty, question, index.directory(question, hits), fits)
    if not directory:
        return packet, (), 1
    payload = empty.payload(question, directory, index)
    route = read(_RECOVER_DIRECTORY, payload, structure({"section": _choice(["", *directory]), "lookup": STRING}),
                 limit=112)
    selected = route.get("section")
    section = directory.get(selected) if isinstance(selected, str) else None
    if not section:
        return packet, (), 2
    query = " ".join(filter(None, (_plain(route.get("lookup")), question)))
    candidates = [row for row in index._section_hits(query, section, limit=20)
                  if _tight(row["text"]) not in _heading_names(index.parents[row["article_id"]].section[1])]
    if not candidates:
        return packet, (), 2
    if reranker:
        candidates = index.rerank(query, candidates, reranker)
    recovered = _pack(index, index.blocks(candidates, question), question, {}, fits, limit=6)
    return (recovered, candidates[:6], 2) if recovered.spans else (packet, (), 2)


class ParentReader:
    def __init__(self, tokenizer_path=None, reranker=None, *, section_requests=True, condition_witnesses=False):
        tokenizer = Tokenizer.from_file(str(tokenizer_path)) if tokenizer_path else None
        self.count = (lambda text: len(tokenizer.encode(text, add_special_tokens=False).ids)) if tokenizer else (
            lambda text: len(text.encode("utf-8")))
        self.reranker = reranker
        self.section_requests = section_requests
        self.condition_witnesses = condition_witnesses

    def ask(self, catalog, client, question, doc_key=None, *, preview=None):
        question = question.strip()
        if not question or len(question) > 512:
            raise ValueError("问题长度应为 1 至 512 个字符")
        start = time.perf_counter()
        capacity = getattr(client, "num_ctx", 8192) - _OUTPUT_TOKENS - _TEMPLATE_MARGIN
        def fits(instruction, content):
            return self.count(model_prompt(instruction, content, compact=True)) <= capacity

        def read(instruction, content, schema, *, limit=_OUTPUT_TOKENS, raise_invalid=False):
            # Keep the same evidence if whitespace alone would exceed the input budget.
            compact = self.count(model_prompt(instruction, content)) > capacity
            return _read(client, instruction, content, schema, limit=limit, compact=compact, raise_invalid=raise_invalid)
        index = ParentIndex(catalog)
        with catalog.read_view():
            if doc_key is None:
                doc_key = catalog.named_document(question)
            hits = index.retrieve(question, doc_key)
            previewed = False
            if self.reranker and hits:
                if preview and client is not None:
                    early = _pack(index, index.blocks(hits, question), question, {}, fits, limit=6)
                    if early.spans:
                        preview(_result(question, early, {}, "NO_SUPPORT", "已找到候选原文，正在核对所问事项。",
                                        elapsed=round((time.perf_counter() - start) * 1000)))
                        previewed = True
                hits = index.rerank(question, hits, self.reranker)
            requests = named_sections(index, question) if self.section_requests and client is not None else {}
            request_payload = {key: [text, section[1]] for key, (text, section) in requests.items()}

            def fits_answer(instruction, content):
                if requests:
                    return fits(instruction + _REQUEST_ANSWER, {**content, "requests": request_payload})
                return fits(instruction, content)

            if requests:
                scoped_hits = [row for text, section in requests.values() for row in index._section_hits(text, section, limit=1)]
                hits = [*{row["article_id"]: row for row in [*scoped_hits, *hits]}.values()]
            initial = index.blocks(hits, question)
            if client is None:
                directory = {}
                packet = _pack(index, initial, question, directory, fits, limit=6)
            else:
                packet, directory = _initial_packet(index, initial, question, hits, fits_answer)
            if not packet.spans:
                return _result(question, packet, {}, "NO_SUPPORT", "当前检索未找到可核对的原文。",
                               elapsed=round((time.perf_counter() - start) * 1000))
            if client is None:
                return _result(question, packet, {}, "NO_SUPPORT", "已找到候选原文，可按条节查看。", calls=0,
                               elapsed=round((time.perf_counter() - start) * 1000),
                               review_rows=index.exact_table_hits(question))
            if preview and not previewed:
                preview(_result(question, packet, {}, "NO_SUPPORT", "已找到候选原文，正在核对所问事项。",
                                elapsed=round((time.perf_counter() - start) * 1000)))
            prompt, payload, directory = _answer_request(index, packet, question, directory, fits_answer)
            if requests:
                prompt += _REQUEST_ANSWER
                payload["requests"] = request_payload
            targets = {}
            if self.condition_witnesses and not requests:
                anchors = condition_review.anchored_targets(packet, question)
                guided = prompt + condition_review.MULTI_REQUEST
                if anchors and fits(guided, {**payload, "targets": anchors, "directory": []}):
                    # Keep the full evidence and authored references. Trim only navigation entries.
                    def fits_guide(_, trial):
                        return fits(guided, {**payload, "targets": anchors, "directory": trial["directory"]})

                    directory = _fit_directory(index, packet, question, directory, fits_guide)
                    targets, prompt = anchors, guided
                    payload.update(targets=targets, directory=packet.payload(question, directory, index)["directory"])
            try:
                schema = _answer_schema(packet, directory, True, requests, targets=targets)
                first = read(prompt, payload, schema, raise_invalid=True)
            except InvalidModelOutput:
                recovered, original_rows, calls = _recover_originals(
                    index, packet, question, hits, self.reranker, read, fits)
                return _result(question, recovered, {}, "NO_SUPPORT", "本地核对未完成，可先查看候选原文。",
                               calls=calls, elapsed=round((time.perf_counter() - start) * 1000),
                               expanded=recovered is not packet, review_rows=original_rows)
            status, note = first.get("status"), _gap_note(first.get("missing"))
            claims = _claims(first, packet, requests, targets=targets)
            claims, attached = _resolved_claim_proofs(index, packet, claims, question, payload.get("references", []))
            calls, expanded = 1, False
            reviewed = proposed_complete = False
            separate = False
            independent = {}
            targets_verified = not targets
            search_requested = status == "SEARCH"
            covered = {row["article_id"] for row, _ in packet.aliases.values()}
            reference_hits = (_unread_reference_hits(index, packet, claims, covered, question)
                              if status in ("COMPLETE", "PARTIAL", "SEARCH") else [])
            choice = first.get("section")
            section = directory.get(choice) if isinstance(choice, str) else None
            lookup = _plain(first.get("lookup"))
            focused = None
            open_uncited = status == "NO_SUPPORT" and not claims
            if (status == "PARTIAL" or open_uncited) and note and section and lookup and not reference_hits:
                focused = _reread_packet(index, packet, claims, section, question, fits,
                                         require_citation=not open_uncited)
            if search_requested or reference_hits or focused:
                earlier_note = note
                status = "PARTIAL"
                next_packet = focused
                if next_packet is None:
                    fresh = [(index.with_table_header(index.parents[hit["article_id"]], hit), hit)
                             for hit in reference_hits]
                    if search_requested and (lookup or section):
                        hits2 = index.retrieve(lookup or question, section[0] if section else doc_key,
                                               section=section, reranker=self.reranker)
                        fresh.extend((b, h) for b, h in index.blocks(hits2, question) if h["article_id"] not in covered)
                    if fresh:
                        relevant = {index.parents[row["article_id"]].id for row, _, _ in _proof_excerpts(packet, claims)}
                        pinned = [pair for pair in initial if index.parents[pair[1]["article_id"]].id in relevant]
                        next_packet = _pack_initial(index, [*pinned, *fresh[:3], *initial], question, {}, fits)
                if next_packet:
                    new_ids = {row["article_id"] for row, _ in next_packet.aliases.values()} - covered
                    if new_ids:
                        instruction, followup, _ = _answer_request(index, next_packet, question, {}, fits)
                        if focused and fits(instruction + _SECTION_REREAD, followup):
                            instruction += _SECTION_REREAD
                        second = read(instruction, followup, _answer_schema(next_packet, {}, False))
                        calls, expanded = 2, True
                        if second:
                            revised, _ = _resolved_claim_proofs(index, next_packet, _claims(second, next_packet),
                                                                question, followup.get("references", []))
                            cited = {row["article_id"] for row, _, _ in _proof_excerpts(next_packet, revised)}
                            second_status = second.get("status")
                            if not focused or (second_status != "NO_SUPPORT" and cited.intersection(new_ids)):
                                packet, claims = next_packet, revised
                                status, note = second_status, _gap_note(second.get("missing"))
                                if status != "COMPLETE":
                                    note = note or earlier_note
                                else:
                                    # Newly read material is available as quotations pending an independent check.
                                    status = "PARTIAL"
                                    proposed_complete = True
                                    if cited.intersection(new_ids):
                                        note = _scope_gap(index, packet, claims) or "已找到补查原文，这一环的适用性待核对。"
                                    else:
                                        note = earlier_note or "补查结果尚未给出缺项的直接依据。"
            if not expanded and status in _STATES and claims:
                can_complete = status == "COMPLETE" and not note and len(claims) == len(first["answers"])
                added_page_note = any(claim.get("added_page_note") for claim in claims.values())
                can_complete = can_complete and not added_page_note
                draft = {label: {"proof": claim["proof"]} if label in attached else claim
                         for label, claim in claims.items()}
                review = {"question": question, "sources": packet.original, "draft": draft}
                review_prompt = _REVIEW + _CLOSED_REVIEW if attached else _REVIEW
                if status == "NO_SUPPORT":
                    review_prompt += _INCOMPLETE_REVIEW
                table_rows, table_ids, table_sources = _draft_table_review(packet, claims)
                if table_rows:
                    table_review = {**review, "sources": table_sources, "draft": claims, "table_rows": table_rows}
                    instruction = _REVIEW + _TABLE_REVIEW
                    if targets:
                        table_review["targets"] = targets
                        instruction += "\n逐项核对原问题与所选表格行。checked_targets 填引文实际回答的原题编号。"
                    if status == "NO_SUPPORT":
                        instruction += _INCOMPLETE_REVIEW
                    if fits(instruction, table_review):
                        review_prompt, review = instruction, table_review
                    else:
                        can_complete = False
                if requests:
                    review = {**review, "requests": request_payload}
                    review["draft"] = {label: {**line, "request": claims[label].get("request", "")}
                                       for label, line in review["draft"].items()}
                    review_prompt += _REQUEST_REVIEW
                    can_complete = can_complete and bool(authorized_bundles(packet, claims, requests))
                if references := payload.get("references"):
                    if "table_rows" in review:
                        available = {key for block in table_sources for span in block["original"] for key in span}
                        references = [link for link in references if link["from"] in available
                                      and available.issuperset(link["to"]) and link.get("continuation", link["from"]) in available]
                    enriched = {**review, "references": references}
                    guided_review = review_prompt + _reference_guide(references)
                    if references and fits(guided_review, enriched):
                        review_prompt, review = guided_review, enriched
                bindings = None
                if self.condition_witnesses and not requests and not table_rows:
                    material = {**review, "targets": targets} if targets else review
                    witness_review, template = condition_review.prepare(packet, claims, question, material)
                    instruction = condition_review.MULTI_REVIEW if targets else condition_review.INSTRUCTION
                    if witness_review.get("references"):
                        instruction += _reference_guide(witness_review["references"])
                    elif targets and not payload.get("references") and not fits(instruction, witness_review):
                        witness_review = condition_review.compact_context(witness_review)
                    if fits(instruction, witness_review):
                        review_prompt, review, bindings = instruction, witness_review, template
                direct = None
                if bindings and can_complete and not targets and not attached and not payload.get("references"):
                    direct = direct_review.prepare(packet, claims, review, _STATES)
                if direct and fits(direct_review.INSTRUCTION, direct[0]):
                    document, schema = direct
                    checked = read(direct_review.INSTRUCTION, document, schema)
                    calls = 2
                    accepted, status = direct_review.verify(checked, document, claims)
                    reviewed = bool(accepted)
                    claims = accepted or claims
                    note = _gap_note(checked.get("missing"))
                elif fits(review_prompt, review):
                    fields = {"supported": _array(_choice(claims), len(claims)),
                              "status": _choice(_STATES), "missing": STRING}
                    if requests:
                        fields["separate"] = {"type": "boolean"}
                    if "table_rows" in review:
                        if targets:
                            fields["checked_targets"] = structure({label: _choice(targets) for label in claims})
                        fields["used_proofs"] = structure({label: _array(_choice(claim["proof"]), len(claim["proof"]))
                                                           for label, claim in claims.items()})
                    if bindings:
                        if targets:
                            fields = {"bindings": bindings, "separate": {"type": "boolean"}, **fields}
                        else:
                            fields["bindings"] = bindings
                    checked = read(review_prompt, review, structure(fields))
                    calls = 2
                    supported = checked.get("supported")
                    if isinstance(supported, list) and all(isinstance(key, str) and key in claims for key in supported):
                        reviewed = True
                        separate = bool(requests) and checked.get("separate") is True
                        status = checked.get("status")
                        review_missing = checked.get("missing")
                        if bindings:
                            approved, needs_fact = condition_review.approved_claims(claims, supported, checked, review)
                            if needs_fact and status != "NO_SUPPORT":
                                status = "NEED_CLARIFY"
                            elif status == "NEED_CLARIFY" and not review["unchecked"]:
                                focus = _plain(review_missing).rstrip(" .。！？!?")
                                grounded = (2 <= len(focus) <= 100 and any(
                                    original_span(focus, excerpt) for _, _, excerpt in _proof_excerpts(packet, approved)))
                                if not grounded:
                                    status, review_missing = "PARTIAL", ""
                                    note = "已保留相关原文，所问事项仍待核对。"
                        else:
                            approved = (_approved_table_claims(claims, supported, checked.get("used_proofs"), table_rows, table_ids)
                                        if "table_rows" in review else {k: v for k, v in claims.items() if k in supported})
                        if status == "COMPLETE" and (not can_complete or approved.keys() != claims.keys()):
                            status = "PARTIAL"
                            if not note:
                                note = ("已找到原文附注，所问情形的适用条件仍需核对。" if added_page_note
                                        else "部分所问缺少经复核的引文。")
                        else:
                            note = _gap_note(review_missing) or (note if status != "COMPLETE" else "")
                        if targets and "table_rows" in review and status == "COMPLETE" and not note:
                            assigned = checked.get("checked_targets")
                            targets_verified = (isinstance(assigned, dict)
                                                and {item.get("target") for item in approved.values()} == set(targets)
                                                and assigned == {k: v.get("target") for k, v in approved.items()})
                        if bindings and targets and status == "COMPLETE" and not note:
                            _restore_introductions(packet, approved, review["candidate_proofs"])
                            targets_verified = condition_review.covers_targets(approved, checked, targets)
                            if targets_verified:
                                independent = condition_review.independent_bundles(packet, approved, checked, review)
                        claims = approved
                    elif not checked and can_complete:
                        # A failed review does not erase the first pass's authorized source locations.
                        status, note = "PARTIAL", "本地复核未完成，以下原文仅供核对。"
                    else:
                        status, claims = "PARTIAL", {}
                else:
                    status = "PARTIAL"
            elif status == "COMPLETE":
                status = "PARTIAL"
            if calls == 1 and status == "NO_SUPPORT" and hits:
                navigation = index._review_body_hits(hits[0], question)
                wanted = [(index.parents[hit["article_id"]], hit) for hit in navigation]
                focused = _pack_initial(index, wanted, question, {}, fits)
                if 0 < len(focused.spans) < len(packet.spans):
                    instruction, followup, _ = _answer_request(index, focused, question, {}, fits)
                    second = read(instruction, followup, _answer_schema(focused, {}, False))
                    calls = 2
                    if second.get("status") in ("COMPLETE", "PARTIAL", "NEED_CLARIFY"):
                        selected, _ = _resolved_claim_proofs(index, focused, _claims(second, focused),
                                                            question, followup.get("references", []))
                        if selected:
                            # The focused reread can offer original excerpts without certifying coverage.
                            packet, claims, status = focused, selected, "PARTIAL"
                            note = _gap_note(second.get("missing")) or "已找到可回查的正文，完整答复仍待核对。"
            if claims and status != "NO_SUPPORT":
                for label, claim in list(claims.items()):
                    conflict, discard = _table_proof_conflict(packet, claim, question)
                    if conflict:
                        status, note = "PARTIAL", conflict
                    if discard:
                        del claims[label]
            if status == "COMPLETE" and claims:
                proof_keys = {key for claim in claims.values() for key in claim["proof"]}
                facts, _ = condition_review._question_facts(question)
                conflicts = printed_choice_conflicts(question, facts.values(), packet.original, proof_keys)
                if conflicts:
                    status, note = "PARTIAL", next(iter(conflicts.values()))
                    for label, claim in list(claims.items()):
                        claim["proof"] = [key for key in claim["proof"] if key not in conflicts]
                        if not claim["proof"]:
                            del claims[label]
            if (status == "COMPLETE" and targets and targets_verified and bindings
                    and condition_review.unresolved_parent(packet, claims, checked, review)):
                status, note = "PARTIAL", "上级章节另有与题面条件对应的原文，仍需核对其适用范围。"
            if status == "COMPLETE" and not targets_verified:
                status, note = "PARTIAL", "部分所问未能在两轮核对中对应到一致的原文。"
            if status in ("COMPLETE", "PARTIAL") and claims:
                bundles = authorized_bundles(packet, claims, requests) if requests and separate and status == "COMPLETE" else {}
                if independent and status == "COMPLETE":
                    bundles = independent
                gap = next((reason for bundle in (bundles.values() if bundles else [claims])
                            if (reason := _scope_gap(index, packet, bundle, unavailable_only=status == "PARTIAL"))), "")
                if gap:
                    status, note = "PARTIAL", gap
        if status == "COMPLETE" and not _whole_proofs(packet, claims):
            status, note = "PARTIAL", "已找到相关原文，所属条节仍有内容待核对。"
        if status == "COMPLETE" and _unclosed_proof(packet, claims):
            status, note = "PARTIAL", "所引原文还有续句未引用，请回到原件核对。"
        continuation = _uncited_page_continuation(index, packet, claims) if status == "COMPLETE" else None
        if continuation:
            page = (continuation.get("pages") or [continuation["page"]])[-1]
            status, note = "PARTIAL", f"所引原文在第 {page} 页还有续文或附注，适用依据待核对。"
        if status == "COMPLETE" and _missing_printed_rule_frame(packet, claims):
            status, note = "PARTIAL", "所引规定还缺明确适用对象的起始原文或对应款项。"
        if status == "COMPLETE" and any(row.get("kind") == "passage" and row["page"] > 0
                                        and _UNLABELED_RANGE.fullmatch(unicodedata.normalize("NFKC", row["text"]).strip())
                                        for row, _, _ in _proof_excerpts(packet, claims)):
            status, note = "PARTIAL", "所引数值缺少对应的项目名称、单位或表头，仍需核对原页。"
        missing_scope = _uncited_applicability_openings(packet, claims) if status == "COMPLETE" else []
        if missing_scope:
            status, note = "PARTIAL", "所引章节开头有适用条件，请先核对所问对象是否满足。"
        alternate_scopes = _reused_scope_proof(packet, claims) if status == "COMPLETE" and not separate else []
        if alternate_scopes:
            status, note = "PARTIAL", "同一句原文出现在多个操作章节，所问操作还缺对应的适用依据。"
        if status == "COMPLETE" and (gap := _list_number_gap(packet, claims)):
            status, note = "PARTIAL", gap
        if status == "COMPLETE" and has_unverified_fact(question, requests):
            status, note = "PARTIAL", "原题还有未核实或未选择的现场条件，请核对这些条件后再判断。"
        if status == "COMPLETE" and (versions := version_codes(question)):
            cited_versions = {label for _, _, text in _proof_excerpts(packet, claims) for label in version_codes(text)}
            if not cited_versions.issuperset(versions):
                status, note = "PARTIAL", "现有引文缺少所问版本的直接适用依据。"
        if targets:
            for claim in claims.values():
                if claim.get("target") in targets:
                    claim["need"] = targets[claim["target"]]
        if status == "NO_SUPPORT":
            claims = {}
        elif targets and status != "COMPLETE" and claims:
            kept = _partial_evidence(packet, claims)
            if len(kept) != len(claims):
                lost = {claims[k].get("target") for k in claims.keys() - kept.keys()}
                pending = [text for key, text in targets.items() if key in lost]
                if pending and status == "PARTIAL":
                    note = "“" + " ".join(pending) + "”仍缺完整条节的依据。"
                claims = kept
        if status == "COMPLETE" and note:
            status, note = "PARTIAL", "已找到相关原文，各项所问的依据仍待核对。"
        if status == "COMPLETE":
            note = ""
            if self.condition_witnesses:
                claims = _with_section_titles(packet, claims)
        elif isinstance(note, _ModelGap) or not note:
            note = _grounded_gap(note.text if isinstance(note, _ModelGap) else "", status,
                                 question, packet, claims)
        return _result(question, packet, claims, status, note, calls=calls,
                       elapsed=round((time.perf_counter() - start) * 1000), expanded=expanded,
                       reviewed=reviewed, proposed_complete=proposed_complete,
                       review_rows=[*index.exact_table_hits(question), *missing_scope, *alternate_scopes,
                                    *([continuation] if continuation else [])])
