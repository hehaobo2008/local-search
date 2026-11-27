/**
 * Offline CJK keyword/BM25 search core (pure TypeScript, no Node/HTTP/FS).
 *
 * Tokenizer contract (documented, intentionally different from the old
 * jieba + BGE + RRF pipeline):
 *  - ASCII letters/digits: one lowercased token per maximal run;
 *  - CJK characters (U+3400-U+4DBF, U+4E00-U+9FFF, U+F900-U+FAFF):
 *    one unigram token per character plus one bigram token for each pair of
 *    adjacent characters inside the same CJK run;
 *  - everything else acts as a separator.
 *
 * Scoring contract: standard positive-IDF BM25, k1=1.2, b=0.75.
 * Repeated query tokens are accumulated once per occurrence (standard BM25
 * query-term sum), so a term repeated in the input contributes repeatedly.
 * Ties are broken deterministically by article_id ascending.
 * The core returns candidate clauses only; it never generates answers and a
 * keyword miss never asserts that no semantic answer exists.
 */

export const BM25_K1: number = 1.2;
export const BM25_B: number = 0.75;
export const DEFAULT_TOP_K: number = 7;
export const DEFAULT_UNIT_CHARS: number = 400;
export const DEFAULT_TOTAL_CHARS: number = 2800;

export const CANDIDATE_NOTE: string =
  '候选条款，需核对原文；本内核不判定充分依据，也不生成答案。';
export const NO_CANDIDATE_NOTE: string =
  '未找到关键词候选；关键词得分不能断言无语义答案。';
export const EMPTY_QUERY_NOTE: string = '查询为空或仅含分隔符，未执行检索。';

export enum SearchStatus {
  OK = 'ok',
  EMPTY_QUERY = 'empty_query',
  NO_KEYWORD_CANDIDATES = 'no_keyword_candidates'
}

export interface ArticleRecord {
  articleId: string;
  docId: string;
  docTitle: string;
  versionId: string;
  articleNo: string;
  chapter: string;
  text: string;
  anchor: string;
  pdfPageStart: number;
  pdfPagesAll: number[];
  sourceUrl: string;
  sha256: string;
}

export interface SearchOptions {
  topK?: number;
  unitCharBudget?: number;
  totalCharBudget?: number;
}

export interface SearchHit {
  articleId: string;
  docId: string;
  docTitle: string;
  versionId: string;
  articleNo: string;
  chapter: string;
  anchor: string;
  pdfPageStart: number;
  pdfPagesAll: number[];
  sourceUrl: string;
  sha256: string;
  score: number;
  snippet: string;
  shownChars: number;
  truncated: boolean;
  fullText: string;
}

export interface SearchResponse {
  query: string;
  tokens: string[];
  status: SearchStatus;
  hits: SearchHit[];
  totalShownChars: number;
  note: string;
}

interface DocEntry {
  record: ArticleRecord;
  length: number;
  termFreq: Map<string, number>;
}

function isAsciiLetterDigit(code: number): boolean {
  return (code >= 48 && code <= 57) ||
    (code >= 65 && code <= 90) ||
    (code >= 97 && code <= 122);
}

function isCjk(code: number): boolean {
  return (code >= 0x3400 && code <= 0x4DBF) ||
    (code >= 0x4E00 && code <= 0x9FFF) ||
    (code >= 0xF900 && code <= 0xFAFF);
}

export function tokenize(text: string): string[] {
  const tokens: string[] = [];
  let ascii = '';
  let previousCjk = '';
  let hasPreviousCjk = false;

  const flushAscii = (): void => {
    if (ascii.length > 0) {
      tokens.push(ascii.toLowerCase());
      ascii = '';
    }
  };

  for (let index = 0; index < text.length; index++) {
    const code = text.charCodeAt(index);
    if (isAsciiLetterDigit(code)) {
      hasPreviousCjk = false;
      ascii += text.charAt(index);
      continue;
    }
    if (isCjk(code)) {
      flushAscii();
      const char = text.charAt(index);
      tokens.push(char);
      if (hasPreviousCjk) {
        tokens.push(previousCjk + char);
      }
      previousCjk = char;
      hasPreviousCjk = true;
      continue;
    }
    flushAscii();
    hasPreviousCjk = false;
  }
  flushAscii();
  return tokens;
}

export class Bm25SearchCore {
  private docs: DocEntry[];
  private df: Map<string, number>;
  private avgdl: number;
  private corpusSize: number;

  constructor(articles: ArticleRecord[]) {
    this.docs = [];
    this.df = new Map<string, number>();
    this.corpusSize = 0;
    this.avgdl = 0.0;
    const seen: Set<string> = new Set<string>();

    for (const article of articles) {
      if (article.articleId.length === 0) {
        throw new Error('articleId must not be empty');
      }
      if (seen.has(article.articleId)) {
        throw new Error('duplicate articleId: ' + article.articleId);
      }
      seen.add(article.articleId);
      if (article.text.length === 0) {
        throw new Error('empty article text: ' + article.articleId);
      }
      const tokens = tokenize(article.text);
      const termFreq = new Map<string, number>();
      for (const token of tokens) {
        const current = termFreq.get(token);
        termFreq.set(token, current === undefined ? 1 : current + 1);
      }
      termFreq.forEach((_count: number, term: string) => {
        const df = this.df.get(term);
        this.df.set(term, df === undefined ? 1 : df + 1);
      });
      this.docs.push({
        record: article,
        length: tokens.length,
        termFreq: termFreq
      });
    }
    this.corpusSize = this.docs.length;
    if (this.corpusSize === 0) {
      throw new Error('corpus must not be empty');
    }
    let totalLength = 0;
    for (const doc of this.docs) {
      totalLength += doc.length;
    }
    this.avgdl = totalLength / this.corpusSize;
  }

  private idf(term: string): number {
    const df = this.df.get(term);
    if (df === undefined) {
      return 0.0;
    }
    return Math.log(1.0 + (this.corpusSize - df + 0.5) / (df + 0.5));
  }

  private scoreDocument(doc: DocEntry, tokens: string[]): number {
    let score = 0.0;
    for (const term of tokens) {
      const tf = doc.termFreq.get(term);
      if (tf === undefined) {
        continue;
      }
      const denominator = tf + BM25_K1 *
        (1.0 - BM25_B + BM25_B * doc.length / this.avgdl);
      score += this.idf(term) * (tf * (BM25_K1 + 1.0)) / denominator;
    }
    return score;
  }

  search(query: string, options?: SearchOptions): SearchResponse {
    const topK = options !== undefined && options.topK !== undefined
      ? options.topK : DEFAULT_TOP_K;
    const unitChars = options !== undefined && options.unitCharBudget !== undefined
      ? options.unitCharBudget : DEFAULT_UNIT_CHARS;
    const totalChars = options !== undefined && options.totalCharBudget !== undefined
      ? options.totalCharBudget : DEFAULT_TOTAL_CHARS;
    if (!Number.isInteger(topK) || topK <= 0) {
      throw new Error('topK must be a positive integer');
    }
    if (!Number.isInteger(unitChars) || unitChars <= 0) {
      throw new Error('unitCharBudget must be a positive integer');
    }
    if (!Number.isInteger(totalChars) || totalChars <= 0) {
      throw new Error('totalCharBudget must be a positive integer');
    }

    const tokens = tokenize(query);
    if (tokens.length === 0) {
      return {
        query: query,
        tokens: [],
        status: SearchStatus.EMPTY_QUERY,
        hits: [],
        totalShownChars: 0,
        note: EMPTY_QUERY_NOTE
      };
    }

    const scored: DocEntry[] = [];
    const scores: number[] = [];
    for (const doc of this.docs) {
      const score = this.scoreDocument(doc, tokens);
      if (score > 0.0) {
        scored.push(doc);
        scores.push(score);
      }
    }

    const order: number[] = [];
    for (let index = 0; index < scored.length; index++) {
      order.push(index);
    }
    order.sort((left: number, right: number): number => {
      if (scores[right] !== scores[left]) {
        return scores[right] - scores[left];
      }
      return scored[left].record.articleId < scored[right].record.articleId ? -1 : 1;
    });

    const hits: SearchHit[] = [];
    let remaining = totalChars;
    const limit = Math.min(topK, order.length);
    for (let position = 0; position < limit; position++) {
      const index = order[position];
      const doc = scored[index];
      const allowed = Math.min(unitChars, remaining, doc.record.text.length);
      if (allowed <= 0) {
        break;
      }
      const snippet = doc.record.text.slice(0, allowed);
      hits.push({
        articleId: doc.record.articleId,
        docId: doc.record.docId,
        docTitle: doc.record.docTitle,
        versionId: doc.record.versionId,
        articleNo: doc.record.articleNo,
        chapter: doc.record.chapter,
        anchor: doc.record.anchor,
        pdfPageStart: doc.record.pdfPageStart,
        pdfPagesAll: doc.record.pdfPagesAll,
        sourceUrl: doc.record.sourceUrl,
        sha256: doc.record.sha256,
        score: scores[index],
        snippet: snippet,
        shownChars: allowed,
        truncated: allowed < doc.record.text.length,
        fullText: doc.record.text
      });
      remaining -= allowed;
      if (remaining <= 0) {
        break;
      }
    }

    return {
      query: query,
      tokens: tokens,
      status: hits.length > 0 ? SearchStatus.OK : SearchStatus.NO_KEYWORD_CANDIDATES,
      hits: hits,
      totalShownChars: totalChars - remaining,
      note: hits.length > 0 ? CANDIDATE_NOTE : NO_CANDIDATE_NOTE
    };
  }

  stats(): { corpusSize: number; avgdl: number; vocabulary: number } {
    return {
      corpusSize: this.corpusSize,
      avgdl: this.avgdl,
      vocabulary: this.df.size
    };
  }
}