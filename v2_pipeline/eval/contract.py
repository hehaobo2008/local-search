"""共享冻结契约：分词、BM25、RRF、哈希与答案组结构校验。

分词规则严格按 contracts/corpus_schema.sql 第 51-70 行：
  * 连续 ASCII 字母/数字整体小写；
  * 中文逐字发出单字，并在同一 CJK 连续段内发出相邻双字 Bigram；
  * 其他字符作为分隔符；
  * 另按出现顺序追加条号/章节与小数的完整保护词元；
  * 保护词元匹配前将 Unicode 十进制数字映射为 ASCII 0-9。

本模块不读取 gold、不调用网络、不依赖云端 API。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from pathlib import Path

TOKENIZER_SPEC_VERSION = "sag2-eval-tokenizer-1"
BM25_K1 = 1.2
BM25_B = 0.75
RRF_K = 60
DEFAULT_TOP_K = 10
DEFAULT_POOL = 50

CN_DIGITS = {
    "零": 0,
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
CN_UNITS = {"十": 10, "百": 100}

ARTICLE_RE = re.compile(r"第([0-9一二三四五六七八九十百零]+)([条章节])")
DECIMAL_RE = re.compile(r"[0-9]+(?:\.[0-9]+)+")

_CJK_RANGES = ((0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF))


class ContractError(ValueError):
    """契约校验失败。"""


def is_cjk_char(ch: str) -> bool:
    code = ord(ch)
    return any(start <= code <= end for start, end in _CJK_RANGES)


def _is_ascii_letter_digit(ch: str) -> bool:
    return ("0" <= ch <= "9") or ("A" <= ch <= "Z") or ("a" <= ch <= "z")


def normalize_unicode_digits(text: str) -> str:
    """把 Unicode 十进制数字按数值映射为 ASCII 0-9。"""
    out = []
    for ch in text:
        if "0" <= ch <= "9":
            out.append(ch)
            continue
        try:
            value = unicodedata.decimal(ch)
        except (TypeError, ValueError):
            out.append(ch)
            continue
        out.append(str(value))
    return "".join(out)


def _char_digit_value(ch: str) -> int:
    if ch in CN_DIGITS:
        return CN_DIGITS[ch]
    if "0" <= ch <= "9":
        return int(ch)
    raise ContractError("unexpected numeral: %r" % ch)


def cn_number_to_int(token: str) -> int:
    """中文/ASCII 混合数字转十进制整数。

    契约示例：第十六条、第一六条、第０１６条 均归一为 第16条。
    含十/百时按位权转换；不含时按逐位拼接（零→0），结果无前导零。
    """
    if not token:
        raise ContractError("empty numeral")
    if any(unit in token for unit in CN_UNITS):
        total = 0
        current = 0
        for ch in token:
            if ch in CN_UNITS:
                unit = CN_UNITS[ch]
                total += (current if current else 1) * unit
                current = 0
            else:
                current = _char_digit_value(ch)
        return total + current
    value = 0
    for ch in token:
        value = value * 10 + _char_digit_value(ch)
    return value


def base_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    ascii_run: list[str] = []
    previous_cjk = ""
    has_previous_cjk = False

    def flush_ascii() -> None:
        nonlocal ascii_run
        if ascii_run:
            tokens.append("".join(ascii_run).lower())
            ascii_run = []

    for ch in text:
        if _is_ascii_letter_digit(ch):
            has_previous_cjk = False
            ascii_run.append(ch)
            continue
        if is_cjk_char(ch):
            flush_ascii()
            tokens.append(ch)
            if has_previous_cjk:
                tokens.append(previous_cjk + ch)
            previous_cjk = ch
            has_previous_cjk = True
            continue
        flush_ascii()
        has_previous_cjk = False
    flush_ascii()
    return tokens


def protected_tokens(text: str) -> list[str]:
    source = normalize_unicode_digits(text)
    matches: list[tuple[int, str]] = []
    for match in ARTICLE_RE.finditer(source):
        number = cn_number_to_int(match.group(1))
        matches.append((match.start(), "第%d%s" % (number, match.group(2))))
    for match in DECIMAL_RE.finditer(source):
        if any(start <= match.start() < start + len(token) for start, token in matches):
            continue
        matches.append((match.start(), match.group(0)))
    matches.sort(key=lambda item: item[0])
    return [token for _, token in matches]


def tokenize(text: str) -> list[str]:
    """冻结分词入口：基础词流 + 按出现顺序追加保护词元。"""
    if not isinstance(text, str):
        raise ContractError("text must be str")
    return base_tokens(text) + protected_tokens(text)


def tokenizer_fingerprint() -> dict:
    spec = {
        "version": TOKENIZER_SPEC_VERSION,
        "article_regex": ARTICLE_RE.pattern,
        "decimal_regex": DECIMAL_RE.pattern,
        "cjk_ranges": _CJK_RANGES,
        "rules": [
            "ascii_letter_digit_maximal_run_lowercased",
            "cjk_unigram_plus_adjacent_bigram",
            "protected_article_and_decimal_tokens_appended_in_order",
            "unicode_decimal_digits_mapped_to_ascii_before_protected_match",
        ],
    }
    return {"spec": spec, "spec_sha256": sha256_canonical(spec)}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path: str | Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_canonical(value) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256_text(payload)


class BM25:
    """标准 positive-IDF BM25，k1/b 冻结，tie 按 article_id 升序。"""

    def __init__(self, documents: list[dict], k1: float = BM25_K1, b: float = BM25_B):
        if not documents:
            raise ContractError("BM25 requires at least one document")
        self.k1 = k1
        self.b = b
        self.ids = [doc["article_id"] for doc in documents]
        self.texts = [doc["text"] for doc in documents]
        self.tokens = [tokenize(doc) for doc in self.texts]
        self.lengths = [len(tokens) for tokens in self.tokens]
        self.avg_length = sum(self.lengths) / len(self.lengths) if self.lengths else 0.0
        self.term_freq: list[dict[str, int]] = []
        doc_freq: dict[str, int] = {}
        for tokens in self.tokens:
            freq: dict[str, int] = {}
            for token in tokens:
                freq[token] = freq.get(token, 0) + 1
            self.term_freq.append(freq)
            for token in freq:
                doc_freq[token] = doc_freq.get(token, 0) + 1
        total = len(self.ids)
        self.idf = {
            term: math.log(1.0 + (total - df + 0.5) / (df + 0.5))
            for term, df in doc_freq.items()
        }
        self.vocabulary = set(doc_freq)
        self.doc_freq = doc_freq

    def scores(self, query_tokens: list[str]) -> list[float]:
        result = []
        for index, freq in enumerate(self.term_freq):
            length = self.lengths[index]
            norm = self.k1 * (1.0 - self.b + self.b * length / (self.avg_length or 1.0))
            score = 0.0
            for token in query_tokens:
                tf = freq.get(token, 0)
                if not tf:
                    continue
                score += self.idf.get(token, 0.0) * (tf * (self.k1 + 1.0)) / (tf + norm)
            result.append(score)
        return result

    def ranking(self, query: str, top_k: int | None = None) -> list[dict]:
        query_tokens = tokenize(query)
        scores = self.scores(query_tokens)
        order = sorted(range(len(self.ids)), key=lambda i: (-scores[i], self.ids[i]))
        if top_k is not None:
            order = order[:top_k]
        return [
            {
                "article_id": self.ids[index],
                "rank": rank,
                "score": float(scores[index]),
            }
            for rank, index in enumerate(order, start=1)
        ]

    def max_score(self, query: str) -> float:
        scores = self.scores(tokenize(query))
        return max(scores) if scores else 0.0


def rrf_fuse(rankings: list[list[str]], k: int = RRF_K, pool: int = DEFAULT_POOL) -> list[dict]:
    """RRF；rankings 为若干已按名次排序的 article_id 列表。"""
    fused: dict[str, float] = {}
    for ranking in rankings:
        for rank, article_id in enumerate(ranking[:pool], start=1):
            fused[article_id] = fused.get(article_id, 0.0) + 1.0 / (k + rank)
    order = sorted(fused, key=lambda article_id: (-fused[article_id], article_id))
    return [
        {"article_id": article_id, "rank": rank, "score": float(fused[article_id])}
        for rank, article_id in enumerate(order, start=1)
    ]


SOURCE_ID_RE = re.compile(r"^S[1-9][0-9]?$")
MODES = {"single", "group", "no_support"}
COMPLETENESS = {"COMPLETE", "PARTIAL"}
SUMMARY_STATUS = {"idle", "streaming", "done", "skipped", "error"}
ITEM_REQUIRED = [
    "source_id",
    "role_tag",
    "article_id",
    "doc_id",
    "doc_title",
    "version_id",
    "article_no",
    "snippet",
    "full_text",
]
GROUP_REQUIRED = ["group_id", "scenario_label", "completeness", "items", "summary"]


def validate_answer_group(result: dict, allowed_item_ids: set[str] | None = None) -> list[str]:
    """按 contracts/answer_group.schema.json 做结构与跨项校验，返回错误列表。"""
    errors: list[str] = []
    if not isinstance(result, dict):
        return ["result_not_object"]
    for key in ("mode", "query", "groups", "timings_ms"):
        if key not in result:
            errors.append("missing:%s" % key)
    if errors:
        return errors
    mode = result.get("mode")
    if mode not in MODES:
        errors.append("mode_invalid:%r" % (mode,))
    if not isinstance(result.get("query"), str):
        errors.append("query_not_string")
    if not isinstance(result.get("groups"), list):
        errors.append("groups_not_array")
        return errors
    if not isinstance(result.get("timings_ms"), dict):
        errors.append("timings_ms_not_object")
    groups = result["groups"]
    if mode == "no_support" and groups:
        errors.append("no_support_requires_empty_groups")
    if mode == "single":
        if len(groups) != 1:
            errors.append("single_requires_exactly_one_group")
    seen_group_ids: set[str] = set()
    for group_index, group in enumerate(groups):
        prefix = "groups[%d]" % group_index
        if not isinstance(group, dict):
            errors.append(prefix + ":not_object")
            continue
        for key in GROUP_REQUIRED:
            if key not in group:
                errors.append(prefix + ":missing:" + key)
        group_id = group.get("group_id")
        if not isinstance(group_id, str) or not group_id:
            errors.append(prefix + ":group_id_invalid")
        elif group_id in seen_group_ids:
            errors.append(prefix + ":group_id_duplicate")
        else:
            seen_group_ids.add(group_id)
        completeness = group.get("completeness")
        if completeness not in COMPLETENESS:
            errors.append(prefix + ":completeness_invalid")
        if completeness == "PARTIAL":
            note = group.get("missing_note")
            if not isinstance(note, str) or not note:
                errors.append(prefix + ":partial_requires_missing_note")
        items = group.get("items")
        if not isinstance(items, list) or not items:
            errors.append(prefix + ":items_invalid")
            continue
        if mode == "single" and len(items) > 1:
            errors.append(prefix + ":single_items_more_than_one")
        if mode == "single" and completeness != "COMPLETE":
            errors.append(prefix + ":single_requires_complete")
        source_ids: set[str] = set()
        for item_index, item in enumerate(items):
            item_prefix = "%s.items[%d]" % (prefix, item_index)
            if not isinstance(item, dict):
                errors.append(item_prefix + ":not_object")
                continue
            for key in ITEM_REQUIRED:
                if key not in item:
                    errors.append(item_prefix + ":missing:" + key)
            source_id = item.get("source_id")
            if not isinstance(source_id, str) or not SOURCE_ID_RE.match(source_id):
                errors.append(item_prefix + ":source_id_invalid")
            elif source_id in source_ids:
                errors.append(item_prefix + ":source_id_duplicate")
            else:
                source_ids.add(source_id)
            article_id = item.get("article_id")
            if allowed_item_ids is not None and article_id not in allowed_item_ids:
                errors.append(item_prefix + ":article_not_authorized:%r" % (article_id,))
            if not isinstance(item.get("snippet"), str):
                errors.append(item_prefix + ":snippet_not_string")
            if not isinstance(item.get("full_text"), str):
                errors.append(item_prefix + ":full_text_not_string")
            hop = item.get("hop")
            if hop is not None and hop not in (1, 2):
                errors.append(item_prefix + ":hop_invalid")
        summary = group.get("summary")
        if not isinstance(summary, dict):
            errors.append(prefix + ":summary_not_object")
            continue
        for key in ("status", "text", "cited_ids"):
            if key not in summary:
                errors.append(prefix + ":summary_missing:" + key)
        status = summary.get("status")
        if status not in SUMMARY_STATUS:
            errors.append(prefix + ":summary_status_invalid")
        cited = summary.get("cited_ids")
        if not isinstance(cited, list):
            errors.append(prefix + ":cited_ids_not_array")
        else:
            if len(cited) != len(set(cited)):
                errors.append(prefix + ":cited_ids_duplicate")
            for cited_id in cited:
                if not isinstance(cited_id, str) or not SOURCE_ID_RE.match(cited_id):
                    errors.append(prefix + ":cited_id_invalid")
                elif cited_id not in source_ids:
                    errors.append(prefix + ":cited_id_not_in_group:%r" % (cited_id,))
            if status == "done" and not cited:
                errors.append(prefix + ":done_requires_cited_ids")
        summary_text = summary.get("text")
        if not isinstance(summary_text, str):
            errors.append(prefix + ":summary_text_not_string")
        elif status == "done" and not re.search(r"\[S[1-9][0-9]?\]", summary_text):
            errors.append(prefix + ":done_requires_inline_citation")
    return errors


def content_terms(text: str) -> list[str]:
    """用于覆盖/隔离检查的内容词：长度>=2 的基础词元，去重保序。"""
    seen: set[str] = set()
    result: list[str] = []
    for token in base_tokens(text):
        if len(token) < 2 or token in seen:
            continue
        seen.add(token)
        result.append(token)
    return result


def char_ngrams(text: str, size: int = 3) -> set[str]:
    cleaned = re.sub(r"\s+", "", text)
    cleaned = re.sub(r"[，。！？、；：,.!?;:\"'“”‘’（）()《》\[\]【】]", "", cleaned)
    if len(cleaned) <= size:
        return {cleaned} if cleaned else set()
    return {cleaned[index:index + size] for index in range(len(cleaned) - size + 1)}


def jaccard(left: set[str], right: set[str]) -> float:
    if not left and not right:
        return 1.0
    union = left | right
    return len(left & right) / len(union) if union else 0.0