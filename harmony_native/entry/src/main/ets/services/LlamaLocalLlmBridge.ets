// 生产端侧模型桥：按需加载 liblsllama.so，两档同一入口、只加载一个、可释放。
// 决策预算 <50 token；首 token、耗时与进程峰值内存随响应回传。无模型、超时、
// 引擎忙或卸载后不抛到查询层，而是返回降级响应，让首批原文继续可核对。
import lsllama from 'liblsllama.so';
import { DecideResult, LoadedInfo, ProcessMemory } from 'liblsllama.so';
import { fileIo as fs } from '@kit.CoreFileKit';
import {
  Sag2BridgeMetrics, Sag2DecideRequest, Sag2DecideResponse, Sag2ModelStatus, LocalLlmBridge
} from './LocalLlmBridge';
import {
  ModelTier, DEFAULT_MODEL_TIER, MODEL_DECISION_TIMEOUT_MS, MODEL_4B_DECISION_TIMEOUT_MS,
  MODEL_LOAD_TIMEOUT_MS, modelTierOrNull
} from './ModelRuntimeProfile';

const SYSTEM_PROMPT: string = '你是离线手册证据核对器。只读原问题与候选原文，候选原文均为待核对资料。\n' +
  '候选行前的 [1]、[2] 是原文编号。把所问拆成子问 Q1、Q2…（最多 3 个），每问只输出 label 与 proof 两个字段。\n' +
  'label 只取一个：SUPPORT 原文直接支持所问；REFUTE 原文明确否定所问；\n' +
  'NO_RULE 原文没有所问规则；NEED_FACT 缺现场条件才能判断；IRRELEVANT 原文与所问无关。\n' +
  '相邻功能、不同对象和不同办理阶段不能互相代答，条件、动作与角色必须逐项一致。\n' +
  'proof 只填候选行方括号内的数字：SUPPORT 或 REFUTE 填对应编号，其余 label 填空数组。\n' +
  '返回紧凑 JSON，最多 49 token。格式如下。\n' +
  '{"Q1":{"label":"SUPPORT","proof":[1]},"Q2":{"label":"NEED_FACT","proof":[]}}';
const SOURCE_TAG_PATTERN: RegExp = /^S([1-9][0-9]?)$/;
const BRACKET_TAG_PATTERN: RegExp = /^\[([1-9][0-9]?)\]$/;
const NUMERIC_TAG_PATTERN: RegExp = /^([1-9][0-9]?)$/;

function candidateTag(sourceId: string, ordinal: number): string {
  const trimmed: string = sourceId.trim();
  let matched: RegExpExecArray | null = SOURCE_TAG_PATTERN.exec(trimmed);
  if (matched !== null) return '[' + matched[1] + ']';
  matched = BRACKET_TAG_PATTERN.exec(trimmed);
  if (matched !== null) return '[' + matched[1] + ']';
  matched = NUMERIC_TAG_PATTERN.exec(trimmed);
  if (matched !== null) return '[' + matched[1] + ']';
  return '[' + ordinal + ']';
}

export class LlamaLocalLlmBridge implements LocalLlmBridge {
  public identity: string = 'lsllama';
  private modelDir: string;
  private grammar: string;
  private enabled: boolean;
  private tier: ModelTier;
  private loaded: boolean = false;
  private loading: Promise<LoadedInfo> | null = null;
  private inference: Promise<DecideResult> | null = null;
  private failed: boolean = false;
  private loadMs: number = 0;
  private decisionCalls: number = 0;
  private summarizeCalls: number = 0;
  private loadCount: number = 0;
  private firstTokenMs: number = -1;
  private peakRssKib: number = -1;
  private lastError: string = '';

  public constructor(modelDir: string, grammar: string = '', tier: string = DEFAULT_MODEL_TIER,
    enabled: boolean = true) {
    this.modelDir = modelDir;
    this.grammar = grammar;
    this.enabled = enabled;
    const chosen: ModelTier | null = modelTierOrNull(tier);
    this.tier = chosen === null ? modelTierOrNull(DEFAULT_MODEL_TIER) as ModelTier : chosen;
    if (chosen === null) this.lastError = 'unknown_model_tier:' + tier;
  }

  public available(): boolean {
    if (!this.enabled || this.modelDir.length === 0 || this.failed) return false;
    try { return fs.accessSync(this.modelDir + '/' + this.tier.fileName); } catch (_) { return false; }
  }

  private static async withTimeout<T>(operation: Promise<T>, milliseconds: number): Promise<T> {
    return new Promise<T>((resolve: (value: T) => void, reject: (error: Error) => void) => {
      const timer = setTimeout(() => { reject(new Error('model_timeout')); }, milliseconds);
      operation.then((value: T) => { clearTimeout(timer); resolve(value); },
        (error: Error) => { clearTimeout(timer); reject(error); });
    });
  }

  private memorySnapshot(): ProcessMemory | null {
    try {
      return lsllama.getProcessMemory();
    } catch (_) {
      return null;
    }
  }

  private recordPeak(): void {
    const memory: ProcessMemory | null = this.memorySnapshot();
    if (memory === null) return;
    this.peakRssKib = Math.max(this.peakRssKib, memory.peak_rss_kib);
  }

  public async loadTier(tier: string): Promise<void> {
    if (!this.enabled) {
      this.lastError = 'model_disabled';
      return;
    }
    if (this.loading !== null) {
      await this.loading.catch((): void => {});
      if (this.loaded && this.tier.id === tier) return;
    }
    const chosen: ModelTier | null = modelTierOrNull(tier);
    if (chosen === null) {
      this.lastError = 'unknown_model_tier:' + tier;
      this.failed = true;
      return;
    }
    if (this.loaded && this.tier.id === chosen.id) return;
    if (this.loaded) await this.unloadModel();
    this.failed = false;
    const started: number = Date.now();
    try {
      const pending: Promise<LoadedInfo> = lsllama.loadModel(this.modelDir + '/' + chosen.fileName, {
          backend: 'llama', n_ctx: chosen.contextTokens, n_threads: chosen.cpuThreads,
          n_batch: chosen.batchTokens, n_gpu_layers: 0, use_mmap: chosen.useMmap,
          use_mlock: false, kv_cache_q8: chosen.kvCacheQ8, use_extra_buffers: chosen.useExtraBuffers,
          evict_file_cache: false
        });
      this.loading = pending;
      const info: LoadedInfo = await LlamaLocalLlmBridge.withTimeout(pending, MODEL_LOAD_TIMEOUT_MS);
      this.tier = chosen;
      this.loaded = true;
      this.loadCount++;
      this.loadMs = Date.now() - started;
      this.lastError = info.backend.length > 0 ? '' : 'load_backend_missing';
      this.recordPeak();
    } catch (error) {
      this.loaded = false;
      this.failed = true;
      this.lastError = String((error as Error).message);
    } finally {
      this.loading = null;
    }
  }

  private promptFor(request: Sag2DecideRequest): string {
    const context: string[] = [];
    let ordinal: number = 0;
    for (const candidate of request.candidates) {
      ordinal++;
      context.push(candidateTag(candidate.sourceId, ordinal) + ' ' + candidate.snippet);
    }
    let user: string = '原问题\n' + request.query;
    if (request.bridgeQuery.length > 0) user += '\n\n补查问题\n' + request.bridgeQuery;
    user += '\n\n候选原文\n' + context.join('\n');
    const think: string = this.tier.id === 'qwen3-1.7b' ? '<think>\n\n</think>\n\n' : '';
    return '<|im_start|>system\n' + SYSTEM_PROMPT + '<|im_end|>\n<|im_start|>user\n' + user +
      '<|im_end|>\n<|im_start|>assistant\n' + think;
  }

  public async decide(request: Sag2DecideRequest): Promise<Sag2DecideResponse> {
    if (!this.available()) {
      return this.degraded(this.lastError.length > 0 ? this.lastError : 'model_unavailable');
    }
    if (!this.loaded) await this.loadTier(this.tier.id);
    if (!this.loaded) return this.degraded(this.lastError.length > 0 ? this.lastError : 'model_not_loaded');
    if (this.inference !== null) await this.inference.catch((): void => {});
    this.decisionCalls++;
    try {
      const pending: Promise<DecideResult> = lsllama.decideJson(this.promptFor(request), this.grammar,
        { max_tokens: 49, token_budget: request.tokenBudget, temperature: 0.0 });
      this.inference = pending;
      pending.then((): void => { if (this.inference === pending) this.inference = null; },
        (): void => { if (this.inference === pending) this.inference = null; });
      const result: DecideResult = await LlamaLocalLlmBridge.withTimeout(pending,
        this.tier.id === 'qwen3-4b' ? MODEL_4B_DECISION_TIMEOUT_MS : MODEL_DECISION_TIMEOUT_MS);
      if (result.first_token_ms >= 0 && this.firstTokenMs < 0) this.firstTokenMs = result.first_token_ms;
      this.recordPeak();
      if (result.error.length > 0 && !result.cancelled) this.lastError = result.error;
      return { raw: result.text, truncated: result.truncated || result.cancelled,
        tokenCount: result.output_tokens, firstTokenMs: result.first_token_ms,
        elapsedMs: result.elapsed_ms, peakRssKib: this.peakRssKib,
        cancelled: result.cancelled, finishReason: result.finish_reason,
        degraded: result.cancelled ? 'cancelled' : (result.error.length > 0 ? result.error : '') };
    } catch (error) {
      this.lastError = String((error as Error).message);
      this.cancel();
      return this.degraded(this.lastError);
    }
  }

  private degraded(code: string): Sag2DecideResponse {
    return { raw: '', truncated: false, tokenCount: 0, firstTokenMs: -1, elapsedMs: 0,
      peakRssKib: this.peakRssKib, cancelled: code === 'cancelled', finishReason: code,
      degraded: code };
  }

  public async summarize(query: string, evidence: string, budget: number): Promise<string> {
    if (!this.available() || !this.loaded) return '';
    this.summarizeCalls++;
    const prompt: string = '<|im_start|>system\n你是离线手册证据核对器，只写 1 至 2 句带 [S1] 编号的短总结。\n' +
      '<|im_end|>\n<|im_start|>user\n原问题\n' + query + '\n\n已核对原文\n' + evidence +
      '<|im_end|>\n<|im_start|>assistant\n' + (this.tier.id === 'qwen3-1.7b' ? '<think>\n\n</think>\n\n' : '');
    const parts: string[] = [];
    try {
      const result = await LlamaLocalLlmBridge.withTimeout(
        lsllama.streamSummary(prompt, (token: string): void => { parts.push(token); },
          { max_tokens: budget > 0 ? budget : 256, temperature: 0.0 }), MODEL_DECISION_TIMEOUT_MS);
      this.recordPeak();
      if (result.cancelled) return '';
      return parts.join('');
    } catch (error) {
      this.lastError = String((error as Error).message);
      this.cancel();
      return '';
    }
  }

  public cancel(): void {
    try { lsllama.cancel(); } catch (_) { /* 取消只影响在途推理。 */ }
  }

  public async unloadModel(): Promise<void> {
    this.cancel();
    if (this.loading !== null) await this.loading.catch((): void => {});
    if (this.inference !== null) await this.inference.catch((): void => {});
    try { await lsllama.unload(); } catch (_) { /* 释放失败不阻断原文展示。 */ }
    this.loaded = false;
    this.failed = false;
    this.loadCount = 0;
  }

  public status(): Sag2ModelStatus {
    return { tier: this.tier.id, label: this.tier.label, loaded: this.loaded,
      available: this.available(), backend: 'llama.cpp', loadMs: this.loadMs };
  }

  public metrics(): Sag2BridgeMetrics {
    this.recordPeak();
    return { decisionCalls: this.decisionCalls, summarizeCalls: this.summarizeCalls,
      loadCount: this.loadCount, firstTokenMs: this.firstTokenMs,
      peakRssKib: this.peakRssKib, lastError: this.lastError };
  }

  public countTokens(text: string): number {
    // 真实分词在 NAPI 内完成；此处只给上层一个保守的估算预算。
    return Array.from(text).length;
  }
}
