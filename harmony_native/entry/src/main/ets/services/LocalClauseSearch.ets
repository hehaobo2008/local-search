import { common } from '@kit.AbilityKit';
import { util } from '@kit.ArkTS';
import { BundledTextEmbedding } from './BundledTextEmbedding';
import { SqliteClauseStore } from './SqliteClauseStore';
import { Sag2RetrievalFlow } from './Sag2RetrievalFlow';
import { MockLocalLlmBridge } from './MockLocalLlmBridge';
import { ClauseReader, QueryEmbedder } from './Sag2Types';
import { LocalLlmBridge } from './LocalLlmBridge';

export interface PublicClause {
  article_id: string; doc_id: string; doc_title: string; version_id: string; article_no: string;
  text: string; chapter: string; anchor: string; pdf_page_start: number; pdf_pages_all: number[]; source_url: string; sha256: string;
}
interface Fixture { articles: PublicClause[] }
export interface LocalHit { row: PublicClause; lexical: number; semantic: number; fusion: number; lexicalRank: number | null; denseRank: number | null; lexicalPart: number; densePart: number }
export interface LocalRun {
  hits: LocalHit[]; neural: boolean; indexed: number; dimension: number; queryNorm: number;
  embedMs: number; indexMs: number; totalMs: number; error: string;
}
export class LocalClauseSearch {
  private model: BundledTextEmbedding = new BundledTextEmbedding();
  private rows: PublicClause[] = [];
  private terms: Map<string, number>[] = [];
  private lengths: number[] = [];
  private documentFrequency: Map<string, number> = new Map<string, number>();
  private vectors: number[][] = [];
  private ready: boolean = false;

  private words(text: string): string[] {
    const out: string[] = [];
    const parts: string[] = text.toLowerCase().match(/[\u3400-\u9fff]+|[a-z0-9]+/g) ?? [];
    for (const part of parts) {
      if (/^[\u3400-\u9fff]+$/.test(part)) {
        for (let i: number = 0; i < part.length; i++) {
          out.push(part[i]);
          if (i + 1 < part.length) out.push(part.substring(i, i + 2));
        }
      } else { out.push(part); }
    }
    return out;
  }
  public async load(ctx: common.UIAbilityContext): Promise<number> {
    if (this.rows.length > 0) return this.rows.length;
    const bytes = await ctx.resourceManager.getRawFileContent('offline/public_clause_fixture.json');
    const fixture: Fixture = JSON.parse(util.TextDecoder.create('utf-8').decodeToString(bytes)) as Fixture;
    if (fixture.articles.length !== 12) throw new Error('public_fixture_count');
    for (const clause of fixture.articles) {
      if (!clause.text || !clause.article_no || !clause.source_url.startsWith('https://')) throw new Error('public_fixture_schema');
      const words = this.words(clause.doc_title + ' ' + clause.text);
      const tf = new Map<string, number>();
      for (const w of words) tf.set(w, (tf.get(w) ?? 0) + 1);
      tf.forEach((_v: number, w: string): void => {
        this.documentFrequency.set(w, (this.documentFrequency.get(w) ?? 0) + 1);
      });
      this.terms.push(tf);
      this.lengths.push(words.length);
    }
    this.rows = fixture.articles;
    return this.rows.length;
  }
  private norm(v: number[]): number {
    if (v.length !== 512) throw new Error('embedding_bad_dimension');
    let squares: number = 0;
    for (const x of v) {
      if (!Number.isFinite(x)) throw new Error('embedding_nonfinite');
      squares += x * x;
    }
    const norm = Math.sqrt(squares);
    if (Math.abs(norm - 1) > 0.001) throw new Error('embedding_bad_unit_norm');
    return norm;
  }
  private cosine(a: number[], b: number[]): number {
    let dot: number = 0;
    for (let i: number = 0; i < 512; i++) dot += a[i] * b[i];
    return dot;
  }
  private bm25(q: Set<string>, i: number, avg: number): number {
    let score: number = 0;
    q.forEach((w: string): void => {
      const freq = this.terms[i].get(w) ?? 0;
      if (freq <= 0) return;
      const df = this.documentFrequency.get(w) ?? 0;
      const idf = Math.log(1 + (this.rows.length - df + 0.5) / (df + 0.5));
      score += idf * freq * 2.2 / (freq + 1.2 * (0.25 + 0.75 * this.lengths[i] / avg));
    });
    return score;
  }
  private async prepare(ctx: common.UIAbilityContext): Promise<void> {
    if (!this.ready) { await this.model.load(ctx); this.ready = true; }
    if (this.vectors.length === this.rows.length) return;
    const fresh: number[][] = [];
    for (const row of this.rows) {
      const v: number[] = await this.model.getEmbedding(row.text);
      this.norm(v);
      fresh.push(v);
    }
    this.vectors = fresh;
  }
  public async check(ctx: common.UIAbilityContext): Promise<number> {
    await this.load(ctx);
    await this.prepare(ctx);
    return this.vectors.length;
  }
  public async search(ctx: common.UIAbilityContext, query: string, topK: number = 4): Promise<LocalRun> {
    const started = Date.now();
    await this.load(ctx);
    let qv: number[] = [];
    let qnorm: number = 0;
    let error: string = '';
    let indexMs: number = 0;
    let embedMs: number = 0;
    try {
      const beginIndex = Date.now();
      await this.prepare(ctx);
      indexMs = Date.now() - beginIndex;
      const beginEmbed = Date.now();
      qv = await this.model.getEmbedding('为这个句子生成表示以用于检索相关文章：' + query);
      qnorm = this.norm(qv);
      embedMs = Date.now() - beginEmbed;
    } catch (e) {
      qv = [];
      error = String(e);
    }
    const neural: boolean = qv.length === 512 && this.vectors.length === this.rows.length;
    const q = new Set<string>(this.words(query));
    let totalLength: number = 0;
    for (const n of this.lengths) totalLength += n;
    const avg = Math.max(1, totalLength / this.lengths.length);
    const scores: LocalHit[] = [];
    for (let i: number = 0; i < this.rows.length; i++) {
      const hit: LocalHit = { row: this.rows[i], lexical: this.bm25(q, i, avg),
        semantic: neural ? this.cosine(qv, this.vectors[i]) : 0, fusion: 0, lexicalRank: null, denseRank: null, lexicalPart: 0, densePart: 0 };
      scores.push(hit);
    }
    const ranks: LocalHit[] = scores.filter((x: LocalHit): boolean => x.lexical > 0)
      .sort((a: LocalHit, b: LocalHit): number => b.lexical - a.lexical);
    for (let i: number = 0; i < ranks.length; i++) {
      ranks[i].lexicalRank = i + 1; ranks[i].lexicalPart = 1 / (61 + i); ranks[i].fusion += ranks[i].lexicalPart;
    }
    if (neural) {
      const sr: LocalHit[] = scores.slice().sort((a: LocalHit, b: LocalHit): number => b.semantic - a.semantic);
      for (let i: number = 0; i < sr.length; i++) {
        sr[i].denseRank = i + 1; sr[i].densePart = 1 / (61 + i); sr[i].fusion += sr[i].densePart;
      }
    }
    const hits: LocalHit[] = scores.filter((x: LocalHit): boolean => x.fusion > 0)
      .sort((a: LocalHit, b: LocalHit): number => b.fusion - a.fusion).slice(0, topK);
    return { hits: hits, neural: neural, indexed: this.vectors.length, dimension: qv.length,
      queryNorm: qnorm, embedMs: embedMs, indexMs: indexMs, totalMs: Date.now() - started, error: error };
  }
}
// SAG2 store-backed 检索入口：以只读 ls_corpus.db + vectors.f32 取代 12 条夹具硬编码。
// 总规划师联调时用 createClauseStore() 打开资产、BundledTextEmbedding 作 QueryEmbedder、真实 Qwen 桥替换 Mock。
export function createClauseStore(): SqliteClauseStore {
  return new SqliteClauseStore();
}

export function createMockLlmBridge(): LocalLlmBridge {
  return new MockLocalLlmBridge();
}

export function createSag2Flow(reader: ClauseReader, embedder: QueryEmbedder, bridge: LocalLlmBridge): Sag2RetrievalFlow {
  return new Sag2RetrievalFlow(reader, embedder, bridge);
}
