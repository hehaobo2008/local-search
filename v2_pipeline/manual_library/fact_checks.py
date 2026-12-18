"""Compare explicit readings with bounds on the same measured fields."""
from collections import defaultdict
from decimal import Decimal
from operator import ge, gt, le, lt
import re
import unicodedata

from ..builder.token_flow import DECIMAL_PATTERN, chinese_number_body_to_ascii, normalize_unicode_digits


_INFIX = {
    gt: ("大于", "高于", "超过", ">"),
    ge: ("至少", "不少于", "不低于", "不小于", "大于等于", ">=", "≥"),
    lt: ("小于", "低于", "少于", "不足", "<"),
    le: ("至多", "不超过", "不高于", "不大于", "小于等于", "<=", "≤"),
}
_SUFFIX = {ge: ("及以上", "以上"), le: ("及以下", "以下", "以内")}
_METRIC_ALIASES = {
    "m": ((3, "km 千米 公里"), (0, "m 米"), (-1, "dm 分米"), (-2, "cm 厘米"), (-3, "mm 毫米")),
    "m2": ((6, "km2 平方公里 平方千米"), (4, "ha 公顷"), (0, "m2 平方米"),
           (-2, "dm2 平方分米"), (-4, "cm2 平方厘米"), (-6, "mm2 平方毫米")),
    "m3": ((0, "m3 立方米"), (-3, "dm3 立方分米 L l 升"), (-6, "cm3 立方厘米 mL ml 毫升")),
    "kg": ((3, "t 吨"), (0, "kg 千克 公斤"), (-3, "g 克"), (-6, "mg 毫克")),
    "°C": ((0, "°C 摄氏度"),),
}
_METRIC = {unit: (base, scale) for base, aliases in _METRIC_ALIASES.items()
           for scale, names in aliases for unit in names.split()}


def _alternatives(words):
    return "|".join(re.escape(word) for word in sorted(words, key=lambda word: (-len(word), word)))


_COMPARISONS = {label: compare for choices in (_INFIX, _SUFFIX)
                for compare, labels in choices.items() for label in labels}
_NAMED_UNITS = _alternatives({unit for unit in _METRIC if not unit.isascii() and unit != "°C"}
                             | {"周岁", "小时", "分钟", *"岁年月日天时分秒元度人件个辆层级"})
_HAN = r"\u3400-\u9fff"
_FIELD = rf"(?P<field>[A-Za-z{_HAN}][ A-Za-z{_HAN}]{{0,23}}?)"
_AMOUNT = (r"(?P<value>[+-]?\d{1,16}(?:\.\d{1,12})?)\s*"
           r"(?:(?P<multiplier>[万亿])\s*)?"
           rf"(?P<unit>[A-Za-z%°][A-Za-z0-9%°/]{{0,11}}|(?:个\s*)?(?:工作日|自然日)|{_NAMED_UNITS})?")
_INFIX_BOUND = rf"(?P<operator>{_alternatives(label for labels in _INFIX.values() for label in labels)})\s*{_AMOUNT}"
_SUFFIX_BOUND = rf"{_AMOUNT}\s*(?P<operator>{_alternatives(label for labels in _SUFFIX.values() for label in labels)})"
_LIMIT = re.compile(rf"{_FIELD}\s*{_INFIX_BOUND}")
_SUFFIX_LIMIT = re.compile(rf"{_FIELD}\s*{_SUFFIX_BOUND}")
_BARE_LIMIT = re.compile(_INFIX_BOUND)
_BARE_SUFFIX = re.compile(_SUFFIX_BOUND)
_READING = re.compile(rf"{_FIELD}\s*(?:等于|是|为|=)\s*{_AMOUNT}")
_JOIN = re.compile(r"\s*,?\s*(并且|且|或者|或)\s*")
_SOFT_WRAP = re.compile(rf"(?<=[{_HAN}])[ \t\r]*\n[ \t]*(?=[{_HAN}])")
_AND = {"并且", "且"}
_LOWER = {gt, ge}
_TEN_POWERS = {None: 0, "万": 4, "亿": 8}
_CHINESE_BOUND = re.compile(
    rf"(?P<operator>{_alternatives(label for labels in _INFIX.values() for label in labels)})\s*"
    rf"(?P<number>[零〇一二三四五六七八九十百]{{1,8}})(?=\s*(?:{_NAMED_UNITS}))")
_UNIT_IN_HEADER = re.compile(r"\(([^()]+)\)")
_COLUMN_REDIRECT = r"(?:采用|按照?|执行)\s*{}\s*的(?:规定值|规定|标准|限值)"
_VERSION_CODE = re.compile(
    rf"(?<![a-z0-9_.])(?:v(?={DECIMAL_PATTERN.pattern})|(?={DECIMAL_PATTERN.pattern}\.?x))"
    rf"(?P<number>{DECIMAL_PATTERN.pattern})(?P<family>\.?x)?(?![a-z0-9_]|\.[0-9])",
    re.ASCII | re.IGNORECASE,
)


def version_codes(text):
    """Read written version labels, without treating plain decimals or measurements as versions."""
    source = normalize_unicode_digits(unicodedata.normalize("NFKC", text))
    return tuple(dict.fromkeys(
        match["number"] + "x" if match["family"] else "v" + match["number"]
        for match in _VERSION_CODE.finditer(source)
    ))


def _text(value):
    text = unicodedata.normalize("NFKC", value).replace("−", "-")
    return _SOFT_WRAP.sub("", text).strip(" \t。；;，,")


def _quantity(match):
    unit = "".join((match["unit"] or "").split())
    if unit in ("个工作日", "个自然日"):
        unit = unit[1:]
    base, scale = _METRIC.get(unit, (unit, 0))
    return base, Decimal(match["value"]).scaleb(scale + _TEN_POWERS[match["multiplier"]])


def _bounds(expression):
    first_text, separator, rest = expression.partition("、")
    first_text = first_text.strip()
    first = _LIMIT.fullmatch(first_text) or _SUFFIX_LIMIT.fullmatch(first_text)
    if not first or not separator:
        return (first,) if first else ()
    tail = rest.strip()
    second = _BARE_LIMIT.fullmatch(tail) or _BARE_SUFFIX.fullmatch(tail)
    if not second or _quantity(first)[0] != _quantity(second)[0]:
        return ()
    first_is_lower = _COMPARISONS[first["operator"]] in _LOWER
    second_is_lower = _COMPARISONS[second["operator"]] in _LOWER
    return (first, second) if first_is_lower != second_is_lower else ()


def _evaluate(bounds, readings):
    field_readings = readings.get(bounds[0]["field"])
    if not field_readings:
        return ""
    if len(field_readings) != 1:
        return "unknown"
    (unit, value), = field_readings
    required = [(bound["operator"], *_quantity(bound)) for bound in bounds]
    if any(required_unit != unit for _, required_unit, _ in required):
        return "unknown"
    return "given" if all(_COMPARISONS[op](value, threshold) for op, _, threshold in required) else "ruled_out"


def numerical_state(guard, statements):
    """Resolve exact readings, retaining uncertainty when a field or comparison is ambiguous."""
    bound = re.sub(r"^(?:如果|若|当)", "", _text(guard))
    bound = re.sub(r"(?:的情况下|时)$", "", bound).strip()
    single = _bounds(bound)
    if single:
        comparisons, joins = [single], []
    else:
        terms = _JOIN.split(bound)
        if not 3 <= len(terms) <= 7:
            return ""
        comparisons = [_bounds(term) for term in terms[::2]]
        if not all(comparisons):
            return ""
        joins = terms[1::2]

    readings = defaultdict(set)
    for statement in statements:
        if reading := _READING.fullmatch(_text(statement)):
            readings[reading["field"]].add(_quantity(reading))
    states = [_evaluate(comparison, readings) for comparison in comparisons]
    if len(states) == 1 or not any(states):
        return states[0]
    conjunctions = {join in _AND for join in joins}
    if len(conjunctions) != 1:
        return "unknown"
    decisive, otherwise = ("ruled_out", "given") if joins[0] in _AND else ("given", "ruled_out")
    if decisive in states:
        return decisive
    return otherwise if all(state == otherwise for state in states) else "unknown"


def _matches_measured_field(field, header):
    field, header = ("".join(value.split()) for value in (field, header))
    if field in header:
        return True
    # Distance can be stated with 离 in the question and 距 in the heading.
    parts = re.split("[离距]", field, maxsplit=1)
    if len(parts) != 2 or any(len(part) < 2 for part in parts) or parts[0] not in header:
        return False
    return parts[1] in header.split(parts[0], 1)[1]


def table_bound_conflicts(question, header, cell):
    """Reject a disjoint printed bound only for the same explicitly stated field and unit."""
    condition = _text(cell)
    required = _LIMIT.fullmatch(condition) or _BARE_LIMIT.fullmatch(condition)
    if not required:
        return False
    unit, threshold = _quantity(required)
    if not unit:
        units = [part.strip() for part in _UNIT_IN_HEADER.findall(_text(header)) if part.strip() in _METRIC]
        if len(units) != 1:
            return False
        unit, scale = _METRIC[units[0]]
        threshold = threshold.scaleb(scale)

    normalized = _CHINESE_BOUND.sub(
        lambda m: m["operator"] + chinese_number_body_to_ascii(m["number"].replace("〇", "零")), _text(question))
    given = [bound for bound in _LIMIT.finditer(normalized)
             if _matches_measured_field(bound["field"], _text(header)) and _quantity(bound)[0] == unit]
    if len(given) != 1:
        return False
    current, = given
    actual = _quantity(current)[1]
    left, right = _COMPARISONS[current["operator"]], _COMPARISONS[required["operator"]]
    if (left in _LOWER) == (right in _LOWER):
        return False
    if right in _LOWER:
        left, right, actual, threshold = right, left, threshold, actual
    return actual > threshold or actual == threshold and (left is gt or right is lt)


def table_redirect_conflicts(answer, columns, cells, notes):
    """Check a claimed limit against the unique column explicitly named in a cited note."""
    labels = [_text(column.rsplit(" / ", 1)[-1]) for column in columns]
    targets = {i for i, name in enumerate(labels) if name and any(
        re.search(_COLUMN_REDIRECT.format(re.escape(name)), _text(note)) for note in notes)}
    if len(targets) != 1:
        return False
    target, = targets
    expected = _BARE_LIMIT.fullmatch(_text(cells[target]))
    if not expected:
        return False
    def key(bound):
        return _COMPARISONS[bound["operator"]], _quantity(bound)[1]

    alternatives = {key(bound) for i, value in enumerate(cells)
                    if i != target and (bound := _BARE_LIMIT.fullmatch(_text(value)))}
    stated = {key(bound) for bound in _BARE_LIMIT.finditer(_text(answer))}
    return key(expected) not in stated and bool(alternatives.intersection(stated))


def requested_table_value_is_blank(question, answer, columns, cells):
    """An explicitly requested empty cell cannot substantiate a complete result."""
    empty = [column for column, value in zip(columns, cells) if not value.strip()]
    if not empty:
        return False
    if any(phrase in answer for phrase in ("为空白", "该列空白", "未列出具体数值", "未给出具体数值")):
        return True
    asked = _text(question).casefold()
    for column in empty:
        label = _text(column.rsplit(" / ", 1)[-1]).lstrip("≤≥<>=").strip().casefold()
        if len(label) > 1 and re.search(rf"(?<![a-z0-9]){re.escape(label)}(?![a-z0-9])", asked):
            return True
    return False
