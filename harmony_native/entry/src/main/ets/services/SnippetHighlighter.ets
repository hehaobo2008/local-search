export interface SnippetSegment {
  text: string;
  hit: boolean;
}

/**
 * An empty snippet-term array must not shadow the query terms: [] is truthy in JS.
 */
export function chooseHighlightTerms(primary: string[] | undefined, fallback: string[] | undefined): string[] {
  if (primary && primary.length > 0) return primary;
  return fallback ? fallback : [];
}

/**
 * Split displayed text into hit/non-hit segments for Span rendering.
 * Longest term wins at the same position; matching is case-insensitive.
 */
export function splitTextByTerms(text: string, terms: string[]): SnippetSegment[] {
  const unique: string[] = [];
  for (const raw of terms) {
    const term = raw.trim();
    if (term.length === 0) continue;
    if (unique.some((item: string) => item.toLowerCase() === term.toLowerCase())) continue;
    unique.push(term);
  }
  unique.sort((a: string, b: string) => b.length - a.length);
  const needles = unique.slice(0, 24);
  const lower = text.toLowerCase();
  const segments: SnippetSegment[] = [];
  let cursor = 0;
  while (cursor < text.length && segments.length < 80) {
    let bestAt = -1;
    let bestLength = 0;
    for (const term of needles) {
      const at = lower.indexOf(term.toLowerCase(), cursor);
      if (at < 0) continue;
      if (bestAt < 0 || at < bestAt || (at === bestAt && term.length > bestLength)) {
        bestAt = at; bestLength = term.length;
      }
    }
    if (bestAt < 0) {
      segments.push({ text: text.slice(cursor), hit: false });
      break;
    }
    if (bestAt > cursor) segments.push({ text: text.slice(cursor, bestAt), hit: false });
    segments.push({ text: text.slice(bestAt, bestAt + bestLength), hit: true });
    cursor = bestAt + bestLength;
  }
  if (!segments.length) segments.push({ text: text, hit: false });
  return segments;
}
