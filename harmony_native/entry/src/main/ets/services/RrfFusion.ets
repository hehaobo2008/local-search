// Reciprocal Rank Fusion：将 FTS5/BM25 词法排名与 BGE 语义排名融合（k=60，Top-N 截断）。
// 纯函数，无设备依赖，可被词流/控制流镜像测试直接执行核对。

export interface RrfEntry {
  id: string;
  score: number;
  lexicalRank: number;
  denseRank: number;
}

export function rrfFuse(lexicalOrder: string[], denseOrder: string[], k: number = 60, topN: number = 12,
  lexicalWeight: number = 1.0, denseWeight: number = 1.0): RrfEntry[] {
  const lexicalRank: Map<string, number> = new Map<string, number>();
  for (let i: number = 0; i < lexicalOrder.length; i++) lexicalRank.set(lexicalOrder[i], i + 1);
  const denseRank: Map<string, number> = new Map<string, number>();
  for (let i: number = 0; i < denseOrder.length; i++) denseRank.set(denseOrder[i], i + 1);
  const ids: Set<string> = new Set<string>();
  for (const id of lexicalOrder) ids.add(id);
  for (const id of denseOrder) ids.add(id);
  const entries: RrfEntry[] = [];
  ids.forEach((id: string): void => {
    const lr: number = lexicalRank.get(id) ?? -1;
    const dr: number = denseRank.get(id) ?? -1;
    let score: number = 0;
    if (lr > 0) score += lexicalWeight / (k + lr);
    if (dr > 0) score += denseWeight / (k + dr);
    entries.push({ id: id, score: score, lexicalRank: lr, denseRank: dr });
  });
  entries.sort((a: RrfEntry, b: RrfEntry): number => {
    if (b.score !== a.score) return b.score - a.score;
    return a.id < b.id ? -1 : (a.id > b.id ? 1 : 0);
  });
  return entries.slice(0, topN);
}