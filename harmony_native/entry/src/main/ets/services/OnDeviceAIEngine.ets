import { deviceInfo, BusinessError } from '@kit.BasicServicesKit';
import { BundledTextEmbedding } from './BundledTextEmbedding';
import { BackgroundTextEmbedding } from './BackgroundTextEmbedding';
import { textProcessing } from '@kit.NaturalLanguageKit';
import { textRecognition } from '@kit.CoreVisionKit';
import { common } from '@kit.AbilityKit';
import { fileIo as fs } from '@kit.CoreFileKit';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { AIReadinessState, DeviceAICapabilityStatus, LanguageCode } from '../models/DomainModels';

interface EncodeJob {
  text: string;
  priority: number;
  sequence: number;
  promise: Promise<number[]>;
  resolve: (vector: number[]) => void;
}

// Learned model and tokenizer ship with the app. No download service is required.
export class OnDeviceAIEngine {
  private static instance: OnDeviceAIEngine;
  public static readonly VECTOR_DIM: number = 512;
  private model: BackgroundTextEmbedding | null = null;
  private backgroundModel: BackgroundTextEmbedding = new BackgroundTextEmbedding();
  private readiness: AIReadinessState = 'temporarily_unavailable';
  private nlpReady: boolean = false;
  private ocrReady: boolean = false;
  private vectors: Map<string, number[]> = new Map<string, number[]>();
  private modelVersion: string = BundledTextEmbedding.VERSION;
  private initialization: Promise<void> | null = null;
  // A user query must not wait behind thousands of background passage encodes.
  private pendingEncodes: EncodeJob[] = [];
  private encodeSequence: number = 0;
  private pumping: boolean = false;
  private idleResolvers: (() => void)[] = [];
  private probeMilliseconds: number = 0;
  private diagnostic: string = '正在启动智能搜索';
  private phase: string = 'not_started';
  private lastErrorCode: number = 0;
  private modelBackend: string = 'cpu';
  private context: common.UIAbilityContext | null = null;

  public static getInstance(): OnDeviceAIEngine {
    if (!OnDeviceAIEngine.instance) OnDeviceAIEngine.instance = new OnDeviceAIEngine();
    return OnDeviceAIEngine.instance;
  }

  private withTimeout<T>(operation: Promise<T>, milliseconds: number): Promise<T> {
    return new Promise<T>((resolve, reject) => {
      const timer = setTimeout(() => { reject(new Error('service_timeout')); }, milliseconds);
      operation.then((value: T) => { clearTimeout(timer); resolve(value); }, (error: Error) => { clearTimeout(timer); reject(error); });
    });
  }

  public async initializeNativeAI(context?: common.UIAbilityContext): Promise<DeviceAICapabilityStatus> {
    if (context) this.context = context;
    if (!this.initialization) {
      this.initialization = this.initializeInternal();
      // These optional capabilities must never delay the text embedding model.
      this.withTimeout(Promise.resolve().then(() => textProcessing.init()), 15000).then((ready: boolean) => { this.nlpReady = ready; }).catch(() => { this.nlpReady = false; });
      this.withTimeout(Promise.resolve().then(() => textRecognition.init()), 15000).then((ready: boolean) => { this.ocrReady = ready; }).catch(() => { this.ocrReady = false; });
    }
    const pending = this.initialization;
    try { await pending; } finally { if (this.initialization === pending) this.initialization = null; }
    return this.getCapabilityStatus();
  }

  private async initializeInternal(): Promise<void> {
    await this.waitForIdle();
    if (this.model && this.readiness === 'ready') return;
    this.readiness = 'temporarily_unavailable'; this.lastErrorCode = 0;
    this.phase = 'loading_bundled_model'; this.diagnostic = '正在准备本地智能搜索'; this.modelBackend = 'mindspore_cpu';
    try {
      if (!this.context) throw new Error('missing_app_context');
      const candidate = this.backgroundModel;
      await candidate.load(this.context);
      this.phase = 'encoding_probe';
      const probeStarted = Date.now();
      const vector = await candidate.getEmbedding('本地搜索');
      this.probeMilliseconds = Date.now() - probeStarted;
      if (vector.length !== BundledTextEmbedding.DIMENSION || vector.some((value: number) => !Number.isFinite(value))) throw new Error('invalid_vector');
      this.model = candidate; this.readiness = 'ready'; this.phase = 'ready'; this.diagnostic = '智能搜索已开启，无需联网';
    } catch (error) {
      this.lastErrorCode = Number((error as BusinessError).code) || 0;
      this.model = null; this.readiness = 'temporarily_unavailable';
      this.diagnostic = '本地搜索模型启动失败，请重试';
      hilog.error(0x0000, 'HCS.AI', 'bundled model error: %{public}s', (error as Error).message);
    }
    this.writeDiagnostic();
  }

  private writeDiagnostic(): void {
    hilog.info(0x0000, 'HCS.AI', 'phase=%{public}s code=%{public}d', this.phase, this.lastErrorCode);
    if (!this.context) return;
    // No query, document text, notes, or native error messages are persisted here.
    const detail: AIDiagnostic = { at: new Date().toISOString(), phase: this.phase, code: this.lastErrorCode,
      readiness: this.readiness, modelVersion: this.modelVersion, backend: this.modelBackend, networkRequired: false, sdkApiVersion: deviceInfo.sdkApiVersion, systemVersion: deviceInfo.osFullName };
    try {
      const file = fs.openSync(this.context.filesDir + '/ai-status.json', fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY | fs.OpenMode.TRUNC);
      try { fs.writeSync(file.fd, JSON.stringify(detail)); } finally { fs.closeSync(file); }
    } catch (_) { /* Diagnostics must not prevent searching. */ }
  }

  public getCapabilityStatus(): DeviceAICapabilityStatus {
    return { readiness: this.readiness, engineTitle: '本地语义搜索 · BGE', modelVersion: this.modelVersion,
      isNativeEmbeddingReady: this.model !== null && this.readiness === 'ready', isNativeNlpReady: this.nlpReady,
      isNativeOcrReady: this.ocrReady, isOfflineVerified: false, lastDiagnosticNote: this.diagnostic };
  }

  public hasCompletedSetup(context: common.UIAbilityContext): boolean {
    this.context = context;
    try { return fs.accessSync(context.filesDir + '/search-setup.json'); } catch (_) { return false; }
  }

  public completeSetup(): void {
    if (!this.context) return;
    try {
      const file = fs.openSync(this.context.filesDir + '/search-setup.json', fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY | fs.OpenMode.TRUNC);
      try { fs.writeSync(file.fd, JSON.stringify({ modelSource: 'bundled' })); } finally { fs.closeSync(file); }
    } catch (_) { /* A missing preference presents setup again on next launch. */ }
  }

  public isSemanticAvailable(): boolean { return this.model !== null && this.readiness === 'ready'; }

  // Slow native calls remain isolated, but a query still needs a bounded wait.
  public isSemanticQuerySafe(): boolean {
    return this.isSemanticAvailable() && (this.probeMilliseconds === 0 || this.probeMilliseconds < 700);
  }

  private waitForIdle(): Promise<void> {
    if (!this.pumping) return Promise.resolve();
    return new Promise<void>((resolve: () => void) => { this.idleResolvers.push(resolve); });
  }

  private sortPending(): void {
    this.pendingEncodes.sort((a: EncodeJob, b: EncodeJob) => {
      if (a.priority !== b.priority) return a.priority - b.priority;
      return a.sequence - b.sequence;
    });
  }

  private async pumpEncodes(): Promise<void> {
    if (this.pumping) return;
    this.pumping = true;
    while (this.pendingEncodes.length > 0) {
      this.sortPending();
      const job = this.pendingEncodes.shift()!;
      try {
        const vector = await this.encodeInternal(job.text);
        job.resolve(vector);
      } catch (_) {
        job.resolve([]);
      }
    }
    this.pumping = false;
    const waiters = this.idleResolvers;
    this.idleResolvers = [];
    for (let i = 0; i < waiters.length; i++) waiters[i]();
  }

  /**
   * priority 0: an interactive query, 1: import/reindex backfill.
   * A timeout releases the caller but never releases the native queue early:
   * MindSpore tensors must not be reused while predict is still running.
   */
  public async encode(text: string, priority: number = 1, reuseCached: boolean = true): Promise<number[]> {
    if (this.initialization) await this.initialization;
    if (!this.model || !this.isSemanticAvailable() || !text.trim()) return [];
    const cached = this.vectors.get(text); if (reuseCached && cached) return cached;

    for (let i = 0; i < this.pendingEncodes.length; i++) {
      const existing = this.pendingEncodes[i];
      if (existing.text !== text) continue;
      if (priority < existing.priority) {
        existing.priority = priority;
        this.sortPending();
      }
      try { return await this.withTimeout(existing.promise, 15000); }
      catch (_) { return []; }
    }

    let resolveJob: (vector: number[]) => void = () => {};
    const promise = new Promise<number[]>((resolve: (vector: number[]) => void) => { resolveJob = resolve; });
    const job: EncodeJob = { text: text, priority: priority, sequence: ++this.encodeSequence, promise: promise, resolve: resolveJob };
    this.pendingEncodes.push(job);
    this.sortPending();
    this.pumpEncodes();
    try { return await this.withTimeout(promise, 15000); }
    catch (_) { return []; }
  }

  public encodeQuery(text: string): Promise<number[]> {
    return this.encode(text, 0);
  }

  private async encodeInternal(text: string): Promise<number[]> {
    if (!this.model || !this.isSemanticAvailable() || !text.trim()) return [];
    try {
      // Bundled encoder tokenizes and pools every window without truncating the passage.
      const parts: string[] = [text];
      const vectors: number[][] = [];
      for (const part of parts) vectors.push(await this.model.getEmbedding(part));
      const dimension = vectors[0].length;
      if (!dimension || vectors.some((v: number[]) => v.length !== dimension || v.some((value: number) => !Number.isFinite(value)))) throw new Error('invalid_vector');
      const pooled: number[] = [];
      for (let i = 0; i < dimension; i++) pooled.push(vectors.reduce((sum: number, v: number[]) => sum + v[i], 0) / vectors.length);
      if (this.vectors.size >= 128) this.vectors.clear();
      this.vectors.set(text, pooled); return pooled;
    } catch (error) {
      this.lastErrorCode = Number((error as BusinessError).code) || 0; this.phase = 'encoding_text';
      // A bad input must not turn a working model into a permanently unavailable model.
      if (this.lastErrorCode === 801 || this.lastErrorCode === 31300000) {
        this.readiness = this.lastErrorCode === 801 ? 'unsupported' : 'temporarily_unavailable';
        this.diagnostic = '智能搜索暂不可用，仍可搜索关键词';
      }
      this.writeDiagnostic(); return [];
    }
  }

  public computeEmbeddingSync(text: string): number[] { return this.vectors.get(text) || []; }

  public cosineSimilarity(a: number[], b: number[]): number {
    if (!this.isSemanticAvailable() || !a.length || a.length !== b.length) return 0;
    let dot = 0; let aa = 0; let bb = 0;
    for (let i = 0; i < a.length; i++) { dot += a[i] * b[i]; aa += a[i] * a[i]; bb += b[i] * b[i]; }
    return aa && bb ? Math.max(0, Math.min(1, dot / Math.sqrt(aa * bb))) : 0;
  }

  public detectLanguage(text: string): LanguageCode {
    const zh = (text.match(/[\u4e00-\u9fff]/g) || []).length;
    const en = (text.match(/[a-zA-Z]/g) || []).length;
    return zh && en > 8 ? 'mixed' : en > zh * 2 ? 'en' : 'zh';
  }

  public async splitDocumentText(text: string, max: number = 320): Promise<string[]> {
    const result: string[] = [];
    for (const paragraph of text.split(/\n+/)) {
      for (let offset = 0; offset < paragraph.length; offset += max) {
        const part = paragraph.slice(offset, offset + max); if (part.trim()) result.push(part);
      }
    }
    return result;
  }
}

interface AIDiagnostic {
  at: string;
  phase: string;
  code: number;
  readiness: AIReadinessState;
  sdkApiVersion: number;
  systemVersion: string;
  modelVersion: string;
  backend: string;
  networkRequired: boolean;
}
