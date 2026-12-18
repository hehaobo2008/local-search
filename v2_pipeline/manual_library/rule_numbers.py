"""Recognize compact numbered clauses and explicitly named local references."""
from dataclasses import dataclass
import re
import unicodedata

from ..builder.token_flow import chinese_number_body_to_ascii


_LABEL = re.compile(r"^\s*(?:[-–—·•∗*]\s*)?"
                    r"(?P<id>(?:[A-Z]{1,2}[ \t]*[0-9](?:[ \t]*[0-9a-z]){0,8}|"
                    r"[0-9](?:[ \t]*[0-9]){0,2}[ \t]*[a-z](?:[ \t]*[0-9a-z]){0,7})"
                    r"(?:[ \t]*\+){0,4})[ \t]*\)")
_ID = r"(?:[A-Z]{1,2}[0-9][0-9a-z]{0,8}|[0-9]{1,3}[a-z][0-9a-z]{0,7})\+{0,4}"
_REFERENCE = re.compile(r"(?:规则|条款|\b(?i:see\s+(?:rule|clause|regulation))\s+)"
                        rf"[ \t]*(?P<id>{_ID})(?![a-zA-Z0-9+])")
_NUMERAL = r"[0-9一二三四五六七八九十百零〇]+"
_DECIMAL = r"[0-9]+(?:\.[0-9]+){1,7}"
_SECTION_HEADING = re.compile(rf"^第\s*({_NUMERAL})\s*[章节]")
_NUMERIC_HEADING = re.compile(r"^([0-9]+(?:\.[0-9]+){0,7})(?:\s+(?=\S)|[.、]\s*(?=[^\s0-9.]))")
_APPENDIX_HEADING = re.compile(r"^附录\s*([A-Z])(?![A-Za-z0-9])")
_NUMBERED_REFERENCE = re.compile(rf"第(?:(?P<chapter>{_NUMERAL})章(?P<chapter_clause>{_DECIMAL})(?![\d.条款项(、,至到-])"
                                 rf"|(?P<article>{_DECIMAL})条"
                                 rf"(?:(?:第)?(?P<paragraph>{_NUMERAL})(?:[至到~](?:第)?(?P<last>{_NUMERAL}))?款)?"
                                 rf"|(?P<section>{_DECIMAL}|{_NUMERAL})[章节])"
                                 rf"|(?<![\d.])(?P<listed_clause>{_DECIMAL})\((?P<clause_item>{_NUMERAL})\)项?"
                                 r"|附录(?P<appendix>[A-Z])(?![A-Za-z0-9])")
_LOCAL_LABEL = r"本(?:标准|规范|指南|规程|规则|文件|手册|书|文|章|节)"
_NUMBERED_CUE = re.compile(rf"(?:{_LOCAL_LABEL}|参见|详见|参照|按照|依照|依据|符合|执行|见|按)$")
_DIRECTIVE = re.compile(
    rf"(?:应(?:当)?|必须|须)(?:按(?:照)?|参照|符合|依照|执行)(?:{_LOCAL_LABEL})?$"
    rf"|(?:按(?:照)?|负责|承担|适用|属于){_LOCAL_LABEL}$"
)
_JOINED_REFERENCE = re.compile(r"(?:第[0-9一二三四五六七八九十]+[款项])*(?:[、和与]|或(?:者)?|(?:以)?及)")

_ITEM_PREFIX = r"(?:中(?:的)?|的)?"
_ITEM_JOIN = r"(?:[、,]|和|及|与)"
_REFERENCE_ITEMS = re.compile(rf"{_ITEM_PREFIX}(?:"
                              rf"(?P<marked>{_NUMERAL}\)(?:{_ITEM_JOIN}{_NUMERAL}\))*)项|"
                              rf"第(?P<ordinal>{_NUMERAL}(?:{_ITEM_JOIN}{_NUMERAL})*)项)")
_UNPARSED_ITEMS = re.compile(rf"{_ITEM_PREFIX}(?:第|[(]?\s*){_NUMERAL}(?=[)、，,至到项])")
_ITEM_CONTINUATION = re.compile(rf"(?:[、,]|和|及|与|至|到)(?:第|\()?{_NUMERAL}(?=[)项])")
_CLAUSE_PART = re.compile(rf"^(?:第(?P<named>{_NUMERAL})款|(?P<number>{_NUMERAL})(?:\s+|、|\.(?![0-9.])))")
_CLAUSE_ITEM = re.compile(rf"^(?P<open>[(])?(?P<number>{_NUMERAL})[)]")


@dataclass(frozen=True)
class NumberedReference:
    kind: str
    label: str
    required: bool
    paragraph: str = ""
    last_paragraph: str = ""
    items: tuple[str, ...] = ()
    marked: bool = False
    unresolved_items: bool = False


def _ordinal(number):
    return chinese_number_body_to_ascii(number.replace("〇", "零"))


def numbered_heading(text):
    """Normalize the identifier printed at the start of a heading or rule."""
    plain = unicodedata.normalize("NFKC", text).strip()
    if match := _SECTION_HEADING.match(plain):
        return chinese_number_body_to_ascii(match[1].replace("〇", "零"))
    if match := _APPENDIX_HEADING.match(plain):
        return "附录" + match[1]
    if match := _NUMERIC_HEADING.match(plain):
        return match[1]
    return ""


def numbered_references(text):
    """Yield local section or decimal clause identifiers present in the original text."""
    plain = "".join(ch for ch in unicodedata.normalize("NFKC", text) if ch.isprintable() and not ch.isspace())
    for sentence in re.split(r"[。！？；;]", plain):
        if "《" in sentence or "》" in sentence:
            continue
        previous_end, required = None, False
        for match in _NUMBERED_REFERENCE.finditer(sentence):
            prefix = sentence[:match.start()]
            joined = previous_end is not None and _JOINED_REFERENCE.fullmatch(sentence[previous_end:match.start()])
            if not joined:
                if not _NUMBERED_CUE.search(prefix):
                    previous_end = None
                    continue
                required = bool(_DIRECTIVE.search(prefix))
            previous_end = match.end()
            if label := match["chapter_clause"]:
                chapter = _ordinal(match["chapter"])
                if label.count(".") < 2 or label.split(".", 1)[0] != chapter:
                    label = f"第{chapter}章{label}"
                yield NumberedReference("article", label, required)
            elif match["article"]:
                paragraph = _ordinal(match["paragraph"]) if match["paragraph"] else ""
                last = _ordinal(match["last"]) if match["last"] else ""
                suffix = sentence[previous_end:]
                details = _REFERENCE_ITEMS.match(suffix) if paragraph else None
                items = ()
                unresolved = False
                if details:
                    items = tuple(dict.fromkeys(_ordinal(number) for number in
                                                re.findall(_NUMERAL, details["marked"] or details["ordinal"])))
                    previous_end += details.end()
                    unresolved = bool(_ITEM_CONTINUATION.match(sentence[previous_end:]))
                elif paragraph:
                    unresolved = bool(_UNPARSED_ITEMS.match(suffix))
                yield NumberedReference("article", match["article"], required, paragraph, last,
                                        items, bool(details and details["marked"]), unresolved)
            elif label := match["listed_clause"]:
                if label.count(".") >= 2 and re.search(rf"{_LOCAL_LABEL}$", prefix):
                    item = _ordinal(match["clause_item"])
                    unresolved = bool(_ITEM_CONTINUATION.match(sentence[previous_end:]))
                    yield NumberedReference("article", label, required, items=(item,), unresolved_items=unresolved)
            elif match["appendix"]:
                yield NumberedReference("section", "附录" + match["appendix"], required)
            else:
                label = match["section"]
                yield NumberedReference("section", label if "." in label else _ordinal(label), required)


def _numbered_parts(rows, pattern, *, marked=False):
    """Slice uniquely printed siblings, keeping each sibling's continuation."""
    starts = []
    style = None
    for i, row in enumerate(rows):
        text = unicodedata.normalize("NFKC", row["text"]).lstrip()
        if not (match := pattern.match(text)):
            continue
        if pattern is _CLAUSE_ITEM:
            opened = bool(match["open"])
            if style is None:
                style = False if marked else opened
            if opened != style:
                continue
        number = _ordinal(match["number"] or match["named"])
        starts.append((i, number))
    found = {}
    for (start, number), (end, _) in zip(starts, [*starts[1:], (len(rows), "")]):
        found[number] = () if number in found else rows[start:end]
    return found


def missing_list_item(rows):
    """Find a gap in an announced, numbered list inside one complete provision."""
    if not rows or not rows[0]["text"].rstrip().endswith(("：", ":")):
        return None
    printed = _numbered_parts(rows[1:], _CLAUSE_ITEM)
    labels = sorted(int(label) for label in printed if label.isdecimal())
    for before, after in zip([0, *labels], labels):
        if after > before + 1:
            return before + 1
    return None


def resolve_numbered_parts(rows, reference):
    """Resolve a decimal article citation through any printed paragraph and items."""
    if not reference.paragraph:
        if reference.unresolved_items:
            yield reference.label + "所引各项", ()
        elif reference.items:
            printed = _numbered_parts(rows[1:], _CLAUSE_ITEM)
            for item in reference.items:
                yield f"{reference.label} 第{item}项", printed.get(item, ())
        else:
            yield reference.label, rows
        return
    label = f"{reference.label} 第{reference.paragraph}款"
    paragraphs = _numbered_parts(rows[1:], _CLAUSE_PART)
    if reference.last_paragraph:
        first, last = int(reference.paragraph), int(reference.last_paragraph)
        if reference.items or reference.unresolved_items or not 1 <= last - first + 1 <= len(rows):
            yield f"{label}至第{last}款", ()
            return
        for number in range(first, last + 1):
            yield f"{reference.label} 第{number}款", paragraphs.get(str(number), ())
        return
    if reference.unresolved_items:
        yield label + "所引各项", ()
        return
    part = paragraphs.get(reference.paragraph, ())
    if not reference.items:
        yield label, part
        return
    items = _numbered_parts(part[1:], _CLAUSE_ITEM, marked=reference.marked)
    for item in reference.items:
        yield f"{label} 第{item}项", items.get(item, ())


def compact_rule_label(text):
    """Return the printed clause identifier and the remainder on its line."""
    plain = unicodedata.normalize("NFKC", text)
    match = _LABEL.match(plain)
    return ("".join(match["id"].split()), plain[match.end():].strip()) if match else ("", "")


def compact_rule_references(text):
    for sentence in re.split(r"[。！？；;\n]", unicodedata.normalize("NFKC", text)):
        if "《" not in sentence and "》" not in sentence:
            yield from (match["id"] for match in _REFERENCE.finditer(sentence))
