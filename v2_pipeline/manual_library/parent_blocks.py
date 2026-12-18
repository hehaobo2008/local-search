"""Rank small passages and retain the original article or section that contains them."""
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from itertools import chain, combinations, groupby, islice, takewhile
import math
import re
import unicodedata

from ..builder.token_flow import tokenize
from .continuations import _adjacent
from .fact_checks import version_codes
from .proof import PRINTED_NOTE
from .rule_numbers import _NUMERIC_HEADING, numbered_heading, numbered_references, resolve_numbered_parts
from .source_outline import pdf_contents_openers, pdf_contents_pages, pdf_navigation
from .sources import PAGE_NUMBER


_MARGINS = {"page_header", "page_footer", "contents", "optical"}
_REFERENCE_TOPICS = ("总则", "适用范围", "术语", "定义", "附则", "附录", "错误代码", "错误信息", "故障排除", "索引")
_FORMAL_ARTICLE = re.compile(r"^第\s*[一二三四五六七八九十百千万零〇两\d]+\s*条")
_CHAPTER_PREFIX = re.compile(r"^第\s*[一二三四五六七八九十百\d]+\s*章\s+")
_DIRECTORY_ORDINAL = re.compile(r"^\d{1,3}\s*[.、]\s*(?=[^\d.\s])")
_HEADING_NUMBER_DOT = re.compile(r"^(\d+(?:\.\d+)*)\.(?=[^\d.])")
_PRINTED_REFERENCE = re.compile(r"第\s*(?:([A-Z])\s*[-–]?\s*)?(\d{1,4})\s*页")
_ATTACHED_DECIMAL = re.compile(r"^(\d{1,3}(?:\.\d{1,3}){2,})(?=[\u3400-\u9fff])")
_SPLIT_DECIMAL = re.compile(r"[0-9]+(?:\.[0-9]+){1,7}")
_TABLE_LABEL = re.compile(r"^(?:附)?表\s*[A-Z0-9]")
_TABLE_IDENTIFIER = re.compile(r"(?<![A-Z0-9])[A-Z0-9]+(?:[._-][A-Z0-9]+)*(?![A-Z0-9]|[._-][A-Z0-9])", re.ASCII | re.I)


_REVIEW_SECTIONS = {"复习题", "练习题", "思考题", "自测题", "课后练习", "questions", "reviewquestions",
                    "lessonreview", "exercises"}
_REVIEW_ANSWER_HEADERS = {"答案", "参考答案", "answers", "answerkey"}
_QUOTED_LABEL = re.compile(r'“([^”]+)”|「([^」]+)」|"([^"]+)"')


@dataclass(frozen=True)
class ParentBlock:
    rows: tuple
    whole: bool = True
    path: str | None = None
    article_number: str = ""

    @property
    def id(self):
        return self.rows[0]["article_id"]

    @property
    def section(self):
        first = self.rows[0]
        return first["doc_key"], self.path if self.path is not None else first.get("chapter", "")

    @property
    def title(self):
        if self.article_number:
            return self.article_number
        first = self.rows[0]
        if caption := (first.get("table") or {}).get("caption"):
            return caption
        if self.path is not None and not _FORMAL_ARTICLE.match(first.get("article_no", "")):
            return self.path.rsplit(" / ", 1)[-1] or first["locator"]
        return first.get("article_no") or self.section[1] or first["locator"]


def _block_key(row):
    chapter = row.get("chapter", "")
    article = row.get("article_token") or row.get("article_no", "")
    if chapter or article:
        return chapter, article
    # A file without detected headings still has physical page boundaries.
    return "", row.get("page", -1)


def _numbered_article(row):
    return bool(_FORMAL_ARTICLE.match(row.get("article_token") or row.get("article_no", "")))


def _printed_decimal_article(row):
    label = _block_key(row)[1]
    if isinstance(label, str):
        code = unicodedata.normalize("NFKC", label)
        if "." in code and numbered_heading(row["text"]) == code:
            return code
    return ""


def _tokens(text):
    return {word for word in tokenize(text) if len(word) > 1}


def _path_prefixes(path):
    parts = path.split(" / ")
    return [" / ".join(parts[:i]) for i in range(1, len(parts) + 1)]


def _heading_key(text):
    key = "".join(ch for ch in unicodedata.normalize("NFKC", text) if ch.isprintable() and not ch.isspace())
    return _HEADING_NUMBER_DOT.sub(r"\1", key)


def _quoted_labels(text):
    return {_heading_key(part).casefold() for quoted in _QUOTED_LABEL.findall(text) for part in quoted if part}


def _outline_ranges(outline):
    bounds = {}
    for i, (path, _, page) in enumerate(outline):
        end = next((later for child, _, later in outline[i + 1:]
                    if not child.startswith(path + " / ")), None)
        bounds[path] = page, end
    return bounds


def _heading_locations(rows, layout, outline, openers):
    anchor_pages = {page for _, _, page in outline}
    by_heading = defaultdict(set)
    by_heading_body = defaultdict(set)
    lines = defaultdict(dict)
    first_on_page, last_on_page = {}, {}
    for i, row in enumerate(rows):
        page = row["page"]
        if page not in anchor_pages:
            continue
        first_on_page.setdefault(page, i)
        last_on_page[page] = i
        if row.get("kind") not in ("passage", "heading"):
            continue
        parts = row["text"].split("\n")
        by_heading[page, _heading_key(parts[0])].add(i)
        printed = unicodedata.normalize("NFKC", parts[0]).strip()
        if row.get("kind") == "heading" and (number := _NUMERIC_HEADING.match(printed)):
            by_heading_body[page, _heading_key(printed[number.end():])].add(i)
        start, end = row.get("line_start"), row.get("line_end")
        if start is None or end is None or end - start + 1 != len(parts):
            continue
        if len(row.get("pages") or (page,)) != 1:
            continue
        for offset, part in enumerate(parts):
            number = start + offset
            location = _heading_key(part), i, offset, end
            lines[page][number] = None if number in lines[page] else location

    top_labels = defaultdict(set)
    first_margin = {}
    for row in layout:
        if isinstance(row.get("line_start"), int):
            first_margin[row["page"]] = min(row["line_start"], first_margin.get(row["page"], row["line_start"]))
        if (row["page"] not in anchor_pages or row["kind"] != "page_header"
                or row["line_start"] != row["line_end"]):
            continue
        page, number = row["page"], row["line_start"]
        key = _heading_key(row["text"])
        lines[page].setdefault(number, (key, None, 0, number))
        first = first_on_page.get(page)
        if first is not None and rows[first].get("line_start") is not None and number < rows[first]["line_start"]:
            top_labels[page].add(key)

    points, after = [], -1
    for path, title, page in outline:
        title = unicodedata.normalize("NFKC", title)
        # Contents can number their entries independently of the printed headings.
        title_forms = {_heading_key(text) for text in (title, _CHAPTER_PREFIX.sub("", title),
                                                      _DIRECTORY_ORDINAL.sub("", title))}
        matches = {i for key in title_forms for i in by_heading[page, key]}
        for number, line in lines[page].items():
            if line is None or line[1] is None or not line[0]:
                continue
            key, i, offset, end = line
            stop = number
            while key not in title_forms:
                # The final dot of an ordinal is a separator only once the next
                # character is known. Preserve decimal digits across line breaks.
                prefix = key[:-1] if key.endswith(".") and _SPLIT_DECIMAL.fullmatch(key[:-1]) else key
                if not any(form.startswith(prefix) for form in title_forms):
                    break
                stop += 1
                tail = lines[page].get(stop)
                if not tail or not tail[0]:
                    break
                key = _heading_key(key + tail[0])
            if key in title_forms and (not offset or stop >= end):
                # A heading can start with a number at the end of the previous row.
                # Leave that fragment there so no earlier body text changes section.
                matches.add(i + bool(offset))
        matches = {i for i in matches if after <= i < len(rows)}
        # A PDF bookmark may omit the ordinal printed beside its title.
        if not matches and not numbered_heading(title):
            matches = {i for i in by_heading_body[page, _heading_key(title)] if i >= after}
        first = first_on_page.get(page)
        opener = _heading_key(openers.get(page, ""))
        if not matches and first is not None and first >= after:
            preceding = rows[first - 1] if first else {}
            pages = tuple(preceding.get("pages") or ())
            # A passage can end on the next page with just that page's opening title.
            end = preceding.get("line_end")
            parts = preceding.get("text", "").split("\n")
            joined_title = (preceding.get("kind") == "passage" and pages == (page - 1, page)
                            and isinstance(end, int) and 0 < end < len(parts)
                            and first_margin.get(page, end + 1) > end
                            and (end == 1 or rows[first].get("line_start") == end + 1)
                            and _heading_key("".join(parts[-end:])) in title_forms)
            if joined_title or (opener and opener in title_forms and page not in pages):
                matches.add(first)
        if len(matches) == 2:
            body, trailing = sorted(matches)
            a, b = rows[body], rows[trailing]
            # A running title can be joined to body text from the next page.
            if (tuple(a.get("pages") or (page,)) == (page,)
                    and tuple(b.get("pages") or (page,)) == (page, page + 1)
                    and trailing == last_on_page[page] and 0 < (b.get("line_end") or 0) <= 3
                    and _heading_key(a["text"].split("\n", 1)[0]) in title_forms):
                matches = {body}
        point = next(iter(matches)) if len(matches) == 1 else None
        points.append((point, path, page, not matches and bool(title_forms & top_labels[page])))
        if point is not None:
            after = point

    # Correct a misplaced bookmark only between two independently located siblings.
    # Never chain corrections, use a running header, or accept a partial title.
    labels = Counter(_heading_key(title) for _, title, _ in outline)
    for i, (left, middle, right) in enumerate(zip(points[:-2], points[1:], points[2:]), 1):
        start, stop = left[0], right[0]
        if (middle[0] is not None or middle[3] or start is None or stop is None
                or len({p[1].rpartition(" / ")[0] for p in (left, middle, right)}) != 1):
            continue
        label = _heading_key(outline[i][1])
        if not label or labels[label] != 1 or by_heading[middle[2], label]:
            continue
        positions = [j for j in range(start + 1, stop) if rows[j].get("kind") in ("heading", "passage")
                     and any(_heading_key(line) == label for line in rows[j]["text"].splitlines())]
        if (len(positions) == 1 and rows[positions[0]]["page"] != middle[2]
                and left[2] <= rows[positions[0]]["page"] <= right[2]
                and rows[positions[0]].get("kind") == "heading"
                and _heading_key(rows[positions[0]]["text"]) == label):
            point = positions[0]
            points[i] = (point, middle[1], rows[point]["page"], False)

    # A matching running heading is not sufficient. A verified first child at the
    # first body row can also close the previous section exactly at this page.
    for i, (point, path, page, at_top) in enumerate(points[:-1]):
        next_point, child, child_page, _ = points[i + 1]
        if (point is None and at_top and child.startswith(path + " / ") and page == child_page
                and next_point is not None and first_on_page[page] == next_point):
            points[i] = (next_point, path, page, at_top)
    return points


def _bounded_sections(rows, outline, layout, *, openers=None):
    points = _heading_locations(rows, layout, outline, openers or {})
    return _sections_from_points(rows, points)


def _sections_from_points(rows, points):
    result = {}
    for (start, path, _, _), (end, _, _, _) in zip(points, points[1:]):
        if start is not None and end is not None and start < end:
            region = tuple(rows[start:end])
            if not any(_numbered_article(row) for row in region):
                result[start] = (end, ParentBlock(region, path=path))
    return result


class ParentIndex:
    def __init__(self, catalog):
        self.catalog = catalog
        self.loaded = set()
        self.parents = {}
        self.sections = defaultdict(list)
        self.headers = {}
        self.titles = {}
        self.documents = {}
        self.outlines = {}
        self.page_offsets = {}
        self.pages = defaultdict(list)
        self.review_answer_pages = set()
        self.numbered_sections = {}
        self.numbered_articles = {}
        self.numbered_starts = {}
        self.continued_markers = {}

    def load(self, doc_key):
        if doc_key not in self.loaded:
            rows = self.catalog.ordered_sources(doc_key)
            layout = self.catalog.source_layout(rows[0]["article_id"]) if rows and rows[0].get("original_file") else ()
            self.load_rows(doc_key, rows, layout=layout)

    def load_rows(self, doc_key, source_rows, *, layout=()):
        self.loaded.add(doc_key)
        rows = [row for row in source_rows if row.get("kind") not in _MARGINS]
        if not rows:
            return
        original = rows[0].get("original_file")
        outline, offsets = pdf_navigation(original) if original else ((), {})
        if original:
            contents = pdf_contents_pages(original)
            rows = [row for row in rows if not contents.issuperset(row.get("pages") or [row["page"]])]
        if not rows:
            return
        self.documents[doc_key] = rows
        self.review_answer_pages.update(
            (doc_key, row["page"]) for row in layout
            if row["kind"] == "page_header" and _heading_key(row["text"]).casefold() in _REVIEW_ANSWER_HEADERS
        )
        points = _heading_locations(rows, layout, outline, pdf_contents_openers(original)) if outline else []
        physical = [(path, title, point[2]) for (path, title, _), point in zip(outline, points)]
        self.outlines[doc_key] = _outline_ranges(physical)
        self.page_offsets[doc_key] = offsets
        verified = _sections_from_points(rows, points)
        if outline:
            verified.update(self._bounded_decimal_articles(doc_key, rows, verified))
        multiple_pages = len({row.get("page", -1) for row in rows if row.get("page", -1) > 0}) > 1
        offset = 0
        defaults = {}
        def block_key(row):
            return ("", row["page"]) if outline and not _numbered_article(row) else _block_key(row)
        for _, members in groupby(rows, block_key):
            block = ParentBlock(tuple(members))
            for row in block.rows:
                defaults[offset] = block
                offset += 1
        start = 0
        while start < len(rows):
            if start in verified:
                end, block = verified[start]
            else:
                default = defaults[start]
                end = start + 1
                while end < len(rows) and end not in verified and defaults[end] is default:
                    end += 1
                region = tuple(rows[start:end])
                formal = _numbered_article(region[0])
                has_heading = any(row.get("chapter") or row.get("article_no") for row in region)
                whole = len(region) == len(default.rows) and (formal or not (outline or multiple_pages and not has_heading))
                path = self._page_path(doc_key, region[0]["page"]) if outline else None
                block = ParentBlock(region, whole=whole, path=path)
            self.sections[block.section].append(block)
            for row in block.rows:
                self.parents[row["article_id"]] = block
                self.pages[doc_key, row["page"]].append(row)
                if row.get("kind") == "table_header" and (table := row.get("table")):
                    self.headers[(doc_key, table["id"])] = row
            start = end
        self._load_captioned_tables(doc_key, rows)
        self.titles[doc_key] = rows[0]["doc_title"]
        self._load_numbered_targets(doc_key, rows)
        self._load_split_numbered_headings(doc_key, rows)

    def following_page_fragment(self, row):
        """Locate a verified sentence that continues across physical PDF pages."""
        document, page = row["doc_key"], row["page"]
        if page < 1 or tuple(row.get("pages") or (page,)) != (page,):
            return None
        current = self.pages.get((document, page))
        following = self.pages.get((document, page + 1))
        if not current or not following or current[-1]["article_id"] != row["article_id"]:
            return None
        tail = following[0]
        # Lowercase text at the first body position can continue a Latin-script sentence.
        if (tail["text"].lstrip()[:1].islower()
                and self.parents[row["article_id"]] is self.parents[tail["article_id"]]
                and _adjacent(row, tail)):
            return tail
        return None

    def following_page_note(self, row):
        """Find a printed note immediately after the cited passage, across a PDF page break."""
        page = row["page"]
        if page < 1 or row.get("kind") != "passage" or tuple(row.get("pages") or (page,)) != (page,):
            return ()
        block = self.parents[row["article_id"]]
        position = next(i for i, item in enumerate(block.rows) if item["article_id"] == row["article_id"])
        following = block.rows[position + 1:position + 4]
        if (following and following[0]["page"] == page
                and re.fullmatch(r"\d{1,4}", following[0]["text"].strip())):
            following = following[1:]  # A standalone printed page number can precede the note.
        if not following:
            return ()
        note = following[0]
        pages = tuple(note.get("pages") or (note["page"],))
        first_body_line = pages == (page + 1,) and 1 <= note.get("line_start", 0) <= 3
        crosses_page = pages == (page, page + 1)
        marker = PRINTED_NOTE.search(note["text"]) if crosses_page else PRINTED_NOTE.match(note["text"].lstrip())
        if note["kind"] != "passage" or not marker or not (crosses_page or first_body_line):
            return ()
        if len(following) > 1 and not PRINTED_NOTE.search(following[1]["text"]) and _adjacent(note, following[1]):
            return note, following[1]
        return (note,)

    def _load_captioned_tables(self, doc_key, rows):
        groups = defaultdict(list)
        for row in rows:
            if (table := row.get("table")) and table.get("caption"):
                groups[table["id"]].append(row)
        for related in groups.values():
            first = related[0]
            if first["kind"] != "table_header" or not any(row["kind"] == "table_row" for row in related):
                continue
            caption = first["table"]["caption"]
            chapter = self.parents[first["article_id"]].section[1]
            block = ParentBlock(tuple(related), path=" / ".join(filter(None, (chapter, caption))))
            self.sections[block.section].append(block)
            for row in related:
                self.parents[row["article_id"]] = block

    def _bounded_decimal_articles(self, doc_key, rows, verified):
        """Recover clauses bounded by adjacent printed numbers within the same chapter."""
        headings = []
        for i, row in enumerate(rows):
            if row.get("kind") not in ("passage", "heading"):
                continue
            label = _printed_decimal_article(row)
            if not label and (attached := _ATTACHED_DECIMAL.match(unicodedata.normalize("NFKC", row["text"]).lstrip())):
                label = attached[1]
            if label.count(".") >= 2 or (label.count(".") == 1 and row["kind"] == "heading"):
                headings.append((i, label))
        frequency = Counter(label for _, label in headings)
        occupied = {i for start, (end, _) in verified.items() for i in range(start, end)}
        recovered = {}
        for (start, first), (following, second) in zip(headings, headings[1:]):
            if first.count(".") < 2 or frequency[first] != 1:
                continue
            prefix, part = first.rsplit(".", 1)
            other_prefix, successor = second.rsplit(".", 1)
            next_clause = prefix == other_prefix and int(successor) == int(part) + 1
            section_root, section_number = prefix.rsplit(".", 1)
            next_section = (rows[following]["kind"] == "heading" and section_root == other_prefix
                            and int(successor) == int(section_number) + 1)
            if not (next_clause or next_section):
                continue
            # The next boundary must be printed in the indexed original.
            if _printed_decimal_article(rows[following]) != second or frequency[second] != 1:
                continue
            begin_page, end_page = rows[start]["page"], rows[following]["page"]
            path = self._page_path(doc_key, begin_page)
            root = path.split(" / ", 1)[0]
            if (begin_page < 1 or not path or self._page_path(doc_key, end_page) != path
                    or numbered_heading(root) != prefix.split(".", 1)[0]):
                continue
            pages = {page for row in rows[start:following] for page in row.get("pages") or (row["page"],)}
            if pages | {end_page} != set(range(begin_page, end_page + 1)):
                continue
            end = next((i for i in range(start + 1, following) if
                        _heading_key(rows[i]["text"].split("\n", 1)[0]) in {"条文说明", "条文说明:"}),
                       following)
            region = tuple(rows[start:end])
            if occupied.intersection(range(start, end)) or any(
                    row.get("kind") in ("table_header", "table_row")
                    or _TABLE_LABEL.match(unicodedata.normalize("NFKC", row["text"]).lstrip()) for row in region):
                continue
            if len(region) == 1 and region[0]["text"].rstrip().endswith(("：", ":")):
                continue
            recovered[start] = (end, ParentBlock(region, path=path, article_number=first))
        return recovered

    def _load_numbered_targets(self, doc_key, rows):
        sections = defaultdict(set)
        paths = [path for key, path in self.sections if key == doc_key]
        for path in chain(self.outlines[doc_key], *(_path_prefixes(path) for path in paths if path)):
            if number := numbered_heading(path.rsplit(" / ", 1)[-1]):
                sections[number].add(path)
        self.numbered_sections[doc_key] = {key: next(iter(paths)) for key, paths in sections.items() if len(paths) == 1}

        candidates = defaultdict(list)
        repeated = set()
        for _, group in groupby(rows, _block_key):
            article = tuple(group)
            head = article[0]
            code = _printed_decimal_article(head)
            if not code:
                continue
            if any(_printed_decimal_article(row) == code for row in article[1:]):
                repeated.add(code)
                continue
            scope = code.rsplit(".", 1)[0]
            if self._numbered_body_section(head) == scope:
                block = self.parents[head["article_id"]]
                if block.whole:
                    start = block.rows.index(head)
                    siblings = takewhile(lambda row: _printed_decimal_article(row).rsplit(".", 1)[0] != scope,
                                          block.rows[start + 1:])
                    article = (head, *siblings)
            elif head.get("kind") != "passage":
                continue
            candidates[code].append(article)
        self.numbered_articles[doc_key] = {code: matches for code, matches in candidates.items() if code not in repeated}
        for (document, _), blocks in self.sections.items():
            if document == doc_key:
                for block in blocks:
                    if block.article_number:
                        self.numbered_articles[doc_key][block.article_number] = [block.rows]

    def _numbered_body_section(self, row):
        doc, path = self.parents[row["article_id"]].section
        if path not in self.outlines[doc]:
            return ""
        root = numbered_heading(path.split(" / ", 1)[0])
        section = numbered_heading(path.rsplit(" / ", 1)[-1])
        return section if root.isdigit() and section.split(".", 1)[0] == root else ""

    def _load_split_numbered_headings(self, doc_key, rows):
        """Anchor a split heading only when the outline and adjacent printed lines agree."""
        matches = defaultdict(list)
        for preceding, body in zip(rows, rows[1:]):
            if preceding.get("kind") not in ("passage", "heading") or body.get("kind") not in ("passage", "heading"):
                continue
            page, line = preceding["page"], preceding.get("line_end")
            if (not isinstance(line, int) or page < 1 or body.get("line_start") != line + 1
                    or tuple(preceding.get("pages") or (page,)) != (page,)
                    or body["page"] != page or tuple(body.get("pages") or (page,)) != (page,)
                    or preceding.get("snapshot_id") != body.get("snapshot_id")
                    or preceding.get("version_id") != body.get("version_id")):
                continue
            previous, _, marker = preceding["text"].rstrip().rpartition("\n")
            code = unicodedata.normalize("NFKC", marker).strip()
            if not _SPLIT_DECIMAL.fullmatch(code) or (previous.strip() and previous.rstrip()[-1] not in "。！？；.!?;"):
                continue
            path = self.numbered_sections[doc_key].get(code)
            if not path or self.directory_page((doc_key, path)) != page:
                continue
            title = unicodedata.normalize("NFKC", path.rsplit(" / ", 1)[-1]).strip()
            number = _NUMERIC_HEADING.match(title)
            if number and _heading_key(body["text"]).startswith(_heading_key(title[number.end():])):
                matches[code].append((preceding, body, len(previous)))
        self.numbered_starts[doc_key] = {}
        for code, owners in matches.items():
            if len(owners) == 1:
                preceding, body, boundary = owners[0]
                self.numbered_starts[doc_key][code] = body
                self.continued_markers[preceding["article_id"]] = boundary

    def _page_path(self, doc_key, page):
        outline = self.outlines[doc_key]
        starts = [path for path, (start, _) in outline.items() if start == page]
        if len(starts) > 1:
            common = [path for path in _path_prefixes(starts[0])
                      if all(other == path or other.startswith(path + " / ") for other in starts)]
            return common[-1] if common else ""
        paths = [path for path, (start, end) in outline.items()
                 if start <= page and (end is None or page < end)]
        return paths[-1] if paths else ""

    def _paths(self):
        detected = [key for key in self.sections if key[1] and not self.outlines[key[0]]]
        outline = [(doc, path) for doc, bounds in self.outlines.items() for path in bounds]
        return list(dict.fromkeys([*outline, *detected]))

    def directory_page(self, section):
        doc, path = section
        bounds = self.outlines.get(doc, {}).get(path)
        return bounds[0] if bounds else None

    def cited_pages(self, row, text):
        doc = row["doc_key"]
        offsets = self.page_offsets[doc]
        for prefix, number in _PRINTED_REFERENCE.findall(unicodedata.normalize("NFKC", text)):
            if prefix in offsets:
                key = doc, offsets[prefix] + int(number)
                if key in self.pages and key[1] != row["page"]:
                    yield key

    def co_citation_links(self, excerpts):
        """Resolve parenthetical page pointers only among already reviewed excerpts."""
        targets, pointers = defaultdict(dict), set()
        for row, block, text in excerpts:
            doc = row["doc_key"]
            offset = self.page_offsets.get(doc, {}).get("")
            if (offset is None or not block.whole or row["kind"] != "passage"
                    or not row.get("snapshot_id") or row["page"] <= 0):
                continue
            edition = (doc, row["snapshot_id"], row["version_id"])
            targets[edition, row["page"]][block.id] = row["article_id"]
            for phrase in unicodedata.normalize("NFKC", text).split("(")[1:]:
                marker, close, _ = phrase.partition(")")
                fields = marker.casefold().split()
                if (not close or not PAGE_NUMBER.fullmatch(marker.strip()) or len(fields) != 2
                        or fields[0] != "page" or not fields[1].isdecimal() or len(fields[1]) > 6):
                    continue
                printed = int(fields[1])
                page = printed + offset
                if printed > 0 and page != row["page"] and (doc, page) in self.pages:
                    pointers.add((row["article_id"], edition, page))
        for source, edition, page in pointers:
            choices = targets[edition, page]
            if len(choices) == 1:
                yield source, next(iter(choices.values()))

    def reference_continuation(self, row, excerpt):
        """Find a clause qualifier wrapped onto the next physical line."""
        end = excerpt.rstrip()
        if not end.endswith("条") or not row["text"].rstrip().endswith(end):
            return None
        references = tuple(numbered_references(end))
        if not references:
            return None
        original = references[-1]
        if original.kind != "article" or not original.required or original.paragraph:
            return None
        end_pos = row.get("line_end")
        block = self.parents[row["article_id"]]
        if not isinstance(end_pos, int) or not block.whole:
            return None
        position = next(i for i, r in enumerate(block.rows) if r["article_id"] == row["article_id"]) + 1
        if position == len(block.rows):
            return None
        following = block.rows[position]
        if (following["page"] != row["page"] or following.get("line_start") != end_pos + 1
                or following.get("snapshot_id") != row.get("snapshot_id") or following["kind"] != "passage"):
            return None
        head = re.split(r"(?<=[。！？；;])", following["text"], maxsplit=1)[0]
        joined = tuple(numbered_references(end + "\n" + head))
        if joined and joined[-1].label == original.label and joined[-1].paragraph:
            return following, head
        return None

    def _numbered_evidence(self, row, excerpt):
        continuation = self.reference_continuation(row, excerpt)
        return excerpt if continuation is None else excerpt + "\n" + continuation[1]

    def _referenced_article(self, row, label):
        matches = self.numbered_articles[row["doc_key"]].get(label, ())
        if len(matches) > 1 and self._numbered_body_section(row):
            scope = label.rsplit(".", 1)[0]
            matches = [article for article in matches if self._numbered_body_section(article[0]) == scope]
        if len(matches) != 1:
            return ()
        return tuple(member for member in matches[0] if member.get("snapshot_id") == row.get("snapshot_id"))

    def cited_listed_parts(self, row, text):
        for reference in numbered_references(self._numbered_evidence(row, text)):
            if (reference.kind == "article" and reference.required and (reference.items or reference.last_paragraph)
                    and not reference.unresolved_items):
                article = self._referenced_article(row, reference.label)
                items = tuple(members for _, members in resolve_numbered_parts(article, reference))
                if any(items):
                    yield article, items

    def cited_numbered(self, row, text):
        doc = row["doc_key"]
        for reference in numbered_references(self._numbered_evidence(row, text)):
            label = reference.label
            if reference.kind == "article":
                parts = resolve_numbered_parts(self._referenced_article(row, label), reference)
            else:
                section = self.numbered_sections[doc].get(label)
                parts = ((label, self._referenced_section(row, section) if section else ()),)
            for name, members in parts:
                yield name, reference.required, tuple(members)

    def _referenced_section(self, row, section):
        doc = row["doc_key"]

        def within(path):
            return path == section or path.startswith(section + " / ")

        candidates = (member for (key, path), blocks in self.sections.items()
                      if key == doc and within(path) for block in blocks for member in block.rows)
        starts = (member for code, member in self.numbered_starts[doc].items()
                  if within(self.numbered_sections[doc][code]))
        targets = {member["article_id"]: member for member in chain(candidates, starts)
                   if member.get("snapshot_id") == row.get("snapshot_id")}
        return targets.values()

    def linked_numbered(self, hit, excerpt, *, question="", required_only=False):
        terms = _tokens(excerpt)
        asked = _tokens(question)

        def relevance(row):
            words = _tokens(row["text"])
            return len(asked & words), len(terms & words)

        for _, required, target in self.cited_numbered(hit, excerpt):
            if required_only and not required:
                continue
            rows = [r for r in target if r["article_id"] != hit["article_id"]
                    and r.get("kind") not in ("heading", "table_header")]
            if rows:
                yield max(rows, key=relevance)

    def _linked_pages(self, block, hit):
        offset = next(i for i, row in enumerate(block.rows) if row["article_id"] == hit["article_id"])
        nearest_first = sorted(enumerate(block.rows), key=lambda pair: abs(pair[0] - offset))
        targets = {}
        for _, row in nearest_first:
            for key in self.cited_pages(row, row["text"]):
                targets.setdefault(key, row)
        title_terms = _tokens(block.title)
        for key, referrer in targets.items():
            rows = [row for row in self.pages[key] if row.get("kind") not in ("heading", "table_header")]
            if rows:
                terms = _tokens(referrer["text"])
                def overlap(row):
                    words = _tokens(row["text"])
                    return len(title_terms & words), len(terms & words)
                yield max(rows, key=overlap)

    def connected(self, selected, *, reference_links=()):
        parents = {block.id for _, block in selected}
        if len(parents) <= 1:
            return True
        by_article = {row["article_id"]: block.id for row, block in selected}
        by_page, by_section = defaultdict(set), defaultdict(set)

        def scope(block):
            return (*block.section, block.article_number.rpartition(".")[0])

        for row, block in selected:
            by_page[row["doc_key"], row["page"]].add(block.id)
            if block.section[1]:
                by_section[scope(block)].add(block.id)
        edges = defaultdict(set)
        for row, block in selected:
            linked = set(by_section.get(scope(block), ()))
            for page in self.cited_pages(row, row["text"]):
                linked.update(by_page.get(page, ()))
            for ref in self.catalog.related(row["article_id"], limit=6):
                if (ref["article_id"] in by_article and ref.get("link_type") == "reference"
                        and ref.get("snapshot_id") == row.get("snapshot_id")):
                    linked.add(by_article[ref["article_id"]])
            edges[block.id].update(linked)
            for target in linked:
                edges[target].add(block.id)
        for source, target in reference_links:
            a, b = by_article[source], by_article[target]
            edges[a].add(b)
            edges[b].add(a)
        seen, todo = set(), [next(iter(parents))]
        while todo:
            current = todo.pop()
            if current not in seen:
                seen.add(current)
                todo.extend(edges[current] - seen)
        return seen == parents

    def _title_scores(self, question):
        terms = _tokens(question)
        matches = {section: _tokens(section[1].rsplit(" / ", 1)[-1]) & terms for section in self._paths()}
        frequency = {word: sum(word in hits for hits in matches.values()) for word in terms}
        return {section: sum(math.log1p(len(matches) / frequency[word]) for word in hits)
                for section, hits in matches.items() if hits}

    def _section_hits(self, question, section, *, limit=2):
        terms = _tokens(question)
        doc, path = section
        rows = [row for (key, title), blocks in self.sections.items()
                if key == doc and (title == path or title.startswith(path + " / "))
                for block in blocks for row in block.rows]
        bounds = self.outlines.get(doc, {}).get(path)
        if not rows and bounds:
            start, end = bounds
            rows = [row for row in self.documents[doc]
                    if start <= row["page"] and (end is None or row["page"] < end or row["page"] == start)]
        rows.sort(key=lambda row: -len(terms & _tokens(row["text"])))
        return [row for row in rows if row.get("kind") not in ("heading", "table_header")][:limit]

    def directory(self, question, hits, *, expand=True):
        paths = self._paths()
        touched = [self.parents[row["article_id"]].section for row in hits[:8] if row["article_id"] in self.parents]
        roots = list(dict.fromkeys((doc, path.split(" / ", 1)[0]) for doc, path in paths))
        active_roots = [(doc, path.split(" / ", 1)[0]) for doc, path in touched if path]
        anchors = [key for key in paths if any(word in key[1].rsplit(" / ", 1)[-1] for word in _REFERENCE_TOPICS)]
        named = [*dict.fromkeys([*anchors, *active_roots, *roots])]
        if expand:
            scores = self._title_scores(question)
            opened = [(doc, title) for doc, path in touched if path for title in _path_prefixes(path)[1:]]
            strongest = sorted(scores, key=scores.get, reverse=True)
            chapters = {(doc, titles[1] if len(titles) > 1 else titles[0])
                        for doc, path in touched if path and (titles := _path_prefixes(path))}
            nearby = [key for key in paths if " / " in key[1] and (key[0], key[1].rsplit(" / ", 1)[0]) in chapters]
            children = [key for key in dict.fromkeys([*opened, *strongest, *nearby]) if " / " in key[1] and key not in named]
            named.extend(children[:16])
        return {f"D{i}": key for i, key in enumerate(dict.fromkeys(named), 1)}

    def retrieve(self, question, doc_key, *, section=None, reranker=None):
        if section:
            self.load(section[0])
            hits = self._section_hits(question, section, limit=30)
            if hits:
                return self.rerank(question, hits, reranker) if reranker else hits
        results = self.catalog.search(question, limit=30, doc_key=doc_key)
        versions = version_codes(question)
        exact = list(islice(self.catalog.version_passages(versions, doc_key), 2)) if versions else []
        if doc_key is not None:
            self.load(doc_key)
        for hit in chain(results, exact):
            self.load(hit["doc_key"])
        scores = self._title_scores(question)
        sections = sorted(scores, key=scores.get, reverse=True)[:2]
        additional = [row for chosen in sections for row in self._section_hits(question, chosen)]
        anchors = [{**row, "requested_version": True} for row in exact]
        hits = list({row["article_id"]: row for row in chain(results, additional, anchors)}.values())
        hits = [row for row in hits if row["article_id"] in self.parents]
        return self.rerank(question, hits, reranker) if reranker and hits else hits

    def rerank(self, question, hits, reranker):
        passages = [self.parents[row["article_id"]].section[1] + "\n" + row["text"] for row in hits]
        scores = reranker(question, passages)
        ranks = {i: rank for rank, i in enumerate(sorted(range(len(hits)), key=scores.__getitem__, reverse=True), 1)}
        fused = sorted(range(len(hits)), key=lambda i: -(1 / (61 + i) + 1 / (60 + ranks[i])))
        return [hits[i] for i in fused]

    def _review_body_hits(self, hit, question):
        doc, path = self.parents[hit["article_id"]].section
        chapter, _, title = path.rpartition(" / ")
        if (not chapter or _heading_key(title).casefold() not in _REVIEW_SECTIONS
                or (doc, hit["page"]) not in self.review_answer_pages):
            return []
        if self.outlines[doc] and chapter not in self.outlines[doc]:
            return []
        labels = {label for label in _quoted_labels(hit["text"]) if 3 <= len(label) <= 24}
        if not labels:
            return []
        sections_by_label = defaultdict(set)
        matches = []
        for (document, section), blocks in self.sections.items():
            if (document != doc or not section.startswith(chapter + " / ")
                    or _heading_key(section.rsplit(" / ", 1)[-1]).casefold() in _REVIEW_SECTIONS):
                continue
            for block in blocks:
                for row in block.rows:
                    if row.get("snapshot_id") != hit.get("snapshot_id") or row.get("kind") != "passage":
                        continue
                    shared = labels & _quoted_labels(row["text"])
                    if shared:
                        matches.append((block.id, row, shared))
                        for label in shared:
                            sections_by_label[label].add(section)
        # A control name used throughout the chapter cannot point to a particular procedure.
        specific = {label for label, paths in sections_by_label.items() if len(paths) <= 2}
        asked = _tokens(question)
        ranked = [(sum(map(len, shared & specific)), len(asked & _tokens(row["text"])), parent, row)
                  for parent, row, shared in matches if shared & specific]
        ranked.sort(key=lambda item: item[:2], reverse=True)
        found = {}
        for _, _, parent, row in ranked:
            found.setdefault(parent, row)
            if len(found) == 2:
                break
        return list(found.values())

    def exact_table_hits(self, question):
        names = dict.fromkeys(
            match[0].casefold() for match in _TABLE_IDENTIFIER.finditer(unicodedata.normalize("NFKC", question))
            if any(letter.isalpha() for letter in match[0]) and any(digit.isdigit() for digit in match[0])
        )
        if not names:
            return []
        matches = defaultdict(list)
        for rows in self.documents.values():
            for row in rows:
                if row.get("kind") != "table_row" or not (cells := (row.get("table") or {}).get("cells")):
                    continue
                if not isinstance(cells[0], str):
                    continue
                label = unicodedata.normalize("NFKC", cells[0]).strip().casefold()
                if label in names:
                    matches[label].append(row)
        # Retain normal ranking when publications provide several rows for one label.
        return [matches[name][0] for name in names if len(matches[name]) == 1]

    def blocks(self, hits, question=""):
        # Explicit references are local to the pinned snapshot, unlike associative term links.
        ordered = []
        represented = set()
        navigation = self._review_body_hits(hits[0], question) if hits else ()
        version_anchors = (hit for hit in hits if hit.get("requested_version"))
        for hit in chain(self.exact_table_hits(question), version_anchors, navigation, hits):
            block = self.parents[hit["article_id"]]
            if block.id in represented:
                continue
            represented.add(block.id)
            ordered.append((self.with_table_header(block, hit), hit))
        linked = []
        prioritized = {block.id for block, _ in ordered[:2]}
        for block, hit in ordered[:3]:
            explicit = (row for row in self.catalog.related(hit["article_id"], limit=6)
                        if row.get("link_type") == "reference" and row.get("snapshot_id") == hit.get("snapshot_id"))
            numbered = self.linked_numbered(hit, hit["text"], question=question)
            for ref in chain(numbered, self._linked_pages(block, hit), explicit):
                other = self.parents.get(ref["article_id"])
                if other and other.id not in prioritized:
                    prioritized.add(other.id)
                    linked.append((self.with_table_header(other, ref), ref))
                if len(linked) == 2:
                    break
            if len(linked) == 2:
                break
        return [*ordered[:2], *linked, *(pair for pair in ordered[2:] if pair[0].id not in prioritized)]

    def alternate_hit_excerpt(self, block, hit, siblings):
        if not block.whole or hit["page"] < 1 or hit.get("kind") != "passage":
            return None
        pages = [hit["page"]]
        for row in siblings:
            page = row["page"]
            if page > 0 and page not in pages and row.get("kind") == "passage":
                pages.append(page)
            if len(pages) == 3:
                break
        ranges = [(min(a, b), max(a, b)) for a, b in combinations(pages, 2) if abs(a - b) <= 2]
        if not ranges:
            return None
        # Keep intervening source pages without treating a clipped section as complete.
        low, high = max(ranges, key=lambda bounds: sum(bounds[0] <= page <= bounds[1] for page in pages))
        rows = tuple(row for row in block.rows if low <= row["page"] <= high)
        if not rows or len(rows) == len(block.rows) or any(
                row.get("kind") in ("table_header", "table_row") for row in rows):
            return None
        return replace(block, rows=rows, whole=False, path=block.section[1])

    def with_table_header(self, block, hit):
        table = hit.get("table")
        if table and hit.get("kind") == "table_row":
            header = self.headers.get((hit["doc_key"], table["id"]))
            if header and not any(r["article_id"] == header["article_id"] for r in block.rows):
                at = next(i for i, row in enumerate(block.rows) if (row.get("table") or {}).get("id") == table["id"])
                return replace(block, rows=(*block.rows[:at], header, *block.rows[at:]))
        return block

    def excerpt(self, block, hit, *, single=False):
        table = hit.get("table")
        if table and table.get("caption"):
            rows = tuple(row for row in block.rows
                         if row["article_id"] == hit["article_id"] or row["kind"] in ("table_header", "table_note"))
            return replace(block, rows=rows, whole=block.whole and len(rows) == len(block.rows))
        if table and hit.get("kind") == "table_row":
            header = self.headers.get((hit["doc_key"], table["id"]))
            rows = (header, hit) if header else (hit,)
        elif single or hit.get("page", -1) < 1:
            rows = (hit,)
        else:
            rows = tuple(row for row in block.rows if row.get("page") == hit["page"])
        return replace(block, rows=rows, whole=False, path=block.section[1])
