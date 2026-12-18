"""直接引用 01-builder 冻结的 tokenizer / FTS 参考实现作为金标准（只读导入）。"""
import sys

from common_paths import BUILDER

if BUILDER not in sys.path:
    sys.path.insert(0, BUILDER)

from v2_pipeline.builder.token_flow import (  # noqa: E402
    tokenize,
    tokenize_base,
    extract_protected_tokens,
    tokenize_to_fts_column,
    normalize_unicode_digits,
    canonical_article_token,
    chinese_number_body_to_ascii,
)
from v2_pipeline.builder.fts_query import (  # noqa: E402
    build_match_expression,
    quote_fts_phrase,
    extract_article_references,
    strip_leading_article_label,
    canonical_article_label,
)

__all__ = [
    "tokenize", "tokenize_base", "extract_protected_tokens", "tokenize_to_fts_column",
    "normalize_unicode_digits", "canonical_article_token", "chinese_number_body_to_ascii",
    "build_match_expression", "quote_fts_phrase", "extract_article_references",
    "strip_leading_article_label", "canonical_article_label",
]