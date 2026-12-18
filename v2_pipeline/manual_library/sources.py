"""Read handbook text with locations in the selected, hashed source file.

PDF row numbers refer to the extracted lines on that page. DOCX row numbers
count body paragraphs in XML order, including empty paragraphs and table cells.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import unicodedata
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from statistics import median
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from ..builder.token_flow import ARTICLE_PATTERN, canonical_article_token, normalize_unicode_digits
from .pdf_layout import inline_chapter_groups, inline_keyboard_groups, inline_rule_groups, reading_order
from .pdf_tables import ruled_tables, spread_order
from .rule_numbers import compact_rule_label
from .table_structure import markdown_table


PDF_READING_ORDER = "columns-v1"
PDF_TABLE_LAYOUT = 7
PDF_ARTICLE_REFERENCE_LAYOUT = 13
PDF_MARGIN_MARK_LAYOUT = 14
PDF_OUTLINE_LAYOUT = PDF_MARGIN_MARK_LAYOUT
PAGE_LAYOUT_KINDS = {"page_header", "page_footer", "contents"}
MAX_CHARS = 480
CN_NUM = r"[〇零一二两三四五六七八九十百千万\d]+"
ARTICLE = rf"第[ \t　]*{CN_NUM}[ \t　]*条(?:之{CN_NUM})?"
ARTICLE_START = re.compile(rf"^({ARTICLE})")
NEXT_ARTICLE = re.compile(rf"(?<=[。！？；;])[ \t　]*(?={ARTICLE})")
# A wrapped citation such as 第八条第二款规定的 has no new article heading.
_ARTICLE_REFERENCE_TAIL = (
    rf"(?:[ \t　]*第[ \t　]*(?:{CN_NUM}|[（(]{CN_NUM}[）)])[ \t　]*[款项目])+"
    r"[ \t　]*(?:规定|所|的|载明|明确|$)"
)
_PRINTED_PDF_ARTICLE = rf"(?>{ARTICLE})(?!{_ARTICLE_REFERENCE_TAIL})"
PDF_ARTICLE_START = re.compile(rf"^({_PRINTED_PDF_ARTICLE})")
NEXT_PDF_ARTICLE = re.compile(rf"(?<=[。！？；;])[ \t　]*(?={_PRINTED_PDF_ARTICLE})")
CHAPTER = re.compile(rf"^第\s*{CN_NUM}\s*([编篇卷章节])")
APPENDIX = re.compile(rf"^附件\s*{CN_NUM}\s*[：:]\s*\S")
CHAPTER_LEVEL = {"编": 1, "篇": 1, "卷": 1, "章": 2, "节": 3}
MARKDOWN_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.+)$")
MD_FENCE = re.compile(r"^([ \t]*)(`{3,}|~{3,})(.*)$")
MD_ITEM = re.compile(r"^[ \t]*(?:[-+*]|[0-9]{1,9}[.)])(?:[ \t]+|$)")
MD_SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
MD_DEFINITION = re.compile(r"^ {0,3}[:~][ \t]+(?=\S)")
NUMBER = re.compile(r"^(\d+(?:[.．]\d+){0,7})[ \t　]+(?=\S)")
OUTLINE_NUMBER = re.compile(r"^(\d+(?:\.\d+){0,7})(?:[.、]|\s+)")
CONTENTS_ENTRY = re.compile(r"^(.+?)\s*(?:\.{3,}|…{2,}|·{3,})\s*[-—]?\s*\d+\s*[-—]?$")
ANSWER_LINE = re.compile(r"^\s*(?:答\s*[：:]|(?:Answer|A)\s*[:.])", re.I)
LIST_ITEM = re.compile(rf"^([（(]{CN_NUM}[）)]|{CN_NUM}[、）)]|\d+[.．](?!\d))")
SENTENCE_END = re.compile(r"[。！？；;!?]|\.(?=\s|$)|\r\n|\n|\r")
END_OF_PARAGRAPH = re.compile(r'[。！？；;!?：:.]["”’）)》]*\s*$')
PAGE_NUMBER = re.compile(r"(?:[-—–]\s*\d+\s*[-—–]|\d+|第\s*\d+\s*页(?:\s*共\s*\d+\s*页)?|page\s*\d+(?:\s*of\s*\d+)?)", re.I)
FOLIO_NUMBER = re.compile(r"\d+")
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


@dataclass
class Line:
    n: int
    text: str
    ending: str = "\n"
    boundary: bool = True
    heading: int = 0
    margin: str = ""
    optical_hint: str = ""
    table: dict | None = None


def _text_lines(text: str):
    for n, value in enumerate(text.splitlines(keepends=True), 1):
        body = value.rstrip("\r\n")
        yield Line(n, body, value[len(body):])


def _definition_end(lines, start):
    description = start + 1
    if description < len(lines) and not lines[description].text.strip():
        description += 1
    if description >= len(lines) or not (marker := MD_DEFINITION.match(lines[description].text)):
        return 0
    indent = len(marker[0].expandtabs(4))
    end = description + 1
    for i in range(end, len(lines)):
        text = lines[i].text.expandtabs(4)
        if not text.strip():
            continue
        if not MD_DEFINITION.match(text) and len(text) - len(text.lstrip(" ")) < indent:
            break
        end = i + 1
    return end


def _markdown_blocks(lines, split_tables, split_definitions):
    """Group physical lines before interpreting headings or article numbers."""
    lines = list(lines)
    index = 0
    item_indent = 0

    def fence(text):
        match = MD_FENCE.match(text)
        if match and len(match[1].expandtabs(4)) <= item_indent + 3:
            if match[2][0] != "`" or "`" not in match[3]:
                return match[2]
        return ""

    while index < len(lines):
        start = index
        text = lines[index].text
        if not text.strip():
            index += 1
            continue
        # End the list container before interpreting the next top-level block.
        indent = len(text.expandtabs(4)) - len(text.expandtabs(4).lstrip(" "))
        if indent < item_indent:
            item_indent = 0
        marker = fence(text)
        if marker:
            close = re.compile(rf"^ {{0,{item_indent + 3}}}{marker[0]}{{{len(marker)},}}[ \t]*$")
            index += 1
            while index < len(lines):
                index += 1
                if close.fullmatch(lines[index - 1].text.expandtabs(4)):
                    break
            yield "code", lines[start:index]
            continue
        if MARKDOWN_HEADING.match(text):
            index += 1
            yield "flow", lines[start:index]
            continue
        table = markdown_table(lines, index, MAX_CHARS) if split_tables and "|" in text else []
        if table:
            for line, metadata in table:
                kind = "table_row" if "cells" in metadata else "table_header"
                yield kind, [replace(line, table=metadata)]
            index += len(table) + 1
            continue
        item = MD_ITEM.match(text)
        if split_definitions and not item and indent <= 3:
            end = _definition_end(lines, index)
            if end:
                yield "definition_term", [lines[index]]
                yield from _markdown_blocks(lines[index + 1:end], split_tables, False)
                yield "definition_end", []
                index = end
                continue
        if item:
            item_indent = len(item[0].expandtabs(4))
        index += 1
        kind = "item" if item else "flow"
        while index < len(lines):
            following = lines[index].text
            if not following.strip():
                if not item:
                    break
                next_text = index + 1
                while next_text < len(lines) and not lines[next_text].text.strip():
                    next_text += 1
                if next_text == len(lines):
                    break
                continuation = lines[next_text].text.expandtabs(4)
                if len(continuation) - len(continuation.lstrip(" ")) < item_indent:
                    break
                if MD_ITEM.match(continuation) or fence(continuation) or MARKDOWN_HEADING.match(continuation):
                    break
                index = next_text
                continue
            if fence(following) or MARKDOWN_HEADING.match(following) or MD_ITEM.match(following):
                break
            if not item and MD_SETEXT.match(following):
                index += 1
                kind = "setext"
                break
            index += 1
        yield kind, lines[start:index]


def _word_lines(raw: bytes):
    # Read the main story in document order. A cell is not appended at the end
    # of the document, as happens when paragraphs and tables are read separately.
    try:
        with ZipFile(io.BytesIO(raw)) as doc:
            root = ET.fromstring(doc.read("word/document.xml"))
            styles = (ET.fromstring(doc.read("word/styles.xml"))
                      if "word/styles.xml" in doc.namelist() else [])
    except (BadZipFile, KeyError, ET.ParseError) as exc:
        raise ValueError("DOCX 正文或样式无法读取") from exc

    def attr(el, child):
        child = el.find(child)
        return child.get(W + "val", "") if child is not None else ""

    style_levels = {}
    for style in styles:
        if style.tag != W + "style":
            continue
        level = attr(style, W + "pPr/" + W + "outlineLvl")
        name = attr(style, W + "name")
        heading = re.fullmatch(r"(?:Heading|标题)\s*([1-9])", name, re.I)
        depth = int(level) + 1 if level.isdigit() else int(heading[1]) if heading else 0
        style_levels[style.get(W + "styleId")] = (depth, attr(style, W + "basedOn"))

    body = root.find(W + "body")
    if body is None:
        raise ValueError("DOCX 没有正文")
    for n, paragraph in enumerate(body.iter(W + "p"), 1):
        parts = []
        def append_content(node):
            # A textbox paragraph is separately visited in document order.
            if node.tag in (W + "del", W + "moveFrom", W + "p"):
                return
            if node.tag == W + "t":
                parts.append(node.text or "")
            elif node.tag in (W + "br", W + "cr"):
                parts.append("\n")
            elif node.tag == W + "tab":
                parts.append("\t")
            else:
                for child in node:
                    append_content(child)

        for child in paragraph:
            append_content(child)
        level = attr(paragraph, W + "pPr/" + W + "outlineLvl")
        style = attr(paragraph, W + "pPr/" + W + "pStyle")
        inherited, visited = 0, set()
        while not inherited and style in style_levels and style not in visited:
            visited.add(style)
            inherited, style = style_levels[style]
        depth = int(level) + 1 if level.isdigit() else inherited
        text = "".join(parts)
        # Some Word handbooks apply an outline level directly to ordinary
        # prose. Retain the text as a citable paragraph under its real heading.
        body = text.strip()
        if level.isdigit() and not 1 <= inherited <= 9 and len(body) >= 48 and body.endswith(tuple("。！？.!?")):
            depth = 0
        yield Line(n, text, heading=depth if depth < 10 else 0)


def optical_profile() -> str:
    """Pin the OCR code, model weights, configuration and installed CPU runtime."""
    from importlib import metadata
    from ..builder.hash_utils import sha256_file
    try:
        package = metadata.distribution("rapidocr-onnxruntime")
        if package.version != "1.2.3":
            raise ValueError("光学识别需要本地 RapidOCR 1.2.3")
        files = {str(p): sha256_file(package.locate_file(p)) for p in package.files or ()
                 if str(p).startswith("rapidocr_onnxruntime/") and p.suffix in (".py", ".yaml", ".onnx")}
        if not any(p.endswith(".onnx") for p in files):
            raise ValueError("缺少本地光学识别模型文件")
        origin = metadata.distribution("onnxruntime")
        runtime = {str(p): sha256_file(origin.locate_file(p)) for p in origin.files or ()
                   if p.suffix in (".dll", ".pyd", ".so", ".dylib") or ".so." in p.name}
        if not runtime:
            raise ValueError("缺少本地 ONNX Runtime 二进制文件")
        import cv2
        versions = {name: metadata.version(name) for name in
                    ("rapidocr-onnxruntime", "onnxruntime", "numpy", "Pillow", "shapely", "pyclipper")}
        versions["OpenCV"] = cv2.__version__
    except (ImportError, metadata.PackageNotFoundError) as exc:
        raise ValueError("矢量文字页需要安装本地 RapidOCR 1.2.3 及其运行依赖") from exc
    return json.dumps({"versions": versions, "ocr_files": files, "runtime_files": runtime},
                      sort_keys=True, separators=(",", ":"))


def _visible_drawings(drawings):
    for drawing in drawings:
        colors = [color for color in (drawing.get("color"), drawing.get("fill")) if color]
        if not colors or any(min(color) < .99 for color in colors):
            yield drawing


def _repeated_margin_marks(doc, vector_pages):
    """Find identical small margin decorations on otherwise empty pages."""
    import pymupdf

    occurrences = defaultdict(list)
    for index, drawings in vector_pages.items():
        page = doc[index]
        if page.rotation or page.first_annot or page.first_widget or page.get_links():
            continue
        bounds = pymupdf.Rect()
        for drawing in drawings:
            stroke = (drawing.get("width") or 0) / 2
            bounds |= drawing["rect"] + (-stroke, -stroke, stroke, stroke)
        rect = page.rect
        in_margin = bounds.y1 <= rect.height * .10 or bounds.y0 >= rect.height * .90
        if (bounds.is_empty or not rect.contains(bounds) or not in_margin
                or bounds.width > rect.width * .10 or bounds.height > rect.height * .07):
            continue
        scale = min(2., 500 / max(bounds.width, bounds.height))
        pix = page.get_pixmap(clip=bounds, matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB)
        key = (tuple(rect), tuple(bounds), hashlib.sha256(pix.samples).digest())
        occurrences[key].append(index)
    return {index for pages in occurrences.values() if len(pages) >= 3 for index in pages}


def pdf_uses_optical(path: Path) -> bool:
    """Probe only pages with neither extractable text nor a raster, without loading OCR."""
    import pymupdf
    with pymupdf.open(path) as doc:
        if doc.needs_pass:
            return False
        vector_pages = {}
        for page in doc:
            if not page.get_text().strip() and not page.get_image_info():
                drawings = list(_visible_drawings(page.get_drawings()))
                if drawings:
                    vector_pages[page.number] = drawings
        return bool(vector_pages.keys() - _repeated_margin_marks(doc, vector_pages))


def _vector_labels(page, drawings, engine):
    """Accept sparse vector labels only if OCR boxes cover the visible drawing geometry."""
    import pymupdf
    visible = []
    for drawing in drawings:
        box = (drawing["rect"] * page.rotation_matrix) & page.rect
        if not box.is_empty:
            visible.append(box)
    if not visible:
        return []
    area = pymupdf.Rect(visible[0])
    for box in visible[1:]:
        area |= box
    if (area.get_area() > .20 * page.rect.get_area() or area.height > .35 * page.rect.height
            or page.rect.get_area() <= 0):
        return []
    if engine[0] is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as exc:
            raise ValueError(f"PDF 第 {page.number + 1} 页需要本地 RapidOCR 1.2.3") from exc
        engine[0] = RapidOCR()
    # Bound memory for unusual page dimensions; coordinates below are display PDF points.
    scale = min(2., 2400 / max(page.rect.width, page.rect.height))
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
    result, _ = engine[0](pix.tobytes("png"), text_score=.5)
    if not result or len(result) > 5:
        return []
    lines, boxes = [], []
    for points, text, score in result:
        score = float(score)
        if not .60 <= score <= 1.0 or not text.strip() or len(text) > 100:
            return []
        xs, ys = zip(*points)
        box = pymupdf.Rect(min(xs)/scale, min(ys)/scale, max(xs)/scale, max(ys)/scale)
        boxes.append(box + (-2, -2, 2, 2))
        coords = ",".join(f"{x:.1f}" for x in box)
        hint = f"光学识别，需核对原页（显示坐标点 {coords}，识别置信度 {score:.2f}）"
        lines.append(Line(len(lines) + 1, text.strip(), optical_hint=hint))
    if not all(any((box & found).get_area() >= .85 * box.get_area() for found in boxes) for box in visible):
        return []
    return lines


def _outline_key(title):
    return "".join(unicodedata.normalize("NFKC", title).split())


def _pdf_outline(doc):
    """Map unambiguous bookmarks to the physical page and written heading."""
    try:
        items = doc.get_toc(simple=True)
    except (RuntimeError, ValueError):
        return {}
    by_page = defaultdict(lambda: defaultdict(list))
    for depth, title, page in items:
        key = _outline_key(title)
        if 1 <= depth <= 12 and 1 <= page <= len(doc) and 2 <= len(key) <= 120:
            by_page[page][key].append(depth)
    return {page: {key: values[0] for key, values in headings.items() if len(values) == 1}
            for page, headings in by_page.items()}


def _bind_pdf_headings(lines, titles, parent, *, bind_numbered_answers):
    """Take bookmark levels only where the written heading is uniquely visible."""
    keys = [_outline_key(line.text) if not line.table else "" for line in lines]
    occurrences = Counter(keys) if titles else {}
    for index, (line, key) in enumerate(zip(lines, keys)):
        if line.table:
            continue
        depth = titles.get(key, 0)
        if depth and occurrences[key] == 1:
            line.heading = depth
            match = OUTLINE_NUMBER.match(unicodedata.normalize("NFKC", line.text.strip()))
            parent = (match[1], depth) if match else None
        elif line.heading:
            parent = None
        elif parent:
            depth, _, number = _structure(line, False)
            number = unicodedata.normalize("NFKC", number)
            prefix, heading_depth = parent
            if (bind_numbered_answers and not depth and NUMBER.match(line.text.strip())
                    and line.text.rstrip().endswith(("？", "?")) and index + 1 < len(lines)
                    and ANSWER_LINE.match(lines[index + 1].text)):
                depth = 1
            if depth and number.startswith(prefix + "."):
                line.heading = heading_depth + number.count(".") - prefix.count(".")
            elif depth:
                parent = None
    return parent


def _printed_title_candidates(lines, geometry, styles, rect):
    """Look for short, uniform, enlarged bold titles above the body text."""
    if rect.width <= 0 or rect.height <= 0:
        return
    body = [styles[id(line)][0] for line, (_, y) in zip(lines, geometry)
            if id(line) in styles and len(line.text.strip()) >= 14
            and rect.y0 + .18 * rect.height <= y <= rect.y0 + .86 * rect.height]
    if len(body) < 3:
        return
    typical = median(body)
    for line, (box, y) in zip(lines, geometry):
        if line.table or line.heading or id(line) not in styles:
            continue
        if not rect.y0 + .07 * rect.height <= y <= rect.y0 + .22 * rect.height:
            continue
        title = line.text.strip()
        size, bold, family = styles[id(line)]
        if (not bold or size < max(typical * 1.15, typical + 1.2) or not 2 <= len(title) <= 50
                or END_OF_PARAGRAPH.search(title) or not any(c.isalpha() for c in title)):
            continue
        signature = (family, round(size * 2), round((box.x0 - rect.x0) / rect.width * 120),
                     round((box.y0 - rect.y0) / rect.height * 120))
        yield signature, line


def _promote_printed_titles(profiles):
    """Require a recurring page template with distinct titles and one match per page."""
    repeated = Counter(_outline_key(line.text) for entries in profiles.values() for _, line in entries)
    supported = defaultdict(list)
    for entries in profiles.values():
        per_page = Counter(page for page, _ in entries)
        unique = [(page, line) for page, line in entries
                  if per_page[page] == 1 and repeated[_outline_key(line.text)] == 1]
        if len(unique) >= 3:
            for page, line in unique:
                supported[page].append(line)
    for lines in supported.values():
        if len(lines) == 1:
            lines[0].heading = 2
            lines[0].margin = ""


def _restore_inline_text(lines, geometry, group_lines):
    labels = [line.text if not (line.table or line.heading) else "" for line in lines]
    boxes = [box for box, _ in geometry]
    groups = group_lines(labels, boxes)
    if not groups:
        return lines, geometry
    consumed = {i for parts in groups.values() for i in parts}
    restored, positions = [], []
    for index, line in enumerate(lines):
        position = geometry[index]
        if index in groups:
            first, *rest = groups[index]
            body, box = lines[first].text, boxes[first]
            for part in rest:
                tail = lines[part].text
                left, right = body[-1:], tail[:1]
                if left.isalnum() and right.isalnum() and (left.isascii() or right.isascii()):
                    body += " "
                body += tail
                box |= boxes[part]
            line = replace(lines[first], text=body)
            position = (box, geometry[first][1])
        elif index in consumed:
            continue
        restored.append(line)
        positions.append(position)
    return restored, positions


def _pdf_pages(raw: bytes, pdf_reading_order: str, split_tables: bool, outline_layout: int, table_layout: int):
    import pymupdf

    def page_marker(text):
        text = text.strip()
        return unicodedata.normalize("NFKC", text) if outline_layout >= 8 else text

    article_start = PDF_ARTICLE_START if outline_layout >= PDF_ARTICLE_REFERENCE_LAYOUT else ARTICLE_START
    rule_groups = (partial(inline_rule_groups, article_label=article_start)
                   if outline_layout >= 6 else inline_rule_groups)
    unreadable = []
    pages = []
    optical_engine = [None]
    margin_pages = defaultdict(set)
    repeated_folios = defaultdict(list)
    printable = defaultdict(list)
    vector_pages = {}
    with pymupdf.open(stream=raw, filetype="pdf") as doc:
        if doc.needs_pass:
            raise ValueError("PDF 已加密，需要先提供可读取的副本")
        outline = _pdf_outline(doc) if outline_layout and pdf_reading_order == PDF_READING_ORDER else {}
        infer_printed_titles = outline_layout >= 3 and pdf_reading_order == PDF_READING_ORDER and not outline
        contents = {title for titles in outline.values() for title in titles} if outline_layout >= 2 else set()
        first_heading_page = min(outline, default=0)
        outline_parent = None
        for n, page in enumerate(doc, 1):
            flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
            blocks = page.get_text("dict", flags=flags, sort=True)["blocks"]
            lines, geometry, interior = [], [], []
            styles = {}
            # The extractor's coordinates are unrotated.
            rect = page.rect * page.derotation_matrix
            for block in blocks:
                for j, line in enumerate(block.get("lines", [])):
                    text = "".join(span["text"] for span in line["spans"])
                    lines.append(Line(len(lines) + 1, text, boundary=j == 0))
                    if infer_printed_titles and not page.rotation and tuple(line.get("dir", ())) == (1., 0.):
                        spans = [span for span in line["spans"] if span["text"].strip()]
                        if spans:
                            sizes = [span["size"] for span in spans]
                            bold = max(sizes) - min(sizes) <= .5 and all(span["flags"] & pymupdf.TEXT_FONT_BOLD
                                                                       for span in spans)
                            styles[id(lines[-1])] = (median(sizes), bold, spans[0]["font"])
                    box = pymupdf.Rect(line["bbox"])
                    y = (box.y0 + box.y1) / 2
                    geometry.append((box, y))
                    if rect.y0 + rect.height * .08 < y < rect.y1 - rect.height * .08:
                        if text.strip():
                            interior.append(text)
            images = page.get_image_info()
            text = "".join(line.text for line in lines).strip()
            large_scan = any((pymupdf.Rect(img["bbox"]) & rect).get_area() >= .60 * rect.get_area()
                             for img in images)
            # A selectable page number/watermark does not make a full-page
            # scanned image searchable. An actually blank separator is fine.
            interior_letters = re.sub(r"[\d\W_]", "", "".join(interior))
            if not text and not images and (drawings := list(_visible_drawings(page.get_drawings()))):
                vector_pages[n - 1] = drawings
                pages.append((n, []))
                continue
            elif not text and images:
                # Some digitally published PDFs contain a white image as a separator.
                # An empty page still occupies its original physical page number.
                pixels = page.get_pixmap(colorspace=pymupdf.csRGB, alpha=False).samples
                if pixels.count(b"\xff") != len(pixels):
                    unreadable.append(n)
            elif large_scan and (len(interior) < 2 or len(interior_letters) < 24):
                unreadable.append(n)
            if pdf_reading_order == PDF_READING_ORDER:
                order, bounds = [], []
                if split_tables:
                    replacements, consumed, bounds = ruled_tables(
                        page, [(box, line.text) for line, (box, _) in zip(lines, geometry)], MAX_CHARS,
                        restore_long_rows=outline_layout >= 12, allow_unnamed_first_column=table_layout >= 2,
                        allow_vertical_overhang=table_layout >= 3, order_overhanging_cells=table_layout >= 4,
                        allow_merged_headers=table_layout >= 5, preserve_cell_positions=table_layout >= 6,
                        extended_numbered_layout=table_layout >= 7)
                    if replacements:
                        original = zip(lines, geometry)
                        lines, geometry = [], []
                        for index, (line, position) in enumerate(original):
                            for body, box, shape in replacements.get(index, ()):
                                lines.append(Line(0, body, table=shape))
                                geometry.append((box, (box.y0 + box.y1) / 2))
                            if index not in consumed:
                                lines.append(line)
                                geometry.append(position)
                    for line in lines:
                        if APPENDIX.match(line.text.strip()):
                            line.heading = 3
                if outline_layout >= 4 and not page.rotation:
                    lines, geometry = _restore_inline_text(lines, geometry, inline_keyboard_groups)
                if outline_layout >= 5 and not page.rotation:
                    lines, geometry = _restore_inline_text(lines, geometry, rule_groups)
                if outline_layout >= 10 and not page.rotation:
                    chapters = partial(inline_chapter_groups, chapter_label=CHAPTER,
                                       page_center=(rect.x0 + rect.x1) / 2, page_width=rect.width)
                    lines, geometry = _restore_inline_text(lines, geometry, chapters)
                if split_tables:
                    order = spread_order([box for box, _ in geometry], bounds, (rect.x0 + rect.x1) / 2)
                if not order:
                    order = reading_order([box for box, _ in geometry])
                lines = [lines[i] for i, _ in order]
                geometry = [geometry[i] for i, _ in order]
                region_starts = {i for i, (_, starts) in enumerate(order) if starts}
                for index, line in enumerate(lines, 1):
                    line.n = index
                    if n < first_heading_page and contents and not line.table:
                        entry = CONTENTS_ENTRY.fullmatch(line.text.strip())
                        if entry and _outline_key(entry[1]) in contents:
                            line.margin = "contents"
                if outline:
                    outline_parent = _bind_pdf_headings(lines, outline.get(n, {}), outline_parent,
                                                        bind_numbered_answers=outline_layout >= 2)
                if styles:
                    for signature, line in _printed_title_candidates(lines, geometry, styles, rect):
                        printable[signature].append((n, line))
            else:
                region_starts = set()
            visible = [i for i, line in enumerate(lines) if line.text.strip()]
            if pdf_reading_order == PDF_READING_ORDER:
                by_y = sorted(visible, key=lambda i: (geometry[i][1], geometry[i][0].x0))
            else:
                by_y = visible
            head, tail = set(by_y[:2]), set(by_y[-2:])
            steps = [geometry[b][1] - geometry[a][1] for a, b in zip(visible, visible[1:])
                     if b not in region_starts and 0 < geometry[b][1] - geometry[a][1] <= 3 * geometry[b][0].height]
            leading = median(steps) if steps else 0
            for position, index in enumerate(visible):
                line = lines[index]
                box, y = geometry[index]
                if line.table or line.heading or line.margin == "contents":
                    continue
                printed_number = page_marker(line.text)
                # A page number can sit above the footer's other printed lines.
                # Require an explicit page marker in the margin before extending the edge check.
                matching_folio = (outline_layout >= 7 and not printed_number.isdecimal()
                                  and PAGE_NUMBER.fullmatch(printed_number)
                                  and FOLIO_NUMBER.search(printed_number)[0].lstrip("0") == str(n))
                if (index in head or matching_folio) and y < rect.y0 + rect.height * .16:
                    line.margin = "page_header"
                elif (index in tail or matching_folio) and y > rect.y1 - rect.height * .16:
                    line.margin = "page_footer"
                if line.margin:
                    margin_pages[(line.margin, "".join(line.text.split()))].add(n)
                if outline_layout >= 9 and matching_folio and index in tail and y > rect.y1 - rect.height * .22:
                    rel_y = (y - rect.y0) / rect.height
                    x_center = (box.x0 + box.x1) / 2
                    edge_distance = abs((x_center - rect.x0) / rect.width - .5)
                    style = FOLIO_NUMBER.sub("#", "".join(printed_number.lower().split()))
                    repeated_folios[(style, round(rel_y, 2), round(edge_distance, 1))].append((n, line))
                if position:
                    prev = visible[position - 1]
                    prev_box, prev_y = geometry[prev]
                    # Many word processors emit a separate PDF block for every visual line.
                    # Use actual geometry, indentation and complete sentences as boundaries.
                    dy = y - prev_y
                    indented = bool(re.match(r"^(?:[ \t]{2,}|　)", line.text))
                    line.boundary = (index in region_starts or (line.boundary and bool(END_OF_PARAGRAPH.search(lines[prev].text)))
                                     or dy <= 0 or dy > 1.55 * max(leading, box.height)
                                     or box.x0 > prev_box.x0 + 1.5 * box.height or indented)
            pages.append((n, lines))
        margin_marks = _repeated_margin_marks(doc, vector_pages) if outline_layout >= PDF_MARGIN_MARK_LAYOUT else set()
        for index, drawings in vector_pages.items():
            if index in margin_marks:
                continue
            labels = _vector_labels(doc[index], drawings, optical_engine)
            if labels:
                pages[index] = (index + 1, labels)
            else:
                unreadable.append(index + 1)
    if unreadable:
        raise ValueError("PDF 第 " + "、".join(map(str, sorted(unreadable))) + " 页缺少可核对的正文文本层，请先 OCR")
    _promote_printed_titles(printable)
    for occurrences in repeated_folios.values():
        # A repeated, page-matching pattern can sit higher than the usual footer.
        # Allow the mirrored alignment of consecutive left and right pages.
        if len(occurrences) >= 3 and len(occurrences) == len({n for n, _ in occurrences}):
            for _, line in occurrences:
                if not line.heading:
                    line.margin = "page_footer"
    for n, lines in pages:
        for line in lines:
            key = (line.margin, "".join(line.text.split()))
            if line.margin in {"page_header", "page_footer"} and not PAGE_NUMBER.fullmatch(page_marker(line.text)):
                if (len(margin_pages[key]) < 2 or ARTICLE_START.match(line.text.strip())
                        or END_OF_PARAGRAPH.search(line.text)):
                    line.margin = ""
        yield n, lines


def _structure(line: Line, markdown: bool, compact_rules: bool = False, *, numbered=True, article_start=ARTICLE_START):
    body = line.text.strip()
    md = MARKDOWN_HEADING.match(line.text) if markdown else None
    article = article_start.match(body)
    chapter = CHAPTER.match(body)
    number = NUMBER.match(body) if numbered else None
    if md:
        return len(md[1]), md[2].strip(), ""
    if line.heading or chapter:
        return line.heading or CHAPTER_LEVEL[chapter[1]], body, ""
    if article:
        return 0, "", article[1]
    if compact_rules and (rule := compact_rule_label(body)[0]):
        return 0, "", rule
    if number:
        label = number[1]
        if len(body) <= 72 and not re.search(r"[。；;？！!?，,:：]", body):
            return len(re.split(r"[.．]", label)), body, label
        return 0, "", label
    item = LIST_ITEM.match(body)
    if item and item[1].endswith("、") and re.fullmatch(r"[〇零一二两三四五六七八九十百千万]+、", item[1]):
        if len(body) < 48 and not re.search(r"[。；;？！!?，,:：]", body):
            return 4, body, item[1]
    return 0, "", item[1] if item else ""


def _pieces(lines: list[Line], *, verbatim=False):
    text, starts = "", []
    for i, line in enumerate(lines):
        starts.append(len(text))
        text += line.text + (line.ending if i + 1 < len(lines) else "")
    pos = 0
    while pos < len(text):
        end = min(pos + MAX_CHARS, len(text))
        if end < len(text) and verbatim:
            # Retain exact contiguous bytes of text across pieces. Prefer full
            # lines so a short command or a mapping entry remains readable.
            line_break = starts[bisect_right(starts, end) - 1]
            if line_break > pos:
                end = line_break
            elif text[end - 1:end + 1] == "\r\n":
                end -= 1
        elif end < len(text):
            for boundary in SENTENCE_END.finditer(text, pos + MAX_CHARS // 2, end):
                end = boundary.end()
        part = text[pos:end] if verbatim else text[pos:end].rstrip("\r\n")
        if part.strip() or (verbatim and part):
            first = lines[bisect_right(starts, pos) - 1].n
            last = lines[bisect_right(starts, pos + len(part) - 1) - 1].n
            yield part, first, last
        pos = end


def read_source(path: str | Path, *, pdf_reading_order: str = PDF_READING_ORDER,
                legacy_markdown: bool = False, split_markdown_tables: bool = True,
                split_markdown_definitions: bool = True, split_pdf_tables: bool = False,
                pdf_outline_layout: int = 0, pdf_table_layout: int = PDF_TABLE_LAYOUT) -> tuple[str, list[dict]]:
    path = Path(path)
    ext = path.suffix.lower()
    if ext not in {".txt", ".md", ".markdown", ".docx", ".pdf"}:
        raise ValueError(f"不支持的手册格式 {ext}")
    raw = path.read_bytes()
    if ext == ".pdf":
        if pdf_reading_order not in ("legacy", PDF_READING_ORDER):
            raise ValueError(f"不支持的 PDF 阅读顺序 {pdf_reading_order}")
        pages = _pdf_pages(raw, pdf_reading_order, split_pdf_tables, pdf_outline_layout, pdf_table_layout)
    elif ext == ".docx":
        pages = [(-1, _word_lines(raw))]
    else:
        text = raw.decode("utf-8-sig")
        if "\0" in text:
            raise ValueError("文本中含有空字节，请使用 UTF-8 格式")
        pages = [(-1, _text_lines(text))]

    rows = []
    markdown = ext in {".md", ".markdown"}
    use_markdown_blocks = markdown and not legacy_markdown
    distinguish_references = ext == ".pdf" and pdf_outline_layout >= PDF_ARTICLE_REFERENCE_LAYOUT
    article_start = PDF_ARTICLE_START if distinguish_references else ARTICLE_START
    next_article = NEXT_PDF_ARTICLE if distinguish_references else NEXT_ARTICLE
    chapters: list[tuple[int, str]] = []
    active_article = ""
    subitem = ""
    for page, lines in pages:
        buffer: list[Line] = []
        definition_term = ""
        def emit(kind="passage"):
            for i, (body, start, end) in enumerate(_pieces(buffer, verbatim=kind == "code"), 1):
                unit = "段" if ext == ".docx" else "行"
                loc = (f"第{page}页 " if page > 0 else "") + f"第{start}" + (f"–{end}" if end != start else "") + unit
                uncited = kind in PAGE_LAYOUT_KINDS or kind == "optical"
                article = "" if uncited else active_article
                if article:
                    loc += " · " + article
                    if subitem:
                        loc += " " + subitem
                if i > 1:
                    loc += f" · 片段{i}"
                if kind == "optical":
                    loc += " · " + buffer[0].optical_hint
                compact = normalize_unicode_digits("".join(article.split()))
                token = canonical_article_token(compact) if ARTICLE_PATTERN.fullmatch(compact) else article
                names = [name for _, name in chapters]
                if definition_term:
                    names.append(definition_term)
                hierarchy = "" if uncited else " / ".join(names)
                rows.append(dict(text=body, chapter=hierarchy,
                                 locator=loc, page=page, line_start=start, line_end=end,
                                 article_no=article, article_token=token, kind=kind,
                                 pages=[page] if page > 0 else []))
                if buffer[0].table:
                    rows[-1]["table"] = buffer[0].table
            buffer.clear()

        blocks = (_markdown_blocks(lines, split_markdown_tables, split_markdown_definitions)
                  if use_markdown_blocks else (("flow", lines),))
        for kind, block in blocks:
            if use_markdown_blocks:
                emit()
            if kind == "definition_term":
                definition_term = block[0].text.strip()
                buffer.extend(block)
                emit("heading")
                continue
            if kind == "definition_end":
                definition_term = ""
                continue
            if kind in {"code", "table_header", "table_row"}:
                buffer.extend(block)
                emit(kind)
                continue
            if kind == "setext":
                depth = 1 if block[-1].text.strip().startswith("=") else 2
                while chapters and chapters[-1][0] >= depth:
                    chapters.pop()
                chapters.append((depth, " ".join(line.text.strip() for line in block[:-1])))
                active_article, subitem = "", ""
                buffer.extend(block)
                emit("heading")
                continue
            if kind == "item":
                # Keep the marker, its label, and subsequent indented lines as
                # one source slice. A description may contain multiple paragraphs.
                parent_article, parent_item = active_article, subitem
                label = LIST_ITEM.match(block[0].text.strip())
                if label and ARTICLE_START.fullmatch(active_article):
                    subitem = label[1]
                elif label:
                    active_article, subitem = label[1], ""
                buffer.extend(block)
                emit()
                active_article, subitem = parent_article, parent_item
                continue
            for physical in block:
                if physical.table:
                    emit()
                    buffer.append(physical)
                    table = physical.table
                    emit("table_note" if table.get("note") else "table_row" if "cells" in table else "table_header")
                    continue
                if physical.optical_hint:
                    emit()
                    buffer.append(physical)
                    emit("optical")
                    continue
                if not physical.text.strip():
                    emit()
                    continue
                if physical.margin:
                    emit()
                    buffer.append(physical)
                    emit(physical.margin)
                    continue
                edges = [0] + [m.start() for m in next_article.finditer(physical.text)] + [len(physical.text)]
                for start, end in zip(edges, edges[1:]):
                    line = Line(physical.n, physical.text[start:end], physical.ending, physical.boundary, physical.heading)
                    # A numeric value at the start of a wrapped printed line
                    # remains part of the enclosing article.
                    previous = buffer[-1].text.strip() if buffer else ""
                    wrapped_number = (ext == ".pdf" and pdf_outline_layout >= 11 and not line.boundary
                                      and ARTICLE_START.fullmatch(active_article) and previous
                                      and not (END_OF_PARAGRAPH.search(previous) or ARTICLE_START.fullmatch(previous)
                                               or LIST_ITEM.fullmatch(previous)))
                    depth, heading, label = _structure(line, markdown, ext == ".pdf" and pdf_outline_layout >= 5,
                                                       numbered=not wrapped_number, article_start=article_start)
                    if depth or label or (not use_markdown_blocks and line.boundary and (not active_article or ext in {".docx", ".pdf"})):
                        emit()
                    if depth:
                        while chapters and chapters[-1][0] >= depth:
                            chapters.pop()
                        chapters.append((depth, heading))
                        active_article = label
                        subitem = ""
                        buffer.append(line)
                        emit("heading")
                        active_article = ""
                    else:
                        if label:
                            if ARTICLE_START.fullmatch(active_article) and LIST_ITEM.match(label):
                                subitem = label
                            else:
                                active_article, subitem = label, ""
                        buffer.append(line)
        emit()
    if not rows:
        raise ValueError(f"手册没有可读取的正文段落：{path.name}")
    if ext == ".pdf":
        rows = _join_page_continuations(rows, article_start=article_start)
    return hashlib.sha256(raw).hexdigest(), rows


def _join_page_continuations(rows, *, article_start=ARTICLE_START):
    joined = []
    previous = None
    for row in rows:
        if row["kind"] in PAGE_LAYOUT_KINDS:
            joined.append(row)
            continue
        if (previous and previous["kind"] == row["kind"] == "passage"
                and row["page"] == previous["pages"][-1] + 1
                and (previous["chapter"], previous["article_no"]) == (row["chapter"], row["article_no"])
                and not END_OF_PARAGRAPH.search(previous["text"])
                and not _structure(Line(0, row["text"]), False, article_start=article_start)[2]
                and len(previous["text"]) + len(row["text"]) + 1 <= MAX_CHARS):
            previous["text"] += "\n" + row["text"]
            previous["locator"] += "；" + row["locator"]
            previous["line_end"] = row["line_end"]
            previous["pages"].append(row["page"])
        else:
            joined.append(row)
            previous = row
    return joined
