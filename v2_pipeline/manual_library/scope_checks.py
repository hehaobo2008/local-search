"""Check explicitly named scopes in the question and the manual."""
from __future__ import annotations

import re
import unicodedata

from .conditional_answers import _witnessed_fact


_TAG = r"([A-Z]{1,12}[-_])(\d{1,8}[A-Z]?(?:\.\d{1,4})*)(?![A-Z0-9])"
_MODEL = re.compile(r"(?<![A-Z0-9])" + _TAG, re.I)
_PRESENT = re.compile(
    r"(?:当前(?:使用的)?型号|本机(?:的)?型号|我这台(?:设备)?(?:的?(?:型号|机型))?|我的(?:型号|机型)|"
    r"这台(?:设备)?(?:的?(?:型号|机型))?)\s*(?:为|是|[：:])?\s*" + _TAG,
    re.I,
)
_EXCEPTION = re.compile(r"不适用|不包括|排除|以外|除.+外|except|excluded|other than", re.I)
_CODE = r"(?<![A-Za-z0-9._-])[A-Z][A-Z0-9._-]{1,19}(?: [A-Z]?\d{1,8})?"
_TYPES = re.compile(rf"(?P<names>{_CODE}(?:\s*、\s*{_CODE})*\s*或(?:者)?\s*{_CODE})\s*"
                    r"(?P<category>[一-龥]{2,8}?)\s*(?:中|内)(?=[的最，、,。\s]|$)")
_OPEN_LIST = re.compile(r"例如|比如|譬如|等(?:类型|[,，。]|$)|其他|其它|不(?:限于|含|属于)|并非")
_OPTION_WORD = r"[a-z][a-z0-9-]*"
_STATED_CHECK = re.compile(
    rf"(?P<state>没有勾选|未勾选|没勾选|已取消勾选|已勾选|勾选了|勾了)\s*[\"“「『]?"
    rf"(?P<label>{_OPTION_WORD}(?: {_OPTION_WORD}){{2,15}})(?![a-z0-9-])"
)
_PRINTED_CHECK = re.compile(r"^(?:[•*‒–—−-]\s*)?if (checked|unchecked)\s*,", re.I)
_CHECK_REFERENCE = re.compile(r"没有勾选|未勾选|没勾选|取消勾选|已勾选|勾选了|勾了|\b(?:uncheck(?:ed)?|checked)\b")


def _names(text):
    return {(a.casefold(), b.casefold()) for a, b in _MODEL.findall(text)}


def stated_device(question):
    """Return the current device only for an explicit, unambiguous user statement."""
    question = unicodedata.normalize("NFKC", question)
    if len(_names(question)) != 1:
        return None
    match = _PRESENT.search(question)
    if not match or not _witnessed_fact(match.group(), question):
        return None
    return match.group(1).casefold(), match.group(2).casefold()


def different_model_in_section(target, section):
    if not target:
        return False
    family, index = target
    for part in reversed(unicodedata.normalize("NFKC", section or "").split(" / ")):
        same_family = {name for prefix, name in _names(part) if prefix == family}
        if same_family:
            return index not in same_family and not _EXCEPTION.search(part)
    return False


def _flat(text):
    return " ".join(unicodedata.normalize("NFKC", text).split())


def _outside_named_types(question, facts, excerpt):
    excerpt = _flat(excerpt)
    if _EXCEPTION.search(excerpt) or _OPEN_LIST.search(excerpt):
        return None
    for scope in _TYPES.finditer(excerpt):
        category = scope["category"]
        names = set(re.findall(_CODE, scope["names"]))
        if any(re.search(rf"(?<![a-z0-9._-]){re.escape(name)}(?![a-z0-9._-])", question, re.I) for name in names):
            continue
        stated = {name for fact in facts for name in re.findall(rf"({_CODE})\s*{category}", fact)}
        if len(stated) == 1:
            name = next(iter(stated))
            if not re.search(rf"(?<![a-z0-9._-]){re.escape(name)}(?![a-z0-9._-])", excerpt, re.I):
                return f"所引条文列的是其他适用类型，缺少「{name} {category}」的直接依据。"
    return None


def _is_checked(text):
    return text in {"checked", "已勾选", "勾选了", "勾了"}


def _checkbox_conflicts(question, facts, entries):
    stated = {(match["label"], _is_checked(match["state"])) for fact in facts
              for match in _STATED_CHECK.finditer(fact.casefold())}
    if not stated:
        return
    mentioned = {_is_checked(match.group()) for match in _CHECK_REFERENCE.finditer(question.casefold())}
    for (_, title), (first, first_text), (second, second_text) in zip(entries, entries[1:], entries[2:]):
        if not title.endswith(":") or len(title) > 160:
            continue
        a, b = _PRINTED_CHECK.match(first_text), _PRINTED_CHECK.match(second_text)
        if not a or not b or a[1].casefold() == b[1].casefold():
            continue
        for label, checked in stated:
            if mentioned != {checked} or not re.match(rf"{re.escape(label)}(?= |:)", title.casefold()):
                continue
            key = second if _is_checked(a[1].casefold()) == checked else first
            other = "未勾选" if checked else "勾选"
            yield key, f"所引段落适用于{other}「{title[:len(label)]}」时，当前操作还缺直接依据。"


def printed_choice_conflicts(question, facts, originals, proof_keys):
    """Return cited spans whose printed alternatives exclude the stated situation."""
    question, facts = _flat(question), [_flat(fact) for fact in facts]
    if not facts:
        return {}
    conflicts = {}
    for block in originals:
        entries = [(key, _flat(text)) for span in block["original"] for key, text in span.items()]
        conflicts.update((key, note) for key, note in _checkbox_conflicts(question, facts, entries)
                         if key in proof_keys)
        for key, excerpt in entries:
            if key in proof_keys and (note := _outside_named_types(question, facts, excerpt)):
                conflicts[key] = note
    return conflicts
