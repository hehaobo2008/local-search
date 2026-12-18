"""Recover literal evidence spans when PDF layout whitespace differs from model output."""


def original_span(proposed: str, source: str) -> str:
    if not isinstance(proposed, str) or not isinstance(source, str):
        return ""
    proposed = proposed.strip()
    if not proposed:
        return ""
    if proposed in source:
        return proposed
    needle = "".join(proposed.split())
    positions = [i for i, char in enumerate(source) if not char.isspace()]
    text = "".join(source[i] for i in positions)
    start = text.find(needle)
    if start < 0:
        return ""
    end = start + len(needle) - 1
    span = source[positions[start]:positions[end] + 1]
    # A normalized fragment can occur with different original layout in the same passage.
    while (start := text.find(needle, start + 1)) != -1:
        if source[positions[start]:positions[start + len(needle) - 1] + 1] != span:
            return ""
    return span
