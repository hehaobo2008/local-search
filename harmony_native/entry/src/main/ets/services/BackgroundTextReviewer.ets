import { common } from '@kit.AbilityKit';
import { worker, MessageEvents } from '@kit.ArkTS';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { ReviewCommand, ReviewReply, ReviewPassage } from './ReviewWorkerProtocol';
import { LocalSearchMemory } from './LocalSearchMemory';
import { REVIEW_SCORE_IDENTITY } from './ReviewModelIdentity';

export interface RerankReviewer {
  lastEncodeMs: number;
  lastInferMs: number;
  lastCacheHit?: boolean;
  parallelism?: number;
  scoreOnLane?(lane: number, query: string, passage: string, title: string, section: string): Promise<RerankScore>;
  prepareRerank?(context: common.UIAbilityContext): Promise<void>;
  planRerank?(query: string, passages: ReviewPassage[]): Promise<number[]>;
  load(context: common.UIAbilityContext): Promise<void>;
  scoreRerank(query: string, passage: string, title: string, section: string): Promise<number>;
}
export interface RerankScore { score: number; encodeMs: number; inferMs: number; cacheHit: boolean; lane: number; startedAt: number; endedAt: number; }

// One owner, one worker, one native operation. Models and tensors never cross
// the worker boundary. A UI timeout does NOT clear this native operation slot.
export class BackgroundTextReviewer implements RerankReviewer {
  private static owners: number = 0;
  private scoreMemory: LocalSearchMemory | null;
  private cpuThreads: number;
  private preferBigCores: boolean;
  private paddingBuckets: boolean;
  private initialPaddingSize: number = 64;
  private allowedPaddingSizes: number[] = [64];
  constructor(scoreMemory: LocalSearchMemory | null = LocalSearchMemory.getInstance(), cpuThreads: number = 4, preferBigCores: boolean = false, paddingBuckets: boolean = false) {
    this.scoreMemory = scoreMemory; this.cpuThreads = cpuThreads; this.preferBigCores = preferBigCores;
    this.paddingBuckets = paddingBuckets;
  }
  private thread: worker.ThreadWorker | null = null;
  private sequence: number = 0;
  private pendingId: number = 0;
  private resolvePending: ((reply: ReviewReply) => void) | null = null;
  private rejectPending: ((error: Error) => void) | null = null;
  private loaded: boolean = false;
  private closing: boolean = false;
  private faulted: boolean = false;
  private loading: Promise<void> | null = null;
  private closingDone: Promise<void> | null = null;
  private resolveClosing: (() => void) | null = null;
  private idleTimer: number = -1;
  private closeSent: boolean = false;
  private demandContext: common.UIAbilityContext | null = null;
  private loadPrerequisite: (() => Promise<void>) | null = null;
  public static readonly IDLE_MS: number = 90000;
  public lastEncodeMs: number = 0;
  public lastInferMs: number = 0;
  public lastThreadId: number = -1;
  public lastCacheHit: boolean = false;
  public lastNativeStarted: number = 0;
  public lastNativeEnded: number = 0;
  public setLoadPrerequisite(prepare: () => Promise<void>): void { this.loadPrerequisite = prepare; }
  public setInitialPaddingSize(size: number): void { if (!this.loaded) this.initialPaddingSize = size; }
  public async configurePaddingSizes(sizes: number[]): Promise<void> {
    // The ArkTS model API has no explicit destructor. Recycle the owner only
    // between requests when changing the allowed bucket set, then wait for
    // actual exit before creating another native model environment.
    if (this.loaded && this.allowedPaddingSizes.some((size: number) => !sizes.includes(size))) {
      this.closeWhenIdle();await this.waitClosed();
    }
    this.allowedPaddingSizes = sizes.slice();
  }
  public async planPairs(query: string, passages: ReviewPassage[]): Promise<number[]> {
    if (this.closingDone) await this.closingDone;
    const reply = await this.send('plan', '', query, '', '', '', passages);
    this.retain();return reply.lengths || [];
  }

  private retain(): void {
    clearTimeout(this.idleTimer);
    if (!this.closing && this.thread) this.idleTimer = setTimeout(() => this.closeWhenIdle(), BackgroundTextReviewer.IDLE_MS);
  }

  private ensureThread(): worker.ThreadWorker {
    if (this.faulted) throw new Error('ce_worker_faulted');
    if (this.closing) throw new Error('ce_worker_closing');
    if (this.thread) return this.thread;
    const thread = new worker.ThreadWorker('../workers/ReviewWorker.ets', { name: 'HCSReview' });
    this.thread = thread;
    BackgroundTextReviewer.owners++;
    thread.onmessage = (event: MessageEvents) => {
      const reply = event.data as ReviewReply;
      if (reply.id !== this.pendingId || !this.resolvePending) return;
      const resolve = this.resolvePending;
      const reject = this.rejectPending;
      this.resolvePending = null;
      this.rejectPending = null;
      this.lastThreadId = reply.threadId;
      this.lastNativeStarted = reply.startedAt; this.lastNativeEnded = reply.endedAt;
      hilog.info(0x0F01, 'HCS_CE', 'native_ended op=%{public}d tid=%{public}d start=%{public}d end=%{public}d ok=%{public}s',
        reply.id, reply.threadId, reply.startedAt, reply.endedAt, String(reply.ok));
      hilog.info(0x0F01, 'HCS_CE', 'worker_resources tid=%{public}d owners=%{public}d loadedModels=%{public}d sizes=%{public}s threads=%{public}d',
        reply.threadId, BackgroundTextReviewer.owners, reply.loadedModelCount === undefined ? -1 : reply.loadedModelCount,
        JSON.stringify(reply.loadedSequenceSizes || []), reply.cpuThreads === undefined ? -1 : reply.cpuThreads);
      if (this.closing) this.closeIdleThread();
      if (reply.ok) resolve(reply);
      else if (reject) reject(new Error(reply.error));
    };
    // Do not replace a possibly live native session after an error. onexit is
    // the only evidence that the old environment has actually gone away.
    thread.onerror = () => { this.faulted = true; this.rejectOperation('ce_worker_error'); };
    thread.onmessageerror = () => { this.faulted = true; this.rejectOperation('ce_worker_message_error'); };
    thread.onexit = () => {
      if (this.thread !== thread) return;
      BackgroundTextReviewer.owners--;
      hilog.info(0x0F01, 'HCS_CE', 'worker_exited tid=%{public}d', this.lastThreadId);
      this.rejectOperation('ce_worker_exited');
      this.thread = null;
      this.loaded = false;
      this.closing = false;
      this.closeSent = false;
      const resolve = this.resolveClosing; this.resolveClosing = null; this.closingDone = null;
      if (resolve) resolve();
      // Faults require process restart; no automatic respawn/retry loop.
    };
    return thread;
  }

  private rejectOperation(reason: string): void {
    const reject = this.rejectPending;
    this.resolvePending = null;
    this.rejectPending = null;
    if (reject) reject(new Error(reason));
  }

  private send(kind: string, filesDir: string = '', query: string = '', passage: string = '',
    title: string = '', section: string = '', passages?: ReviewPassage[]): Promise<ReviewReply> {
    if (this.resolvePending) return Promise.reject(new Error('ce_native_busy'));
    const thread = this.ensureThread();
    const command: ReviewCommand = { id: ++this.sequence, kind: kind, filesDir: filesDir, cpuThreads: this.cpuThreads, preferBigCores: this.preferBigCores, paddingBuckets: this.paddingBuckets,
      initialPaddingSize: this.initialPaddingSize, passages: passages, query: query, passage: passage, title: title, section: section };
    return new Promise<ReviewReply>((resolve: (reply: ReviewReply) => void, reject: (error: Error) => void) => {
      this.pendingId = command.id;
      this.resolvePending = resolve;
      this.rejectPending = reject;
      try { thread.postMessage(command); }
      catch (_) { this.faulted = true; this.rejectOperation('ce_worker_send_failed'); }
    });
  }

  public async load(context: common.UIAbilityContext): Promise<void> {
    if (this.closingDone) await this.closingDone;
    if (this.loading) return this.loading;
    if (this.loaded && !this.faulted) { this.retain(); return; }
    return this.prepare(context, false, () => false);
  }

  public async preload(context: common.UIAbilityContext, shouldWarm: () => boolean): Promise<void> {
    if (this.closing || this.faulted) return;
    if (!this.thread && BackgroundTextReviewer.owners > 0) return;
    if (this.loading) return this.loading;
    if (this.loaded) { this.retain(); return; }
    return this.prepare(context, true, shouldWarm);
  }

  public async prepareRerank(context: common.UIAbilityContext): Promise<void> {
    this.demandContext = context;
    // Reuse a preload already running. Otherwise defer native loading until a
    // real cache miss: an all-hit request need not allocate a model at all.
    if (this.loading) await this.loading;
  }

  private async prepare(context: common.UIAbilityContext, warm: boolean, shouldWarm: () => boolean): Promise<void> {
    this.loading = this.prepareNative(context, warm, shouldWarm);
    try { await this.loading; } finally { this.loading = null; }
  }

  private async prepareNative(context: common.UIAbilityContext, warm: boolean, shouldWarm: () => boolean): Promise<void> {
    clearTimeout(this.idleTimer);
    await this.send('load', context.filesDir);
    this.loaded = this.thread !== null && !this.closing && !this.faulted;
    if (!this.loaded) throw new Error('ce_closed_during_load');
    // One public synthetic warmup; never read documents or populate score cache.
    if (warm && shouldWarm()) await this.send('score', '', '预热测试', '这是一条公开的模型预热示例。');
    this.retain();
  }

  public async scoreRerank(query: string, passage: string, title: string = '', section: string = ''): Promise<number> {
    if (!this.loaded && !this.demandContext) throw new Error('review_model_not_loaded');
    // Preserve the busy contract even if a cache lookup would otherwise hit.
    if (this.resolvePending) throw new Error('ce_native_busy');
    const memory = this.scoreMemory;
    const epoch = memory ? memory.getPairEpoch() : '';
    const key = memory ? memory.pairKey(REVIEW_SCORE_IDENTITY, query, passage, title, section) : '';
    this.lastCacheHit = false; this.lastEncodeMs = 0; this.lastInferMs = 0;
    const cached = memory ? await memory.getPairScore(key, epoch) : null;
    if (cached !== null) { this.lastCacheHit = true; this.retain(); return cached; }
    if (!this.loaded || this.closing || this.faulted) {
      const context = this.demandContext;
      if (!context) throw new Error('review_model_not_loaded');
      if (this.loadPrerequisite) await this.loadPrerequisite();
      await this.load(context);
    }
    clearTimeout(this.idleTimer);
    try {
      const reply = await this.send('score', '', query, passage, title, section);
      this.lastEncodeMs = reply.encodeMs;
      this.lastInferMs = reply.inferMs;
      if (memory) memory.putPairScore(key, epoch, reply.score);
      return reply.score;
    } finally { this.retain(); }
  }

  public closeWhenIdle(): void {
    clearTimeout(this.idleTimer);
    if (!this.thread) return;
    this.closing = true;
    if (!this.closingDone) this.closingDone = new Promise<void>((resolve: () => void) => { this.resolveClosing = resolve; });
    if (!this.resolvePending) this.closeIdleThread();
  }
  public async waitClosed(): Promise<void> { if (this.closingDone) await this.closingDone; }

  private closeIdleThread(): void {
    if (!this.thread) { this.closing = false; return; }
    // The worker closes itself after its current native call has returned.
    // Never terminate a thread while it may be accessing tensors.
    if (this.closeSent) return;
    this.closeSent = true;
    const command: ReviewCommand = { id: ++this.sequence, kind: 'close', filesDir: '', query: '', passage: '', title: '', section: '' };
    try { this.thread.postMessage(command); } catch (_) { this.faulted = true; }
    this.loaded = false;
  }
}
