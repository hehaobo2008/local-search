import { ContentChunk, DocumentEntity } from '../models/DomainModels';
import { HybridRetrievalEngine } from './HybridRetrievalEngine';

export interface DraftPrediction {
  count: number; ids: string[]; weights: number[]; added: number; removed: number;
  reusedTerms: number; newProbes: number; prefixRefinements: number;
}
interface TermPosting { hits: number[]; bytes: number; }

// A full-corpus, query-independent index. Predictions never restrict the final
// candidate pool and never masquerade as completed cross-encoder scores.
export class IncrementalDraftIndex {
  private chunks: ContentChunk[] = [];
  private docs: Map<string, DocumentEntity> = new Map<string, DocumentEntity>();
  private surfaces: string[] = [];
  private characters: Map<string, number[]> = new Map<string, number[]>();
  private terms: Map<string, TermPosting> = new Map<string, TermPosting>();
  private termBytes: number = 0;
  private active: Map<string, number> = new Map<string, number>();
  private totals: Map<number, number> = new Map<number, number>();
  private probes: number = 0;
  private refinements: number = 0;
  public build(chunks: ContentChunk[], documents: DocumentEntity[]): void {
    this.chunks = chunks; this.docs.clear(); this.surfaces = []; this.characters.clear();
    this.terms.clear(); this.termBytes = 0; this.active.clear(); this.totals.clear();
    documents.forEach((doc: DocumentEntity) => this.docs.set(doc.id, doc));
    let postings = 0;
    for (let i = 0; i < chunks.length; i++) {
      const chunk = chunks[i];
      const text = [chunk.rawText, chunk.sectionTitle, chunk.tableSummary, this.docs.get(chunk.docId)?.title || ''].join(' ').toLowerCase();
      this.surfaces.push(text);
      for (const char of new Set<string>(Array.from(text))) {
        // Partial indexing is safe: a missing character falls back to a full
        // scan below. Once the budget is reached, discard the partial index.
        if (++postings > 2000000) { this.characters.clear(); break; }
        const list = this.characters.get(char) || []; list.push(i); this.characters.set(char, list);
      }
    }
    if (postings > 2000000) this.characters.clear();
  }
  private matches(term: string): number[] {
    const hit = this.terms.get(term);
    if (hit) { this.terms.delete(term); this.terms.set(term, hit); return hit.hits; }
    let source: number[] | undefined = this.characters.get(Array.from(term)[0]);
    let longest = 0;
    this.terms.forEach((posting: TermPosting, prefix: string) => {
      if (prefix.length > longest && term.startsWith(prefix)) { source = posting.hits; longest = prefix.length; }
    });
    if (longest) this.refinements++;
    this.probes++;
    const hits: number[] = [];
    if (source) { for (const index of source) if (this.surfaces[index].includes(term)) hits.push(index); }
    else { for (let i = 0; i < this.surfaces.length; i++) if (this.surfaces[i].includes(term)) hits.push(i); }
    const bytes = hits.length * 8 + term.length * 2 + 64;
    while (this.terms.size && (this.terms.size >= 128 || this.termBytes + bytes > 4 * 1024 * 1024)) {
      const key = Array.from(this.terms.keys())[0]; this.termBytes -= this.terms.get(key)!.bytes; this.terms.delete(key);
    }
    if (bytes <= 4 * 1024 * 1024) { this.terms.set(term, { hits: hits, bytes: bytes }); this.termBytes += bytes; }
    return hits;
  }
  public update(query: string, scope: string, historical: boolean): DraftPrediction {
    const parsed = HybridRetrievalEngine.parseQuery(query);
    const weights = new Map<string, number>();
    for (const term of parsed.tokens.slice(0, 48)) if (term) weights.set(term.toLowerCase(), this.active.has(term.toLowerCase()) ? 1 : 1.25);
    for (const term of parsed.expandedTerms.slice(0, 16)) if (term && !weights.has(term)) weights.set(term, 0.45);
    const probes = this.probes, refinements = this.refinements; let added = 0, removed = 0, reused = 0;
    this.active.forEach((weight: number, term: string) => {
      if (!weights.has(term)) removed++;
      const delta = (weights.get(term) || 0) - weight;
      if (delta) for (const index of this.matches(term)) this.totals.set(index, (this.totals.get(index) || 0) + delta);
      if (weights.has(term)) reused++;
    });
    weights.forEach((weight: number, term: string) => {
      if (this.active.has(term)) return;
      added++; for (const index of this.matches(term)) this.totals.set(index, (this.totals.get(index) || 0) + weight);
    });
    this.active = weights;
    const candidates: number[] = [];
    this.totals.forEach((score: number, index: number) => {
      const chunk = this.chunks[index], doc = this.docs.get(chunk.docId);
      if (score <= 0.000001 || !doc || doc.accessibilityStatus !== 'accessible' || chunk.indexGenerationId !== doc.indexGenerationId) return;
      if (!['searchable', 'partially_searchable', 'indexing', 'paused'].includes(doc.indexStatus)) return;
      if (scope !== '全部资料' && scope !== '中英跨语言' && doc.folderName !== scope && !doc.folderName.startsWith(scope + '/')) return;
      if (scope === '中英跨语言' && chunk.language !== 'en' && chunk.language !== 'mixed' && parsed.detectedLanguage !== 'en') return;
      const version = parsed.explicitVersionFilter;
      if (version === 'historical' && doc.versionStatus !== 'historical') return;
      if (version && version !== 'historical' && !doc.versionLabel.toLowerCase().includes(version)) return;
      if (!version && !historical && !doc.isLatestVersion) return;
      candidates.push(index);
    });
    candidates.sort((a: number, b: number) => (this.totals.get(b) || 0) - (this.totals.get(a) || 0) || a - b);
    const top = candidates.slice(0, 50);
    return { count: candidates.length, ids: top.map((index: number) => this.chunks[index].id),
      weights: top.map((index: number) => this.totals.get(index) || 0), added: added, removed: removed,
      reusedTerms: reused, newProbes: this.probes - probes, prefixRefinements: this.refinements - refinements };
  }
}
