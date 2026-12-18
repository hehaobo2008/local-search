// MockLocalLlmBridge：用脚本化解耦 Agent 1/3，不触网、不加载模型。
// 每个 decide() 按入队顺序回放一条预置 JSON；summarize() 回放预置文本或按快速模式降级。
// 同时按与生产桥相同的字段记录决策调用、首 token 与峰值内存，供运行时指标核对。
import {
  Sag2BridgeMetrics, Sag2DecideRequest, Sag2DecideResponse, Sag2ModelStatus, LocalLlmBridge
} from './LocalLlmBridge';

export interface ScriptedDecision {
  raw: string;
  truncated: boolean;
  firstTokenMs?: number;
  cancelled?: boolean;
  degraded?: string;
}

export class MockLocalLlmBridge implements LocalLlmBridge {
  public identity: string;
  private decisions: ScriptedDecision[] = [];
  private summaryText: string = '';
  private tokenScale: number;
  private tier: string = 'qwen3-1.7b';
  private loaded: boolean = true;
  private decisionCalls: number = 0;
  private summarizeCalls: number = 0;
  private loadCount: number = 0;
  private firstTokenMs: number = -1;
  private peakRssKib: number = -1;
  private lastError: string = '';
  private loadMs: number = 0;

  public constructor(identity: string = 'mock-qwen', tokenScale: number = 1) {
    this.identity = identity;
    this.tokenScale = tokenScale;
  }

  public pushDecision(raw: string, truncated: boolean = false, firstTokenMs: number = 1): void {
    this.decisions.push({ raw: raw, truncated: truncated, firstTokenMs: firstTokenMs });
  }

  public pushFailure(degraded: string): void {
    this.decisions.push({ raw: '', truncated: false, firstTokenMs: -1, cancelled: false, degraded: degraded });
  }

  public setSummary(text: string): void {
    this.summaryText = text;
  }

  public setAvailable(available: boolean): void {
    this.loaded = available;
  }

  public countTokens(text: string): number {
    return Math.ceil(Array.from(text).length * this.tokenScale);
  }

  // 决策输出预算 <50 token；Mock 用保守的三字符一 token 估算，避免把长 JSON 当超预算。
  private outputTokens(text: string): number {
    return Math.min(49, Math.max(1, Math.ceil(Array.from(text).length / 3)));
  }

  public available(): boolean {
    return this.loaded;
  }

  public async loadTier(tier: string): Promise<void> {
    if (!this.loaded) return;
    this.tier = tier;
    this.loadCount++;
    this.loadMs = 1;
  }

  public async unloadModel(): Promise<void> {
    this.loaded = false;
  }

  public cancel(): void {
    // 脚本桥没有在途推理；取消只影响调用方按代次丢弃旧结果。
  }

  public status(): Sag2ModelStatus {
    return { tier: this.tier, label: this.tier, loaded: this.loaded,
      available: this.loaded, backend: 'mock', loadMs: this.loadMs };
  }

  public metrics(): Sag2BridgeMetrics {
    return { decisionCalls: this.decisionCalls, summarizeCalls: this.summarizeCalls,
      loadCount: this.loadCount, firstTokenMs: this.firstTokenMs,
      peakRssKib: this.peakRssKib, lastError: this.lastError };
  }

  public async decide(_request: Sag2DecideRequest): Promise<Sag2DecideResponse> {
    this.decisionCalls++;
    const next: ScriptedDecision | undefined = this.decisions.shift();
    if (next === undefined) {
      return { raw: '{"status":"NO_SUPPORT","selected_ids":[],"roles":{},"bridge_query":"","missing_aspect":""}',
        truncated: false, tokenCount: this.outputTokens(''), firstTokenMs: -1, elapsedMs: 0,
        peakRssKib: this.peakRssKib, cancelled: false, finishReason: 'stop', degraded: '' };
    }
    if (next.firstTokenMs !== undefined && next.firstTokenMs >= 0 && this.firstTokenMs < 0) {
      this.firstTokenMs = next.firstTokenMs;
    }
    if (next.degraded !== undefined && next.degraded.length > 0) this.lastError = next.degraded;
    return { raw: next.raw, truncated: next.truncated, tokenCount: this.outputTokens(next.raw),
      firstTokenMs: next.firstTokenMs ?? -1, elapsedMs: 0, peakRssKib: this.peakRssKib,
      cancelled: next.cancelled ?? false, finishReason: next.cancelled === true ? 'cancelled' : 'stop',
      degraded: next.degraded ?? '' };
  }

  public async summarize(_query: string, _evidence: string, _budget: number): Promise<string> {
    this.summarizeCalls++;
    return this.summaryText;
  }
}