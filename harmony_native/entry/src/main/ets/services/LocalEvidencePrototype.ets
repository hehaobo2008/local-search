import { ContentChunk, DocumentEntity } from '../models/DomainModels';
import { HybridSearchResponse } from './HybridRetrievalEngine';
import { EvidenceLink } from './EvidenceStructureIndex';

export type EvidenceStatus = 'SUPPORTED' | 'PARTIAL' | 'NEED_CONTEXT' | 'CONFLICT' | 'NO_SUPPORT_FOUND' | 'INVALID';
export interface EvidenceCorpus {
  libraryEpoch: string; accessEpoch: string;
  documents: DocumentEntity[]; chunks: ContentChunk[]; links: EvidenceLink[];
}
export interface EvidenceRetriever {
  search(query: string, chunks: ContentChunk[], documents: DocumentEntity[]): Promise<HybridSearchResponse>;
}
export interface EvidenceTokenCounter { identity: string; count(text: string): number; }
export interface EvidenceWindow {
  sourceId: string; documentId: string; version: string; sourceHash: string;
  chunkId: string; start: number; end: number; quote: string; location: string;
}
export interface EvidenceOutcome {
  status: EvidenceStatus; stopReason: string; windows: EvidenceWindow[];
  searches: number; rounds: number; usedTokens: number; tokenizer: string;
}
export interface EvidenceToolReply { ok: boolean; code: string; payload: string; }
interface EvidenceAction { action: string; query?: string; source_ids?: string[]; kind?: string; stop_reason?: string; }
interface EvidenceGrant { sourceId: string; chunkId: string; docId: string; version: string; hash: string; generation: string; text: string; }

// Isolated engineering prototype; no UI entry point, no model adapter and no
// automatic SUPPORTED verdict. The host owns scope, epochs and token counting.
// No network/filesystem/shell APIs, persistence or summary generator exist here.
export class LocalEvidencePrototype {
  private corpus: () => EvidenceCorpus;
  private retriever: EvidenceRetriever;
  private counter: EvidenceTokenCounter;
  private isCurrent: () => boolean;
  private libraryEpoch: string;
  private accessEpoch: string;
  private folder: string;
  private historical: boolean;
  private grants: EvidenceGrant[] = [];
  private windows: EvidenceWindow[] = [];
  private queries: string[] = [];
  private rounds: number = 0;
  private roundQueries: number = 0;
  private readSinceSearch: boolean = false;
  private usedTokens: number = 0;
  private stopped: string = '';
  private status: EvidenceStatus = 'PARTIAL';
  private busy: boolean = false;
  private cancelled: boolean = false;

  public constructor(corpus: () => EvidenceCorpus, retriever: EvidenceRetriever, counter: EvidenceTokenCounter,
    isCurrent: () => boolean, originalQuery: string, systemPrompt: string, folder: string = '全部资料', historical: boolean = false) {
    this.corpus = corpus; this.retriever = retriever; this.counter = counter; this.isCurrent = isCurrent;
    this.folder = folder; this.historical = historical;
    const initial = corpus(); this.libraryEpoch = initial.libraryEpoch; this.accessEpoch = initial.accessEpoch;
    // Reserve a future answer/tool-action window, even though this prototype
    // does not generate a summary. Full history stays charged; no fake compression.
    this.usedTokens = this.tokens(systemPrompt) + this.tokens(originalQuery) + 256;
    if (!counter.identity || this.usedTokens > 4096) this.stop('context_budget', 'PARTIAL');
  }

  private tokens(text: string): number {
    const count = this.counter.count(text);
    if (!Number.isSafeInteger(count) || count < 0 || (text.length > 0 && count === 0)) throw new Error('invalid_token_counter');
    return count;
  }
  private stop(reason: string, status: EvidenceStatus): void { this.stopped = reason; this.status = status; }
  public cancel(): void { this.cancelled = true; this.stop('cancelled', 'PARTIAL'); }
  private current(): boolean {
    if (!this.isCurrent()) { this.stop('superseded', 'PARTIAL'); this.windows = []; return false; }
    if (this.cancelled) { this.stop('cancelled', 'PARTIAL'); return false; }
    const now = this.corpus();
    if (now.libraryEpoch !== this.libraryEpoch || now.accessEpoch !== this.accessEpoch) {
      this.stop('source_epoch_changed', 'INVALID'); this.windows = []; return false;
    }
    return true;
  }
  private allowed(doc: DocumentEntity): boolean {
    return doc.accessibilityStatus === 'accessible' &&
      ['searchable', 'partially_searchable', 'indexing', 'paused'].includes(doc.indexStatus) &&
      (this.historical || (doc.isLatestVersion && doc.versionStatus !== 'historical')) &&
      (this.folder === '全部资料' || doc.folderName === this.folder || doc.folderName.startsWith(this.folder + '/'));
  }
  private grant(chunk: ContentChunk, doc: DocumentEntity): EvidenceGrant {
    const previous = this.grants.find((item: EvidenceGrant) => item.chunkId === chunk.id && item.docId === doc.id);
    if (previous) return previous;
    if (this.grants.length >= 64) throw new Error('grant_budget');
    const item: EvidenceGrant = { sourceId: 'S' + (this.grants.length + 1), chunkId: chunk.id, docId: doc.id,
      version: doc.versionLabel, hash: doc.sha256Fingerprint, generation: doc.indexGenerationId, text: chunk.rawText };
    this.grants.push(item); return item;
  }
  private resolve(sourceId: string, allowCancelled: boolean = false): ContentChunk {
    if (!allowCancelled && !this.current()) throw new Error('stale_source');
    const item = this.grants.find((candidate: EvidenceGrant) => candidate.sourceId === sourceId);
    if (!item) throw new Error('unknown_source');
    const snapshot = this.corpus();
    if (snapshot.libraryEpoch !== this.libraryEpoch || snapshot.accessEpoch !== this.accessEpoch) throw new Error('stale_source');
    const doc = snapshot.documents.find((candidate: DocumentEntity) => candidate.id === item.docId);
    const chunk = snapshot.chunks.find((candidate: ContentChunk) => candidate.id === item.chunkId && candidate.docId === item.docId);
    if (!doc || !chunk || !this.allowed(doc) || !item.hash || doc.sha256Fingerprint !== item.hash ||
      doc.versionLabel !== item.version || doc.indexGenerationId !== item.generation ||
      chunk.indexGenerationId !== item.generation || chunk.rawText !== item.text) throw new Error('invalid_source');
    return chunk;
  }
  private reply(payload: string, code: string = 'ok'): EvidenceToolReply {
    const count = this.tokens(payload);
    if (this.usedTokens + count > 4096) { this.stop('context_budget', 'PARTIAL'); return { ok: false, code: 'context_budget', payload: '' }; }
    this.usedTokens += count;
    return { ok: true, code: code, payload: payload };
  }
  private parse(raw: string): EvidenceAction {
    if (raw.length > 8192 || this.tokens(raw) > 192) throw new Error('invalid_action');
    const action = JSON.parse(raw) as EvidenceAction;
    if (!action || Array.isArray(action)) throw new Error('invalid_action');
    let keys: string[] = [];
    if (action.action === 'search') keys = ['action', 'query'];
    else if (action.action === 'read') keys = ['action', 'source_ids'];
    else if (action.action === 'expand') keys = ['action', 'source_ids', 'kind'];
    else if (action.action === 'stop') keys = ['action', 'stop_reason'];
    else throw new Error('invalid_action');
    if (Object.keys(action).some((key: string) => !keys.includes(key))) throw new Error('invalid_action');
    if (action.action === 'search' && (typeof action.query !== 'string' || !action.query.trim() || action.query.length > 256)) throw new Error('invalid_action');
    if (action.action === 'read' || action.action === 'expand') {
      if (!Array.isArray(action.source_ids) || action.source_ids.length < 1 || action.source_ids.length > 6 ||
        action.source_ids.some((id: string) => typeof id !== 'string' || !/^S[1-9]\d?$/.test(id)) ||
        new Set<string>(action.source_ids).size !== action.source_ids.length) throw new Error('invalid_action');
    }
    if (action.action === 'expand' && !['parent', 'neighbor', 'table', 'reference'].includes(action.kind || '')) throw new Error('invalid_action');
    if (action.action === 'stop' && !['complete', 'need_context', 'no_support'].includes(action.stop_reason || '')) throw new Error('invalid_action');
    return action;
  }

  // Format-only preflight for one bounded model repair. It grants no source
  // access, consumes no tool budget, and cannot override execute() validation.
  public validateAction(raw: string): boolean {
    try { this.parse(raw); return true; } catch (_) { return false; }
  }

  public async execute(raw: string): Promise<EvidenceToolReply> {
    if (this.busy) return { ok: false, code: 'native_busy', payload: '' };
    if (this.stopped || !this.current()) return { ok: false, code: this.stopped, payload: '' };
    this.busy = true;
    try {
      if (this.usedTokens + 192 > 4096) { this.stop('context_budget', 'PARTIAL'); return { ok: false, code: this.stopped, payload: '' }; }
      const action = this.parse(raw);
      this.usedTokens += this.tokens(raw);
      if (this.usedTokens > 4096) { this.stop('context_budget', 'PARTIAL'); return { ok: false, code: this.stopped, payload: '' }; }
      if (action.action === 'stop') {
        // Reading a window is not a semantic support verdict. A bounded
        // no-support decision retains all read provenance for inspection.
        const status: EvidenceStatus = action.stop_reason === 'need_context' ? 'NEED_CONTEXT' :
          action.stop_reason === 'no_support' && this.queries.length ? 'NO_SUPPORT_FOUND' : 'PARTIAL';
        this.stop(action.stop_reason || 'complete', status);
        return this.reply('{}');
      }
      if (action.action === 'search') return await this.search(action.query || '');
      const ids = action.source_ids || [];
      for (const id of ids) this.resolve(id);
      if (action.action === 'read') return this.read(ids);
      // Expansion may only start at an actually read, still valid source.
      if (ids.some((id: string) => !this.windows.some((window: EvidenceWindow) => window.sourceId === id))) throw new Error('unread_expansion');
      if (action.kind === 'table') { this.stop('structure_unavailable', 'PARTIAL'); return this.reply('{}', 'structure_unavailable'); }
      const snapshot = this.corpus(); const expanded: string[] = [];
      for (const id of ids) {
        const anchor = this.resolve(id);
        for (const link of snapshot.links) {
          if (expanded.length >= 6) break;
          if (link.from !== anchor.id || link.kind !== action.kind) continue;
          const target = snapshot.chunks.find((chunk: ContentChunk) => chunk.id === link.to);
          if (!target || target.docId !== anchor.docId || target.indexGenerationId !== anchor.indexGenerationId) throw new Error('invalid_link');
          const doc = snapshot.documents.find((candidate: DocumentEntity) => candidate.id === target.docId);
          if (!doc || !this.allowed(doc)) throw new Error('invalid_source');
          const grant = this.grant(target, doc);
          if (!expanded.includes(grant.sourceId) && expanded.length < 6) expanded.push(grant.sourceId);
        }
      }
      if (!expanded.length) { this.stop('structure_unavailable', 'PARTIAL'); return this.reply('{}', 'structure_unavailable'); }
      return this.read(expanded);
    } catch (_) {
      // Fixed code only: errors can contain a private native path or text.
      this.stop('invalid_action_or_source', 'INVALID'); this.windows = [];
      return { ok: false, code: this.stopped, payload: '' };
    } finally { this.busy = false; }
  }

  private async search(query: string): Promise<EvidenceToolReply> {
    const key = query.trim().replace(/\s+/g, ' ');
    if (this.queries.includes(key)) { this.stop('repeated_query', 'PARTIAL'); return { ok: false, code: this.stopped, payload: '' }; }
    if (!this.rounds || this.roundQueries >= 2 || this.readSinceSearch) { this.rounds++; this.roundQueries = 0; }
    if (this.rounds > 3) { this.rounds = 3; this.stop('search_budget', 'PARTIAL'); return { ok: false, code: this.stopped, payload: '' }; }
    this.roundQueries++; this.readSinceSearch = false; this.queries.push(key);
    const snapshot = this.corpus(), docs = snapshot.documents.filter((doc: DocumentEntity) => this.allowed(doc));
    const chunks = snapshot.chunks.filter((chunk: ContentChunk) => docs.some((doc: DocumentEntity) => doc.id === chunk.docId && doc.indexGenerationId === chunk.indexGenerationId));
    let response: HybridSearchResponse;
    try { response = await this.retriever.search(query, chunks, docs); }
    catch (_) { this.stop('retrieval_unavailable', 'PARTIAL'); return { ok: false, code: this.stopped, payload: '' }; }
    if (!this.current()) return { ok: false, code: this.stopped, payload: '' };
    const descriptors: string[] = [];
    for (const result of response.candidatePool.slice(0, 6)) {
      const chunk = chunks.find((candidate: ContentChunk) => candidate.id === result.chunk.id && candidate.docId === result.doc.id);
      const doc = docs.find((candidate: DocumentEntity) => candidate.id === result.doc.id);
      if (!chunk || !doc) throw new Error('invalid_retriever_source');
      const grant = this.grant(chunk, doc); this.resolve(grant.sourceId);
      descriptors.push(JSON.stringify({ source_id: grant.sourceId, title: doc.title, version: doc.versionLabel,
        location: chunk.printedPageLabel, section: chunk.sectionTitle }));
    }
    return this.reply('[' + descriptors.join(',') + ']');
  }
  private read(ids: string[]): EvidenceToolReply {
    const added: EvidenceWindow[] = [];
    for (const id of ids) {
      const chunk = this.resolve(id);
      if (this.windows.some((window: EvidenceWindow) => window.sourceId === id)) continue;
      if (this.windows.length + added.length >= 12) { this.stop('read_budget', 'PARTIAL'); return { ok: false, code: this.stopped, payload: '' }; }
      const grant = this.grants.find((item: EvidenceGrant) => item.sourceId === id)!;
      const end = Math.min(chunk.rawText.length, 1400);
      added.push({ sourceId: id, documentId: grant.docId, version: grant.version, sourceHash: grant.hash,
        chunkId: grant.chunkId, start: 0, end: end, quote: chunk.rawText.slice(0, end), location: chunk.printedPageLabel });
    }
    if (!added.length) { this.stop('no_new_evidence', 'PARTIAL'); return { ok: false, code: this.stopped, payload: '' }; }
    const reply = this.reply(JSON.stringify(added));
    if (reply.ok) { this.windows.push(...added); this.readSinceSearch = true; }
    return reply;
  }
  public outcome(): EvidenceOutcome {
    this.current();
    try { for (const window of this.windows) {
      const chunk = this.resolve(window.sourceId, true);
      if (chunk.rawText.slice(window.start, window.end) !== window.quote) throw new Error('quote_changed');
    } } catch (_) { this.stop('invalid_source', 'INVALID'); this.windows = []; }
    // Multiple versions of one logical source are a deterministic conflict
    // signal, not a license to choose the newer-looking or higher-scored one.
    const documents = this.corpus().documents;
    const readDocs = documents.filter((doc: DocumentEntity) => this.windows.some((window: EvidenceWindow) => window.documentId === doc.id));
    if (this.status !== 'INVALID' && readDocs.some((left: DocumentEntity) => readDocs.some((right: DocumentEntity) =>
      left.id !== right.id && left.logicalDocId === right.logicalDocId &&
      (left.versionLabel !== right.versionLabel || left.sha256Fingerprint !== right.sha256Fingerprint)))) this.status = 'CONFLICT';
    return { status: this.status, stopReason: this.stopped || 'incomplete', windows: this.windows.map((window: EvidenceWindow): EvidenceWindow => ({
      sourceId: window.sourceId, documentId: window.documentId, version: window.version, sourceHash: window.sourceHash,
      chunkId: window.chunkId, start: window.start, end: window.end, quote: window.quote, location: window.location })),
      searches: this.queries.length, rounds: this.rounds, usedTokens: this.usedTokens, tokenizer: this.counter.identity };
  }
}
