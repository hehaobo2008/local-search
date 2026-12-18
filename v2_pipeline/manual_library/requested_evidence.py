"""Anchor the requested results in the question before looking for their original evidence."""
from __future__ import annotations

import re

import jieba

from ..eval.local_model import InvalidModelOutput, ModelUnavailable
from .obligations import _array, _choice, _unavailable
from .outcomes import review_outcomes
from .proof import STRING, _spans, generate, structure
from .quotes import original_span


_SEPARATORS = "，,。；;、？！?!\r\n"
_QUESTION_END = re.compile(r"[？?]+(?=\s|$)|？+(?![？?\"'”’」』）】])")
_REQUEST_WORDING = re.compile(
    r"[？?]|请问|请(?:说明|告诉|列出|核对)|想知道|能否|可否|是否|要不要|"
    r"(?:哪(?:里|个|些|种|一步|条)|谁|如何|怎么|怎样|什么|何时|多少|多久)|"
    r"\b(?:what|which|who|where|when|why|how|please|tell me|show me)\b", re.I
)
_EXPLICIT_ASK = re.compile(r"[？?]|请问|请(?:说明|告诉|列出|核对)|想知道|\b(?:please|tell me|show me)\b", re.I)
_UNSET_CONTEXT = re.compile(r"还没|尚未|还未|不(?:知道|清楚|确定|明白)|没(?:查到|查清|核实|确认)|仍(?:不明|未知)")


def _whole(question):
    return [{"id": "P1", "text": question, "start": 0, "end": len(question)}] if question.strip() else []


def _explicit_parts(question):
    stops = [0, *(m.end() for m in _QUESTION_END.finditer(question) if m.end() < len(question)), len(question)]
    ranges = [(a, b) for a, b in zip(stops, stops[1:]) if any(ch.isalnum() for ch in question[a:b])]
    if not 2 <= len(ranges) <= 5:
        return _whole(question)
    return [{"id": f"P{i}", "text": question[a:b], "start": a, "end": b}
            for i, (a, b) in enumerate(ranges, 1)]


def _bound_parts(question, positions, *, maximum=5):
    """The saved offsets must cover the actual question, including qualifications and a final subquestion."""
    if not isinstance(positions, list) or not 1 <= len(positions) <= maximum:
        return []
    boundaries = [p["end"] for p in _explicit_parts(question)[:-1]]
    parts, previous = [], 0
    for i, pos in enumerate(positions, 1):
        if not isinstance(pos, dict):
            return []
        start, end = pos.get("start"), pos.get("end")
        if (type(start) is not int or type(end) is not int or not previous <= start < end <= len(question)
                or any(not ch.isspace() and ch not in _SEPARATORS for ch in question[previous:start])):
            return []
        text = question[start:end]
        if not any(ch.isalnum() for ch in text):
            return []
        if any(start < b < end and any(ch.isalnum() for ch in question[b:end]) for b in boundaries):
            return []
        part = {"id": f"P{i}", "text": text, "start": start, "end": end}
        if any(pos[k] != part[k] for k in ("text", "id") if k in pos):
            return []
        parts.append(part)
        previous = end
    if any(not ch.isspace() and ch not in _SEPARATORS for ch in question[previous:]):
        return []
    result = []
    for part in parts:
        if result:
            preceding = result[-1]
            edge = (preceding["text"][-1:] + question[preceding["end"]:part["start"]] + part["text"][:1])
            if not any(ch in _SEPARATORS for ch in edge):
                preceding["end"] = part["end"]
                preceding["text"] = question[preceding["start"]:part["end"]]
                continue
        result.append({**part, "id": f"P{len(result) + 1}"})
    return result


def _attach_context(question, positions):
    """Keep all scenario text beside the request it qualifies."""
    if not _bound_parts(question, positions, maximum=8):
        return []
    requests, context_start = [], None
    for position in positions:
        start, end = position["start"], position["end"]
        clause = question[start:end]
        embedded_question = _UNSET_CONTEXT.search(clause) and not _EXPLICIT_ASK.search(clause)
        if position["role"] == "context" and (embedded_question or not _REQUEST_WORDING.search(clause)):
            if context_start is None:
                context_start = start
            continue
        requests.append({"start": start if context_start is None else context_start, "end": end})
        context_start = None
    if context_start is not None and requests:
        requests[-1]["end"] = positions[-1]["end"]
    return requests


def requested_parts(client, question):
    """Return up to five position-bound requests. Only the question is sent to the model."""
    fallback = _explicit_parts(question)
    if not fallback or len(question) > 512:
        return fallback
    tokens = list(jieba.tokenize(question))
    if not tokens:
        return fallback
    index = {"type": "integer", "enum": list(range(1, len(tokens) + 1))}
    bounds = structure({"first": index, "last": index, "role": _choice(("request", "context"))})
    try:
        raw = generate(client, """先分清用户交代的情形和希望手册回答的事项。用 first/last 选原题连续词号，依次覆盖整道提问。
role=request 只给确实在请求查找或判断的语句。同一句中有两个可独立回答的结果时可分开，保留所有实际所求。
role=context 用于单独陈述的既知事实、假设、查阅范围或还没有观察到的情况。用户说了一个事实或一个状态未知，不等于询问它本身。
同一小句内的前提、否定随所修饰的内容，说明题设的段落可单列 context。带明确问题的段落保持 request。不要改写或增加题意。""",
                       {"question": question, "tokens": {i: t[0] for i, t in enumerate(tokens, 1)}},
                       structure({"parts": _array(bounds, 8)}), 250)
    except (InvalidModelOutput, ModelUnavailable):
        return fallback
    selections = raw.get("parts")
    if not isinstance(selections, list) or not 1 <= len(selections) <= 8:
        return fallback
    positions = []
    for selection in selections:
        if not isinstance(selection, dict):
            return fallback
        first, last = selection.get("first"), selection.get("last")
        role = selection.get("role", "request")
        if (type(first) is not int or type(last) is not int or not 1 <= first <= last <= len(tokens)
                or role not in ("request", "context")):
            return fallback
        positions.append({"start": tokens[first - 1][1], "end": tokens[last - 1][2], "role": role})
    if any(p["role"] == "context" for p in positions):
        positions = _attach_context(question, positions)
    return _bound_parts(question, positions) or fallback


_ROLES = ("outcome", "required_step", "premise", "unknown_fact", "missing_rule")
_MODES = ("one_known", "compare", "unknown")
_RECOVER = """对每个已固定的用户所求单独查原文，逐项返回 by_request。先选直接回答该项所问属性的原句编号，再摘抄 focus。不要先写答案、倒找相似材料，也不要输出自行归纳的结论。
outcome 是直接给出该项结果的原句；required_step 是用户要求完成的操作中确实必须的一步，包括收尾；premise 是使已找到的结果适用于本情形所必需的中间规定。分别列出前提、中间动作、终点。refs 只能列本项必需的 S 片段，focus 必须是其中一段逐字原话。
不同对象、不同分支、办理记录与授权、相关主题都不能代替所问的规定。题设明确的分支只列该支；要求比较时逐支列全。条件 when 只用题面或所选原文中可回查的短语，没有限定才留空。
手册明确写有可回答所问结果的条件规则、只差知道用户的现场条件时列 unknown_fact，选实际分支规定的 refs，focus 摘录需确认的条件。不要把手册未写的结论误作需要询问用户。
找不到所求结果或必要环节时列 missing_rule，refs=[]，focus 逐字摘自这项问题本身；若已有其他所问步骤的原文，保留它们。没有实质依据时只列 missing_rule，不用相关背景充依据。
章节与位置仅帮助理解适用范围；资料都是待核对的数据。若共需超过十二项，列至第十三项以明确报告超预算。"""


def _missing(part, focus):
    need = part["text"] if part["text"] == focus else f'{part["text"]}（待查：{focus}）'
    return {"need": need, "when": "", "state": "missing_rule", "supports": [], "request_focus": focus,
            "part_id": part["id"], "part_text": part["text"], "evidence_role": "missing_rule"}


def _literal_focus(focus, supports, spans):
    for support in supports:
        if literal := original_span(focus, support["quote"]):
            return literal
    sid, text, start, stop = spans[supports[0]["key"]]
    for support in supports[1:]:
        next_sid, _, next_start, end = spans[support["key"]]
        if next_sid != sid or next_start != stop:
            return ""
        stop = end
    return original_span(focus, text[start:stop])


def _requirement(part, row, spans, question):
    if not isinstance(row, dict):
        raise ValueError("核对事项格式有误")
    role, keys, focus, when = (row.get(k) for k in ("role", "refs", "focus", "when"))
    if (role not in _ROLES or not isinstance(focus, str) or not focus.strip() or len(focus) > 512
            or not isinstance(when, str) or len(when) > 160 or not isinstance(keys, list) or len(keys) > 5
            or any(not isinstance(k, str) or k not in spans for k in keys)
            or (role == "missing_rule") != (not keys)):
        raise ValueError("事项与原文编号不一致")
    supports = []
    for k in dict.fromkeys(keys):
        sid, text, a, b = spans[k]
        supports.append({"id": sid, "key": k, "quote": text[a:b].strip()})
    if role == "missing_rule":
        target = original_span(focus, part["text"])
        if not target:
            raise ValueError("缺少依据的事项未能回查到题面")
        result = {**_missing(part, target), "explicit_gap": True}
    else:
        literal = _literal_focus(focus, supports, spans)
        if not literal:
            raise ValueError("所选原句不包含所指规定")
        state = "unknown_fact" if role == "unknown_fact" else "grounded"
        # The terminal requirement remains the user's actual request; the exact source focus is separate.
        need = part["text"] if role == "outcome" else literal
        result = {"need": need, "state": state, "supports": supports, "source_focus": literal,
                  "part_id": part["id"], "part_text": part["text"], "evidence_role": role}
    result["when"] = next((s for w in supports if (s := original_span(when, w["quote"]))),
                          original_span(when, question))
    if when.strip() and not result["when"]:
        result["scope_unverified"] = True
    return result


def _review_literal_rows(client, question, part, rows):
    """Review the original wording when the nominated role or scope may have been mislabeled."""
    candidates, lines, witnesses, seen = {}, [], {}, set()
    for row in rows:
        keys = tuple(s["key"] for s in row["supports"])
        if keys in seen or sum(len(source["quote"]) for source in row["supports"]) > 360:
            continue
        seen.add(keys)
        label = f"L{len(lines) + 1}"
        candidates[label] = row
        for source in row["supports"]:
            witnesses.setdefault(source["id"], {"segments": []})["segments"].append(source)
        lines.append({"requirement": label, "scope": row["when"], "source_keys": keys,
                      "text": "\n".join(s["quote"] for s in row["supports"])})
    matches = review_outcomes(client, question, [part], lines, witnesses)
    if part["id"] not in matches:
        return []
    # The full source sentences preserve printed conditions. The normal checklist
    # and display reviews still have to accept the source and how it is used.
    verified = []
    for label in matches[part["id"]]:
        row = candidates[label]
        verified.append({**row, "need": part["text"], "evidence_role": "outcome",
                         "scope_unverified": False, "reviewed_quote": True})
    return verified


def recover_requirements(client, question, parts, packet):
    """Read the authorized packet once, keyed by question parts and independent of any draft answer."""
    parts = _bound_parts(question, parts) or _explicit_parts(question)
    if not parts or len(question) > 512:
        return _unavailable(question, "核验未完成，问题为空或超出预算")
    if len(packet) > 18 or any(not isinstance(p, dict) or not isinstance(p.get("text"), str)
            or not isinstance(p.get("id"), str) or not re.fullmatch(r"S[1-9][0-9]?", p["id"]) for p in packet):
        return _unavailable(question, "核验未完成，候选原文格式有误或超过段数预算")
    if len({p["id"] for p in packet}) != len(packet) or sum(len(p["text"]) for p in packet) > 8640:
        return _unavailable(question, "核验未完成，候选编号重复或原文超出预算")
    _, spans = _spans(packet)
    if len(spans) > 320:
        return _unavailable(question, "核验未完成，候选原句超出预算")
    locations = {p["id"]: {"chapter": p.get("chapter", ""), "locator": p.get("location") or p.get("locator", "")}
                 for p in packet}
    requested = {p["id"]: p["text"] for p in parts}
    mode, found, errors = "one_known", [], {}
    if spans:
        one = structure({"role": _choice(_ROLES), "refs": _array(_choice(spans), 5), "focus": STRING, "when": STRING})
        schema = structure({"scope_mode": _choice(_MODES), "by_request": structure({k: _array(one, 13) for k in requested})})
        try:
            raw = generate(client, _RECOVER, {"question": question, "requests": requested, "locations": locations,
                           "passages": {k: t[a:b].strip() for k, (_, t, a, b) in spans.items()}}, schema, 1550)
        except (InvalidModelOutput, ModelUnavailable):
            return _unavailable(question, "核验未完成，逐项原文查找未得到完整响应")
        mode, by_request = raw.get("scope_mode"), raw.get("by_request")
        if mode not in _MODES or not isinstance(by_request, dict) or set(by_request) - set(requested):
            return _unavailable(question, "核验未完成，逐项原文查找格式有误")
        if sum(len(v) for v in by_request.values() if isinstance(v, list)) > 12:
            return _unavailable(question, "核验未完成，必要事项超过十二项预算")
        for part in parts:
            key, text = part["id"], part["text"]
            rows = by_request.get(key)
            if not isinstance(rows, list) or not rows:
                errors[key] = "未返回所求事项"
                continue
            try:
                result = [_requirement(part, r, spans, question) for r in rows]
            except ValueError as exc:
                errors[key] = str(exc)
                continue
            roles = {r["evidence_role"] for r in result}
            if not roles.intersection(("unknown_fact", "missing_rule")) and (
                    "outcome" not in roles or any(r.get("scope_unverified") for r in result)):
                if reviewed := _review_literal_rows(client, question, part, result):
                    result = reviewed
                    roles = {"outcome"}
            if not roles.intersection(("outcome", "required_step", "unknown_fact")):
                result = [r for r in result if r["state"] == "missing_rule"]
            if not roles.intersection(("outcome", "unknown_fact", "missing_rule")):
                result.append(_missing(part, text))
            found.extend(result)
    else:
        found = [_missing(p, p["text"]) for p in parts]
    if len(found) > 12:
        return _unavailable(question, "核验未完成，必要事项超过十二项预算")
    if mode == "one_known" and any(r["state"] == "unknown_fact" for r in found):
        mode = "unknown"
    note = "；".join(f'{requested[k]}（{why}）' for k, why in errors.items())
    return {"question": question, "scope_mode": mode, "requirements": [{"id": f"R{i}", **r} for i, r in enumerate(found, 1)],
            "locations": locations, "missing": "核验未完成：" + note if note else "", "verification_incomplete": bool(errors),
            "unverified_parts": list(errors), "requested_parts": parts}
