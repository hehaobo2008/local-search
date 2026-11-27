// LocalRepositoryService.ets - 鸿蒙端侧资料库、文件授权、可恢复整理任务、版本链与标记持久化服务
// PRD v0.1 本地资料、任务、版本与标记；验收状态见 PRD_STATUS.md。
import { picker, fileIo as fs, fileUri, hash, fileShare } from '@kit.CoreFileKit';
import { photoAccessHelper } from '@kit.MediaLibraryKit';
import { common } from '@kit.AbilityKit';
import { util, taskpool, process } from '@kit.ArkTS';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { DocumentProcessingService, ExtractedPage } from './DocumentProcessingService';
import {
  AccessibilityStatus,
  AnchorStatus,
  ContentChunk,
  DocFormat,
  DocIndexStatus,
  DocumentEntity,
  FolderCategory,
  IndexGeneration,
  IndexingTask,
  LanguageCode,
  MarkType,
  SaveMode,
  SearchHistoryRecord,
  ReadingHistoryRecord,
  TaskErrorType,
  TaskStage,
  ThemeColorMode,
  UserMark
} from '../models/DomainModels';
import { OnDeviceAIEngine } from './OnDeviceAIEngine';
import { TextPassageBuilder } from './TextPassageBuilder';
import { HybridRetrievalEngine } from './HybridRetrievalEngine';
import { chunkMetadata } from './ChunkSnapshot';
import { LocalSearchMemory } from './LocalSearchMemory';
import { SearchMemoryCore } from './SearchMemoryCore';
import { describeImportFailure } from './DocumentImportStatus';
import { ImportBackgroundGuard } from './ImportBackgroundGuard';
import { ImportSegmentCheckpoint, ImportSegmentVector } from './ImportSegmentCheckpoint';
import { ImportProgressPresentation } from './ImportProgressPresentation';

export interface NewChunkSeed {
  pageNumber: number;
  printedPageLabel: string;
  sectionTitle: string;
  clauseNumber: string;
  rawText: string;
  tableSummary: string;
  language: LanguageCode;
  sourceType: 'text_layer' | 'ocr' | 'docx_struct' | 'doc_struct' | 'table_cell' | 'pptx_struct' | 'ppt_struct';
  ocrConfidence: number;
  bboxRatio: number[];
  modalityType: string;
  keyEntities: string[];
}

export interface ImportInspectionResult {
  isExactDuplicate: boolean;
  duplicateDoc: DocumentEntity | null;
  isVersionCandidate: boolean;
  baseDoc: DocumentEntity | null;
}

export interface VersionStrategyResult {
  freedSizeFormatted: string;
  preservedExcerptCount: number;
}

export interface RebuildResult {
  newGenId: string;
  relocatedMarksCount: number;
}

interface PreparedCheckpoint { temp: string; backup: string; elapsedMs: number; threadId: number; }

@Concurrent
async function prepareCheckpoint(filesDir: string, revision: number, snapshot: RepositorySnapshot, fragments: string[]): Promise<PreparedCheckpoint> {
  const started = Date.now();
  const temp = filesDir + '/repository.json.async_' + revision + '.tmp';
  const backup = temp + '.bak';
  try {
    const header = JSON.stringify(snapshot);
    const entries = fragments.map((fragment: string) => fragment.slice(1, -1)).filter((fragment: string) => fragment.length > 0).join(',');
    const marker = '"chunks":[]'; const at = header.indexOf(marker);
    if (at < 0) throw new Error('invalid_checkpoint_header');
    const text = header.slice(0, at) + '"chunks":[' + entries + ']' + header.slice(at + marker.length);
    const bytes = new util.TextEncoder().encodeInto(text);
    const file = await fs.open(temp, fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY | fs.OpenMode.TRUNC);
    try {
      if (await fs.write(file.fd, bytes.buffer as ArrayBuffer) !== bytes.byteLength) throw new Error('incomplete_snapshot_write');
      await fs.fsync(file.fd);
    } finally { await fs.close(file); }
    await fs.copyFile(temp, backup);
    return { temp: temp, backup: backup, elapsedMs: Date.now() - started, threadId: process.tid };
  } catch (_) {
    for (const ownFile of [temp, backup]) if (fs.accessSync(ownFile)) fs.unlinkSync(ownFile);
    throw new Error('checkpoint_prepare_failed');
  }
}

export class LocalRepositoryService {
  private static instance: LocalRepositoryService;

  public folders: FolderCategory[] = [];
  public documents: DocumentEntity[] = [];
  public chunks: ContentChunk[] = [];
  public searchHistory: SearchHistoryRecord[] = [];
  public readingHistory: ReadingHistoryRecord[] = [];
  private historyMigrated: boolean = false;
  public userMarks: UserMark[] = [];
  public indexingTasks: IndexingTask[] = [];
  public dismissedTaskBannerIds: string[] = [];
  public indexGenerations: IndexGeneration[] = [];

  // 存储空间细分展示 (PRD 05 SET-01, 17 PRI-05, 18 CAP-01)
  public totalUsedFormatted: string = '0 B';
  public libraryUsedFormatted: string = '0 B';
  public originalFilesFormatted: string = '0 B';
  public readerCopiesFormatted: string = '0 B';
  public ocrTextFormatted: string = '0 B';
  public vectorAndInvertedIndexFormatted: string = '0 B';
  public tempCacheFormatted: string = '0 B';

  // 用户全局设置与偏好
  public isHistoryRecordingEnabled: boolean = true;
  public hideSensitiveHistoryOnHome: boolean = false;
  public defaultSearchScope: string = '全部资料';
  public includeHistoricalVersionsByDefault: boolean = false;
  public themeColorMode: ThemeColorMode = 'system';
  public readingDirection: string = 'vertical';
  public reduceMotion: boolean = false;
  public currentGenerationId: string = 'gen_local_initial';

  private constructor() {
    this.initializeRepository();
  }

  public static getInstance(): LocalRepositoryService {
    if (!LocalRepositoryService.instance) {
      LocalRepositoryService.instance = new LocalRepositoryService();
    }
    return LocalRepositoryService.instance;
  }

  private filesDir: string = '';
  private sequence: number = 0;
  public storageError: string = '';
  public snapshotFormatted: string = '0 B';
  private busy: boolean = false;

  public isBusy(): boolean { return this.busy; }
  private folderAssignments: Map<string, string> = new Map<string, string>();
  public onChange: (() => void) | null = null;
  private persistTimer: number = -1;
  private vectorsDirty: boolean = false;
  private vectorBytes: number = 0;
  private vectorGroups: Map<string, SavedVectorGroup> = new Map<string, SavedVectorGroup>();
  private lastStatisticsAt: number = 0;
  private semanticPreparation: Promise<void> | null = null;
  private metadataRevision: number = 0;
  private checkpointPromise: Promise<void> | null = null;
  private checkpointRequested: boolean = false;
  public searchGeneration: string = '';
  private searchSignature: string = '';
  private searchSequence: number = 0;

  private updateSearchGeneration(): void {
    const signature = JSON.stringify([this.currentGenerationId,
      this.documents.map((doc: DocumentEntity) => [doc.id, doc.sha256Fingerprint, doc.indexGenerationId, doc.indexStatus,
        doc.indexedPages, doc.versionStatus, doc.versionLabel, doc.isLatestVersion, doc.folderId, doc.folderName,
        doc.title, doc.accessibilityStatus, doc.statusNote]),
      this.chunks.map((chunk: ContentChunk) => [chunk.id, SearchMemoryCore.textHash(chunk.rawText), chunk.embedding.length, chunk.embeddingModelVersion]),
      this.folders.map((folder: FolderCategory) => [folder.id, folder.name, folder.parentId])]);
    if (!this.searchGeneration || (this.searchSignature && signature !== this.searchSignature) || this.vectorsDirty)
      this.searchGeneration = Date.now() + '_' + (++this.searchSequence) + '_' + Math.random().toString(36).slice(2, 12);
    this.searchSignature = signature;
  }

  private initializeRepository(): void {
    this.folders = [];
    this.totalUsedFormatted = '0 B'; this.originalFilesFormatted = '0 B';
    this.readerCopiesFormatted = '0 B'; this.ocrTextFormatted = '0 B';
    this.vectorAndInvertedIndexFormatted = '0 B'; this.tempCacheFormatted = '0 B';
  }

  public initialize(context: common.UIAbilityContext): void {
    if (this.filesDir) return;
    this.filesDir = context.filesDir;
    for (const name of ['originals', 'work']) {
      if (!fs.accessSync(this.filesDir + '/' + name)) fs.mkdirSync(this.filesDir + '/' + name);
    }
    const path = this.filesDir + '/repository.json';
    if (!fs.accessSync(path) && fs.accessSync(path + '.bak')) {
      try { this.restore(fs.readTextSync(path + '.bak')); } catch (_) { this.storageError = '本地资料库读取失败，已停止写入以保护数据。'; return; }
    }
    if (fs.accessSync(path)) {
      try { this.restore(fs.readTextSync(path)); }
      catch (_) {
        try { this.restore(fs.readTextSync(path + '.bak')); this.storageError = '已从上次有效快照恢复，请核对最近操作。'; }
        catch (_) { this.storageError = '本地资料库读取失败，已停止写入以保护数据。请保留应用数据并联系支持。'; return; }
      }
    }
    for (const task of this.indexingTasks) {
      if (task.stage !== 'completed' && task.stage !== 'failed') {
        task.stage = 'paused'; task.isPaused = true;
        task.stageDescription = task.autoResume ? '已保存整理进度，模型就绪后自动继续' : '上次整理中断，点击重试继续';
      }
    }
    const legacyNames = ['操作规范', '项目资料', '培训手册', '其他资料'];
    const before = this.folders.length;
    this.folders = this.folders.filter((folder: FolderCategory) => {
      const seeded = legacyNames.some((name: string, index: number) => folder.id === 'folder_' + index && folder.name === name);
      return !seeded || this.documents.some((doc: DocumentEntity) => doc.folderId === folder.id || doc.folderName === folder.name || doc.folderName.startsWith(folder.name + '/')) || this.folders.some((child: FolderCategory) => child.parentId === folder.id);
    });
    const migratedFolders = this.migrateUncategorizedDocuments();
    this.loadVectors();
    LocalSearchMemory.getInstance().initialize(this.filesDir);
    const needsSearchGeneration = !this.searchGeneration;
    this.updateSearchGeneration();
    for (const name of fs.listFileSync(this.filesDir)) {
      if (/^repository\.json\.async_\d+\.tmp(?:\.bak)?$/.test(name)) {
        try { fs.unlinkSync(this.filesDir + '/' + name); } catch (_) { /* Only abandoned checkpoints are removed. */ }
      }
    }
    this.refreshStatistics();
    if (before !== this.folders.length || this.historyMigrated || migratedFolders || (needsSearchGeneration && fs.accessSync(path))) { this.persist(); this.historyMigrated = false; }
  }

  /**
   * “默认”是系统分类：未选择自定义文件夹的新资料都归入这里，旧版“未分类”也迁移过来。
   */
  private ensureDefaultFolder(): FolderCategory {
    const existing = this.folders.find((folder: FolderCategory) => folder.name === '默认' && !folder.parentId);
    if (existing) return existing;
    const created: FolderCategory = {
      id: 'folder_default', name: '默认', parentId: '',
      colorHex: '#3B82F6', tintBgHex: '#EFF6FF', docCount: 0,
      sizeBytes: 0, sizeFormatted: '0 MB', updateTimeFormatted: '默认分类'
    };
    this.folders.unshift(created);
    return created;
  }

  private migrateUncategorizedDocuments(): boolean {
    const needsMigration = this.documents.some((doc: DocumentEntity) => !doc.folderName || doc.folderName === '未分类' ||
      !this.folders.some((folder: FolderCategory) => folder.id === doc.folderId));
    if (!needsMigration) return false;
    const target = this.ensureDefaultFolder();
    let changed = false;
    for (const doc of this.documents) {
      let current = this.folders.find((folder: FolderCategory) => folder.id === doc.folderId);
      if (!current && doc.folderName && doc.folderName !== '未分类') {
        // Repair a stale folder id before falling back to the default bucket.
        current = this.folders.find((folder: FolderCategory) => folder.name === doc.folderName);
        if (current) { doc.folderId = current.id; changed = true; }
      }
      if (!current || !doc.folderName || doc.folderName === '未分类') {
        doc.folderId = target.id; doc.folderName = target.name; changed = true;
      }
    }
    for (const chunk of this.chunks) {
      const doc = this.documents.find((item: DocumentEntity) => item.id === chunk.docId);
      if (doc && (chunk.folderId !== doc.folderId || chunk.folderName !== doc.folderName)) {
        chunk.folderId = doc.folderId; chunk.folderName = doc.folderName; changed = true;
      }
    }
    return changed;
  }

  private restore(text: string): void {
    const state = JSON.parse(text) as RepositorySnapshot;
    if (state.schemaVersion !== 1 || !Array.isArray(state.documents) || !Array.isArray(state.chunks) || !Array.isArray(state.userMarks) || !Array.isArray(state.folders) || !Array.isArray(state.searchHistory) || !Array.isArray(state.indexingTasks) || !Array.isArray(state.indexGenerations)) throw new Error('invalid_snapshot');
    this.documents = state.documents; this.chunks = state.chunks; this.folders = state.folders;
    this.userMarks = state.userMarks; this.searchHistory = state.searchHistory;
    this.readingHistory = (state.readingHistory || []).filter((record: ReadingHistoryRecord) => this.documents.some((doc: DocumentEntity) => doc.id === record.docId));
    this.dismissedTaskBannerIds = state.dismissedTaskBannerIds || [];
    if (state.searchHistoryVersion !== 2) {
      const compact = this.searchHistory.filter((record: SearchHistoryRecord) => !this.searchHistory.some((other: SearchHistoryRecord) =>
        other.query.length > record.query.length && other.query.startsWith(record.query) && Math.abs(other.timestamp - record.timestamp) < 90000 && other.scopeFolder === record.scopeFolder && other.includeHistoryVersions === record.includeHistoryVersions));
      if (compact.length < this.searchHistory.length) {
        // Preserve the exact legacy list before compacting input fragments.
        const backup = this.filesDir + '/search-history-before-0.2.5.json';
        try {
          if (!fs.accessSync(backup)) {
            const file = fs.openSync(backup, fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY);
            try { fs.writeSync(file.fd, JSON.stringify(this.searchHistory)); } finally { fs.closeSync(file); }
          }
          this.searchHistory = compact; this.historyMigrated = true;
        } catch (_) { /* Keep the old list if its recovery copy cannot be saved. */ }
      }
    }
    this.indexingTasks = state.indexingTasks; this.indexGenerations = state.indexGenerations;
    this.isHistoryRecordingEnabled = state.recordHistory;
    this.hideSensitiveHistoryOnHome = state.hideHistory;
    this.includeHistoricalVersionsByDefault = state.includeHistorical;
    this.themeColorMode = state.theme || 'system'; this.reduceMotion = state.reduceMotion;
    this.readingDirection = state.readingDirection === 'horizontal' ? 'horizontal' : 'vertical';
    this.currentGenerationId = state.currentGenerationId;
    this.searchGeneration = state.searchGeneration || '';
  }

  private textHash(text: string): number {
    let value = 2166136261;
    for (let i = 0; i < text.length; i++) {
      value ^= text.charCodeAt(i);
      value = Math.imul(value, 16777619);
    }
    return value >>> 0;
  }

  private writeVectors(): void {
    if (!this.vectorsDirty) return;
    const path = this.filesDir + '/vectors.json';
    const directory = this.filesDir + '/vector-shards';
    if (!fs.accessSync(directory)) fs.mkdirSync(directory);
    const groups = new Map<string, VectorEntry[]>();
    for (const chunk of this.chunks) {
      if (!chunk.embedding || !chunk.embedding.length) continue;
      let entries = groups.get(chunk.docId);
      if (!entries) { entries = []; groups.set(chunk.docId, entries); }
      entries.push({ id: chunk.id, n: chunk.rawText.length, h: this.textHash(chunk.rawText), v: chunk.embedding });
    }
    const next = new Map<string, SavedVectorGroup>();
    const shards: VectorShard[] = [];
    groups.forEach((entries: VectorEntry[], docId: string) => {
      const previous = this.vectorGroups.get(docId);
      const unchanged = previous && previous.entries.length === entries.length && entries.every((entry: VectorEntry, i: number) => {
        const old = previous.entries[i];
        return entry.id === old.id && entry.n === old.n && entry.h === old.h && entry.v === old.v;
      });
      let saved: SavedVectorGroup;
      if (unchanged && previous) saved = previous;
      else {
        const name = 'v_' + this.textHash(docId) + '_' + Date.now() + '_' + (++this.sequence) + '.json';
        const payload: VectorSnapshot = { version: 1, entries: entries };
        this.atomicWrite(directory + '/' + name, JSON.stringify(payload));
        saved = { shard: { docId: docId, file: name, bytes: fs.statSync(directory + '/' + name).size }, entries: entries };
      }
      next.set(docId, saved); shards.push(saved.shard);
    });
    // Immutable document shards are durable before their small manifest is
    // switched. A failed shard/manifest write leaves the previous manifest
    // valid and prevents the metadata checkpoint from dropping inline vectors.
    const manifest: VectorSnapshot = { version: 2, entries: [], shards: shards };
    this.atomicWrite(path, JSON.stringify(manifest));
    this.vectorGroups = next;
    this.vectorsDirty = false;
    this.vectorBytes = fs.statSync(path).size + shards.reduce((sum: number, shard: VectorShard) => sum + shard.bytes, 0);
    const retained = new Set<string>(shards.map((shard: VectorShard) => shard.file));
    for (const name of fs.listFileSync(directory)) {
      if (/^v_\d+_\d+_\d+\.json(?:\.tmp)?$/.test(name) && !retained.has(name)) {
        try { fs.unlinkSync(directory + '/' + name); } catch (_) { /* Retry cleanup at the next vector commit. */ }
      }
    }
  }

  private atomicWrite(path: string, text: string): void {
    const file = fs.openSync(path + '.tmp', fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY | fs.OpenMode.TRUNC);
    try {
      const bytes = new util.TextEncoder().encodeInto(text);
      if (fs.writeSync(file.fd, bytes.buffer as ArrayBuffer) !== bytes.byteLength) throw new Error('incomplete_snapshot_write');
      fs.fsyncSync(file.fd);
    } finally { fs.closeSync(file); }
    fs.renameSync(path + '.tmp', path);
  }

  private loadVectors(): void {
    const path = this.filesDir + '/vectors.json';
    if (!fs.accessSync(path)) {
      for (const chunk of this.chunks) {
        if (chunk.embedding && chunk.embedding.length) { this.vectorsDirty = true; break; }
      }
      return;
    }
    try {
      const state = JSON.parse(fs.readTextSync(path)) as VectorSnapshot;
      const byId = new Map<string, VectorEntry>();
      for (const entry of state.entries || []) byId.set(entry.id, entry);
      let bytes = fs.statSync(path).size;
      if (state.version === 2) {
        for (const shard of state.shards || []) {
          if (!/^v_\d+_\d+_\d+\.json$/.test(shard.file)) { this.vectorsDirty = true; continue; }
          try {
            const location = this.filesDir + '/vector-shards/' + shard.file;
            const payload = JSON.parse(fs.readTextSync(location)) as VectorSnapshot;
            if (payload.version !== 1 || !Array.isArray(payload.entries)) throw new Error('invalid_vector_shard');
            for (const entry of payload.entries) byId.set(entry.id, entry);
            this.vectorGroups.set(shard.docId, { shard: shard, entries: payload.entries });
            bytes += fs.statSync(location).size;
          } catch (_) { this.vectorsDirty = true; }
        }
      } else this.vectorsDirty = true;
      for (const chunk of this.chunks) {
        const entry = byId.get(chunk.id);
        if (!entry) continue;
        if (entry.n === chunk.rawText.length && entry.h === this.textHash(chunk.rawText) &&
          entry.v.length === 512 && entry.v.every((value: number) => Number.isFinite(value))) {
          chunk.embedding = entry.v;
        } else {
          this.vectorsDirty = true;
        }
      }
      this.vectorBytes = bytes;
    } catch (_) {
      this.vectorsDirty = true;
    }
  }

  private snapshotData(): RepositorySnapshot {
      const snapshot: RepositorySnapshot = {
        schemaVersion: 1, searchGeneration: this.searchGeneration, documents: this.documents,
        chunks: this.chunks.map((chunk: ContentChunk): ContentChunk => chunkMetadata(chunk)), folders: this.folders,
        userMarks: this.userMarks, searchHistory: this.searchHistory, readingHistory: this.readingHistory, searchHistoryVersion: 2, indexingTasks: this.indexingTasks, dismissedTaskBannerIds: this.dismissedTaskBannerIds,
        indexGenerations: this.indexGenerations, recordHistory: this.isHistoryRecordingEnabled,
        hideHistory: this.hideSensitiveHistoryOnHome, includeHistorical: this.includeHistoricalVersionsByDefault,
        theme: this.themeColorMode, readingDirection: this.readingDirection, reduceMotion: this.reduceMotion, currentGenerationId: this.currentGenerationId
      };
      return snapshot;
  }

  public persist(): void {
    if (!this.filesDir || this.storageError.indexOf('停止写入') >= 0) return;
    this.updateSearchGeneration();
    ++this.metadataRevision;
    this.writeVectors();
    const text = JSON.stringify(this.snapshotData());
    const bytes = new util.TextEncoder().encodeInto(text);
    const path = this.filesDir + '/repository.json';
      const temp = path + '.tmp';
      const file = fs.openSync(temp, fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY | fs.OpenMode.TRUNC);
      try {
        if (fs.writeSync(file.fd, bytes.buffer as ArrayBuffer) !== bytes.byteLength) throw new Error('incomplete_snapshot_write');
        fs.fsyncSync(file.fd);
      }
      finally { fs.closeSync(file); }
      fs.copyFileSync(temp, path + '.bak.tmp');
      fs.renameSync(path + '.bak.tmp', path + '.bak');
      fs.renameSync(temp, path);
      this.refreshStatistics();
  }

  private async persistCheckpoint(): Promise<void> {
    if (!this.filesDir || this.storageError.indexOf('停止写入') >= 0) return;
    this.updateSearchGeneration();
    const revision = ++this.metadataRevision;
    const start = Date.now();
    this.writeVectors();
    const vectorEnd = Date.now();
    const snapshot = this.snapshotData();
    const chunks = snapshot.chunks; snapshot.chunks = [];
    const fragments: string[] = [];
    // A deep structured clone of the entire object graph can itself block UI.
    // Freeze small fragments between event-loop turns; send flat strings only.
    for (let offset = 0; offset < chunks.length; offset += 100) {
      if (revision !== this.metadataRevision) return;
      fragments.push(JSON.stringify(chunks.slice(offset, offset + 100)));
      if (offset + 100 < chunks.length) await new Promise<void>((resolve: () => void) => { setTimeout(resolve, 0); });
    }
    const handedOff = Date.now();
    const path = this.filesDir + '/repository.json';
    let prepared: PreparedCheckpoint | null = null;
    try {
      prepared = await taskpool.execute(new taskpool.Task(prepareCheckpoint, this.filesDir, revision, snapshot, fragments)) as PreparedCheckpoint;
      // A foreground deletion, note or settings save supersedes this older
      // checkpoint. Only the final two atomic renames run on the UI thread.
      if (revision !== this.metadataRevision) return;
      fs.renameSync(prepared.backup, path + '.bak'); fs.renameSync(prepared.temp, path);
      this.refreshStatistics();
    } finally {
      if (prepared) for (const ownFile of [prepared.temp, prepared.backup]) if (fs.accessSync(ownFile)) fs.unlinkSync(ownFile);
      hilog.info(0x0F01, 'HCS_STORE', 'checkpoint vectors=%{public}d snapshot=%{public}d worker=%{public}d workerTid=%{public}d total=%{public}d',
        vectorEnd - start, handedOff - vectorEnd, prepared ? prepared.elapsedMs : -1, prepared ? prepared.threadId : -1, Date.now() - start);
    }
  }

  public checkpoint(): Promise<void> {
    this.checkpointRequested = true;
    if (!this.checkpointPromise) this.checkpointPromise = this.pumpCheckpoints();
    return this.checkpointPromise;
  }

  private async pumpCheckpoints(): Promise<void> {
    try {
      while (this.checkpointRequested) {
        this.checkpointRequested = false;
        await this.persistCheckpoint();
        if (this.onChange) this.onChange();
      }
    } finally { this.checkpointPromise = null; }
  }

  public static formatBytes(bytes: number): string {
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1048576) return (bytes / 1024).toFixed(1) + ' KB';
    if (bytes < 1073741824) return (bytes / 1048576).toFixed(1) + ' MB';
    return (bytes / 1073741824).toFixed(2) + ' GB';
  }

  private refreshStatistics(): void {
    // Import progress can change several times per page. Recursive file stats
    // and UTF-8 accounting need not run on every UI notification/checkpoint.
    if (this.busy && Date.now() - this.lastStatisticsAt < 1200) return;
    this.lastStatisticsAt = Date.now();
    let originals = 0;
    for (const folder of this.folders) {
      const docs = this.documents.filter((doc: DocumentEntity) => doc.folderId === folder.id || doc.folderName.startsWith(folder.name + '/'));
      folder.docCount = docs.length; folder.sizeBytes = docs.reduce((sum: number, doc: DocumentEntity) => sum + doc.fileSizeBytes, 0);
      folder.sizeFormatted = LocalRepositoryService.formatBytes(folder.sizeBytes);
    }
    const textBytes = this.chunks.reduce((sum: number, chunk: ContentChunk) => sum + new util.TextEncoder().encodeInto(chunk.rawText).length, 0);
    const indexBytes = this.vectorBytes;
    const searchMemory = LocalSearchMemory.getInstance();
    const searchBytes = searchMemory.getDiskBytes() > 0 || searchMemory.getRecordCount() > 0 ? searchMemory.getTrackedStorageBytes() : 0;
    const cache = (this.filesDir ? this.directoryBytes(this.filesDir + '/work') : 0) + searchBytes;
    originals = this.filesDir ? this.directoryBytes(this.filesDir + '/originals') : 0;
    let snapshots = 0;
    if (this.filesDir) for (const name of ['repository.json', 'repository.json.bak', 'repository.json.tmp', 'repository.json.bak.tmp']) {
      const path = this.filesDir + '/' + name; if (fs.accessSync(path)) snapshots += fs.statSync(path).size;
    }
    this.originalFilesFormatted = LocalRepositoryService.formatBytes(originals);
    this.ocrTextFormatted = LocalRepositoryService.formatBytes(textBytes);
    this.vectorAndInvertedIndexFormatted = LocalRepositoryService.formatBytes(indexBytes);
    this.tempCacheFormatted = LocalRepositoryService.formatBytes(cache);
    this.snapshotFormatted = LocalRepositoryService.formatBytes(snapshots);
    this.totalUsedFormatted = LocalRepositoryService.formatBytes(originals + snapshots + cache);
    // Product storage excludes empty application bookkeeping; technical totals remain available internally.
    const markBytes = this.userMarks.length ? new util.TextEncoder().encodeInto(JSON.stringify(this.userMarks)).length : 0;
    this.libraryUsedFormatted = LocalRepositoryService.formatBytes(originals + cache + textBytes + indexBytes + markBytes);
  }

  private directoryBytes(path: string): number {
    if (!fs.accessSync(path)) return 0;
    let size = 0;
    for (const name of fs.listFileSync(path)) {
      const child = path + '/' + name; const stat = fs.statSync(child);
      size += stat.isDirectory() ? this.directoryBytes(child) : stat.size;
    }
    return size;
  }

  private changed(deferPersist: boolean = false): void {
    this.updateSearchGeneration();
    if (deferPersist) this.schedulePersist(); else this.persist();
    if (this.onChange) this.onChange();
  }

  // Search/reading history changes are small but used to rewrite every
  // passage embedding synchronously before the search could finish.
  private schedulePersist(): void {
    if (this.persistTimer >= 0) clearTimeout(this.persistTimer);
    this.persistTimer = setTimeout(() => {
      this.persistTimer = -1;
      try {
        if (this.busy) this.checkpoint().catch(() => { this.storageError = '后台保存失败，已保留内存中的资料，请检查可用空间。'; });
        else this.persist();
      }
      catch (_) { this.storageError = '后台保存失败，已保留内存中的资料，请检查可用空间。'; }
    }, 1200);
  }

  public flushPersistence(): void {
    if (this.persistTimer >= 0) clearTimeout(this.persistTimer);
    this.persistTimer = -1;
    try { this.persist(); }
    catch (_) { this.storageError = '保存失败，请检查可用空间。'; }
  }

  public getOriginalPath(doc: DocumentEntity): string {
    if (doc.saveMode === 'linked' && doc.statusNote.includes('原件已变化')) throw new Error('原件已变化，请作为新版导入；当前仅展示索引摘录');
    return doc.saveMode === 'independent' ? doc.sandboxPath : doc.sourceUri;
  }

  public async prepareReaderPath(doc: DocumentEntity): Promise<string> {
    if (doc.saveMode === 'independent') return this.getOriginalPath(doc);
    const suffix = ['doc', 'docx', 'xlsx', 'ppt', 'pptx'].includes(doc.format) ? '.' + doc.format : '';
    const cached = this.filesDir + '/work/reader_' + doc.id + suffix;
    if (fs.accessSync(cached) && (await hash.hash(cached, 'sha256')).toLowerCase() === doc.sha256Fingerprint) return cached;
    const original = this.getOriginalPath(doc);
    const temporary = cached + '_' + (++this.sequence) + '.tmp';
    try {
      await this.copyToSandbox(original, temporary);
      if ((await hash.hash(temporary, 'sha256')).toLowerCase() !== doc.sha256Fingerprint) {
        doc.statusNote = '原件已变化，结果来自旧索引快照；请作为新版导入。'; this.changed();
        throw new Error('原件已变化，已保留旧索引摘录，请作为新版导入');
      }
      fs.renameSync(temporary, cached);
    } finally { if (fs.accessSync(temporary)) fs.unlinkSync(temporary); }
    return cached;
  }

  public async importFiles(uris: string[], folder: string, mode: SaveMode, logicalId: string = ''): Promise<string> {
    if (!this.filesDir || this.storageError.indexOf('停止写入') >= 0) throw new Error('资料库尚未就绪');
    if (this.busy) throw new Error('正在整理上一批资料，请稍后再试');
    this.busy = true;
    ImportBackgroundGuard.getInstance().begin();
    let imported = 0; const failures: string[] = [];
    try {
      for (const uri of uris) {
        const title = this.titleFromUri(uri);
        try {
          if (await this.importFile(uri, this.folderAssignments.get(uri) || folder, mode, logicalId)) imported++;
          else {
            const failedDoc = this.documents.find((doc: DocumentEntity) =>
              doc.title === title && (doc.indexStatus === 'needs_action' || doc.indexStatus === 'partially_searchable'));
            failures.push(title + '：' + (failedDoc ? failedDoc.statusNote : '部分页面或文件处理失败，请在资料详情重试'));
          }
        } catch (error) { failures.push(title + '：' + (error as Error).message); }
      }
    } finally { this.busy = false; ImportBackgroundGuard.getInstance().end(); await this.checkpoint(); }
    return '成功 ' + imported + ' 项' + (failures.length ? '；未完成 ' + failures.length + ' 项：' + failures.join('；') : '');
  }

  private titleFromUri(uri: string): string {
    try {
      const path = uri.split('?')[0].replace(/\\/g, '/');
      return decodeURIComponent(path.split('/').pop() || '未命名文件');
    } catch (_) { return '未命名文件'; }
  }

  private async copyToSandbox(uri: string, path: string): Promise<void> {
    const source = await fs.open(uri, fs.OpenMode.READ_ONLY);
    try { await fs.copyFile(source.fd, path); } finally { await fs.close(source); }
  }

  private async importFile(uri: string, folderName: string, mode: SaveMode, logicalId: string): Promise<boolean> {
    let title = this.titleFromUri(uri);
    let extension = title.split('.').pop()!.toLowerCase();
    const imageExtensions = ['jpg', 'jpeg', 'png', 'webp', 'bmp', 'gif', 'heic', 'heif'];
    if (extension === 'xls') throw new Error('旧版 XLS 请先在表格软件中另存为 XLSX 后导入');
    if (!['pdf', 'doc', 'docx', 'xlsx', 'ppt', 'pptx'].concat(imageExtensions).includes(extension)) {
      // Photo picker URIs occasionally carry no suffix; ImageSource sniffs the
      // actual bytes, so a jpg container name is enough for storage.
      if (/^file:\/\/media\//i.test(uri) || title.indexOf('.') < 0) {
        extension = 'jpg';
        if (title.indexOf('.') < 0) title = title + '.jpg';
      } else {
        throw new Error('不支持此格式，可导入 PDF、DOC、DOCX、XLSX、PPT、PPTX 或图片');
      }
    }
    if (this.chunks.length >= 20000) throw new Error('当前索引达到资源预算，已有资料仍可读可搜');
    const id = 'doc_' + Date.now() + '_' + (++this.sequence);
    const path = this.filesDir + '/originals/' + id + '.' + extension;
    await this.copyToSandbox(uri, path);
    let retained = false;
    try {
      const fingerprint = (await hash.hash(path, 'sha256')).toLowerCase();
      const inspection = this.inspectImportCandidate(title, fingerprint);
      if (inspection.isExactDuplicate) {
        if (inspection.duplicateDoc && inspection.duplicateDoc.saveMode === 'linked') {
          inspection.duplicateDoc.sourceUri = uri;
          inspection.duplicateDoc.persistedAccess = await this.persistLinkedPermission(uri);
          inspection.duplicateDoc.accessibilityStatus = 'accessible'; this.changed();
        }
        throw new Error('与已入库资料内容相同，已跳过');
      }
      const persistedAccess = mode === 'linked' ? await this.persistLinkedPermission(uri) : false;
      const base = logicalId ? this.documents.find((d: DocumentEntity) => d.logicalDocId === logicalId && d.isLatestVersion) : inspection.baseDoc;
      const selectedFolder = folderName ? this.folders.find((f: FolderCategory) => f.name === folderName) : undefined;
      const folder = selectedFolder || this.ensureDefaultFolder();
      const bytes = fs.statSync(path).size;
      const doc: DocumentEntity = {
        persistedAccess: persistedAccess,
        id: id, logicalDocId: base ? base.logicalDocId : id, title: title,
        format: extension === 'pdf' ? 'pdf_text' : extension === 'doc' ? 'doc' : extension === 'docx' ? 'docx' : extension === 'xlsx' ? 'xlsx' : extension === 'ppt' ? 'ppt' : extension === 'pptx' ? 'pptx' : 'image',
        folderId: folder.id, folderName: folder.name, saveMode: mode, sourceUri: uri,
        sandboxPath: mode === 'independent' ? path : '', fileSizeBytes: bytes,
        fileSizeFormatted: LocalRepositoryService.formatBytes(bytes), sha256Fingerprint: fingerprint,
        importTime: Date.now(), updateTimeFormatted: new Date().toLocaleString(), versionLabel: new Date().toISOString().slice(0, 10),
        isLatestVersion: !base, versionStatus: base ? 'pending_decision' : 'active', accessibilityStatus: 'accessible',
        indexStatus: 'indexing', statusNote: '正在读取原文', totalPages: 0, indexedPages: 0, failedPages: [],
        isEncrypted: false, isFavorite: false, indexGenerationId: this.currentGenerationId, lastIndexedTime: ''
      };
      this.documents.unshift(doc);
      const task: IndexingTask = {
        id: 'task_' + id, docId: id, docTitle: title, folderName: doc.folderName, saveMode: mode,
        stage: 'validating', stageDescription: '已复制并校验 SHA-256', completedPages: 0, totalPages: 0,
        progressPercent: 2, checkpointStageIndex: 0, errorType: 'none', errorMessage: '', isPaused: false, autoResume: true, updatedAt: new Date().toISOString()
      };
      this.indexingTasks.unshift(task);
      retained = mode === 'independent'; await this.checkpoint();
      await this.processDocument(doc, task, path);
      return task.stage === 'completed';
    } finally { if (!retained && fs.accessSync(path)) fs.unlinkSync(path); }
  }

  private async processDocument(doc: DocumentEntity, task: IndexingTask, path: string): Promise<void> {
    let noTextImage = false;
    let pageFailureNote = '';
    try {
      if (!await this.waitForImportWindow(doc, task)) return;
      const isWord = doc.format === 'docx' || doc.format === 'doc';
      const isSheet = doc.format === 'xlsx';
      const isPresentation = doc.format === 'pptx' || doc.format === 'ppt';
      const isTextDocument = isWord || isSheet || isPresentation;
      let documentText = '';
      let slides: string[] = [];
      if (isTextDocument) {
        task.stage = 'converting';
        task.stageDescription = isWord ? '本地解析 Word 正文' : isSheet ? '本地解析 Excel 单元格' : '本地解析 PPT 幻灯片';
        task.progressPercent = Math.max(task.progressPercent, 8);
        await this.checkpoint();
        const work = this.filesDir + '/work/' + doc.id;
        if (!fs.accessSync(work)) fs.mkdirSync(work);
        try {
          if (isPresentation) slides = doc.format === 'ppt' ? await DocumentProcessingService.legacyPresentation(path) : await DocumentProcessingService.presentation(path, work);
          else documentText = isWord ? (doc.format === 'doc' ? await DocumentProcessingService.legacyWord(path, work) : await DocumentProcessingService.word(path, work))
            : await DocumentProcessingService.spreadsheet(path, work);
        } finally { if (fs.accessSync(work)) fs.rmdirSync(work); }
        task.progressPercent = Math.max(task.progressPercent, 18); this.changed(true);
      }
      doc.totalPages = isPresentation ? slides.length : isTextDocument || doc.format === 'image' ? 1 : await DocumentProcessingService.countPages(path);
      if (doc.totalPages < 1) throw new Error('corrupted');
      task.totalPages = doc.totalPages;
      const pageShare = 70 / Math.max(1, doc.totalPages);
      // Resume skips already committed pages; failed pages remain retryable.
      for (let page = 1; page <= doc.totalPages; page++) {
        if (!this.documents.some((d: DocumentEntity) => d.id === doc.id)) return;
        if (task.isPaused) { task.stage = 'paused'; doc.indexStatus = 'paused'; doc.statusNote = '整理已暂停，可继续'; await this.checkpoint(); return; }
        if (this.chunks.some((c: ContentChunk) => c.docId === doc.id && c.pageNumber === page) && !doc.failedPages.includes(page)) continue;
        if (this.chunks.length >= 20000) throw new Error('storage_full');
        task.stage = 'extracting_ocr'; task.checkpointStageIndex = 2;
        if (!await this.waitForImportWindow(doc, task)) return;
        task.stageDescription = ImportProgressPresentation.extracting(doc.format, page, doc.totalPages);
        task.progressPercent = Math.max(task.progressPercent, Math.floor(18 + pageShare * (page - 1))); this.changed(true);
        const extracted: ExtractedPage = isWord
          ? { pageNumber: 1, text: documentText, source: 'docx_struct', boxes: [], lines: [], error: documentText.trim() ? '' : 'no_text' }
          : isSheet
            ? { pageNumber: 1, text: documentText, source: 'spreadsheet', boxes: [], lines: [], error: documentText.trim() ? '' : 'no_text' }
            : isPresentation
              ? { pageNumber: page, text: slides[page - 1], source: 'pptx_struct', boxes: [], lines: [], error: slides[page - 1].trim() ? '' : 'no_text' }
            : await DocumentProcessingService.extract(path, page - 1, doc.format !== 'image');
        if (!this.documents.some((d: DocumentEntity) => d.id === doc.id)) return;
        if (extracted.error) {
          if (extracted.error === 'no_text' && doc.format === 'image') {
            // A photo with no recognizable text is still a valid library item;
            // the original stays browsable instead of becoming a failed import.
            noTextImage = true;
            task.stageDescription = '未识别到文字，已保留原图';
            await this.checkpoint();
            continue;
          }
          if (!doc.failedPages.includes(page)) doc.failedPages.push(page);
          pageFailureNote = extracted.error === 'ocr_failed' ? '文字识别失败，请重试或换一张清晰的图片'
            : extracted.error === 'image_read_failed' ? '图片读取失败，可能格式不支持或文件损坏'
            : extracted.error === 'no_text' && isTextDocument ? '部分正文未提取到文字，图片文字尚未识别，可打开原件核对'
            : '部分页面处理失败，请在资料详情重试';
          task.errorMessage = '第 ' + page + ' 页处理失败：' + extracted.error;
          await this.checkpoint(); continue;
        }
        const ai = OnDeviceAIEngine.getInstance();
        const passages = isTextDocument ? [] : TextPassageBuilder.build(extracted.text, extracted.lines, extracted.boxes);
        const parts = isTextDocument ? await ai.splitDocumentText(extracted.text) : passages.map((passage) => passage.text);
        const staged: ContentChunk[] = [];
        task.stage = 'embedding'; task.checkpointStageIndex = 4;
        const checkpointDir = this.filesDir + '/work/import_' + doc.id;
        const modelVersion = ai.getCapabilityStatus().modelVersion;
        const restored = await ImportSegmentCheckpoint.load(checkpointDir, doc.sha256Fingerprint, page, modelVersion, parts);
        let pending: ImportSegmentVector[] = [];
        task.totalSegments = parts.length; task.completedSegments = restored.size;
        task.stageDescription = ImportProgressPresentation.embedding(doc.format, page, doc.totalPages, restored.size, parts.length);
        if (this.chunks.length + parts.length > 20000 || extracted.text.length > 4000000) throw new Error('storage_full');
        const progressStep = Math.max(1, Math.floor(parts.length / 8));
        for (let n = 0; n < parts.length; n++) {
          if (!this.documents.some((item: DocumentEntity) => item.id === doc.id)) return;
          if (!ImportBackgroundGuard.getInstance().canRun()) {
            await ImportSegmentCheckpoint.save(checkpointDir, doc.sha256Fingerprint, page, modelVersion, pending);
            pending = []; await this.checkpoint();
            if (!await this.waitForImportWindow(doc, task)) return;
            task.stage = 'embedding';
          }
          const text = parts[n];
          const clause = text.match(/^(第\s*[一二三四五六七八九十百\d]+\s*[条章节部分]|[一二三四五六七八九十]{1,3}、|\d+(?:\.\d+)+)/);
          const vector = restored.get(n) || await ai.encode(text);
          if (!this.documents.some((item: DocumentEntity) => item.id === doc.id)) return;
          if (!restored.has(n)) {
            pending.push({ index: n, text: text, vector: vector });
            task.completedSegments = (task.completedSegments || 0) + 1;
          }
          task.progressPercent = Math.max(task.progressPercent, Math.min(92, Math.floor(18 + pageShare * (page - 1) +
            pageShare * (task.completedSegments || 0) / Math.max(1, parts.length))));
          // Native inference has settled; cancellation can now safely discard
          // this page's uncommitted work without touching shared tensors.
          if (task.isPaused) {
            await ImportSegmentCheckpoint.save(checkpointDir, doc.sha256Fingerprint, page, modelVersion, pending);
            task.stage = 'paused'; doc.indexStatus = 'paused';
            task.stageDescription = '整理已暂停，可继续'; doc.statusNote = task.stageDescription;
            await this.checkpoint(); return;
          }
          const chunk: ContentChunk = {
            passageVersion: isWord ? (doc.format === 'doc' ? 'doc-auto-body-v2' : 'docx-paragraphs-v1') : isSheet ? 'xlsx-rows-v1' : isPresentation ? (doc.format === 'ppt' ? 'ppt-live-slides-v1' : 'pptx-slides-v1') : TextPassageBuilder.VERSION,
            id: doc.id + '_p' + page + '_' + n, docId: doc.id, logicalDocId: doc.logicalDocId,
            docTitle: doc.title, folderId: doc.folderId, folderName: doc.folderName, versionLabel: doc.versionLabel,
            pageNumber: page, printedPageLabel: isWord ? (doc.format === 'doc' ? 'DOC' : 'DOCX') + ' 连续正文 · 段落 ' + (n + 1)
              : isSheet ? 'Excel 表格 · 片段 ' + (n + 1) : isPresentation ? '第 ' + page + ' 张幻灯片' : '第 ' + page + ' 页',
            sectionTitle: clause ? clause[0] : '', clauseNumber: clause ? clause[0] : '', rawText: text,
            normalizedText: text.toLowerCase(), tableSummary: !isSheet && text.includes('\t') ? text : '', language: ai.detectLanguage(text),
            sourceType: extracted.source === 'ocr' ? 'ocr' : isWord ? (text.includes('\t') ? 'table_cell' : doc.format === 'doc' ? 'doc_struct' : 'docx_struct')
              : isSheet ? 'table_cell' : isPresentation ? (doc.format === 'ppt' ? 'ppt_struct' : 'pptx_struct') : 'text_layer',
            ocrConfidence: extracted.source === 'ocr' ? -1 : 1, bboxRatio: isTextDocument ? [] : passages[n].box,
            prevContext: n > 0 ? parts[n - 1] : '', nextContext: n + 1 < parts.length ? parts[n + 1] : '',
            modalityType: /不得|禁止|严禁|must not|shall not/i.test(text) ? 'prohibition' : /必须|应当|must|shall/i.test(text) ? 'obligation' : 'neutral',
            keyEntities: text.match(/\d+(?:\.\d+)?(?:年|小时|分钟|kV|A|MPa)?/g) || [],
            embedding: vector, embeddingModelVersion: ai.getCapabilityStatus().modelVersion, indexGenerationId: this.currentGenerationId
          };
          staged.push(chunk);
          task.stageDescription = ImportProgressPresentation.embedding(doc.format, page, doc.totalPages, task.completedSegments || 0, parts.length);
          if (pending.length >= 16 || n === parts.length - 1) {
            await ImportSegmentCheckpoint.save(checkpointDir, doc.sha256Fingerprint, page, modelVersion, pending);
            pending = []; await this.checkpoint();
          }
          if (n === parts.length - 1 || n % progressStep === 0) {
            this.changed(true);
          }
        }
        if (!this.documents.some((d: DocumentEntity) => d.id === doc.id)) return;
        // Saving a final batch yields to the UI. A pause received during that
        // write must still keep the page uncommitted and its vectors reusable.
        if (task.isPaused) {
          task.stage = 'paused'; doc.indexStatus = 'paused';
          task.stageDescription = '整理已暂停，可继续'; doc.statusNote = task.stageDescription;
          await this.checkpoint(); return;
        }
        this.chunks = this.chunks.filter((c: ContentChunk) => !(c.docId === doc.id && c.pageNumber === page)).concat(staged);
        this.vectorsDirty = true;
        doc.failedPages = doc.failedPages.filter((p: number) => p !== page);
        doc.indexedPages = new Set(this.chunks.filter((c: ContentChunk) => c.docId === doc.id).map((c: ContentChunk) => c.pageNumber)).size;
        doc.indexStatus = 'partially_searchable'; task.completedPages = doc.indexedPages;
        task.progressPercent = Math.min(94, Math.floor(18 + pageShare * page));
        task.checkpointStageIndex = 5; await this.checkpoint();
        ImportSegmentCheckpoint.removePage(checkpointDir, page);
      }
      task.progressPercent = 96; this.changed(true);
      if (this.chunks.some((c: ContentChunk) => c.docId === doc.id && c.sourceType === 'ocr') && doc.format === 'pdf_text') doc.format = this.chunks.some((c: ContentChunk) => c.docId === doc.id && c.sourceType === 'text_layer') ? 'pdf_hybrid' : 'pdf_scanned';
      doc.indexStatus = doc.failedPages.length ? (doc.indexedPages ? 'partially_searchable' : 'needs_action') : 'searchable';
      doc.statusNote = noTextImage && !doc.indexedPages ? '未识别到文字，可按文件名浏览原图'
        : doc.failedPages.length ? (pageFailureNote || '部分页面未成功，请重试或核对原件') : '正文已入库';
      doc.lastIndexedTime = new Date().toISOString();
      task.stage = doc.failedPages.length ? 'failed' : 'completed';
      task.autoResume = false;
      if (!doc.failedPages.length) { task.errorMessage = ''; task.progressPercent = 100; }
      task.errorType = doc.failedPages.length ? 'blurry_ocr' : 'none';
      task.stageDescription = doc.statusNote;
      HybridRetrievalEngine.learnDocumentAbbreviations(this.chunks);
    } catch (error) {
      doc.indexStatus = doc.indexedPages ? 'partially_searchable' : 'needs_action';
      const diagnosis = describeImportFailure((error as Error).message);
      doc.isEncrypted = diagnosis.code === 'password_required';
      doc.statusNote = diagnosis.note;
      task.stage = 'failed'; task.errorType = diagnosis.errorType as TaskErrorType;
      task.autoResume = false;
      task.errorMessage = doc.statusNote; task.stageDescription = doc.statusNote;
    }
    this.refreshStatistics();
    await this.checkpoint();
  }

  private async fingerprintUri(uri: string): Promise<string> {
    const file = await fs.open(uri, fs.OpenMode.READ_ONLY);
    try {
      const digest = hash.createHash('sha256');
      const buffer = new ArrayBuffer(64 * 1024);
      while (true) {
        const length = await fs.read(file.fd, buffer);
        if (!length) break;
        digest.update(buffer.slice(0, length));
      }
      return digest.digest().toLowerCase();
    } finally { await fs.close(file); }
  }

  private async persistLinkedPermission(uri: string): Promise<boolean> {
    if (!canIUse('SystemCapability.FileManagement.AppFileService.FolderAuthorization')) return false;
    try {
      const policy: fileShare.PolicyInfo = { uri: uri, operationMode: fileShare.OperationMode.READ_MODE };
      await fileShare.persistPermission([policy]); await fileShare.activatePermission([policy]); return true;
    } catch (_) { return false; }
  }

  public async refreshLinkedAccess(): Promise<void> {
    const before = JSON.stringify(this.documents.map((doc: DocumentEntity) => [doc.id, doc.accessibilityStatus, doc.statusNote]));
    for (const doc of this.documents) {
      if (doc.saveMode !== 'linked') continue;
      try {
        if (doc.persistedAccess && canIUse('SystemCapability.FileManagement.AppFileService.FolderAuthorization')) {
          const policy: fileShare.PolicyInfo = { uri: doc.sourceUri, operationMode: fileShare.OperationMode.READ_MODE };
          await fileShare.activatePermission([policy]);
        }
        const actual = await this.fingerprintUri(doc.sourceUri);
        doc.accessibilityStatus = 'accessible';
        if (actual !== doc.sha256Fingerprint) doc.statusNote = '原件已变化，结果来自旧索引快照；请作为新版导入。';
        else doc.statusNote = '原件可访问 · 索引更新于 ' + doc.lastIndexedTime;
      }
      catch (_) { doc.accessibilityStatus = 'temporarily_unreachable'; doc.statusNote = '原文件无法访问，当前结果来自 ' + doc.lastIndexedTime + ' 的本地索引快照'; }
    }
    if (before !== JSON.stringify(this.documents.map((doc: DocumentEntity) => [doc.id, doc.accessibilityStatus, doc.statusNote]))) this.changed(true);
  }

  public async relinkDocument(docId: string, uri: string): Promise<void> {
    const doc = this.documents.find((d: DocumentEntity) => d.id === docId);
    if (!doc) throw new Error('资料不存在');
    const path = this.filesDir + '/work/relink_' + Date.now();
    try {
      await this.copyToSandbox(uri, path);
      if ((await hash.hash(path, 'sha256')).toLowerCase() !== doc.sha256Fingerprint) throw new Error('所选文件内容不同，请作为新版导入');
      doc.persistedAccess = await this.persistLinkedPermission(uri);
      doc.sourceUri = uri; doc.accessibilityStatus = 'accessible'; doc.statusNote = '原文件指纹校验一致'; this.changed();
    } finally { if (fs.accessSync(path)) fs.unlinkSync(path); }
  }

  public async pickFolder(): Promise<string[]> {
    const chooser = new picker.DocumentViewPicker();
    const selected = await chooser.select({ selectMode: picker.DocumentSelectMode.FOLDER, maxSelectNumber: 1 });
    if (!selected.length) return [];
    const directory = new fileUri.FileUri(selected[0]).path;
    const names = await fs.listFile(directory, { recursion: true });
    this.folderAssignments.clear();
    const rootName = directory.split('/').pop() || '导入目录';
    const selectedFiles: string[] = [];
    for (const name of names) {
      if (!/\.(pdf|docx?|xlsx|pptx?|png|jpe?g|webp|bmp|gif|heic|heif)$/i.test(name)) continue;
      const uri = fileUri.getUriFromPath(directory + '/' + name);
      const folders = [rootName].concat(name.split('/').slice(0, -1));
      let parentId = ''; let category = '';
      for (const segment of folders) {
        category = category ? category + '/' + segment : segment;
        const created = this.createNewFolder(category, parentId);
        if (created) parentId = created.id;
      }
      this.folderAssignments.set(uri, category); selectedFiles.push(uri);
    }
    return selectedFiles;
  }

  /**
   * 系统相册选择器：照片通常不在文件管理器的可见目录中。
   */
  public async pickPhotos(): Promise<string[]> {
    try {
      const photoPicker = new photoAccessHelper.PhotoViewPicker();
      const options = new photoAccessHelper.PhotoSelectOptions();
      options.MIMEType = photoAccessHelper.PhotoViewMIMETypes.IMAGE_TYPE;
      options.maxSelectNumber = 9;
      const result = await photoPicker.select(options);
      return result.photoUris || [];
    } catch (_e) {
      throw new Error('无法打开相册，请检查系统权限后重试');
    }
  }

  /**
   * 调起鸿蒙系统原生文件选择器 (@kit.CoreFileKit picker.DocumentViewPicker)
   */
  public async pickSystemFiles(): Promise<string[]> {
    try {
      const docPicker = new picker.DocumentViewPicker();
      const selectOpts = new picker.DocumentSelectOptions();
      selectOpts.maxSelectNumber = 10;
      const uris = await docPicker.select(selectOpts);
      if (uris && uris.length > 0) {
        return uris;
      }
    } catch (_e) { throw new Error('文件选择失败或权限不可用，请重新选择'); }
    return [];
  }

  /**
   * 检查内容指纹是否重复 (PRD LIB-04) 或是否构成已有资料的新版本候选 (PRD VER-01)
   */
  public inspectImportCandidate(title: string, fingerprint: string): ImportInspectionResult {
    for (let i = 0; i < this.documents.length; i++) {
      const d = this.documents[i];
      if (d.sha256Fingerprint === fingerprint) {
        return {
          isExactDuplicate: true,
          duplicateDoc: d,
          isVersionCandidate: false,
          baseDoc: null
        };
      }
    }
    for (let i = 0; i < this.documents.length; i++) {
      const d = this.documents[i];
      if (d.title.toLowerCase() === title.toLowerCase() && d.isLatestVersion) {
        return {
          isExactDuplicate: false,
          duplicateDoc: null,
          isVersionCandidate: true,
          baseDoc: d
        };
      }
    }
    return {
      isExactDuplicate: false,
      duplicateDoc: null,
      isVersionCandidate: false,
      baseDoc: null
    };
  }

  /**
   * 新旧版本逐次决策处理 (PRD 14 VER-01~04, AC12)
   * strategy: 'keep_history' (保留历史版本) | 'keep_new_only' (仅保留新版，旧笔记保留为摘录) | 'decide_later' (稍后决定)
   */
  public applyVersionStrategy(
    logicalDocId: string,
    newDocId: string,
    strategy: 'keep_history' | 'keep_new_only' | 'decide_later'
  ): VersionStrategyResult {
    const next = this.documents.find((d: DocumentEntity) => d.id === newDocId && d.logicalDocId === logicalDocId);
    if (!next || next.indexStatus !== 'searchable') throw new Error('新版尚未处理成功，旧版继续保留');
    let freedBytes = 0;
    let preservedNotes = 0;

    if (strategy === 'decide_later') {
      for (let i = 0; i < this.documents.length; i++) {
        if (this.documents[i].id === newDocId) {
          this.documents[i].versionStatus = 'pending_decision';
          this.documents[i].statusNote = '版本策略待确认 · 新旧并存';
        }
      }
      this.changed();
      return { freedSizeFormatted: '0 B', preservedExcerptCount: 0 };
    }

    const oldDocIds: string[] = [];
    for (let i = 0; i < this.documents.length; i++) {
      const d = this.documents[i];
      if (d.logicalDocId === logicalDocId && d.id !== newDocId) {
        d.isLatestVersion = false;
        d.versionStatus = 'historical';
        d.statusNote = '历史版本 · 默认搜索已排除';
        oldDocIds.push(d.id);
        if (d.saveMode === 'independent') freedBytes += d.fileSizeBytes;
      } else if (d.id === newDocId) {
        d.isLatestVersion = true;
        d.versionStatus = 'active';
        d.statusNote = '当前默认最新版 · 已可搜索';
      }
    }

    if (strategy === 'keep_new_only') {
      // 保留旧版上的用户笔记与批注为独立摘录 (PRD 01 默认规则 & 14 VER-02)
      for (let m = 0; m < this.userMarks.length; m++) {
        const mark = this.userMarks[m];
        if (oldDocIds.indexOf(mark.docId) >= 0) {
          mark.anchorStatus = 'source_removed_excerpt';
          preservedNotes++;
        }
      }
      // 清理旧版应用内副本与检索分段索引 (关联模式绝不删除外部原件)
      for (const oldId of oldDocIds) this.removeDocumentFromLibrary(oldId, true);
      this.chunks = this.chunks.filter((c: ContentChunk) => oldDocIds.indexOf(c.docId) < 0);
      this.vectorsDirty = true;
    }

    this.changed();
    return {
      freedSizeFormatted: strategy === 'keep_new_only' ? LocalRepositoryService.formatBytes(freedBytes) : '0 B',
      preservedExcerptCount: preservedNotes
    };
  }

  /**
   * 将关联模式文档转为应用内独立保存副本 (PRD 09 STO-01)
   */
  public async convertLinkedToIndependent(docId: string): Promise<void> {
    const doc = this.documents.find((d: DocumentEntity) => d.id === docId);
    if (!doc) return;
    const path = this.filesDir + '/originals/' + doc.id;
    await this.copyToSandbox(await this.prepareReaderPath(doc), path);
    if ((await hash.hash(path, 'sha256')).toLowerCase() !== doc.sha256Fingerprint) { fs.unlinkSync(path); throw new Error('原文件内容已变化，请作为新版导入'); }
    doc.saveMode = 'independent';
    doc.accessibilityStatus = 'accessible';
    doc.sandboxPath = path;
    this.changed();
    doc.statusNote = '已转为独立保存 · 应用内原件完好';
  }

  /**
   * 移动资料分类文件夹 (PRD 09 LIB-03, AC10: 不破坏文档身份、标记或索引)
   */
  public moveDocumentToFolder(docId: string, targetFolderName: string): void {
    const doc = this.documents.find((d: DocumentEntity) => d.id === docId);
    const targetFolder = this.folders.find((f: FolderCategory) => f.name === targetFolderName);
    if (!doc || !targetFolder) return;

    const oldFolder = this.folders.find((f: FolderCategory) => f.id === doc.folderId);
    if (oldFolder && oldFolder.docCount > 0) {
      oldFolder.docCount -= 1;
    }
    doc.folderId = targetFolder.id;
    doc.folderName = targetFolder.name;
    targetFolder.docCount += 1;
    targetFolder.updateTimeFormatted = '刚刚更新';

    for (let i = 0; i < this.chunks.length; i++) {
      if (this.chunks[i].docId === docId) {
        this.chunks[i].folderId = targetFolder.id;
        this.chunks[i].folderName = targetFolder.name;
      }
    }
    this.changed();
  }

  /**
   * 新建自定义分类文件夹 (PRD 05 LIB-01)
   */
  public createNewFolder(name: string, parentId: string = ''): FolderCategory | null {
    const trimmed = name.trim();
    if (!trimmed) return null;
    const exists = this.folders.find((f: FolderCategory) => f.name === trimmed);
    if (exists) return exists;

    const newF: FolderCategory = {
      id: 'folder_' + Date.now() + '_' + (++this.sequence),
      name: trimmed,
      parentId: parentId,
      colorHex: '#6366F1',
      tintBgHex: '#E0E7FF',
      docCount: 0,
      sizeBytes: 0,
      sizeFormatted: '0 MB',
      updateTimeFormatted: '刚刚创建'
    };
    this.folders.push(newF);
    this.changed();
    return newF;
  }

  /**
   * 从资料库移除文档 (PRD 14 DEL-01, DEL-03: 默认保留用户笔记为摘录，也可选择同时删除笔记，绝不删除外部原件)
   */
  public removeDocumentFromLibrary(docId: string, keepUserNotesAsExcerpt: boolean = true): void {
    const doc = this.documents.find((d: DocumentEntity) => d.id === docId);
    const previousDocs = this.documents.slice(); const previousChunks = this.chunks.slice();
    const previousTasks = this.indexingTasks.slice();
    const previousMarks: UserMark[] = JSON.parse(JSON.stringify(this.userMarks)) as UserMark[];
    // 取消该文档关联的整理任务 (IDX-05)
    this.indexingTasks = this.indexingTasks.filter((t: IndexingTask) => t.docId !== docId);

    if (keepUserNotesAsExcerpt) {
      for (let i = 0; i < this.userMarks.length; i++) {
        if (this.userMarks[i].docId === docId) {
          this.userMarks[i].anchorStatus = 'source_removed_excerpt';
        }
      }
    } else {
      this.userMarks = this.userMarks.filter((m: UserMark) => m.docId !== docId);
    }

    this.chunks = this.chunks.filter((c: ContentChunk) => c.docId !== docId);
    this.vectorsDirty = true;
    this.documents = this.documents.filter((d: DocumentEntity) => d.id !== docId);
    try {
      // Commit deletion to both recovery snapshots before touching the original copy.
      this.persist();
    } catch (_) {
      this.documents = previousDocs; this.chunks = previousChunks;
      this.indexingTasks = previousTasks; this.userMarks = previousMarks;
      throw new Error('无法保存移除结果，已保留原件和索引，请检查可用空间');
    }
    if (doc && doc.saveMode === 'independent' && doc.sandboxPath.startsWith(this.filesDir + '/originals/') && fs.accessSync(doc.sandboxPath)) {
      try { fs.unlinkSync(doc.sandboxPath); }
      catch (_) { this.storageError = '资料已移除，但原件副本清理失败，仍占用本地空间。'; }
    }
    if (/^doc_\d+_\d+$/.test(docId)) {
      const pendingDirectory = this.filesDir + '/work/import_' + docId;
      if (fs.accessSync(pendingDirectory)) { try { fs.rmdirSync(pendingDirectory); } catch (_) {} }
    }
    this.refreshStatistics();
    if (this.onChange) this.onChange();
  }

  /**
   * 重试或补全部分可搜索文档的剩余页面 (PRD 10 IDX-01, IDX-02)
   */
  public pauseTask(docId: string): void {
    const task = this.indexingTasks.find((t: IndexingTask) => t.docId === docId);
    if (!task || task.stage === 'completed' || task.stage === 'failed') return;
    const doc = this.documents.find((item: DocumentEntity) => item.id === docId);
    task.autoResume = false; task.isPaused = true;
    task.stageDescription = ImportProgressPresentation.pausing(doc ? doc.format : ''); this.changed();
  }

  public async retryFailedPages(docId: string): Promise<void> {
    if (this.busy) throw new Error('正在整理资料，请稍后再试');
    const doc = this.documents.find((d: DocumentEntity) => d.id === docId);
    const task = this.indexingTasks.find((t: IndexingTask) => t.docId === docId);
    if (!doc || !task) return;
    this.busy = true; task.isPaused = false; task.errorType = 'none'; task.errorMessage = '';
    task.autoResume = true; ImportBackgroundGuard.getInstance().begin();
    let temporary = '';
    try {
      let path = doc.sandboxPath;
      if (doc.saveMode === 'linked') {
        temporary = this.filesDir + '/work/retry_' + doc.id;
        await this.copyToSandbox(doc.sourceUri, temporary); path = temporary;
        if ((await hash.hash(path, 'sha256')).toLowerCase() !== doc.sha256Fingerprint) throw new Error('原文件已变化，请作为新版导入');
      }
      await this.processDocument(doc, task, path);
    } catch (error) {
      task.autoResume = false;
      task.stage = 'failed';
      const diagnosis = describeImportFailure((error as Error).message);
      task.errorType = diagnosis.errorType as TaskErrorType;
      task.errorMessage = doc.saveMode === 'linked'
        ? '无法读取关联原件，或原件已变化；请恢复原文件访问，或作为新版导入'
        : diagnosis.note;
      task.stageDescription = task.errorMessage; doc.statusNote = task.errorMessage;
      doc.indexStatus = doc.indexedPages ? 'partially_searchable' : 'needs_action';
      await this.checkpoint();
      throw error as Error;
    } finally { this.busy = false; ImportBackgroundGuard.getInstance().end(); if (temporary && fs.accessSync(temporary)) fs.unlinkSync(temporary); }
  }

  private async waitForImportWindow(doc: DocumentEntity, task: IndexingTask): Promise<boolean> {
    const guard = ImportBackgroundGuard.getInstance();
    if (!guard.canRun()) {
      const stage = task.stage;
      task.stage = 'paused'; doc.indexStatus = 'paused';
      task.stageDescription = '已保存进度，系统后台运行时间用尽，回到应用后自动继续';
      doc.statusNote = task.stageDescription;
      await this.checkpoint();
      await guard.waitForForeground();
      if (task.isPaused || !this.documents.some((item: DocumentEntity) => item.id === doc.id)) return false;
      task.stage = stage === 'paused' ? 'embedding' : stage; doc.indexStatus = 'indexing';
    }
    return !task.isPaused && this.documents.some((item: DocumentEntity) => item.id === doc.id);
  }

  public async resumeInterruptedImports(): Promise<void> {
    if (this.busy || !ImportBackgroundGuard.getInstance().canRun()) return;
    for (const task of this.indexingTasks) {
      if (task.autoResume && task.stage === 'paused') {
        // Each failure is persisted by retryFailedPages. An unavailable linked
        // source must not prevent recovery of the remaining independent files.
        try { await this.retryFailedPages(task.docId); } catch (_) {}
      }
    }
  }

  /**
   * 添加或更新用户标记 (支持全文收藏、片段收藏、多色高亮、文字批注、个人笔记, PRD 13)
   */
  public addMark(
    type: MarkType,
    doc: DocumentEntity,
    chunk: ContentChunk,
    selectedText: string,
    color: string,
    noteTitle: string,
    userComment: string,
    selectionStart?: number,
    pageBoxes?: number[][]
  ): UserMark {
    if (selectionStart !== undefined && (selectionStart < 0 || chunk.rawText.slice(selectionStart, selectionStart + selectedText.length) !== selectedText)) throw new Error('选文位置已变化，请重新选择');
    const now = new Date();
    const hh = String(now.getHours()).padStart(2, '0');
    const mm = String(now.getMinutes()).padStart(2, '0');
    const timeStr = now.toISOString();

    const mark: UserMark = {
      sourceText: chunk.rawText, selectionStart: selectionStart, pageBoxes: pageBoxes,
      id: 'mark_' + Date.now() + '_' + (++this.sequence),
      type: type,
      docId: doc.id,
      logicalDocId: doc.logicalDocId,
      docTitle: doc.title,
      versionLabel: doc.versionLabel,
      chunkId: chunk.id,
      pageNumber: chunk.pageNumber,
      sectionTitle: chunk.sectionTitle,
      selectedText: selectedText.length > 0 ? selectedText : chunk.rawText,
      prefixContext: chunk.prevContext,
      suffixContext: chunk.nextContext,
      color: color,
      noteTitle: noteTitle,
      userComment: userComment,
      anchorStatus: 'valid',
      createdAt: timeStr,
      updatedAt: timeStr
    };
    this.userMarks.unshift(mark);
    this.changed();
    return mark;
  }

  public updateMark(id: string, title: string, comment: string, type?: MarkType): void {
    const mark = this.userMarks.find((m: UserMark) => m.id === id);
    if (!mark) throw new Error('标记不存在');
    mark.noteTitle = title; mark.userComment = comment; mark.updatedAt = new Date().toISOString();
    if (type === 'annotation' || type === 'personal_note') mark.type = type;
    this.changed();
  }

  public deleteMark(markId: string): void {
    this.userMarks = this.userMarks.filter((m: UserMark) => m.id !== markId);
    this.changed();
  }

  public toggleDocumentFavorite(docId: string): boolean {
    const doc = this.documents.find((d: DocumentEntity) => d.id === docId);
    if (!doc) return false;
    doc.isFavorite = !doc.isFavorite;
    this.changed();
    return doc.isFavorite;
  }

  /**
   * 搜索历史记录管理 (PRD 05 HOM-02, 17 PRI-04)
   */
  public recordSearchQuery(query: string, scopeFolder: string, includeHist: boolean): void {
    if (!this.isHistoryRecordingEnabled) return;
    const q = query.trim();
    if (!q) return;

    this.searchHistory = this.searchHistory.filter((h: SearchHistoryRecord) => !(h.query === q && h.scopeFolder === scopeFolder && h.includeHistoryVersions === includeHist));
    const now = new Date();
    const hh = String(now.getHours()).padStart(2, '0');
    const mm = String(now.getMinutes()).padStart(2, '0');

    const item: SearchHistoryRecord = {
      id: 'hist_' + Date.now() + '_' + (++this.sequence),
      query: q,
      scopeFolder: scopeFolder,
      includeHistoryVersions: includeHist,
      timeFormatted: hh + ':' + mm,
      timestamp: Date.now()
    };
    this.searchHistory.unshift(item);
    this.searchHistory = this.searchHistory.slice(0, 100);
    this.changed(true);
  }

  public recordReading(docId: string, chunkId: string, pageNumber: number): void {
    if (!this.documents.some((doc: DocumentEntity) => doc.id === docId)) return;
    const item: ReadingHistoryRecord = { docId: docId, chunkId: chunkId, pageNumber: pageNumber, timestamp: Date.now() };
    this.readingHistory = [item, ...this.readingHistory.filter((record: ReadingHistoryRecord) => record.docId !== docId)].slice(0, 50);
    this.changed(true);
  }

  public deleteSingleHistory(id: string): void {
    this.searchHistory = this.searchHistory.filter((h: SearchHistoryRecord) => h.id !== id);
    this.changed();
  }

  public clearAllHistory(): void {
    LocalSearchMemory.getInstance().clearLearning();
    this.searchHistory = [];
    this.changed();
  }

  /**
   * 清理可重建缓存 (PRD 14 DEL-02: 绝不删除原件、索引与个人笔记)
   */
  public clearRebuildableCache(): void {
    if (this.busy) throw new Error('整理期间暂不能清理缓存');
    LocalSearchMemory.getInstance().clearCache();
    for (const name of fs.listFileSync(this.filesDir + '/work')) {
      const path = this.filesDir + '/work/' + name;
      if (fs.statSync(path).isDirectory()) fs.rmdirSync(path); else fs.unlinkSync(path);
    }
    this.tempCacheFormatted = '0 B';
    this.changed();
  }

  /**
   * 重建索引代次并执行批注锚点恢复校验 (PRD 10 IDX-05, 13 NOTE-02, 14 DEL-02)
   */
  public async upgradePdfPassages(): Promise<void> {
    const ai = OnDeviceAIEngine.getInstance();
    if (!ai.isSemanticAvailable() || this.busy) return;
    for (const doc of this.documents.slice()) {
      if (doc.format === 'docx' || doc.format === 'doc' || doc.format === 'xlsx' || doc.format === 'pptx' || doc.format === 'ppt') continue;
      const legacy = this.chunks.filter((chunk: ContentChunk) => chunk.docId === doc.id && chunk.passageVersion !== TextPassageBuilder.VERSION);
      if (!legacy.length) continue;
      for (const page of Array.from(new Set(legacy.map((chunk: ContentChunk) => chunk.pageNumber)))) {
        const originals = this.chunks.filter((chunk: ContentChunk) => chunk.docId === doc.id && chunk.pageNumber === page);
        const built = TextPassageBuilder.build(originals.map((chunk: ContentChunk) => chunk.rawText).join('\n'), [], originals.map((chunk: ContentChunk) => chunk.bboxRatio));
        const staged: ContentChunk[] = [];
        for (let i = 0; i < built.length; i++) {
          const chunk = JSON.parse(JSON.stringify(originals[0])) as ContentChunk;
          chunk.id = doc.id + '_p' + page + '_passage_' + i;
          chunk.rawText = built[i].text; chunk.normalizedText = built[i].text.toLowerCase(); chunk.bboxRatio = built[i].box;
          chunk.prevContext = i ? built[i - 1].text : ''; chunk.nextContext = i + 1 < built.length ? built[i + 1].text : '';
          chunk.sectionTitle = ''; chunk.clauseNumber = '';
          chunk.embedding = await ai.encode(chunk.rawText);
          if (!chunk.embedding.length) throw new Error('passage_embedding_failed');
          chunk.embeddingModelVersion = ai.getCapabilityStatus().modelVersion; chunk.passageVersion = TextPassageBuilder.VERSION;
          staged.push(chunk);
        }
        // Commit only while this exact page still exists; concurrent deletes win.
        if (!this.documents.some((item: DocumentEntity) => item.id === doc.id) || !originals.every((old: ContentChunk) => this.chunks.includes(old))) continue;
        for (const mark of this.userMarks.filter((mark: UserMark) => mark.docId === doc.id && mark.pageNumber === page)) {
          const text = mark.selectedText.replace(/\s/g, '');
          const target = staged.find((chunk: ContentChunk) => chunk.rawText.replace(/\s/g, '').includes(text));
          if (target && text) { mark.chunkId = target.id; mark.anchorStatus = 'valid'; }
          else if (mark.anchorStatus !== 'source_removed_excerpt') mark.anchorStatus = 'needs_relocation';
        }
        this.chunks = this.chunks.filter((chunk: ContentChunk) => !(chunk.docId === doc.id && chunk.pageNumber === page)).concat(staged);
        this.vectorsDirty = true;
        this.changed(true);
      }
    }
  }

  // Backfill documents imported before model readiness; commit each surviving chunk.
  public prepareSemanticIndexes(): Promise<void> {
    if (!this.semanticPreparation) {
      this.semanticPreparation = this.upgradePdfPassages().then(() => this.ensureSemanticIndexes());
    }
    return this.semanticPreparation;
  }

  public async ensureSemanticIndexes(): Promise<void> {
    const ai = OnDeviceAIEngine.getInstance();
    if (!ai.isSemanticAvailable()) return;
    const version = ai.getCapabilityStatus().modelVersion;
    let updated = 0;
    for (const original of this.chunks.slice()) {
      if (original.embedding.length && original.embeddingModelVersion === version) continue;
      const sourceText = original.rawText;
      const vector = await ai.encode(sourceText);
      if (!vector.length) throw new Error('embedding_failed');
      const current = this.chunks.find((chunk: ContentChunk) => chunk.id === original.id && chunk.rawText === sourceText);
      if (!current || !this.documents.some((doc: DocumentEntity) => doc.id === current.docId)) continue;
      current.embedding = vector; current.embeddingModelVersion = version; updated++;
      this.vectorsDirty = true;
      if (updated % 20 === 0) this.changed(true);
    }
    if (updated) this.changed();
  }

  public async rebuildAllIndexesWithAnchorRecovery(): Promise<RebuildResult> {
    const aiEngine = OnDeviceAIEngine.getInstance();
    if (this.busy) throw new Error('整理期间暂不能重建');
    if (!aiEngine.isSemanticAvailable()) throw new Error('本地模型尚未就绪，已保留现有索引；请先重新检查本机能力');
    this.busy = true;
    try {
    const newGenId = 'gen_' + Date.now();
    const staged: ContentChunk[] = [];
    for (const chunk of this.chunks) {
      const copy: ContentChunk = JSON.parse(JSON.stringify(chunk)) as ContentChunk;
      copy.embedding = await aiEngine.encode(copy.rawText); copy.embeddingModelVersion = aiEngine.getCapabilityStatus().modelVersion;
      if (!copy.embedding.length) throw new Error('本地模型编码失败，已保留原索引代次');
      copy.indexGenerationId = newGenId; staged.push(copy);
    }
    this.chunks = staged.filter((c: ContentChunk) => this.documents.some((d: DocumentEntity) => d.id === c.docId));
    this.vectorsDirty = true;

    for (let i = 0; i < this.chunks.length; i++) {
      const c = this.chunks[i];
      // Vectors have been staged before switching the active generation.
      c.indexGenerationId = newGenId;
    }

    for (let i = 0; i < this.documents.length; i++) {
      this.documents[i].indexGenerationId = newGenId;
      this.documents[i].lastIndexedTime = '刚刚';
    }

    // 校验所有用户标记锚点并在原件内自动重定位 (NOTE-02)
    let relocated = 0;
    for (let m = 0; m < this.userMarks.length; m++) {
      const mark = this.userMarks[m];
      if (mark.anchorStatus === 'source_removed_excerpt') continue;

      const matchedChunk = this.chunks.find((c: ContentChunk) =>
        c.id === mark.chunkId ||
        (c.docId === mark.docId && c.rawText.indexOf(mark.selectedText.slice(0, 10)) >= 0)
      );
      if (matchedChunk) {
        mark.chunkId = matchedChunk.id;
        mark.pageNumber = matchedChunk.pageNumber;
        mark.anchorStatus = 'valid';
        relocated++;
      } else {
        mark.anchorStatus = 'needs_relocation';
      }
    }

    for (let g = 0; g < this.indexGenerations.length; g++) {
      this.indexGenerations[g].isCurrentActive = false;
    }

    const newGen: IndexGeneration = {
      generationId: newGenId,
      modelName: aiEngine.getCapabilityStatus().engineTitle,
      modelVersion: aiEngine.getCapabilityStatus().modelVersion,
      chunkRuleVersion: 'struct_v2.2',
      vectorDimension: this.chunks.length ? this.chunks[0].embedding.length : 0,
      totalDocs: this.documents.length,
      totalChunks: this.chunks.length,
      isCurrentActive: true,
      createdAt: '刚刚'
    };
    this.indexGenerations.unshift(newGen);
    this.currentGenerationId = newGenId;

    this.changed();
    return { newGenId: newGenId, relocatedMarksCount: relocated };
    } finally { this.busy = false; }
  }
}

interface VectorEntry {
  id: string;
  n: number;
  h: number;
  v: number[];
}

interface VectorSnapshot {
  version: number;
  entries: VectorEntry[];
  shards?: VectorShard[];
}

interface VectorShard { docId: string; file: string; bytes: number; }
interface SavedVectorGroup { shard: VectorShard; entries: VectorEntry[]; }

interface RepositorySnapshot {
  schemaVersion: number;
  searchGeneration?: string;
  documents: DocumentEntity[];
  chunks: ContentChunk[];
  folders: FolderCategory[];
  userMarks: UserMark[];
  searchHistory: SearchHistoryRecord[];
  readingHistory?: ReadingHistoryRecord[];
  dismissedTaskBannerIds?: string[];
  searchHistoryVersion?: number;
  indexingTasks: IndexingTask[];
  indexGenerations: IndexGeneration[];
  recordHistory: boolean;
  hideHistory: boolean;
  includeHistorical: boolean;
  theme: ThemeColorMode;
  readingDirection?: string;
  reduceMotion: boolean;
  currentGenerationId: string;
}
