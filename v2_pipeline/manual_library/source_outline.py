"""Recover navigation from PDF bookmarks or the publication's printed contents."""
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
import re
import unicodedata

import pymupdf


_CONTENTS = re.compile(r"^(?:目\s*[录錄次]|(?:table of )?contents)$", re.I)
_VOLUME = re.compile(r"^([A-Z])\s+([^\d.].{1,55})$")
_CHAPTER = re.compile(r"^(?:第\s*[0-9一二三四五六七八九十百]+\s*章|chapter\s+\d+)\s*(.*)$", re.I)
_NUMBERED_TITLE = re.compile(r"^(\d+(?:\.\d+)*)(?:\s+|[.、]\s*)(?![\d.])\S")
_PAGE = re.compile(r"^(?:([A-Z])\s*[-–]\s*)?([0-9]{1,4}|[ivxlcdm]{1,9})$")
_ENTRY = re.compile(r"^(.+?)\s*(?:\.{3,}|…{2,}|·{4,})\s*([A-Z]?\s*[-–]?\s*(?:\d{1,4}|[ivxlcdm]{1,9}))$")


def _point(text, current=""):
    match = _PAGE.fullmatch(text.strip())
    if not match:
        return None
    prefix, word = match.groups()
    if word.isdigit():
        return prefix or current, int(word)
    digits = dict(i=1, v=5, x=10, l=50, c=100, d=500, m=1000)
    pairs = [digits[c] for c in word] + [0]
    return "roman", sum(a if a >= b else -a for a, b in zip(pairs, pairs[1:]))


def _printed_pages(document):
    offsets = defaultdict(Counter)
    for page in document:
        rect = page.rect
        height = rect.height * 0.10
        regions = (pymupdf.Rect(rect.x0, rect.y0, rect.x1, rect.y0 + height),
                   pymupdf.Rect(rect.x0, rect.y1 - height, rect.x1, rect.y1))
        labels = {point for box in regions for line in page.get_text(clip=box).splitlines()
                  if (point := _point(line)) and point[1] > 0}
        for prefix, printed in labels:
            offsets[prefix][page.number + 1 - printed] += 1
    result = {}
    for prefix, counts in offsets.items():
        best, *alternatives = counts.most_common(2)
        offset, count = best
        if count >= 2 and (not alternatives or count > alternatives[0][1]):
            result[prefix] = offset
    return result


def _contents_lines(document):
    found = []
    for page in document[:min(len(document), 20)]:
        lines = []
        has_title = False
        title_limit = page.rect.y0 + page.rect.height / 4
        for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
            for line in block["lines"]:
                title = "".join(span["text"] for span in line["spans"]).strip()
                if title:
                    left, top, _, _ = line["bbox"]
                    lines.append((title, round(left)))
                    # The PDF can draw its heading after all the directory entries.
                    has_title |= top <= title_limit and bool(_CONTENTS.fullmatch(title))
        entries = sum(bool(_ENTRY.fullmatch(line)) for line, _ in lines)
        if entries >= 3 and (found or has_title or any(_CONTENTS.fullmatch(line) for line, _ in lines[:12])):
            found.extend(lines)
        elif found:
            break
    return found


def _contents_pages(document):
    """Mark a page as navigation when all body lines after its title are contents rows."""
    contents = set()
    for page in document[:min(len(document), 20)]:
        spans = []
        for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
            for line in block["lines"]:
                if tuple(line["dir"]) != (1, 0):
                    continue
                for span in line["spans"]:
                    left, top = span["origin"]
                    spans.append((top, left, span["text"]))
        baselines = []
        for top, left, text in sorted(spans):
            # Leaders and page numbers can use different fonts on the same visual line.
            if not baselines or top - baselines[-1][0] > 2.5:
                baselines.append((top, []))
            baselines[-1][1].append((left, text))
        rows = [(y, unicodedata.normalize("NFKC", " ".join(s for _, s in sorted(parts))).strip())
                for y, parts in baselines]
        title = next((y for y, text in rows[:12] if _CONTENTS.fullmatch(text)), None)
        if title is None:
            continue
        body = [text for y, text in rows if y > title and text and not _point(text.lower())]
        if len(body) >= 3 and all(_ENTRY.fullmatch(text) or _ENTRY.fullmatch(text.lower()) for text in body):
            contents.add(page.number + 1)
    return frozenset(contents)


def _printed_depths(lines):
    entries = [(match[1], left) for text, left in lines if (match := _ENTRY.fullmatch(text))]
    stops, depths = [], {}
    for left in sorted({left for _, left in entries}):
        if not stops or left - stops[-1] >= 6:
            stops.append(left)
        depths[left] = len(stops)
    chapter_depths = {depths[left] for title, left in entries if _CHAPTER.fullmatch(title)}
    # Repeated chapter styling at distinct indents indicates nesting.
    # Large gaps can be separate columns rather than indentation.
    if len(chapter_depths) < 2 or any(b - a > 36 for a, b in zip(stops, stops[1:])):
        return {}
    return depths


def _wrapped_entry(lines, index, title, document, physical):
    """Restore a wrapped contents entry only if the destination prints it in full."""
    parts = [title]
    for previous, left in reversed(lines[max(0, index - 2):index]):
        if (left != lines[index][1] or _ENTRY.fullmatch(previous) or _point(previous)
                or _CONTENTS.fullmatch(previous) or _CHAPTER.match(previous)):
            break
        parts.insert(0, previous)
    if len(parts) == 1:
        return title
    body = ["".join(line.split()) for line in document[physical - 1].get_text().splitlines() if line.strip()]
    # Wrapping can differ between the printed contents and the body heading.
    for start in range(len(parts) - 1):
        candidate = " ".join(parts[start:])
        key = "".join(candidate.split())
        matches = sum("".join(body[i:j]) == key for i in range(len(body))
                      for j in range(i + 1, min(i + 4, len(body)) + 1))
        if matches == 1:
            return candidate
    return title


def _printed_outline(document, offsets):
    lines = _contents_lines(document)
    if not lines:
        return []
    if not offsets:
        return []
    indents = _printed_depths(lines)
    rows, volume, depth = [], "", 1
    numbered = not indents and not any(_CHAPTER.match(line) or _VOLUME.match(line) for line, _ in lines)
    numbering = []
    last = 0
    for i, (line, left) in enumerate(lines):
        if (vol := _VOLUME.fullmatch(line)) and vol[1] in offsets:
            physical = offsets[vol[1]] + 1
            if last <= physical <= len(document):
                volume, depth = vol[1], 2
                rows.append((1, line, physical))
                last = physical
            continue
        entry = _ENTRY.fullmatch(line)
        chapter = _CHAPTER.fullmatch(entry[1] if entry else line)
        if chapter and not entry:
            if chapter[1]:
                title, next_line = line, i + 1
            elif i + 1 < len(lines):
                title, next_line = line + " " + lines[i + 1][0], i + 2
            else:
                continue
            number = _point(lines[next_line][0], volume) if next_line < len(lines) else None
            level = 2 if volume else 1
            depth = level + 1
        elif entry:
            title, number, level = entry[1], _point(entry[2], volume), depth
            if chapter:
                level = 2 if volume else 1
                depth = level + 1
        else:
            continue
        if number and number[0] in offsets:
            physical = offsets[number[0]] + number[1]
            if last <= physical <= len(document):
                if entry and not chapter:
                    title = _wrapped_entry(lines, i, title, document, physical)
                if left in indents:
                    level = indents[left] + bool(volume)
                elif numbered and (code := _NUMBERED_TITLE.match(title)):
                    chapter_id = code[1]
                    while numbering and not chapter_id.startswith(numbering[-1][0] + "."):
                        numbering.pop()
                    level = numbering[-1][1] + 1 if numbering else 1
                    numbering.append((chapter_id, level))
                elif numbered:
                    numbering.clear()
                rows.append((level, title, physical))
                last = physical
    return rows if len(rows) >= 4 else []


def _printed_openers(document, offsets):
    by_title = defaultdict(list)
    for page in document:
        number = page.number + 1
        top = page.rect
        top.y1 = top.y0 + top.height / 4
        for line in page.get_text(clip=top, sort=True).splitlines():
            title = unicodedata.normalize("NFKC", line).strip()
            folio = _point(title.casefold())
            if not title or (folio and folio[0] in offsets and offsets[folio[0]] + folio[1] == number):
                continue
            by_title["".join(title.split())].append(number)
            break
    return {pages[0]: title for title, pages in by_title.items() if len(pages) == 1}


def _merge_printed_roots(document, bookmarks, printed, contents):
    """Keep bookmark detail within the independently verified chapters of a flat printed contents."""
    if len(printed) < 4 or any(level != 1 for level, _, _ in printed):
        return bookmarks

    def key(text):
        return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())

    names = {key(title): title for _, title, _ in printed}
    if len(names) != len(printed):
        return bookmarks
    bookmark_points = {(key(title), page) for _, title, page in bookmarks}
    if all((key(title), page) in bookmark_points for _, title, page in printed):
        return bookmarks

    locations = defaultdict(list)
    for page in document:
        number = page.number + 1
        if number in contents:
            continue
        top = page.rect
        top.y1 = top.y0 + top.height / 3
        lines = [name for line in page.get_text(clip=top, sort=True).splitlines() if (name := key(line))]
        joined = set(lines) | {a + b for a, b in zip(lines, lines[1:])}
        for name in names.keys() & joined:
            locations[name].append(number)
    if any(len(locations[name]) != 1 for name in names):
        return bookmarks
    pages = [locations[name][0] for name in names]
    if pages != sorted(set(pages)) or all((name, page) in bookmark_points for name, page in zip(names, pages)):
        return bookmarks

    # Printed page numbers can be stale in a compiled publication. The body titles establish the boundaries.
    starts = dict(zip(pages, names))
    roots = [(1, names[name], page) for page, name in starts.items()]
    details = [(level + 1 if page >= pages[0] else level, title, page) for level, title, page in bookmarks
               if key(title) != starts.get(page)]
    return sorted([*roots, *details], key=lambda item: item[2])


@lru_cache(maxsize=16)
def _pdf_structure(filename: str):
    if Path(filename).suffix.lower() != ".pdf":
        return (), {}, frozenset(), {}
    try:
        with pymupdf.open(filename) as document:
            offsets = _printed_pages(document)
            bookmarks = document.get_toc()
            printed = _printed_outline(document, offsets)
            contents = _contents_pages(document)
            headings = _merge_printed_roots(document, bookmarks, printed, contents) if bookmarks else printed
            openers = _printed_openers(document, offsets) if headings and not bookmarks else {}
            total_pages = len(document)
    except (OSError, pymupdf.FileDataError):
        return (), {}, frozenset(), {}
    stack, result = [], []
    for level, title, page in headings:
        title = " ".join(title.split())
        if not title or not 1 <= page <= total_pages:
            continue
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        result.append((" / ".join(name for _, name in stack), title, page))
    return tuple(result), offsets, contents, openers


def pdf_navigation(filename: str):
    """Read headings and verified printed-page offsets from the original PDF."""
    headings, offsets, _, _ = _pdf_structure(filename)
    return headings, offsets


def pdf_contents_pages(filename: str):
    return _pdf_structure(filename)[2]


def pdf_contents_openers(filename: str):
    """Unique first text lines in PDFs whose navigation comes from printed contents."""
    return _pdf_structure(filename)[3]
