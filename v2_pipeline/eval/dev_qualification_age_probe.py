"""DEV-only qualification-age branch: category definition -> age rule.

All matching is local, deterministic, and synthetic-testable. No corpus IDs,
questions, frozen artifacts, or models are embedded here.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

PARTIAL = "PARTIAL"
UNHANDLED = "UNHANDLED"
COMPLETE = "COMPLETE"

CODE_RE = re.compile(r"^[A-Z]+[0-9]{1,2}$")
CODE_LINE_RE = re.compile(r"(?P<code>[A-Z]+[0-9]{1,2})类[：:]")
BASE_AGE_RE = re.compile(
    r"年龄(?:在|为)?(?P<min>[0-9]{1,3})(?:周岁)?(?:至|到|—|-|~|～)(?P<max>[0-9]{1,3})周岁"
)
EXCEPTION_AGE_RE = re.compile(
    r"申请(?P<code>[A-Z]+[0-9]{1,2})类(?P<subject>[\u3400-\u9fff]{0,12}资格)的"
    r"年龄上限(?:可以|可)(?:延长|放宽)(?:至|到)"
    r"(?P<upper>[0-9]{1,3})周岁"
)
AGE_FIELD_SPLIT_RE = re.compile(r"[；;。]")
FIELD_PREFIX_RE = re.compile(
    r"^(?:第[0-9一二三四五六七八九十百]+条)?"
    r"(?:[（(][0-9一二三四五六七八九十百]+[）)])?"
    r"(?:[0-9一二三四五六七八九十]+[、.．])?"
)
AGE_OTHER_RE = re.compile(r"年龄|周岁|[0-9零一二三四五六七八九十百]岁")
DEFAULT_NEGATION = [
    "不得", "未", "禁止", "除外", "不含", "并非", "不是", "不包括", "取消", "免除", "不予",
]


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text or ""))


def _string_list(value, name: str, allow_empty: bool = False) -> list[str]:
    if not isinstance(value, list) or (not value and not allow_empty):
        raise ValueError("%s must be a non-empty list of strings" % name)
    result = []
    for item in value:
        if not isinstance(item, str) or not _norm(item):
            raise ValueError("%s contains an empty/non-string term" % name)
        result.append(_norm(item))
    return result


def _groups(value, name: str) -> list[list[str]]:
    if not isinstance(value, list) or not value:
        raise ValueError("%s must be a non-empty list of OR-groups" % name)
    result = []
    for group in value:
        if not isinstance(group, list) or not group:
            raise ValueError("%s contains an empty OR-group" % name)
        terms = []
        for item in group:
            if not isinstance(item, str) or not _norm(item):
                raise ValueError("%s contains an empty term" % name)
            terms.append(_norm(item))
        result.append(terms)
    return result


def _validate_profile(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("each profile must be an object")
    profile = {
        "intent_any": _string_list(raw.get("intent_any"), "intent_any"),
        "premise_all": _string_list(raw.get("premise_all"), "premise_all"),
        "scope_required": _groups(raw.get("scope_required"), "scope_required"),
        "scope_excluded": _string_list(raw.get("scope_excluded", []), "scope_excluded", allow_empty=True),
        "rule_all": _string_list(raw.get("rule_all"), "rule_all"),
        "rule_query_terms": _string_list(raw.get("rule_query_terms"), "rule_query_terms"),
    }
    if "negation_any" in raw:
        profile["negation_any"] = _string_list(raw["negation_any"], "negation_any", allow_empty=True)
    categories = raw.get("categories")
    if not isinstance(categories, list) or not categories:
        raise ValueError("categories must be a non-empty list")
    seen = set()
    normalized_categories = []
    for category in categories:
        if not isinstance(category, dict):
            raise ValueError("each category must be an object")
        code = category.get("code")
        if not isinstance(code, str) or CODE_RE.fullmatch(code) is None:
            raise ValueError("category code must be uppercase letters plus 1-2 digits")
        if code in seen:
            raise ValueError("duplicate category code: %s" % code)
        seen.add(code)
        normalized_categories.append(
            {
                "code": code,
                "evidence_all": _string_list(category.get("evidence_all"), "evidence_all"),
                "required_any_groups": _groups(
                    category.get("required_any_groups"), "required_any_groups"
                ),
                "excluded_any": _string_list(
                    category.get("excluded_any", []), "excluded_any", allow_empty=True
                ),
            }
        )
    profile["categories"] = normalized_categories
    if "source" in raw:
        source = raw["source"]
        if not isinstance(source, dict):
            raise ValueError("source must be an object with doc_id and version_id")
        doc_id = source.get("doc_id")
        version_id = source.get("version_id")
        if not isinstance(doc_id, str) or not _norm(doc_id):
            raise ValueError("source.doc_id must be a non-empty string")
        if not isinstance(version_id, str) or not _norm(version_id):
            raise ValueError("source.version_id must be a non-empty string")
        profile["source"] = {"doc_id": _norm(doc_id), "version_id": _norm(version_id)}
    return profile


def load_qualification_profiles(path) -> list[dict]:
    """Load and validate a profiles JSON object. Raises ValueError on invalid input."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("profiles"), list):
        raise ValueError("profile file must be an object with a profiles array")
    return [_validate_profile(profile) for profile in data["profiles"]]


def _match_any(terms: list[str], text: str) -> bool:
    return any(term in text for term in terms)


def _match_groups(groups: list[list[str]], text: str) -> bool:
    return all(any(term in text for term in group) for group in groups)


def _parse_code_segments(text: str) -> tuple[dict[str, str], bool]:
    normalized = _norm(text)
    matches = list(CODE_LINE_RE.finditer(normalized))
    segments = {}
    conflict = False
    for index, match in enumerate(matches):
        code = match["code"]
        end = matches[index + 1].start() if index + 1 < len(matches) else len(normalized)
        segment = normalized[match.start():end]
        if code in segments:
            conflict = True
            continue
        segments[code] = segment
    return segments, conflict


def _field_body(field: str) -> str:
    normalized = _norm(field)
    prefix = FIELD_PREFIX_RE.match(normalized)
    return normalized[prefix.end():] if prefix else normalized


def _parse_age_rule(text: str, profile: dict) -> dict:
    fields = [field for field in AGE_FIELD_SPLIT_RE.split(text) if _norm(field)]
    headers = sorted((term for term in profile["rule_all"] if term.endswith(":")), key=len, reverse=True)
    age_fields = []
    for index, field in enumerate(fields):
        body = _field_body(field)
        for header in headers:
            if body.startswith(header):
                body = _field_body(body.removeprefix(header))
                break
        bases = list(BASE_AGE_RE.finditer(body))
        if bases:
            age_fields.append((index, field, body, bases))
    if not age_fields:
        return {"error": "age_rule_unresolved"}
    if len(age_fields) > 1:
        return {"error": "multiple_age_ranges"}
    index, field, body, bases = age_fields[0]
    if len(bases) > 1:
        return {"error": "multiple_age_ranges"}
    base = bases[0]
    age_min = int(base["min"])
    age_max = int(base["max"])
    if not (0 < age_min < age_max <= 100):
        return {"error": "age_range_out_of_range"}
    exceptions = {}
    spans = [(base.start(), base.end())]
    for match in EXCEPTION_AGE_RE.finditer(body):
        if match["subject"] not in profile["rule_query_terms"]:
            return {"error": "unrecognized_age_condition"}
        code = match["code"]
        upper = int(match["upper"])
        if not (age_max < upper <= 100):
            return {"error": "exception_out_of_range"}
        if code in exceptions:
            return {"error": "exception_conflict"}
        exceptions[code] = upper
        spans.append((match.start(), match.end()))
    mask = [False] * len(body)
    for begin, end in spans:
        for position in range(max(0, begin), min(len(mask), end)):
            mask[position] = True
    leftover = "".join(char for position, char in enumerate(body) if not mask[position])
    leftover = re.sub(r"[\s，,。；;：:、（）()\[\]【】]", "", leftover)
    if leftover:
        return {"error": "unrecognized_age_condition"}
    for other_index, other_field in enumerate(fields):
        if other_index == index:
            continue
        other_body = _field_body(other_field)
        if AGE_OTHER_RE.search(other_body):
            return {"error": "additional_age_field"}
    return {
        "age_min": age_min,
        "age_max": age_max,
        "exceptions": exceptions,
        "quote": field,
    }


def _result(status: str, reason: str, **values) -> dict:
    result = {
        "status": status,
        "reason": reason,
        "bridge": values.pop("bridge", ""),
        "bridge_query": values.pop("bridge_query", ""),
        "premise": values.pop("premise", None),
        "rule": values.pop("rule", None),
        "answer": values.pop("answer", ""),
        "outside_first_hop": values.pop("outside_first_hop", False),
        "age_min": values.pop("age_min", None),
        "age_max": values.pop("age_max", None),
        "exception_applied": values.pop("exception_applied", False),
    }
    result.update(values)
    return result


def predict_qualification_age(question: str, retriever, hop1: list[dict], profiles: list[dict]) -> dict:
    """Resolve a qualification category, then its same-version age rule."""
    if isinstance(profiles, dict):
        profiles = profiles.get("profiles", [])
    if not isinstance(profiles, list) or not profiles:
        return _result(UNHANDLED, "no_profiles")
    normalized_question = _norm(question)
    all_codes = {category["code"] for profile in profiles for category in profile["categories"]}
    if any(code in normalized_question for code in all_codes):
        return _result(UNHANDLED, "already_named_category")

    intent_profiles = [
        profile for profile in profiles if _match_any(profile["intent_any"], normalized_question)
    ]
    if not intent_profiles:
        return _result(UNHANDLED, "outside_qualification_intent")

    bundle = retriever.bundle
    profile_definitions = []
    for profile in intent_profiles:
        definitions = []
        seen = set()
        source = profile.get("source")
        for row in hop1[:4]:
            article_id = row["article_id"]
            if article_id in seen:
                continue
            seen.add(article_id)
            clause = bundle.clause(article_id)
            if source is not None and (
                _norm(clause.get("doc_id", "")) != source["doc_id"]
                or _norm(clause.get("version_id", "")) != source["version_id"]
            ):
                continue
            if all(term in _norm(clause["text"]) for term in profile["premise_all"]):
                definitions.append(clause)
        if definitions:
            profile_definitions.append((profile, definitions))
    if not profile_definitions:
        return _result(UNHANDLED, "definition_unresolved")
    if any(len(definitions) > 1 for _, definitions in profile_definitions):
        return _result(PARTIAL, "definition_ambiguous")
    if len(profile_definitions) > 1:
        return _result(PARTIAL, "profile_ambiguous")
    profile, definitions = profile_definitions[0]
    definition = definitions[0]
    if _match_any(profile["scope_excluded"], normalized_question):
        return _result(PARTIAL, "scope_excluded")
    negation_terms = profile.get("negation_any", DEFAULT_NEGATION)
    if _match_any(negation_terms, normalized_question):
        return _result(PARTIAL, "negation_in_question")
    if not _match_groups(profile["scope_required"], normalized_question):
        return _result(PARTIAL, "scope_missing")
    segments, conflict = _parse_code_segments(definition["text"])
    if conflict:
        return _result(PARTIAL, "definition_conflict")

    matched = []
    evidence_missing = []
    excluded_categories = []
    for category in profile["categories"]:
        if not _match_groups(category["required_any_groups"], normalized_question):
            continue
        if _match_any(category["excluded_any"], normalized_question):
            excluded_categories.append(category["code"])
            continue
        segment = segments.get(category["code"])
        if segment is None or not all(term in segment for term in category["evidence_all"]):
            evidence_missing.append(category["code"])
            continue
        matched.append((category, segment))
    if len(matched) > 1:
        return _result(PARTIAL, "category_ambiguous")
    if not matched:
        if evidence_missing:
            return _result(PARTIAL, "category_evidence_missing")
        if excluded_categories:
            return _result(PARTIAL, "category_excluded")
        return _result(PARTIAL, "category_unresolved")

    category, segment = matched[0]
    code = category["code"]
    premise = {"article_id": definition["article_id"], "quote": definition["text"]}
    bridge_query = " ".join([code, *profile["rule_query_terms"]])
    search = retriever.ranking_bm25(bridge_query, top_k=12)
    candidates = {}
    for row in search:
        article_id = row["article_id"]
        if article_id == definition["article_id"]:
            continue
        clause = bundle.clause(article_id)
        if (clause["doc_id"], clause["version_id"]) != (
            definition["doc_id"], definition["version_id"]
        ):
            continue
        text = _norm(clause["text"])
        if not all(term in text for term in profile["rule_all"]):
            continue
        candidates.setdefault(article_id, (clause, row))
    diagnostics = {
        "bridge": code,
        "bridge_query": bridge_query,
        "premise": premise,
        "second_search_top12": [row["article_id"] for row in search],
    }
    if not candidates:
        return _result(PARTIAL, "same_version_rule_unresolved", **diagnostics)
    if len(candidates) > 1:
        return _result(PARTIAL, "rule_ambiguous", **diagnostics)

    rule_clause, rule_row = next(iter(candidates.values()))
    age = _parse_age_rule(rule_clause["text"], profile)
    if "error" in age:
        return _result(PARTIAL, age["error"], **diagnostics)
    age_min = age["age_min"]
    age_max = age["age_max"]
    exception_applied = False
    if code in age["exceptions"]:
        age_max = age["exceptions"][code]
        exception_applied = True
    answer = "%d周岁至%d周岁" % (age_min, age_max)
    if exception_applied:
        answer += "（%s类上限例外）" % code
    rule = {
        "article_id": rule_clause["article_id"],
        "quote": age["quote"],
        "rank": rule_row.get("rank"),
    }
    return _result(
        COMPLETE,
        "",
        **diagnostics,
        rule=rule,
        answer=answer,
        outside_first_hop=rule_clause["article_id"] not in {
            row["article_id"] for row in hop1
        },
        age_min=age_min,
        age_max=age_max,
        exception_applied=exception_applied,
        age_exceptions=age["exceptions"],
    )
