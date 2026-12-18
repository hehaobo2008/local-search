// 端侧 LLM 桥接口（Agent 1 初判 / Agent 3 联合判定）。生产实现绑定 liblsllama.so；
// 验收用 MockLocalLlmBridge。请求只含已授权候选的脱敏摘要；桥返回原始 JSON 文本、
// token 计数、首 token 与进程峰值内存，截断标记由生成层给出。总调用次数由上层限制为两轮。

export interface Sag2PromptCandidate {
  sourceId: string;
  articleNo: string;
  docTitle: string;
  versionId: string;
  hop: number;
  snippet: string;
}

export interface Sag2DecideRequest {
  stage: string;
  query: string;
  bridgeQuery: string;
  candidates: Sag2PromptCandidate[];
  tokenBudget: number;
}

export interface Sag2DecideResponse {
  raw: string;
  truncated: boolean;
  tokenCount: number;
  firstTokenMs?: number;
  elapsedMs?: number;
  peakRssKib?: number;
  cancelled?: boolean;
  finishReason?: string;
  degraded?: string;
}

export interface Sag2BridgeMetrics {
  decisionCalls: number;
  summarizeCalls: number;
  loadCount: number;
  firstTokenMs: number;
  peakRssKib: number;
  lastError: string;
}

export interface Sag2ModelStatus {
  tier: string;
  label: string;
  loaded: boolean;
  available: boolean;
  backend: string;
  loadMs: number;
}

export interface LocalLlmBridge {
  identity: string;
  available(): boolean;
  loadTier(tier: string): Promise<void>;
  unloadModel(): Promise<void>;
  cancel(): void;
  metrics(): Sag2BridgeMetrics;
  status(): Sag2ModelStatus;
  decide(request: Sag2DecideRequest): Promise<Sag2DecideResponse>;
  summarize(query: string, evidence: string, budget: number): Promise<string>;
  countTokens(text: string): number;
}