import re
import unicodedata

CJK_RANGES = ((0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF))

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

ARTICLE_PATTERN = re.compile(r"第[一二三四五六七八九十百零0-9]+[条章节]")
DECIMAL_PATTERN = re.compile(r"[0-9]+(?:\.[0-9]+)+")
ARTICLE_PARTS = re.compile(r"^(第)([一二三四五六七八九十百零0-9]+)([条章节])$")


def is_ascii_letter_digit(char: str) -> bool:
    return char.isascii() and char.isalnum()


def is_cjk(char: str) -> bool:
    code = ord(char)
    return any(start <= code <= end for start, end in CJK_RANGES)


def normalize_unicode_digits(text: str) -> str:
    result = []
    for char in text:
        if unicodedata.category(char) == "Nd":
            value = unicodedata.digit(char)
            if 0 <= value <= 9:
                result.append(str(value))
                continue
        result.append(char)
    return "".join(result)


def chinese_number_body_to_ascii(body: str) -> str:
    if not any(char in "十百" for char in body):
        digits = []
        for char in body:
            if char in CN_DIGITS:
                digits.append(str(CN_DIGITS[char]))
            elif char.isascii() and char.isdigit():
                digits.append(char)
            else:
                raise ValueError(f"not a decimal digit: {char!r}")
        return "".join(digits).lstrip("0") or "0"

    total = 0
    current = 0
    for char in body:
        if char in CN_DIGITS:
            current = CN_DIGITS[char]
        elif char.isascii() and char.isdigit():
            current = int(char)
        elif char == "十":
            total += (current if current else 1) * 10
            current = 0
        elif char == "百":
            total += (current if current else 1) * 100
            current = 0
        else:
            raise ValueError(f"not a numeral character: {char!r}")
    total += current
    return str(total)


def canonical_article_token(raw: str) -> str:
    match = ARTICLE_PARTS.match(raw)
    if not match:
        raise ValueError(f"not an article/chapter token: {raw!r}")
    prefix, body, suffix = match.groups()
    return prefix + chinese_number_body_to_ascii(body) + suffix


def tokenize_base(text: str) -> list[str]:
    tokens = []
    ascii_run = []
    previous_cjk = ""
    has_previous_cjk = False

    def flush_ascii() -> None:
        nonlocal ascii_run
        if ascii_run:
            tokens.append("".join(ascii_run).lower())
            ascii_run = []

    for char in text:
        if is_ascii_letter_digit(char):
            has_previous_cjk = False
            ascii_run.append(char)
            continue
        if is_cjk(char):
            flush_ascii()
            tokens.append(char)
            if has_previous_cjk:
                tokens.append(previous_cjk + char)
            previous_cjk = char
            has_previous_cjk = True
            continue
        flush_ascii()
        has_previous_cjk = False
    flush_ascii()
    return tokens


def extract_protected_tokens(text: str) -> list[str]:
    normalized = normalize_unicode_digits(text)
    matches = []
    for match in ARTICLE_PATTERN.finditer(normalized):
        matches.append((match.start(), match.end(), canonical_article_token(match.group(0))))
    for match in DECIMAL_PATTERN.finditer(normalized):
        matches.append((match.start(), match.end(), match.group(0)))
    matches.sort(key=lambda item: (item[0], item[1], item[2]))
    return [token for _, _, token in matches]


def tokenize(text: str) -> list[str]:
    return tokenize_base(text) + extract_protected_tokens(text)


def tokenize_to_fts_column(text: str) -> str:
    return " ".join(tokenize(text))