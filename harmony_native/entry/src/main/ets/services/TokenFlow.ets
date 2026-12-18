// 冻结 SQL 词流规范复刻（contracts/corpus_schema.sql 第 52-70 行；参考 01-builder/token_flow.py、fts_query.py）。
// 必须与建库端逐词一致：ASCII 字母/数字整体小写，中文单字+相邻双字 Bigram，其他字符分隔；
// 之后按源顺序追加受保护完整词元（第X条/章/节 归一化为 ASCII 十进制的“第16条”；多级小数各前导零照录）。

const CJK_RANGES: number[][] = [[0x3400, 0x4DBF], [0x4E00, 0x9FFF], [0xF900, 0xFAFF]];

function buildCnDigits(): Map<string, number> {
  const digits: Map<string, number> = new Map<string, number>();
  digits.set('零', 0); digits.set('一', 1); digits.set('二', 2); digits.set('三', 3); digits.set('四', 4);
  digits.set('五', 5); digits.set('六', 6); digits.set('七', 7); digits.set('八', 8); digits.set('九', 9);
  return digits;
}
const CN_DIGITS: Map<string, number> = buildCnDigits();
const ARTICLE_PARTS: RegExp = /^(第)([一二三四五六七八九十百零0-9]+)([条章节])$/;
const LEADING_ARTICLE_LABEL: RegExp = /^\s*第[一二三四五六七八九十百零0-9]+[条章节][\s\u3000\xa0]*/;

export function isAsciiLetterDigit(ch: string): boolean {
  const code: number = ch.codePointAt(0) ?? 0;
  return (code >= 0x30 && code <= 0x39) || (code >= 0x41 && code <= 0x5A) || (code >= 0x61 && code <= 0x7A);
}

export function isCjk(ch: string): boolean {
  const code: number = ch.codePointAt(0) ?? 0;
  for (const range of CJK_RANGES) {
    if (code >= range[0] && code <= range[1]) return true;
  }
  return false;
}

// Unicode 十进制数字（Nd）各区块起点，每块为连续的 0..9 十个码点。
const ND_BLOCK_STARTS: number[] = [
  0x0030, 0x0660, 0x06F0, 0x07C0, 0x0966, 0x09E6, 0x0A66, 0x0AE6, 0x0B66, 0x0BE6,
  0x0C66, 0x0CE6, 0x0D66, 0x0DE6, 0x0E50, 0x0ED0, 0x0F20, 0x1040, 0x1090, 0x17E0,
  0x1810, 0x1946, 0x19D0, 0x1A80, 0x1A90, 0x1B50, 0x1BB0, 0x1C40, 0x1C50, 0xA620,
  0xA8D0, 0xA900, 0xA9D0, 0xA9F0, 0xAA50, 0xABF0, 0xFF10, 0x104A0, 0x10D30, 0x11066,
  0x110F0, 0x11136, 0x111D0, 0x112F0, 0x11450, 0x114D0, 0x11650, 0x116C0, 0x11730, 0x118E0,
  0x11950, 0x11C50, 0x11D50, 0x11DA0, 0x11F50, 0x16A60, 0x16AC0, 0x16B50, 0x1D7CE, 0x1D7D8, 0x1D7E2,
  0x1D7EC, 0x1D7F6, 0x1E140, 0x1E2F0, 0x1E4F0, 0x1E950, 0x1FBF0
];

function ndDigitValue(code: number): number {
  for (const start of ND_BLOCK_STARTS) {
    if (code >= start && code < start + 10) return code - start;
  }
  return -1;
}

// 将 Unicode 十进制数字（Nd）按其数字值映射为 ASCII 0-9（例如 １６ → 16、٣ → 3）。
export function normalizeUnicodeDigits(text: string): string {
  let out: string = '';
  for (const ch of text) {
    const value: number = ndDigitValue(ch.codePointAt(0) ?? 0);
    out += value >= 0 ? String(value) : ch;
  }
  return out;
}

function chineseNumberBodyToAscii(body: string): string {
  const hasWeight: boolean = body.includes('十') || body.includes('百');
  if (!hasWeight) {
    let digits: string = '';
    for (const ch of body) {
      const value: number | undefined = CN_DIGITS.get(ch);
      if (value !== undefined) { digits += String(value); continue; }
      const code: number = ch.codePointAt(0) ?? 0;
      if (code >= 0x30 && code <= 0x39) { digits += ch; continue; }
      throw new Error('not_a_decimal_digit');
    }
    const stripped: string = digits.replace(/^0+/, '');
    return stripped.length > 0 ? stripped : '0';
  }
  let total: number = 0;
  let current: number = 0;
  for (const ch of body) {
    const value: number | undefined = CN_DIGITS.get(ch);
    if (value !== undefined) { current = value; continue; }
    const code: number = ch.codePointAt(0) ?? 0;
    if (code >= 0x30 && code <= 0x39) { current = code - 0x30; continue; }
    if (ch === '十') { total += (current > 0 ? current : 1) * 10; current = 0; continue; }
    if (ch === '百') { total += (current > 0 ? current : 1) * 100; current = 0; continue; }
    throw new Error('not_a_numeral_character');
  }
  total += current;
  return String(total);
}

export function canonicalArticleToken(raw: string): string {
  const match: RegExpMatchArray | null = raw.match(ARTICLE_PARTS);
  if (match === null) throw new Error('not_an_article_token');
  return match[1] + chineseNumberBodyToAscii(match[2]) + match[3];
}

export function tokenizeBase(text: string): string[] {
  const tokens: string[] = [];
  let asciiRun: string[] = [];
  let previousCjk: string = '';
  let hasPreviousCjk: boolean = false;
  for (const ch of text) {
    if (isAsciiLetterDigit(ch)) {
      hasPreviousCjk = false;
      asciiRun.push(ch);
      continue;
    }
    if (isCjk(ch)) {
      if (asciiRun.length > 0) { tokens.push(asciiRun.join('').toLowerCase()); asciiRun = []; }
      tokens.push(ch);
      if (hasPreviousCjk) tokens.push(previousCjk + ch);
      previousCjk = ch;
      hasPreviousCjk = true;
      continue;
    }
    if (asciiRun.length > 0) { tokens.push(asciiRun.join('').toLowerCase()); asciiRun = []; }
    hasPreviousCjk = false;
  }
  if (asciiRun.length > 0) tokens.push(asciiRun.join('').toLowerCase());
  return tokens;
}

interface ProtectedMatch {
  start: number;
  end: number;
  token: string;
}

export function extractProtectedTokens(text: string): string[] {
  const normalized: string = normalizeUnicodeDigits(text);
  const matches: ProtectedMatch[] = [];
  const articlePattern: RegExp = /第[一二三四五六七八九十百零0-9]+[条章节]/g;
  let article: RegExpExecArray | null = articlePattern.exec(normalized);
  while (article !== null) {
    matches.push({ start: article.index, end: article.index + article[0].length, token: canonicalArticleToken(article[0]) });
    article = articlePattern.exec(normalized);
  }
  const decimalPattern: RegExp = /[0-9]+(?:\.[0-9]+)+/g;
  let decimal: RegExpExecArray | null = decimalPattern.exec(normalized);
  while (decimal !== null) {
    matches.push({ start: decimal.index, end: decimal.index + decimal[0].length, token: decimal[0] });
    decimal = decimalPattern.exec(normalized);
  }
  matches.sort((a: ProtectedMatch, b: ProtectedMatch): number => {
    if (a.start !== b.start) return a.start - b.start;
    if (a.end !== b.end) return a.end - b.end;
    return a.token < b.token ? -1 : (a.token > b.token ? 1 : 0);
  });
  return matches.map((item: ProtectedMatch): string => item.token);
}

export function tokenize(text: string): string[] {
  const base: string[] = tokenizeBase(text);
  const protectedTokens: string[] = extractProtectedTokens(text);
  return base.concat(protectedTokens);
}

export function tokenizeToFtsColumn(text: string): string {
  return tokenize(text).join(' ');
}

// 逐词加双引号，内部双引号转义为 ""（参数化 MATCH 的字面量短语绑定）。
export function quoteFtsPhrase(term: string): string {
  return '"' + term.replace(/"/g, '""') + '"';
}

export function buildMatchExpression(terms: string[]): string {
  const quoted: string[] = [];
  for (const term of terms) {
    if (term) quoted.push(quoteFtsPhrase(term));
  }
  return quoted.join(' ');
}

// 召回用 OR 组合：每个词元独立加双引号，整体作为单个绑定参数；去重保序。
export function buildOrMatchExpression(terms: string[]): string {
  const quoted: string[] = [];
  const seen: Set<string> = new Set<string>();
  for (const term of terms) {
    if (term && !seen.has(term)) { seen.add(term); quoted.push(quoteFtsPhrase(term)); }
  }
  return quoted.join(' OR ');
}

export function stripLeadingArticleLabel(text: string): string {
  return text.replace(LEADING_ARTICLE_LABEL, '');
}

export function extractArticleReferences(text: string): string[] {
  const normalized: string = normalizeUnicodeDigits(text);
  const references: string[] = [];
  const seen: Set<string> = new Set<string>();
  const articlePattern: RegExp = /第[一二三四五六七八九十百零0-9]+[条章节]/g;
  let match: RegExpExecArray | null = articlePattern.exec(normalized);
  while (match !== null) {
    const token: string = canonicalArticleToken(match[0]);
    if (token.endsWith('条') && !seen.has(token)) { references.push(token); seen.add(token); }
    match = articlePattern.exec(normalized);
  }
  return references;
}

export function canonicalArticleLabel(label: string): string {
  const normalized: string = normalizeUnicodeDigits(label.trim());
  if (!ARTICLE_PARTS.test(normalized)) throw new Error('not_an_article_label');
  return canonicalArticleToken(normalized);
}