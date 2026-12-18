import re

from .token_flow import ARTICLE_PATTERN, canonical_article_token, normalize_unicode_digits

LEADING_ARTICLE_LABEL = re.compile(r"^\s*第[一二三四五六七八九十百零0-9]+[条章节][\s\u3000\xa0]*")


def quote_fts_phrase(term: str) -> str:
    return '"' + term.replace('"', '""') + '"'


def build_match_expression(terms) -> str:
    quoted = [quote_fts_phrase(term) for term in terms if term]
    return " ".join(quoted)


def strip_leading_article_label(text: str) -> str:
    return LEADING_ARTICLE_LABEL.sub("", text, count=1)


def extract_article_references(text: str) -> list[str]:
    normalized = normalize_unicode_digits(text)
    references = []
    seen = set()
    for match in ARTICLE_PATTERN.finditer(normalized):
        token = canonical_article_token(match.group(0))
        if token.endswith("条") and token not in seen:
            references.append(token)
            seen.add(token)
    return references


def canonical_article_label(label: str) -> str:
    normalized = normalize_unicode_digits(label.strip())
    match = ARTICLE_PATTERN.fullmatch(normalized)
    if not match:
        raise ValueError(f"not an article label: {label!r}")
    return canonical_article_token(match.group(0))