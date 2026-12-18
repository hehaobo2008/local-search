"""Recover ruled text-layer tables with checks against the original PDF page."""

from collections import Counter
import re
import unicodedata

from .table_structure import value_key


_CAPTION = re.compile(r"^(?:附?表\s*[A-Z]?\d+(?:[.．-]\d+)+|Table\s+[A-Z]?\d+(?:[.-]\d+)*)\s+\S", re.I)
_NUMBERED_CAPTION = re.compile(
    r"^(?:附?表(?:格)?\s*[A-Z]?\d+(?:[.．-]\d+)*|Table\s+[A-Z]?\d+(?:[.-]\d+)*)"
    r"(?:\s*[:：]\s*|\s+)\S", re.I)
_NOTE = re.compile(r"^(?:注|备注|Notes?)\s*[:：]", re.I)
_NOTE_ITEM = re.compile(r"^(?:\d+[.．、)](?!\d)|[（(]\d+[）)]|[▲*†‡]\s*\d*\s*[:：])")
_BODY_ITEM = re.compile(r"^\d+(?:\s+|(?:[.．]\d+){2,}\s*)\S")


def _characters(strings):
    return Counter(char for text in strings if text
                   for char in unicodedata.normalize("NFKC", text)
                   if not char.isspace())


def _cell_text(text):
    parts = [part.strip() for part in text.splitlines() if part.strip()]
    # A narrow vertically merged Chinese cell may print one character per line.
    if parts and all(re.fullmatch(r"[\u3400-\u9fff]", part) for part in parts):
        return "".join(parts)
    return " ".join(parts)


def _splits_label(header, characters):
    start, top, _, bottom = header[0]
    end = header[-1][2]
    edges = [cell[2] for cell in header[:-1]]
    for line in characters:
        for left, right in zip(line, line[1:]):
            a, b, c, d = left
            e, f, g, h = right
            if not (top <= (b + d) / 2 < bottom and top <= (f + h) / 2 < bottom):
                continue
            if not (start <= a < g <= end and e - c <= .75 * min(c - a, g - e)):
                continue
            if any((a + c) / 2 < edge <= (e + g) / 2 for edge in edges):
                return True
    return False


def _read_single_line_cell(cell, glyphs):
    x0, y0, x1, y1 = cell
    inside = []
    for char in glyphs:
        left, top, right, bottom = char["bbox"]
        if x0 <= (left + right) / 2 < x1 and y0 <= (top + bottom) / 2 < y1:
            inside.append(char)
    visible = [char for char in inside if char["c"].strip()]
    baselines = [char["origin"][1] for char in visible]
    if not baselines or max(baselines) - min(baselines) > 1:
        return None
    text = []
    for char in sorted(inside, key=lambda char: char["origin"][0]):
        if char.get("synthetic") and not char["c"].strip():
            # The PDF may draw a decimal point after MuPDF has inferred a gap.
            center = (char["bbox"][0] + char["bbox"][2]) / 2
            if any(shown["bbox"][0] <= center < shown["bbox"][2] for shown in visible):
                continue
        text.append(char["c"])
    return "".join(text).strip()


def _grid_rows(grid, characters, max_chars, *, read_cell=None, read_single_line=None,
               allow_unnamed_first_column=False):
    rows = grid.extract()
    boxes = [row.cells for row in grid.rows]
    if (len(rows) != len(boxes) or not rows
            or any(len(row) != grid.col_count for row in rows)
            or any(len(cells) != grid.col_count or not any(cells) for cells in boxes)):
        return []
    columns = [_cell_text(value or "") for value in rows[0]]
    unnamed_first_column = allow_unnamed_first_column and not columns[0]
    labels = columns[1:] if unnamed_first_column else columns
    if (not all(labels) or len(set(map(value_key, labels))) != len(labels)
            or not all(boxes[0]) or _splits_label(boxes[0], characters)):
        return []
    row_tops = [min(cell[1] for cell in cells if cell) for cells in boxes]
    row_ends = row_tops[1:] + [grid.bbox[3]]
    result, columns_seen = [], [[] for _ in columns]
    for values, cells, top, bottom in zip(rows, boxes, row_tops, row_ends):
        if bottom <= top:
            return []
        row, cell_bounds = [], []
        for column, (value, cell, anchor) in enumerate(zip(values, cells, boxes[0])):
            seen = columns_seen[column]
            if cell:
                if abs(cell[0] - anchor[0]) > 1 or abs(cell[2] - anchor[2]) > 1:
                    return []  # A spanning column needs a richer table representation.
                seen.append((cell, value or ""))
            else:
                continued = [(rect, original) for rect, original in seen if rect[1] < top < rect[3]]
                if len(continued) != 1:
                    return []
                cell, value = continued[0]
            value = _cell_text(value or "")
            if read_single_line:
                ordered = read_single_line(cell)
                if ordered and _characters([ordered]) == _characters([value]):
                    value = ordered
            row.append(value)
            cell_bounds.append(cell)
        line = "| " + " | ".join(row) + " |"
        if len(line) > max_chars and read_cell:
            # Reading in physical order can remove whitespace from separately
            # drawn glyphs. Recheck every cell before trusting the new order.
            ordered = [_cell_text(read_cell(box)) for box in cell_bounds]
            if all(_characters([before]) == _characters([after]) for before, after in zip(row, ordered)):
                row = ordered
                line = "| " + " | ".join(row) + " |"
        if len(line) > max_chars or not any(row) or (unnamed_first_column and result and not row[0]):
            return []
        result.append((line, row, (grid.bbox[0], top, grid.bbox[2], bottom)))
    return result, columns, _characters(value for row in rows for value in row)


def _table_line(values):
    return "| " + " | ".join(values) + " |"


def _aligned_header_columns(bands, cuts, values, glyphs):
    """Follow each leaf through the header, allowing a small empty border offset."""
    labels = []
    for left, _, right, _ in bands[-1]:
        path = []
        width = right - left
        for band, top, bottom in zip(bands, cuts, cuts[1:]):
            def overlap(box):
                return min(right, box[2]) - max(left, box[0])

            owner = max(band, key=overlap)
            difference = width - overlap(owner)
            if difference > min(5, width / 10) or not values[owner]:
                return []
            if difference > 1:
                gaps = [(left, owner[0]), (owner[2], right)]
                for char in glyphs:
                    x0, y0, x1, y1 = char["bbox"]
                    if (char["c"].strip() and top <= (y0 + y1) / 2 < bottom
                            and any(a < b and a < x1 and x0 < b for a, b in gaps)):
                        return []
            path.append(owner)
        labels.append(" / ".join(values[box] for box in dict.fromkeys(path)))
    return labels


def _merged_rows(grid, glyphs, max_chars, *, align_header_borders=False):
    """Use printed cell boundaries to bind a merged header and its data rows."""
    rows = grid.extract()
    boxes = [row.cells for row in grid.rows]
    if len(rows) != len(boxes) or not boxes or any(not any(row) for row in boxes):
        return None
    cells = [(box, value or "") for row, values in zip(boxes, rows) for box, value in zip(row, values) if box]
    x0, _, x1, bottom = grid.bbox
    cuts = [min(box[1] for box in row if box) for row in boxes] + [bottom]
    if (any(b - a <= 1 for a, b in zip(cuts, cuts[1:]))
            or any(not all(any(abs(box[i] - y) <= 1 for y in cuts) for i in (1, 3)) for box, _ in cells)
            or any(any(unicodedata.category(c) == "Co" for c in text) for _, text in cells)):
        return None
    header_bottom = max(box[3] for box in boxes[0] if box)
    header_depth = next((i for i, y in enumerate(cuts) if abs(y - header_bottom) <= 1), 0)
    if (not 1 < header_depth < len(rows)
            or any(box[1] < header_bottom - 1 and box[3] > header_bottom + 1 for box, _ in cells)):
        return None

    values = {}
    for box, text in cells:
        ordered = _read_single_line_cell(box, glyphs)
        values[box] = ordered if ordered and _characters([ordered]) == _characters([text]) else _cell_text(text)
    bands = []
    for a, b in zip(cuts, cuts[1:]):
        y = (a + b) / 2
        row = sorted(box for box in values if box[1] < y < box[3])
        if (not row or abs(row[0][0] - x0) > 1 or abs(row[-1][2] - x1) > 1
                or any(abs(a[2] - b[0]) > 1 for a, b in zip(row, row[1:]))):
            return None
        bands.append(row)

    leaves = bands[header_depth - 1]
    upper = list(dict.fromkeys(box for row in bands[:header_depth] for box in row))
    if align_header_borders:
        columns = _aligned_header_columns(bands[:header_depth], cuts[:header_depth + 1], values, glyphs)
    else:
        columns = []
        for left, _, right, _ in leaves:
            intersecting = [box for box in upper if min(right, box[2]) - max(left, box[0]) > 1]
            if any(box[0] > left + 1 or box[2] < right - 1 or not values[box] for box in intersecting):
                return None
            columns.append(" / ".join(values[b] for b in intersecting))
    if len(columns) < 2 or len(set(map(value_key, columns))) != len(columns):
        return None

    data = []
    for row, a, b in zip(bands[header_depth:], cuts[header_depth:], cuts[header_depth + 1:]):
        fields = [[] for _ in leaves]
        for box in row:
            columns_hit = [i for i, leaf in enumerate(leaves) if min(leaf[2], box[2]) - max(leaf[0], box[0]) > 1]
            if len(columns_hit) > 1 and any(box[0] > leaves[i][0] + 1 or box[2] < leaves[i][2] - 1
                                            for i in columns_hit):
                return None
            for i in columns_hit:
                fields[i].append(values[box])
        row_values = [" / ".join(filter(None, field)) for field in fields]
        if not any(row_values) or len(_table_line(row_values)) > max_chars:
            return None
        data.append((row_values, (x0, a, x1, b), row))
    return columns, upper, data, _characters(text for _, text in cells)


def _flat_rows(grid, characters, glyphs, max_chars):
    boxes = [row.cells for row in grid.rows]
    if not all(all(row) for row in boxes):
        return None
    parsed = _grid_rows(grid, characters, max_chars,
                        read_single_line=lambda box: _read_single_line_cell(box, glyphs),
                        allow_unnamed_first_column=True)
    if not parsed:
        return None
    rows, columns, original = parsed
    return columns, boxes[0], [(values, rect, cells) for (_, values, rect), cells in zip(rows[1:], boxes[1:])], original


def _numbered_tables(page, physical, max_chars, characters, glyphs, captions, *, extended_numbered_layout=False):
    import pymupdf

    caption_pattern = _NUMBERED_CAPTION if extended_numbered_layout else _CAPTION
    minimum_rows = 2 if extended_numbered_layout else 3
    tables = page.find_tables(strategy="lines", use_layout=False).tables
    for grid in tables:
        if not (2 <= grid.col_count <= 16 and minimum_rows <= grid.row_count <= 120):
            continue
        rect = pymupdf.Rect(grid.bbox)
        outer = rect + (-3, 0, 3, 0)
        adjacent = []
        for i in captions:
            label = physical[i][0]
            centered = abs((label.x0 + label.x1 - rect.x0 - rect.x1) / 2) <= rect.width / 4
            left_aligned = extended_numbered_layout and abs(label.x0 - rect.x0) <= 3 and label.x1 <= outer.x1
            if 0 <= rect.y0 - label.y1 <= max(15, label.height) and (centered or left_aligned):
                adjacent.append(i)
        if len(adjacent) != 1:
            continue
        caption_id, = adjacent
        region = [(i, box, text) for i, (box, text) in enumerate(physical) if text.strip()
                  and rect.y0 < (box.y0 + box.y1) / 2 < rect.y1 and not (rect & box).is_empty]
        if not region or any(box.x0 < outer.x0 or box.x1 > outer.x1 for _, box, _ in region):
            continue
        result = _merged_rows(grid, glyphs, max_chars, align_header_borders=extended_numbered_layout)
        if not result and extended_numbered_layout:
            result = _flat_rows(grid, characters, glyphs, max_chars)
        if not result:
            continue
        columns, upper, rows, original = result
        if original != _characters(text for _, _, text in region):
            continue
        caption_box, caption = physical[caption_id]
        caption = caption.strip()
        header = caption + "\n" + _table_line(columns)
        if len(header) > max_chars:
            continue
        shape = {"id": f"pdf:{page.number + 1}:caption:{caption_id}", "caption": caption, "columns": columns}
        header_box = pymupdf.Rect(rect.x0, caption_box.y0, rect.x1, rows[0][1][1])
        replacements = [(header, header_box, {**shape, "rects": [tuple(caption_box), *upper]})]
        replacements.extend((_table_line(values), pymupdf.Rect(box), {**shape, "cells": values, "rects": parts})
                            for values, box, parts in rows)
        used = {caption_id, *(i for i, _, _ in region)}
        following = sorted((box.y0, i) for i, (box, text) in enumerate(physical) if text.strip()
                           and box.y0 >= rect.y1 and box.x0 >= outer.x0 and box.x1 <= outer.x1)
        notes = []
        for y, i in following:
            box, text = physical[i]
            if not notes:
                if y - rect.y1 > max(14, box.height) or not _NOTE.match(text.strip()):
                    break
            else:
                first = physical[notes[0]][0]
                previous, previous_text = physical[notes[-1]]
                fragment = text.strip()
                continuation = not previous_text.rstrip().endswith(("。", "！", "？", ".")) and not _BODY_ITEM.match(fragment)
                if (box.height > first.height * 1.35 or y - previous.y0 > first.height * 2.65
                        or y <= previous.y0 or caption_pattern.match(fragment)
                        or not (continuation or _NOTE_ITEM.match(fragment))):
                    break
            notes.append(i)
        if notes:
            body = "\n".join(physical[i][1].strip() for i in notes)
            if len(body) > max_chars:
                continue
            bound = pymupdf.Rect(rect.x0, physical[notes[0]][0].y0, rect.x1, physical[notes[-1]][0].y1)
            replacements.append((body, bound, {**shape, "note": True}))
            used.update(notes)
        yield rect, used, replacements


def ruled_tables(page, physical, max_chars, *, restore_long_rows=False, allow_unnamed_first_column=False,
                 allow_vertical_overhang=False, order_overhanging_cells=False, allow_merged_headers=False,
                 preserve_cell_positions=False, extended_numbered_layout=False):
    """Return disjoint source-line replacements and grid bounds for spread ordering."""
    import pymupdf

    if page.rotation or not physical:
        return {}, set(), []
    try:
        grids = page.find_tables(strategy="lines_strict", use_layout=False).tables
        grids = [grid for grid in grids if 2 <= grid.col_count <= 16 and 2 <= grid.row_count <= 120]
    except (RuntimeError, ValueError, IndexError):
        return {}, set(), []
    caption_pattern = _NUMBERED_CAPTION if extended_numbered_layout else _CAPTION
    captions = ([i for i, (_, text) in enumerate(physical) if caption_pattern.match(text.strip())]
                if allow_merged_headers else [])
    if not grids and not captions:
        return {}, set(), []
    flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    raw_lines = [line for block in page.get_text("rawdict", flags=flags)["blocks"] for line in block.get("lines", [])]
    characters = [[char["bbox"] for span in line["spans"] for char in span["chars"] if char["c"].strip()]
                  for line in raw_lines]
    read_cell = None
    if restore_long_rows:
        def read_cell(box):
            return page.get_text("text", clip=pymupdf.Rect(box), sort=True)

    replacements, consumed, bounds = {}, set(), []
    glyphs = None
    if captions:
        glyphs = [char for line in raw_lines for span in line["spans"] for char in span["chars"]]
        try:
            for rect, used, rows in _numbered_tables(page, physical, max_chars, characters, glyphs, captions,
                                                    extended_numbered_layout=extended_numbered_layout):
                if not consumed.intersection(used) and not any(not (rect & old).is_empty for old in bounds):
                    bounds.append(rect)
                    replacements[min(used)] = rows
                    consumed.update(used)
        except (RuntimeError, ValueError, IndexError):
            pass  # Keep the legacy extraction available if the alternate detector fails.
    for index, grid in enumerate(grids, 1):
        rect = pymupdf.Rect(grid.bbox)
        outer = pymupdf.Rect(rect.x0 - 1, rect.y0 - 1, rect.x1 + 1, rect.y1 + 1)
        inside = {i for i, (box, _) in enumerate(physical) if outer.contains(box)}
        crosses = any(i not in inside and not (rect & box).is_empty for i, (box, _) in enumerate(physical))
        overhang = allow_vertical_overhang and (crosses or not inside)
        if overhang:
            # Font bounds can reach into the next row or beyond the grid even
            # when the visible text belongs inside. Keep horizontal containment.
            row_lines = [(i, box) for i, (box, _) in enumerate(physical)
                         if rect.y0 <= (box.y0 + box.y1) / 2 < rect.y1]
            inside = {i for i, box in row_lines if outer.x0 <= box.x0 and box.x1 <= outer.x1}
            crosses = any(i not in inside and box.x0 < rect.x1 and box.x1 > rect.x0 for i, box in row_lines)
        if not inside or crosses or consumed.intersection(inside) or any(not (rect & old).is_empty for old in bounds):
            continue
        bounds.append(rect)
        read_single_line = None
        if preserve_cell_positions or (overhang and order_overhanging_cells):
            if glyphs is None:
                glyphs = [char for line in raw_lines for span in line["spans"] for char in span["chars"]]

            def read_single_line(box):
                return _read_single_line_cell(box, glyphs)

        result = _grid_rows(grid, characters, max_chars, read_cell=read_cell,
                            read_single_line=read_single_line,
                            allow_unnamed_first_column=allow_unnamed_first_column)
        if not result:
            continue
        rows, columns, original = result
        if original != _characters(physical[i][1] for i in inside):
            continue
        if preserve_cell_positions:
            columns = rows[0][1]
            labels = list(filter(None, columns))
            if len(set(map(value_key, labels))) != len(labels):
                continue
        shape = {"id": f"pdf:{page.number + 1}:{index}", "columns": columns}
        records = []
        for row, (line, values, row_box) in enumerate(rows):
            table = dict(shape)
            if preserve_cell_positions:
                table["rects"] = [row_box]
            if row:
                table["cells"] = values
            records.append((line, pymupdf.Rect(row_box), table))
        replacements[min(inside)] = records
        consumed.update(inside)
    return replacements, consumed, bounds


def spread_order(boxes, bounds, middle):
    """Resolve two independent grid regions across a clear central page gutter."""
    left_grid = any(box.x1 < middle - 10 for box in bounds)
    right_grid = any(box.x0 > middle + 10 for box in bounds)
    if not (left_grid and right_grid):
        return []
    left, right = [], []
    for i, box in enumerate(boxes):
        if box.x1 < middle - 10:
            left.append(i)
        elif box.x0 > middle + 10:
            right.append(i)
        else:
            return []
    return [(i, pos == 0) for indices in (left, right)
            for pos, i in enumerate(sorted(indices, key=lambda i: (boxes[i].y0, boxes[i].x0)))]
