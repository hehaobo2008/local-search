"""Read explicit table boundaries without paraphrasing any cell."""
from __future__ import annotations

import re
import unicodedata


_SEPARATOR = re.compile(r":?-{3,}:?")
_PIPE = re.compile(r"(?<!\\)\|")


def value_key(text):
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def cells(line):
    """Parse a physical pipe row. The answer citation still uses the original line."""
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith(r"\|"):
        line = line[:-1]
    fields = [part.strip() for part in _PIPE.split(line)]
    return fields if 2 <= len(fields) <= 16 else []


def markdown_table(lines, index, max_chars):
    """Return a header and complete rows for a supported Markdown table."""
    if index + 2 >= len(lines):
        return []
    header, delimiter = (cells(lines[i].text) for i in (index, index + 1))
    if (not header or len(header) != len(delimiter) or not all(_SEPARATOR.fullmatch(x) for x in delimiter)
            or any(not x for x in header) or len(set(map(value_key, header))) != len(header)
            or len(lines[index].text) > max_chars):
        return []
    rows = []
    for line in lines[index + 2:]:
        if not line.text.strip() or "|" not in line.text:
            break
        fields = cells(line.text)
        if len(fields) != len(header) or len(line.text) > max_chars:
            return []
        rows.append((line, fields))
    if not rows:
        return []
    table = {"id": f"md:{lines[index].n}", "columns": header}
    return [(lines[index], table), *((line, {**table, "cells": fields}) for line, fields in rows)]
