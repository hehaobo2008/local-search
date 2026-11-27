import { fileIo as fs, hash } from '@kit.CoreFileKit';
import { util } from '@kit.ArkTS';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { ContentChunk, DocumentEntity, HybridSearchResult, ParsedQuery } from '../models/DomainModels';
import { HybridSearchResponse } from './HybridRetrievalEngine';
import { CacheEnvelope, LearningRecord, SearchMemoryCore, SearchMemoryKey } from './SearchMemoryCore';
import { SearchExperimentConfig } from './SearchExperimentConfig';

interface SearchMemoryState {
  schema: number; cacheEnabled: boolean; learningEnabled: boolean;
  epoch: string; profile: string; records: LearningRecord[];
  ceEnabled?: boolean;
  pairEpoch?: string;
}
interface DiskEntry { name: string; bytes: number; used: number; }
interface MemoryEntry { text: string; bytes: number; }
interface PairScoreEnvelope { schema: number; key: string; epoch: string; expires: number; score: number; }
interface CacheWrite { key: string; epoch: string; pair: boolean; text: string; count: number; }
export interface SearchCacheHit { response: HybridSearchResponse; ceApplied: boolean; source: string; }

export class LocalSearchMemory {
  public static readonly L1_BYTES: number = 4 * 1024 * 1024;
  public static readonly L2_BYTES: number = 16 * 1024 * 1024;
  public static readonly LEARNING_BYTES: number = 4 * 1024 * 1024;
  public static readonly PHYSICAL_BYTES: number = 32 * 1024 * 1024;
  private static instance: LocalSearchMemory;
  public static getInstance(): LocalSearchMemory {
    if (!LocalSearchMemory.instance) LocalSearchMemory.instance = new LocalSearchMemory();
    return LocalSearchMemory.instance;
  }
  private directory: string = '';
  private sequence: number = 0;
  private state: SearchMemoryState = { schema: 1, cacheEnabled: true, learningEnabled: true,
    epoch: '', profile: '', records: [] };
  private memory: Map<string, MemoryEntry> = new Map<string, MemoryEntry>();
  private disk: Map<string, DiskEntry> = new Map<string, DiskEntry>();
  private memoryBytes: number = 0;
  private writing: boolean = false;
  private extraPhysicalBytes: number = 0;
  private stateBytes: number = 0;
  private writingBytes: number = 0;
  private pending: CacheWrite | null = null;
  private pendingPairs: Map<string, CacheWrite> = new Map<string, CacheWrite>();
  private sessionFeedback: Set<string> = new Set<string>();
  public lastError: string = '';

  private token(): string { return Date.now() + '_' + (++this.sequence) + '_' + Math.random().toString(36).slice(2, 12); }
  private bytes(text: string): number { return new util.TextEncoder().encodeInto(text).byteLength; }
  public digest(text: string): string {
    const digest = hash.createHash('sha256'); const data = new util.TextEncoder().encodeInto(text);
    digest.update(data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength)); return digest.digest().toLowerCase();
  }
  public initialize(filesDir: string): void {
    if (this.directory) return;
    this.directory = filesDir + '/search-memory-v1';
    try {
      if (!fs.accessSync(this.directory)) fs.mkdirSync(this.directory);
      const path = this.directory + '/state.json';
      if (fs.accessSync(path) && fs.statSync(path).size <= LocalSearchMemory.LEARNING_BYTES) {
        try {
          const state = JSON.parse(fs.readTextSync(path)) as SearchMemoryState;
          if (state.schema === 1 && typeof state.cacheEnabled === 'boolean' && typeof state.learningEnabled === 'boolean' &&
            typeof state.epoch === 'string' && typeof state.profile === 'string' && Array.isArray(state.records)) this.state = state;
        } catch (_) { /* Rebuildable local preferences never block the library. */ }
      }
      if (!this.state.epoch) this.state.epoch = this.token();
      if (!this.state.profile) this.state.profile = this.token();
      if (!this.state.pairEpoch) this.state.pairEpoch = this.token();
      if (typeof this.state.ceEnabled !== 'boolean') this.state.ceEnabled = true;
      SearchExperimentConfig.setCeRerankEnabled(this.state.ceEnabled);
      this.state.records = this.state.records.filter((record: LearningRecord) => this.validRecord(record)).slice(-2048);
      for (const name of fs.listFileSync(this.directory)) {
        if (/^(?:(?:pair-)?[a-f0-9]{64}\.json|state\.json)\.tmp$/.test(name)) this.remove(name);
        else if (/^(?:pair-)?[a-f0-9]{64}\.json$/.test(name)) this.disk.set(name.slice(0, -5), { name: name, bytes: fs.statSync(this.directory + '/' + name).size, used: 0 });
        else if (name !== 'state.json') this.extraPhysicalBytes += fs.statSync(this.directory + '/' + name).size;
      }
      this.trimDisk(0); this.saveState();
    } catch (_) { this.lastError = '本地缓存暂不可用，普通搜索仍可用'; this.state.cacheEnabled = false; this.state.learningEnabled = false; }
  }
  private validRecord(record: LearningRecord): boolean {
    return !!record && typeof record.key === 'string' && typeof record.query === 'string' && typeof record.chunkId === 'string' &&
      typeof record.docId === 'string' && typeof record.contentHash === 'string' &&
      [1, -1, 0.1].includes(record.value) && Number.isFinite(record.at) && record.at <= Date.now() && Date.now() - record.at < 90 * 86400000;
  }
  public isCacheEnabled(): boolean { return this.state.cacheEnabled; }
  public isLearningEnabled(): boolean { return this.state.learningEnabled; }
  public isDepthEnabled(): boolean { return this.state.ceEnabled !== false; }
  public setDepthEnabled(enabled: boolean): void {
    this.state.ceEnabled = enabled; SearchExperimentConfig.setCeRerankEnabled(enabled); this.clearCache();
  }
  public getEpoch(): string { return this.state.epoch; }
  public getPairEpoch(): string { return this.state.pairEpoch || ''; }
  public pairKey(version: string, query: string, passage: string, title: string, section: string): string {
    // Conservative exact inputs: no query normalization and no raw text on disk.
    return 'pair-' + this.digest(JSON.stringify([version, query, passage, title, section]));
  }
  public async getPairScore(key: string, epoch: string): Promise<number | null> {
    if (!this.directory || !this.state.cacheEnabled || epoch !== this.getPairEpoch()) return null;
    try {
      let text = this.memory.get(key)?.text || '';
      if (!text) {
        const disk = this.disk.get(key);
        if (!disk || disk.bytes > 1024) return null;
        text = await fs.readText(this.directory + '/' + disk.name); disk.used = Date.now();
      }
      const entry = JSON.parse(text) as PairScoreEnvelope;
      if (!this.state.cacheEnabled || epoch !== this.getPairEpoch() || entry.schema !== 1 || entry.key !== key ||
        entry.epoch !== epoch || !Number.isFinite(entry.expires) || entry.expires <= Date.now() ||
        !Number.isFinite(entry.score) || entry.score < 0 || entry.score > 1) return null;
      this.remember(key, text); return entry.score;
    } catch (_) { return null; }
  }
  public putPairScore(key: string, epoch: string, score: number): void {
    if (!this.directory || !this.state.cacheEnabled || epoch !== this.getPairEpoch() ||
      !Number.isFinite(score) || score < 0 || score > 1 || !/^pair-[a-f0-9]{64}$/.test(key)) return;
    const entry: PairScoreEnvelope = { schema: 1, key: key, epoch: epoch, expires: Date.now() + 86400000, score: score };
    const text = JSON.stringify(entry); this.remember(key, text);
    if (this.pendingPairs.size >= 28) this.pendingPairs.delete(Array.from(this.pendingPairs.keys())[0]);
    this.pendingPairs.set(key, { key: key, epoch: epoch, pair: true, text: text, count: 1 }); this.pump();
  }
  public profileVersion(): string { return this.state.learningEnabled ? this.state.profile + ':' + Math.floor(Date.now() / 86400000) : 'disabled'; }
  public key(input: SearchMemoryKey): string { return this.digest(SearchMemoryCore.keyFields(input)); }
  public queryKey(query: string, scope: string, historical: boolean): string { return this.digest(JSON.stringify([query.trim(), scope, historical])); }
  public getRecordCount(): number { return this.state.records.length; }
  public getDiskBytes(): number { return Array.from(this.disk.values()).reduce((sum: number, entry: DiskEntry) => sum + entry.bytes, 0); }
  public getMemoryBytes(): number { return this.memoryBytes; }
  public getTrackedStorageBytes(): number { return this.getDiskBytes() + this.stateBytes + this.writingBytes + this.extraPhysicalBytes; }
  public getPhysicalBytes(): number {
    if (!this.directory) return 0;
    return fs.listFileSync(this.directory).reduce((sum: number, name: string) => sum + fs.statSync(this.directory + '/' + name).size, 0);
  }
  private remove(name: string): void { const path = this.directory + '/' + name; if (fs.accessSync(path)) fs.unlinkSync(path); }
  private saveState(): void {
    if (!this.directory) return;
    const text = JSON.stringify(this.state); const bytes = new util.TextEncoder().encodeInto(text);
    if (bytes.byteLength > LocalSearchMemory.LEARNING_BYTES) throw new Error('learning_quota');
    this.trimDisk(bytes.byteLength);
    const path = this.directory + '/state.json';
    const file = fs.openSync(path + '.tmp', fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY | fs.OpenMode.TRUNC);
    try { if (fs.writeSync(file.fd, bytes.buffer as ArrayBuffer) !== bytes.byteLength) throw new Error('incomplete_state_write'); fs.fsyncSync(file.fd); }
    finally { fs.closeSync(file); }
    fs.renameSync(path + '.tmp', path);
    this.stateBytes = bytes.byteLength;
  }
  private trimDisk(incoming: number): void {
    const entries = Array.from(this.disk.entries()).sort((left: [string, DiskEntry], right: [string, DiskEntry]) => left[1].used - right[1].used);
    while (entries.length && (this.getDiskBytes() + incoming > LocalSearchMemory.L2_BYTES || this.disk.size >= 1000 ||
      this.getDiskBytes() + incoming + 2 * LocalSearchMemory.LEARNING_BYTES + 65536 + this.extraPhysicalBytes > LocalSearchMemory.PHYSICAL_BYTES)) {
      const item = entries.shift(); if (!item) break;
      this.remove(item[1].name); this.disk.delete(item[0]);
    }
    if (this.getDiskBytes() + incoming + 2 * LocalSearchMemory.LEARNING_BYTES + 65536 + this.extraPhysicalBytes > LocalSearchMemory.PHYSICAL_BYTES) throw new Error('physical_quota');
  }
  private remember(key: string, text: string): void {
    const bytes = this.bytes(text); const old = this.memory.get(key);
    if (old) { this.memoryBytes -= old.bytes; this.memory.delete(key); }
    if (bytes > LocalSearchMemory.L1_BYTES) return;
    while (this.memory.size && (this.memory.size >= 128 || this.memoryBytes + bytes > LocalSearchMemory.L1_BYTES)) {
      const first = Array.from(this.memory.keys())[0]; const item = this.memory.get(first);
      if (item) this.memoryBytes -= item.bytes; this.memory.delete(first);
    }
    this.memory.set(key, { text: text, bytes: bytes }); this.memoryBytes += bytes;
  }
  public async get(key: string, generation: string, parsed: ParsedQuery, chunks: ContentChunk[], documents: DocumentEntity[],
    scope: string, historical: boolean): Promise<SearchCacheHit | null> {
    if (!this.state.cacheEnabled || !this.directory) return null;
    const epoch = this.state.epoch; let source = 'memory'; let text = this.memory.get(key)?.text || '';
    try {
      if (!text) {
        source = 'disk'; const entry = this.disk.get(key); if (!entry || entry.bytes > 64 * 1024) return null;
        text = await fs.readText(this.directory + '/' + entry.name); entry.used = Date.now();
      }
      const entry = JSON.parse(text) as CacheEnvelope;
      if (epoch !== this.state.epoch || !this.state.cacheEnabled || entry.schema !== 1 || entry.key !== key || entry.epoch !== epoch ||
        entry.generation !== generation || !Number.isFinite(entry.expires) || entry.expires <= Date.now() ||
        typeof entry.ceApplied !== 'boolean' || typeof entry.truncated !== 'boolean') return null;
      const response = SearchMemoryCore.restore(entry, parsed, chunks, documents, scope, historical);
      if (!response) return null;
      for (const result of response.results) {
        // Linked originals are revalidated by the repository before lookup;
        // independently saved originals are immutable and privately owned.
        const path = result.doc.saveMode === 'independent' ? result.doc.sandboxPath : result.doc.sourceUri;
        const info = await fs.stat(path);
        if (!info.isFile() || info.size !== result.doc.fileSizeBytes || this.state.epoch !== epoch) return null;
      }
      this.remember(key, text);
      hilog.info(0x0F01, 'HCS_CACHE', 'hit source=%{public}s count=%{public}d', source, response.results.length);
      return { response: response, ceApplied: entry.ceApplied, source: source };
    } catch (_) { const old = this.memory.get(key); if (old) this.memoryBytes -= old.bytes; this.memory.delete(key); return null; }
  }
  public put(key: string, generation: string, epoch: string, response: HybridSearchResponse, ceApplied: boolean): void {
    if (!this.state.cacheEnabled || epoch !== this.state.epoch) return;
    if (response.results.some((result: HybridSearchResult) => result.doc.accessibilityStatus !== 'accessible' || result.doc.saveMode === 'linked')) {
      hilog.info(0x0F01, 'HCS_CACHE', 'bypass reason=linked_or_inaccessible count=%{public}d', response.results.length); return;
    }
    const now = Date.now();
    const entry: CacheEnvelope = { schema: 1, key: key, epoch: epoch, generation: generation, created: now,
      expires: now + (response.results.length ? 86400000 : 30000), ceApplied: ceApplied, truncated: response.truncated,
      results: response.results.map((result: HybridSearchResult) => SearchMemoryCore.freeze(result)) };
    const text = JSON.stringify(entry);
    if (this.bytes(text) > 64 * 1024) return;
    this.remember(key, text);
    this.pending = { key: key, epoch: epoch, pair: false, text: text, count: entry.results.length }; this.pump();
  }
  private writeIsCurrent(entry: CacheWrite): boolean {
    return this.state.cacheEnabled && entry.epoch === (entry.pair ? this.getPairEpoch() : this.state.epoch);
  }
  private async pump(): Promise<void> {
    if (this.writing) return;
    const entry = this.pending || Array.from(this.pendingPairs.values())[0];
    if (!entry) return;
    if (this.pending) this.pending = null; else this.pendingPairs.delete(entry.key);
    this.writing = true;
    const name = entry.key + '.json'; const temp = this.directory + '/' + name + '.tmp';
    try {
      if (!this.writeIsCurrent(entry)) return;
      const bytes = new util.TextEncoder().encodeInto(entry.text); this.trimDisk(bytes.byteLength); this.writingBytes = bytes.byteLength;
      const file = await fs.open(temp, fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY | fs.OpenMode.TRUNC);
      try {
        if (!this.writeIsCurrent(entry)) return;
        if (await fs.write(file.fd, bytes.buffer as ArrayBuffer) !== bytes.byteLength) throw new Error('incomplete_cache_write');
        await fs.fsync(file.fd);
      } finally { await fs.close(file); }
      if (!this.writeIsCurrent(entry)) return;
      fs.renameSync(temp, this.directory + '/' + name);
      this.disk.set(entry.key, { name: name, bytes: bytes.byteLength, used: Date.now() });
      hilog.info(0x0F01, 'HCS_CACHE', 'stored count=%{public}d bytes=%{public}d', entry.count, bytes.byteLength);
    } catch (_) { this.lastError = '本地缓存写入未完成，普通搜索仍可用'; }
    finally { if (fs.accessSync(temp)) fs.unlinkSync(temp); this.writingBytes = 0; this.writing = false; this.pump(); }
  }
  public clearCache(includePairs: boolean = true): void {
    this.state.epoch = this.token(); this.pending = null;
    if (includePairs) { this.state.pairEpoch = this.token(); this.pendingPairs.clear(); }
    for (const key of Array.from(this.memory.keys())) {
      if (includePairs || !key.startsWith('pair-')) {
        const entry = this.memory.get(key); if (entry) this.memoryBytes -= entry.bytes; this.memory.delete(key);
      }
    }
    this.saveState();
    for (const name of fs.listFileSync(this.directory)) {
      if (/^[a-f0-9]{64}\.json(?:\.tmp)?$/.test(name) || (includePairs && /^pair-[a-f0-9]{64}\.json(?:\.tmp)?$/.test(name))) this.remove(name);
    }
    for (const key of Array.from(this.disk.keys())) if (includePairs || !key.startsWith('pair-')) this.disk.delete(key);
  }
  public setCacheEnabled(enabled: boolean): void { this.state.cacheEnabled = enabled; this.clearCache(); }
  public setLearningEnabled(enabled: boolean): void {
    this.state.learningEnabled = enabled; this.state.profile = this.token(); this.clearCache();
  }
  public clearLearning(): void { this.state.records = []; this.sessionFeedback.clear(); this.state.profile = this.token(); this.clearCache(); }
  public feedback(query: string, result: HybridSearchResult, kind: string): boolean {
    if (!this.state.learningEnabled) return false;
    const key = this.digest(JSON.stringify([query, result.chunk.id]));
    const existing = this.state.records.find((item: LearningRecord) => item.key === key);
    if (existing && ((kind === 'helpful' && existing.value === 1) || (kind === 'irrelevant' && existing.value === -1))) return false;
    if (kind === 'opened' && existing && Math.abs(existing.value) === 1) return false;
    if (kind === 'opened' && (this.sessionFeedback.has(key) || this.sessionFeedback.size >= 20)) return false;
    this.state.records = this.state.records.filter((item: LearningRecord) => item.key !== key && this.validRecord(item));
    if (kind !== 'none') {
      this.state.records.push({ key: key, query: query, chunkId: result.chunk.id, docId: result.doc.id,
        contentHash: SearchMemoryCore.textHash(result.chunk.rawText), value: kind === 'helpful' ? 1 : kind === 'irrelevant' ? -1 : 0.1, at: Date.now() });
      this.sessionFeedback.add(key);
    }
    this.state.records = this.state.records.slice(-2048); this.state.profile = this.token(); this.clearCache(false); return true;
  }
  public feedbackKind(query: string, result: HybridSearchResult): string {
    const value = SearchMemoryCore.feedbackValue(this.state.records, query, result, Date.now());
    return value > 0.2 ? 'helpful' : value < -0.2 ? 'irrelevant' : 'none';
  }
  public apply(response: HybridSearchResponse, query: string): HybridSearchResponse {
    response.results.forEach((result: HybridSearchResult, index: number) => { result.localRankBefore = index; });
    if (this.state.learningEnabled) {
      const day = Math.floor(Date.now() / 86400000) * 86400000 + 86399999;
      response.results = SearchMemoryCore.personalize(response.results, this.state.records, query, day);
    }
    response.results.forEach((result: HybridSearchResult, index: number) => {
      result.localRankAfter = index;
      result.userFeedback = this.state.learningEnabled ? this.feedbackKind(query, result) : 'none';
    });
    return response;
  }
  public async waitForWrites(): Promise<void> {
    while (this.writing || this.pending || this.pendingPairs.size) await new Promise<void>((resolve: () => void) => { setTimeout(resolve, 5); });
  }
}
