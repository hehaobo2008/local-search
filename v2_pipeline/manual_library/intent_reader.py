"""Read the user's requested operation before exposing similar handbook procedures."""
from itertools import zip_longest
import json
import time
import unicodedata

from .parent_blocks import ParentIndex
from .parent_reader import (
    ParentReader, _ANSWER, _OUTPUT_TOKENS, _STATES, _TEMPLATE_MARGIN, _answer_schema, _array,
    _claims, _pack, _plain, _read, _result, _scope_gap, _whole_proofs,
)
from .proof import STRING, structure


_INTENT = """先读懂用户原问，为查本地手册写检索目标。这一步无手册原文，只写检索词，不给结论。
goal 保留用户要做的动作、所求结果和会改变结果的条件。
operation 只写最接近手册标题的简短术语，表达所求操作或规定的类别。需要将口语转换为常用技术叫法时写转换后的术语；难以确定则留空。
queries 最多两条补查词，优先查原问题面中会改变结果的适用对象、限制或例外。无需重复 operation。
原问没给的现场事实、操作步骤或结果不得提前推定。"""
_ANSWER_WITH_INTENT = _ANSWER + """
search_goal 是在阅读任何手册原文之前记录的检索目标，须与原问核对。它不是手册结论。
分别检查原文的操作目标和适用条件。有相近操作时，只用直接对应原问目标的依据。题面给出了可能触发限制的事实时，另引明示该限制的条文。"""


def _normalized(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def _find_anchor(index, operation, pools):
    """Open a named section even when its passages were outside the initial ranking."""
    operation = _normalized(operation)
    matches = []
    for section, blocks in index.sections.items():
        title = _normalized(section[1].rsplit(" / ", 1)[-1])
        if len(title) >= 3 and title in operation and any(block.whole for block in blocks):
            matches.append((len(title), section))
    if not matches:
        return None
    length = max(length for length, _ in matches)
    sections = [section for n, section in matches if n == length]
    if len(sections) != 1:
        return None
    section = sections[0]
    for pool in pools:
        for block, hit in pool:
            if block.section == section and block.whole:
                return block, hit
    block = next(block for block in index.sections[section] if block.whole)
    lead = next((row for row in block.rows if row.get("kind") not in ("heading", "table_header")), block.rows[0])
    return block, lead


def _shortlist(index, pools, anchor):
    # With a unique matching original title, keep its reference targets and separate other procedures.
    heading = anchor[0].section if anchor else None
    branch = heading[1].rpartition(" / ")[0] if heading else ""
    pinned = index.blocks([anchor[1]]) if anchor else []

    def competing(block):
        doc, path = block.section
        return bool(branch and doc == heading[0] and path.rpartition(" / ")[0] == branch and path != heading[1])

    selected = {block.id: (block, hit) for block, hit in pinned}
    for block, hit in pools[0][:6]:
        if not competing(block):
            selected.setdefault(block.id, (block, hit))
    for rank in zip_longest(*(pool[:3] for pool in pools[1:])):
        for pair in rank:
            if pair and not competing(pair[0]):
                selected.setdefault(pair[0].id, pair)
    return list(selected.values())


def _support_gap(index, packet, claims, anchor):
    if not _whole_proofs(packet, claims):
        return "已找到相关原文，所属条节仍有内容待核对。"
    gap = _scope_gap(index, packet, claims)
    if gap:
        return gap
    selected = {packet.aliases[packet.spans[key][0]][1].section
                for claim in claims.values() for key in claim["proof"]}
    if anchor and anchor[0].section not in selected:
        return "所引条节没有对应原问的操作目标。"
    if not anchor and len(selected) > 1:
        return "跨条节依据已找到，仍需确认各项适用条件与所问操作相符。"
    return ""


class IntentReader(ParentReader):
    def ask(self, catalog, client, question, doc_key=None, *, preview=None):
        if client is None:
            return super().ask(catalog, None, question, doc_key, preview=preview)
        question = question.strip()
        if not question or len(question) > 512:
            raise ValueError("问题长度应为 1 至 512 个字符")
        started = time.perf_counter()
        capacity = getattr(client, "num_ctx", 8192) - _OUTPUT_TOKENS - _TEMPLATE_MARGIN

        def fits(instruction, content):
            return self.count(instruction + "\n" + json.dumps(content, ensure_ascii=False)) <= capacity

        def elapsed():
            return round((time.perf_counter() - started) * 1000)

        index = ParentIndex(catalog)
        with catalog.read_view():
            hits = index.retrieve(question, doc_key)
            if preview and hits:
                before = _pack(index, index.blocks(hits), question, {}, fits, limit=5)
                if before.spans:
                    preview(_result(question, before, {}, "NO_SUPPORT", "已找到候选原文，正在核对适用条件。",
                                    elapsed=elapsed()))

            plan = _read(client, _INTENT, {"question": question},
                         structure({"goal": STRING, "operation": STRING, "queries": _array(STRING, 2)}), limit=300)
            goal = _plain(plan.get("goal"))
            operation = _plain(plan.get("operation"))[:64]
            proposed = plan.get("queries")
            queries = list(dict.fromkeys(_plain(v)[:120] for v in proposed[:2])) if isinstance(proposed, list) else []
            if self.reranker and hits:
                hits = index.rerank(question, hits, self.reranker)
            pools = [index.blocks(hits)]
            for query in dict.fromkeys([operation, *queries]):
                if query and query != question:
                    pools.append(index.blocks(index.retrieve(query, doc_key)))
            anchor = _find_anchor(index, operation, pools)
            wanted = _shortlist(index, pools, anchor)
            def fits_answer(_instruction, content):
                return fits(_ANSWER_WITH_INTENT, {**content, "search_goal": goal})
            packet = _pack(index, wanted, question, {}, fits_answer, limit=len(wanted))
            if not packet.spans:
                return _result(question, packet, {}, "NO_SUPPORT", "当前检索未找到可核对的原文。",
                               calls=1, elapsed=elapsed())

            payload = {**packet.payload(question, {}, index), "search_goal": goal}
            output = _read(client, _ANSWER_WITH_INTENT, payload, _answer_schema(packet, {}, False))
            claims = _claims(output, packet)
            status = output.get("status")
            note = _plain(output.get("missing"))
            if status == "COMPLETE":
                if not goal or not claims or len(claims) != len(output.get("answers", ())) or note.strip("无。 ."):
                    status = "PARTIAL"
                else:
                    note = _support_gap(index, packet, claims, anchor)
                    status = "PARTIAL" if note else "COMPLETE"
            elif status not in _STATES or status == "NO_SUPPORT":
                claims = {}
                status = "NO_SUPPORT"
            if status != "COMPLETE" and not note.strip("无。 ."):
                note = "当前原文仍有事项待核对。"
            answer = _result(question, packet, claims, status, note, calls=2, elapsed=elapsed(),
                             certified=status == "COMPLETE")
            answer["reader"]["intent_checked"] = bool(goal)
            return answer
