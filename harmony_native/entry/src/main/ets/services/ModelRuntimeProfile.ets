// 端侧模型档位与运行参数（v1.4）。默认值取总控在 nova 12 Pro 上的实测决定：
// qwen3-1.7b-q4km.gguf / 2048 上下文 / Q8_0 KV / 4 CPU 线程 / n_batch 256 /
// mmap 开启 / 额外权重缓冲关闭 / 总模型调用至多两轮。4B 档位保留为备选。

export type ModelTierId = 'qwen3-1.7b' | 'qwen3-4b';
export type ModelTierChoice = ModelTierId | 'none';

export interface ModelTier {
  id: ModelTierId;
  label: string;
  fileName: string;
  bytes: number;
  sha256: string;
  contextTokens: number;
  kvCacheQ8: boolean;
  cpuThreads: number;
  batchTokens: number;
  useMmap: boolean;
  useExtraBuffers: boolean;
  maxDecisions: number;
}

export const DEFAULT_MODEL_TIER: ModelTierId = 'qwen3-1.7b';
export const BACKUP_MODEL_TIER: ModelTierId = 'qwen3-4b';
export const MODEL_MAX_DECISIONS: number = 2;
// 1.7B 的双步骤测量为 28.5 秒，较长父块另留少量时间。4B 以实测双步骤耗时设置上限。
export const MODEL_DECISION_TIMEOUT_MS: number = 40000;
export const MODEL_4B_DECISION_TIMEOUT_MS: number = 85000;
export const MODEL_LOAD_TIMEOUT_MS: number = 15000;

const tiers: Map<string, ModelTier> = new Map<string, ModelTier>();

tiers.set('qwen3-1.7b', {
  id: 'qwen3-1.7b', label: 'Qwen3-1.7B Q4_K_M', fileName: 'qwen3-1.7b-q4km.gguf',
  bytes: 1107408640, sha256: 'eac273dc9041902d6d830daeef4a506512986b4a9f946b8928284983426c4198',
  contextTokens: 2048, kvCacheQ8: true, cpuThreads: 4, batchTokens: 256,
  useMmap: true, useExtraBuffers: false, maxDecisions: MODEL_MAX_DECISIONS
});
tiers.set('qwen3-4b', {
  id: 'qwen3-4b', label: 'Qwen3-4B Instruct Q4_K_M', fileName: 'qwen3-4b-instruct-2507-q4km.gguf',
  bytes: 2497278944, sha256: '8c8b80a274e7263b320527fc311ab43642203877fe64300ac7268dda2f398f82',
  contextTokens: 2048, kvCacheQ8: true, cpuThreads: 4, batchTokens: 256,
  useMmap: true, useExtraBuffers: false, maxDecisions: MODEL_MAX_DECISIONS
});

export function modelTierOrNull(choice: string): ModelTier | null {
  if (choice === 'none') return null;
  const tier: ModelTier | undefined = tiers.get(choice);
  return tier === undefined ? null : tier;
}

export function resolveModelTier(choice: string): ModelTier {
  const tier: ModelTier | null = modelTierOrNull(choice);
  if (tier === null) throw new Error('unknown_model_tier:' + choice);
  return tier;
}

export function listModelTiers(): ModelTier[] {
  const out: ModelTier[] = [];
  out.push(resolveModelTier(DEFAULT_MODEL_TIER));
  out.push(resolveModelTier(BACKUP_MODEL_TIER));
  return out;
}

export function modelFileName(choice: string): string {
  const tier: ModelTier | null = modelTierOrNull(choice);
  return tier === null ? '' : tier.fileName;
}
