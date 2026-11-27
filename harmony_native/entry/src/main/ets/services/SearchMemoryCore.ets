import { ContentChunk, DocumentEntity, HybridSearchResult, ParsedQuery } from '../models/DomainModels';
import { HybridSearchResponse } from './HybridRetrievalEngine';
import { chunkMetadata } from './ChunkSnapshot';

export interface TextRange { start: number; end: number; lower: boolean; }
export interface CachedResult {
  docId: string; chunkId: string; fingerprint: string; contentHash: string;
  presentation: string; highlights: TextRange[]; snippetTerms: TextRange[];
}
export interface CacheEnvelope {
  schema: number; key: string; epoch: string; generation: string; created: number; expires: number;
  ceApplied: boolean; truncated: boolean; results: CachedResult[];
}
export interface SearchMemoryKey {
  query: string; language: string; scope: string; historical: boolean; mode: string;
  generation: string; model: string; ce: boolean; profile: string;
}
export interface LearningRecord {
  key: string; query: string; chunkId: string; docId: string; contentHash: string;
  value: number; at: number;
}
export interface ResultPresentation {
  id: string; finalScore: number; rrfScore: number; bm25Score: number; fuzzyScore: number;
  semanticScore: number; bm25Rank: number; fuzzyRank: number; semanticRank: number;
  conditionCoverageScore: number; isWeakMatch: boolean; weakReason: string; isCrossLingual: boolean;
  matchTags: string[]; confidence: string; confidenceReasons: string[];
  snippetStart?: number; snippetEnd?: number; textReviewScore?: number; textReviewState?: string;
  experimentCeScore?: number; experimentRankBefore?: number; experimentRankAfter?: number;
  versionAmbiguity?: boolean; versionLabels?: string; identityAmbiguity?: boolean; identityCount?: number;
  localRankBefore?: number; localRankAfter?: number;
}

export class SearchMemoryCore {
  public static readonly PIPELINE: string = 'hcs-v38-hybrid-20261022-memory1';
  public static keyFields(key: SearchMemoryKey): string {
    // Deterministic field encoding; trimming only, preserving case, versions,
    // identifiers, negation and all internal whitespace. No approximate hits.
    return JSON.stringify([1, 'local-single-user', key.query.trim(), key.language, key.scope, key.historical,
      key.mode, 20, key.generation, SearchMemoryCore.PIPELINE, key.model, 'wordpiece-pinned-v1',
      key.ce ? 'rocketqa-b4137ce9-top28-50:50-preserve' : 'legacy-no-ce', key.profile]);
  }
  public static textHash(text: string): string {
    let value = 2166136261;
    for (let i = 0; i < text.length; i++) { value ^= text.charCodeAt(i); value = Math.imul(value, 16777619); }
    return (value >>> 0).toString(16);
  }
  private static ranges(terms: string[], text: string): TextRange[] {
    const output: TextRange[] = [];
    for (const term of terms) {
      if (!term) continue;
      const start = text.toLowerCase().indexOf(term.toLowerCase());
      if (start >= 0) output.push({ start: start, end: start + term.length, lower: term === term.toLowerCase() });
    }
    return output;
  }
  public static freeze(result: HybridSearchResult): CachedResult {
    const p: ResultPresentation = {
      id: result.id, finalScore: result.finalScore, rrfScore: result.rrfScore, bm25Score: result.bm25Score,
      fuzzyScore: result.fuzzyScore, semanticScore: result.semanticScore, bm25Rank: result.bm25Rank,
      fuzzyRank: result.fuzzyRank, semanticRank: result.semanticRank, conditionCoverageScore: result.conditionCoverageScore,
      isWeakMatch: result.isWeakMatch, weakReason: result.weakReason, isCrossLingual: result.isCrossLingual,
      matchTags: result.matchTags, confidence: result.confidence, confidenceReasons: result.confidenceReasons,
      snippetStart: result.snippetStart, snippetEnd: result.snippetEnd, textReviewScore: result.textReviewScore,
      textReviewState: result.textReviewState, experimentCeScore: result.experimentCeScore,
      experimentRankBefore: result.experimentRankBefore, experimentRankAfter: result.experimentRankAfter,
      versionAmbiguity: result.versionAmbiguity, versionLabels: result.versionLabels,
      identityAmbiguity: result.identityAmbiguity, identityCount: result.identityCount,
      localRankBefore: result.localRankBefore, localRankAfter: result.localRankAfter
    };
    return { docId: result.doc.id, chunkId: result.chunk.id, fingerprint: result.doc.sha256Fingerprint,
      contentHash: SearchMemoryCore.textHash(result.chunk.rawText), presentation: JSON.stringify(p),
      highlights: SearchMemoryCore.ranges(result.highlightTerms || [], result.chunk.rawText),
      snippetTerms: SearchMemoryCore.ranges(result.snippetTerms || [], result.chunk.rawText) };
  }
  public static restore(entry: CacheEnvelope, parsed: ParsedQuery, chunks: ContentChunk[], documents: DocumentEntity[],
    scope: string, historical: boolean): HybridSearchResponse | null {
    if (!Array.isArray(entry.results) || entry.results.length > 20) return null;
    const results: HybridSearchResult[] = [];
    for (const ref of entry.results) {
      const doc = documents.find((item: DocumentEntity) => item.id === ref.docId);
      const chunk = chunks.find((item: ContentChunk) => item.id === ref.chunkId && item.docId === ref.docId);
      if (!doc || !chunk || doc.accessibilityStatus !== 'accessible' || doc.sha256Fingerprint !== ref.fingerprint ||
        SearchMemoryCore.textHash(chunk.rawText) !== ref.contentHash) return null;
      const filter = parsed.explicitVersionFilter;
      if (filter === 'historical' && doc.versionStatus !== 'historical') return null;
      if (filter && filter !== 'historical' && !doc.versionLabel.toLowerCase().includes(filter)) return null;
      if (!filter && !historical && !doc.isLatestVersion) return null;
      if (scope !== '全部资料' && scope !== '中英跨语言' && doc.folderName !== scope && !doc.folderName.startsWith(scope + '/')) return null;
      if (scope === '中英跨语言' && chunk.language !== 'en' && chunk.language !== 'mixed' && parsed.detectedLanguage !== 'en') return null;
      const result = JSON.parse(ref.presentation) as HybridSearchResult;
      if (result.id !== chunk.id || !Number.isFinite(result.finalScore) || !Number.isFinite(result.rrfScore) ||
        !Number.isFinite(result.bm25Score) || !Number.isFinite(result.fuzzyScore) || !Number.isFinite(result.semanticScore) ||
        !['high', 'medium', 'low'].includes(result.confidence) || typeof result.isWeakMatch !== 'boolean' ||
        typeof result.weakReason !== 'string' || typeof result.isCrossLingual !== 'boolean' ||
        !Array.isArray(result.matchTags) || !Array.isArray(result.confidenceReasons) ||
        !result.matchTags.every((value: string) => typeof value === 'string' && value.length < 1024) ||
        !result.confidenceReasons.every((value: string) => typeof value === 'string' && value.length < 1024)) return null;
      result.chunk = chunkMetadata(chunk); result.doc = JSON.parse(JSON.stringify(doc)) as DocumentEntity;
      const start = result.snippetStart; const end = result.snippetEnd;
      if (start !== undefined && end !== undefined) {
        if (start < 0 || end < start || end > chunk.rawText.length) return null;
        result.snippet = chunk.rawText.slice(start, end);
      }
      result.highlightTerms = SearchMemoryCore.restoreRanges(ref.highlights, chunk.rawText);
      result.snippetTerms = SearchMemoryCore.restoreRanges(ref.snippetTerms, chunk.rawText);
      result.userFeedback = 'none'; results.push(result);
    }
    return { results: results, parsedQuery: parsed, truncated: entry.truncated, candidatePool: results };
  }
  private static restoreRanges(ranges: TextRange[], text: string): string[] {
    return ranges.filter((range: TextRange) => range.start >= 0 && range.end >= range.start && range.end <= text.length)
      .map((range: TextRange) => range.lower ? text.slice(range.start, range.end).toLowerCase() : text.slice(range.start, range.end));
  }
  public static feedbackValue(records: LearningRecord[], query: string, result: HybridSearchResult, now: number): number {
    const record = records.find((item: LearningRecord) => item.query === query && item.chunkId === result.chunk.id &&
      item.docId === result.doc.id && item.contentHash === SearchMemoryCore.textHash(result.chunk.rawText));
    return record && now - record.at < 90 * 86400000 && now >= record.at
      ? record.value * Math.pow(0.5, (now - record.at) / (30 * 86400000)) : 0;
  }
  public static compatible(left: HybridSearchResult, right: HybridSearchResult): boolean {
    // Only neighbours in the same document/version/evidence tier can swap.
    // No learned signal can elevate a weak result across an evidence tier or
    // choose a different entity/version/document on the user's behalf.
    return left.doc.logicalDocId === right.doc.logicalDocId && left.doc.id === right.doc.id &&
      left.doc.versionLabel === right.doc.versionLabel && left.confidence === right.confidence &&
      left.isWeakMatch === right.isWeakMatch && left.versionAmbiguity === right.versionAmbiguity &&
      left.identityAmbiguity === right.identityAmbiguity &&
      Math.abs(left.finalScore - right.finalScore) <= Math.max(0.03, Math.abs(left.finalScore) * 0.1);
  }
  public static personalize(results: HybridSearchResult[], records: LearningRecord[], query: string, now: number): HybridSearchResult[] {
    const output = results.slice(); const moved = new Set<string>();
    for (let i = 1; i < output.length; i++) {
      const left = output[i - 1]; const right = output[i];
      if (!moved.has(left.id) && !moved.has(right.id) && SearchMemoryCore.compatible(left, right) &&
        SearchMemoryCore.feedbackValue(records, query, right, now) - SearchMemoryCore.feedbackValue(records, query, left, now) > 0.05) {
        output[i - 1] = right; output[i] = left; moved.add(left.id); moved.add(right.id);
      }
    }
    return output;
  }
}
