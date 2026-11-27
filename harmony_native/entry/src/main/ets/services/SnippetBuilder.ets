// Cascade convergence: from a ranked passage to the smallest contiguous span
// that actually carries the answer. Extractive only; never synthesizes text.
export type ValueKind = 'clock' | 'duration' | 'distance' | 'quantity' | 'place' | 'none';

export interface SnippetQueryContext {
  tokens: string[];
  expandedTerms: string[];
  exactTerms: string[];
  valueKind: ValueKind;
  frequencies: Map<string, number>;
  corpusSize: number;
}

export interface SnippetResult {
  text: string;
  start: number;
  end: number;
  terms: string[];
  merged: boolean;
}

interface SentenceUnit {
  start: number;
  end: number;
  text: string;
}

interface SentenceWindow {
  start: number;
  end: number;
  score: number;
  hits: number;
  terms: string[];
}

export class SnippetBuilder {
  private static readonly MAX_SNIPPET_CHARS: number = 170;
  private static readonly COMMON_CHARS: string = '的了着吗呢吧啊呀是要在有和与就都也很我你他她它这那些么怎能不几啥可';

  private static isBreak(text: string, index: number): boolean {
    const ch = text.charAt(index);
    if ('。！？!?；;\n'.indexOf(ch) >= 0) return true;
    if (ch === '.' && index + 1 < text.length && /\s/.test(text.charAt(index + 1))) {
      const prev = index > 0 ? text.charAt(index - 1) : '';
      if (!/\d/.test(prev)) return true;
    }
    return false;
  }

  private static splitUnits(text: string): SentenceUnit[] {
    const units: SentenceUnit[] = [];
    let start = 0;
    for (let i = 0; i < text.length; i++) {
      if (!SnippetBuilder.isBreak(text, i)) continue;
      const end = i + 1;
      const piece = text.slice(start, end);
      if (piece.trim()) units.push({ start: start, end: end, text: piece });
      start = end;
    }
    if (start < text.length) {
      const piece = text.slice(start);
      if (piece.trim()) units.push({ start: start, end: text.length, text: piece });
    }
    return units.length ? units : [{ start: 0, end: text.length, text: text }];
  }

  private static valuePattern(kind: ValueKind): RegExp | null {
    if (kind === 'clock') return /\d{1,2}\s*[:：]\s*\d{2}|[零一二三四五六七八九十两\d]{1,3}\s*点(?:半|\d{1,2}\s*分)?/;
    if (kind === 'duration') return /[零一二三四五六七八九十百半两\d]+\s*(?:分钟|小时|个工作日|工作日|天|个月)/;
    if (kind === 'distance') return /[零一二三四五六七八九十百两\d]+\s*(?:公里|千米|米)/;
    if (kind === 'quantity') return /[零一二三四五六七八九十两\d]+\s*(?:本|名|人|位)/;
    if (kind === 'place') return /(?:地点|地址|位于|会场|举办地)[^。；\n]{0,24}(?:楼|室|馆|厅|中心|公园|校区|广场|酒店|报告厅|图书馆)|(?:图书馆|报告厅|会议室|操场|公园|广场|校区)/;
    return null;
  }

  private static uniqueTokens(tokens: string[]): string[] {
    const set = new Set<string>();
    const out: string[] = [];
    for (const token of tokens) {
      if (token && !set.has(token)) { set.add(token); out.push(token); }
    }
    return out;
  }

  private static scoreWindow(text: string, context: SnippetQueryContext, tokens: string[], titleText: string, sectionTitle: string): SentenceWindow {
    // Titles, running heads and section labels repeat the query words without
    // answering it. Score the body copy, not the page furniture.
    let scoring = text.toLowerCase();
    const title = titleText.toLowerCase();
    if (title.length >= 2 && scoring.indexOf(title) >= 0) scoring = scoring.split(title).join(' ');
    const section = sectionTitle.toLowerCase();
    if (section.length >= 2 && scoring.indexOf(section) >= 0) scoring = scoring.split(section).join(' ');
    const terms: string[] = [];
    let score = 0;
    let hits = 0;
    for (const token of tokens) {
      if (token.length < 1 || scoring.indexOf(token) < 0) continue;
      hits++;
      const df = context.frequencies.get(token) || 0;
      score += 1.0 + Math.log(1.0 + context.corpusSize / (1.0 + df));
      if (terms.indexOf(token) < 0) terms.push(token);
    }
    if (tokens.length > 0) score += 2.0 * hits / tokens.length;
    let hasLongExact = false;
    for (const exact of context.exactTerms) if (exact.length >= 3 && /\D/.test(exact)) hasLongExact = true;
    for (const exact of context.exactTerms) {
      if (/^\d{1,3}$/.test(exact) && hasLongExact) continue;
      if (exact.length > 0 && scoring.replace(/\s/g, '').indexOf(exact.toLowerCase()) >= 0) {
        score += 2.0 + Math.min(2.0, exact.length * 0.15);
        if (terms.indexOf(exact) < 0) terms.push(exact);
      }
    }
    let expansionScore = 0;
    for (const expanded of context.expandedTerms) {
      if (expanded.length < 2 || scoring.indexOf(expanded) < 0) continue;
      const df = context.frequencies.get(expanded) || 0;
      const weight = df > 0 && df <= 1 ? 1.6 : df > 0 && df <= Math.max(1, Math.floor(context.corpusSize * 0.05)) ? 1.1 : 0.7;
      expansionScore += weight;
      if (terms.indexOf(expanded) < 0) terms.push(expanded);
    }
    score += Math.min(3.6, expansionScore);
    const pattern = SnippetBuilder.valuePattern(context.valueKind);
    if (pattern) {
      if (pattern.test(text)) {
        score += 3.0;
      } else if (context.valueKind === 'clock' && /[零一二三四五六七八九十百半两\d]+\s*(?:分钟|小时|个工作日|工作日|天|个月)/.test(text)) {
        score -= 0.6;
      }
    }
    score -= Math.min(2.0, text.length * 0.006);
    return { start: 0, end: 0, score: score, hits: hits, terms: terms };
  }

  private static fallbackUnit(units: SentenceUnit[], tokens: string[], text: string): SentenceUnit {
    let best: SentenceUnit = units[0];
    let bestScore = -1;
    const chars = new Set<string>();
    for (const token of tokens) {
      for (const ch of token) if (SnippetBuilder.COMMON_CHARS.indexOf(ch) < 0) chars.add(ch);
    }
    for (const unit of units) {
      let score = 0;
      for (const ch of chars) if (unit.text.indexOf(ch) >= 0) score++;
      // A short title is a poor answer when a body sentence exists.
      if (unit.text.trim().length <= 18 && units.length > 1) score -= 0.5;
      if (score > bestScore) { bestScore = score; best = unit; }
    }
    if (bestScore <= 0 && units.length > 1) {
      for (const unit of units) {
        if (unit.text.trim().length > 18) return unit;
      }
    }
    return best;
  }

  private static leadingSpaces(text: string): number {
    let count = 0;
    while (count < text.length && /\s/.test(text.charAt(count))) count++;
    return count;
  }

  private static trailingSpaces(text: string): number {
    let count = 0;
    while (count < text.length && /\s/.test(text.charAt(text.length - 1 - count))) count++;
    return count;
  }

  public static build(rawText: string, context: SnippetQueryContext, titleText: string = '', sectionTitle: string = ''): SnippetResult {
    const source = rawText || '';
    if (!source.trim()) return { text: '', start: 0, end: 0, terms: [], merged: false };
    if (source.trim().length <= 40) {
      const lead = SnippetBuilder.leadingSpaces(source);
      return { text: source.trim(), start: lead, end: lead + source.trim().length, terms: [], merged: false };
    }

    const units = SnippetBuilder.splitUnits(source);
    const tokens = SnippetBuilder.uniqueTokens(context.tokens);
    const windows: SentenceWindow[] = [];
    for (let i = 0; i < units.length; i++) {
      for (let count = 1; count <= 2 && i + count <= units.length; count++) {
        const start = units[i].start;
        const end = units[i + count - 1].end;
        if (count > 1 && end - start > 190) break;
        const scored = SnippetBuilder.scoreWindow(source.slice(start, end), context, tokens, titleText, sectionTitle);
        // Documents usually lead with the operative sentence; use a small
        // positional prior to break ties between equally scored sentences.
        if (i === 0) scored.score += 0.4;
        scored.start = start; scored.end = end;
        windows.push(scored);
      }
    }
    windows.sort((a: SentenceWindow, b: SentenceWindow) => b.score - a.score || (a.end - a.start) - (b.end - b.start));

    let best = windows[0];
    let merged = false;
    if (!best || best.score <= 0) {
      const unit = SnippetBuilder.fallbackUnit(units, tokens, source);
      const lead = SnippetBuilder.leadingSpaces(unit.text);
      const trail = SnippetBuilder.trailingSpaces(unit.text);
      return { text: unit.text.trim(), start: unit.start + lead, end: unit.end - trail, terms: [], merged: false };
    }

    // Merge an adjacent, nearly tied window; otherwise stop at the first
    // confident sentence. This is the convergence step that avoids showing a
    // whole page when one sentence carries the answer.
    for (let i = 1; i < windows.length; i++) {
      const other = windows[i];
      if (other.score < best.score * 0.82) continue;
      const overlaps = (other.start >= best.start && other.end <= best.end) || (best.start >= other.start && best.end <= other.end);
      if (overlaps) continue;
      const adjacent = Math.abs(other.start - best.end) <= 2 || Math.abs(best.start - other.end) <= 2;
      if (!adjacent) continue;
      const start = Math.min(best.start, other.start);
      const end = Math.max(best.end, other.end);
      if (end - start > 180) continue;
      best = { start: start, end: end, score: best.score + other.score * 0.35, hits: best.hits + other.hits, terms: best.terms.concat(other.terms) };
      merged = true;
      break;
    }

    let start = best.start;
    let end = best.end;
    let text = source.slice(start, end);
    if (text.length > SnippetBuilder.MAX_SNIPPET_CHARS) {
      const positions: number[] = [];
      for (const term of best.terms) {
        const at = text.toLowerCase().indexOf(term.toLowerCase());
        if (at >= 0) positions.push(at + Math.floor(term.length / 2));
      }
      const center = positions.length ? positions[Math.floor(positions.length / 2)] : Math.floor(text.length / 2);
      let localStart = Math.max(0, center - Math.floor(SnippetBuilder.MAX_SNIPPET_CHARS / 2));
      let localEnd = Math.min(text.length, localStart + SnippetBuilder.MAX_SNIPPET_CHARS);
      if (localEnd - localStart < SnippetBuilder.MAX_SNIPPET_CHARS) localStart = Math.max(0, localEnd - SnippetBuilder.MAX_SNIPPET_CHARS);
      start += localStart; end = start + (localEnd - localStart);
      text = source.slice(start, end);
    }

    const lead = SnippetBuilder.leadingSpaces(text);
    start += lead;
    text = text.trim();
    end = start + text.length;
    const terms = SnippetBuilder.uniqueTokens(best.terms);
    return { text: text, start: start, end: end, terms: terms, merged: merged };
  }
}
