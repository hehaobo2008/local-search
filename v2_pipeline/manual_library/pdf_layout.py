"""Conservative reading order for PDF lines with a sustained whitespace gutter."""
from __future__ import annotations

from dataclasses import dataclass
import re
from statistics import median

from .rule_numbers import compact_rule_label


_KEYBOARD_LABEL = re.compile(r"(?:[A-Z]|F[1-9]\d?|Enter|Esc|Tab|Space|Backspace|Delete|"
                             r"(?:Ctrl|Alt|Shift|Cmd)(?:\s*\+\s*[A-Z0-9]+){0,3})")


def inline_keyboard_groups(texts, boxes):
    """Reconstruct the printed line when a small keycap has its own text box."""
    groups, used = {}, set()
    for i, (text, label) in enumerate(zip(texts, boxes)):
        if i in used or not _KEYBOARD_LABEL.fullmatch(text.strip()) or not 0 < label.height:
            continue
        center = (label.y0 + label.y1) / 2
        candidates = []
        neighbors = range(max(0, i - 8), min(len(boxes), i + 9))
        for j in neighbors:
            box = boxes[j]
            if (j in used or j == i or not any(ch.isalnum() for ch in texts[j])
                    or label.height > .8 * box.height or not box.y0 < center < box.y1):
                continue
            if abs(center - (box.y0 + box.y1) / 2) <= .2 * box.height:
                candidates.append(j)
        left = [j for j in candidates if 0 <= label.x0 - boxes[j].x1 <= .65 * boxes[j].height]
        right = [j for j in candidates if 0 <= boxes[j].x0 - label.x1 <= .65 * boxes[j].height]
        if len(left) != 1 or len(right) != 1:
            continue
        a, b = boxes[left[0]], boxes[right[0]]
        height = max(a.height, b.height)
        if abs(a.y0 - b.y0) > .13 * height or abs(a.y1 - b.y1) > .13 * height:
            continue
        aligned = []
        for j in neighbors:
            if j in used or not texts[j].strip():
                continue
            box = boxes[j]
            shares_baseline = abs(a.y0 - box.y0) <= .13 * height and abs(a.y1 - box.y1) <= .13 * height
            is_keycap = (_KEYBOARD_LABEL.fullmatch(texts[j].strip()) and box.height <= .8 * height
                         and abs(center - (box.y0 + box.y1) / 2) <= .12 * height)
            if shares_baseline or is_keycap:
                aligned.append(j)
        aligned.sort(key=lambda j: boxes[j].x0)
        start, end = aligned.index(left[0]), aligned.index(right[0])
        between = aligned[start:end + 1]
        if between != [left[0], i, right[0]]:
            continue

        def connected(u, v):
            return 0 <= boxes[v].x0 - boxes[u].x1 <= 2.2 * height

        while start and connected(aligned[start - 1], aligned[start]):
            start -= 1
        while end + 1 < len(aligned) and connected(aligned[end], aligned[end + 1]):
            end += 1
        group = tuple(aligned[start:end + 1])
        groups[min(group)] = group
        used.update(group)
    return groups


def inline_rule_groups(texts, boxes, *, article_label=None):
    """Join an isolated printed clause label to its unique, aligned body."""
    groups, used = {}, set()
    labels = [compact_rule_label(text) for text in texts]
    if article_label is not None:
        for i, text in enumerate(texts):
            body = text.strip()
            match = article_label.match(body)
            if match:
                labels[i] = (match[0], body[match.end():].strip())
    for i, (label, body) in enumerate(labels):
        tag = boxes[i]
        if not label or body or i in used or not 0 < tag.height:
            continue
        nearby = []
        for j in range(max(0, i - 4), min(len(boxes), i + 5)):
            line = boxes[j]
            gap = line.x0 - tag.x1
            if (j != i and j not in used and not labels[j][0] and len(texts[j].strip()) >= 5
                    and abs(line.y0 - tag.y0) <= tag.height * .12
                    and abs(line.y1 - tag.y1) <= tag.height * .12 and 0 <= gap <= 3 * tag.height):
                nearby.append(j)
        if len(nearby) == 1:
            group = (i, nearby[0])
            groups[min(group)] = group
            used.update(group)
    return groups


def inline_chapter_groups(texts, boxes, *, chapter_label, page_center, page_width):
    """Restore a centered chapter heading whose number and title occupy separate text boxes."""
    groups, used = {}, set()
    for i, (text, tag) in enumerate(zip(texts, boxes)):
        if i in used or not chapter_label.fullmatch(text.strip()) or tag.height <= 0:
            continue
        aligned = []
        for j in range(max(0, i - 8), min(len(boxes), i + 9)):
            box = boxes[j]
            if (j in used or not texts[j].strip() or abs(box.y0 - tag.y0) > .12 * tag.height
                    or abs(box.y1 - tag.y1) > .12 * tag.height):
                continue
            aligned.append(j)
        aligned.sort(key=lambda j: boxes[j].x0)
        if not 2 <= len(aligned) <= 4 or aligned[0] != i:
            continue
        title = "".join(texts[j].strip() for j in aligned[1:])
        if (not 1 <= len(title) <= 28 or not any(ch.isalpha() for ch in title)
                or not all(ch.isalnum() or ch.isspace() for ch in title)
                or any(chapter_label.match(texts[j].strip()) for j in aligned[1:])):
            continue
        if any(not 0 <= boxes[b].x0 - boxes[a].x1 <= 2.2 * tag.height for a, b in zip(aligned, aligned[1:])):
            continue
        if abs((tag.x0 + boxes[aligned[-1]].x1) / 2 - page_center) > .045 * page_width:
            continue
        groups[min(aligned)] = tuple(aligned)
        used.update(aligned)
    return groups


@dataclass(frozen=True)
class _Gutter:
    before: tuple[int, ...]
    left: tuple[int, ...]
    right: tuple[int, ...]
    after: tuple[int, ...]


def _bands(indices, boxes, cut, half_gap, height):
    """A line spanning the gutter ends the current window of separate columns."""
    band = []
    for i in indices:
        box = boxes[i]
        if box.x1 <= cut - half_gap:
            band.append((i, 0))
        elif box.x0 >= cut + half_gap:
            band.append((i, 1))
        else:
            if band:
                # Do not assign partially overlapping lines to either side of a spanning heading.
                yield [(j, side) for j, side in band if boxes[j].y1 <= box.y0 + height * .2]
                band = []
    if band:
        yield band


def _width_score(indices, boxes, height):
    """Check for aligned text of meaningful width, excluding icons and isolated labels."""
    broad = [i for i in indices if boxes[i].width >= height * 3.5]
    if len(broad) < 3:
        return 0
    start = min(boxes[i].x0 for i in broad)
    aligned = [i for i in broad if boxes[i].x0 <= start + height * 2.2]
    return len(aligned) if len(aligned) >= 3 else 0


def _trim_noncolumn_margins(band, boxes, height):
    """A short title or a diagram label after a large common gap can span the next section."""
    breaks, bottom = [], None
    for n, (index, _) in enumerate(band):
        box = boxes[index]
        if bottom is not None and box.y0 - bottom > height * 2.4:
            breaks.append(n)
        bottom = max(box.y1, bottom or box.y1)

    def two_lanes(part):
        return all(_width_score([i for i, which in part if which == side], boxes, height)
                   for side in (0, 1))

    def touches_both(part):
        return len({side for _, side in part}) == 2

    start, end = 0, len(band)
    for cut in breaks:
        if touches_both(band[start:cut]) and not two_lanes(band[start:cut]) and two_lanes(band[cut:end]):
            start = cut
    for cut in reversed(breaks):
        if cut > start and touches_both(band[cut:end]) and not two_lanes(band[cut:end]) and two_lanes(band[start:cut]):
            end = cut
    return band[start:end]


def _find_gutter(indices, boxes, height):
    if len(indices) < 8:
        return None
    by_y = sorted(indices, key=lambda i: ((boxes[i].y0 + boxes[i].y1) / 2, boxes[i].x0, i))
    left_edge = min(boxes[i].x0 for i in indices)
    right_edge = max(boxes[i].x1 for i in indices)
    half_gap = max(3.5, height * .55)
    min_lane = height * 8
    # A constant bound keeps complex pages inexpensive. Narrow possible gutters still get sampled.
    stride = max(1.0, height * .3, (right_edge - left_edge) / 240)
    start = left_edge + min_lane
    stops = int((right_edge - min_lane - start) / stride) + 1
    best, found = None, None
    for step in range(max(0, stops)):
        cut = start + step * stride
        for band in _bands(by_y, boxes, cut, half_gap, height):
            if len(band) < 8:
                continue
            band = _trim_noncolumn_margins(band, boxes, height)
            left = [i for i, lane in band if lane == 0]
            right = [i for i, lane in band if lane == 1]
            if min(len(left), len(right)) < 4:
                continue
            left_text = _width_score(left, boxes, height)
            right_text = _width_score(right, boxes, height)
            overlap = min(boxes[left[-1]].y1, boxes[right[-1]].y1) - max(boxes[left[0]].y0, boxes[right[0]].y0)
            if not left_text or not right_text or overlap < height * 3:
                continue
            group = set(left) | set(right)
            a, b = min(boxes[i].y0 for i in group), max(boxes[i].y1 for i in group)
            remaining = [i for i in indices if i not in group]
            before = [i for i in remaining if boxes[i].y1 <= a + height * .2]
            after = [i for i in remaining if boxes[i].y0 >= b - height * .2 and i not in before]
            if len(before) + len(after) != len(remaining):
                continue
            gap = min(boxes[i].x0 for i in right) - max(boxes[i].x1 for i in left)
            score = (len(group), min(left_text, right_text), overlap, gap)
            if best is None or score > best:
                best = score
                # Keep the extractor's ordering when a subgroup has no discernible gutter.
                found = _Gutter(tuple(before), tuple(sorted(left)), tuple(sorted(right)), tuple(after))
    return found


def reading_order(boxes):
    """Return (line index, starts region). Pages without a confident cut keep their original order."""
    if len(boxes) < 8:
        return [(i, False) for i in range(len(boxes))]
    heights = [box.height for box in boxes if box.height > 0]
    height = median(heights) if heights else 1

    def order(indices, depth):
        if not indices:
            return []
        cut = _find_gutter(indices, boxes, height) if depth < 5 else None
        if not cut:
            return [(i, i == indices[0]) for i in indices]
        return [item for region in (cut.before, cut.left, cut.right, cut.after)
                for item in order(region, depth + 1)]

    return order(tuple(range(len(boxes))), 0)
