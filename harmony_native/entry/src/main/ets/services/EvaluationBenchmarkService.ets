import { deviceInfo } from '@kit.BasicServicesKit';
// EvaluationBenchmarkService.ets - PRD 第 02 (FUS-04) & 第 19 节 检索质量三路对照评测服务
import {
  BenchmarkCase,
  BenchmarkCaseResult,
  BenchmarkSummaryReport,
  ContentChunk,
  DocumentEntity,
  HybridSearchResult
} from '../models/DomainModels';
import { OnDeviceAIEngine } from './OnDeviceAIEngine';
import { HybridRetrievalEngine } from './HybridRetrievalEngine';

export class EvaluationBenchmarkService {
  // Frozen annotations are supplied explicitly; demo IDs are never treated as a user's corpus.
  public static BENCHMARK_CASES: BenchmarkCase[] = [];

  public static setCases(cases: BenchmarkCase[], chunks: ContentChunk[]): void {
    if (!Array.isArray(cases) || !cases.length || cases.length > 10000) throw new Error('评测标注须为非空数组，最多 10000 条');
    const ids = new Set<string>();
    for (const item of cases) {
      if (typeof item.id !== 'string' || ids.has(item.id) || typeof item.query !== 'string' || !item.query.trim() || typeof item.category !== 'string') throw new Error('评测标注缺少字段或编号重复');
      if (!(item.expectedDocId === 'NONE' && item.expectedChunkId === 'NONE') && !chunks.some((chunk: ContentChunk) => chunk.docId === item.expectedDocId && chunk.id === item.expectedChunkId)) throw new Error('标注中的文件或片段不存在，请核对当前资料库');
      ids.add(item.id);
    }
    EvaluationBenchmarkService.BENCHMARK_CASES = cases;
  }

  /**
   * 执行「模糊单独」「语义单独」「二者RRF融合」三路同集对照评测 (PRD FUS-04, 第19节)
   */
  public static async runComparativeBenchmark(
    chunks: ContentChunk[],
    docs: DocumentEntity[]
  ): Promise<BenchmarkSummaryReport> {
    if (!EvaluationBenchmarkService.BENCHMARK_CASES.length) throw new Error('请先导入针对当前资料库的评测标注 JSON');
    EvaluationBenchmarkService.setCases(EvaluationBenchmarkService.BENCHMARK_CASES, chunks);
    const caseResults: BenchmarkCaseResult[] = [];
    const latencies: number[] = [];

    let answerableCount = 0;
    let fuzzyTop5Hits = 0;
    let semanticTop5Hits = 0;
    let hybridTop5Hits = 0;
    let hybridTop1Hits = 0;

    let zhToEnTotal = 0;
    let zhToEnHits = 0;
    let enToZhTotal = 0;
    let enToZhHits = 0;

    let unanswerableTotal = 0;
    let unanswerableSafe = 0;

    for (let i = 0; i < EvaluationBenchmarkService.BENCHMARK_CASES.length; i++) {
      const c = EvaluationBenchmarkService.BENCHMARK_CASES[i];
      const fuzzyOut = HybridRetrievalEngine.executeHybridSearch(c.query, chunks, docs, '全部资料', false, 'fuzzy_only');
      const t0 = Date.now();
      await OnDeviceAIEngine.getInstance().encode(c.query);
      const hybOut = HybridRetrievalEngine.executeHybridSearch(c.query, chunks, docs, '全部资料', false, 'hybrid');
      const elapsed = Math.max(1, Date.now() - t0);
      const semOut = HybridRetrievalEngine.executeHybridSearch(c.query, chunks, docs, '全部资料', false, 'semantic_only');
      latencies.push(elapsed);

      if (c.expectedChunkId === 'NONE') {
        unanswerableTotal++;
        const isSafe = hybOut.results.length === 0;
        if (isSafe) unanswerableSafe++;

        caseResults.push({
          caseItem: c,
          fuzzyTop1Hit: fuzzyOut.results.length === 0,
          fuzzyTop5Hit: fuzzyOut.results.length === 0,
          semanticTop1Hit: semOut.results.length === 0,
          semanticTop5Hit: semOut.results.length === 0,
          hybridTop1Hit: isSafe,
          hybridTop5Hit: isSafe,
          hybridRank: isSafe ? 1 : 0,
          latencyMs: elapsed
        });
        continue;
      }

      answerableCount++;

      const fRank = EvaluationBenchmarkService.findRank(fuzzyOut.results, c.expectedChunkId, c.expectedDocId);
      const sRank = EvaluationBenchmarkService.findRank(semOut.results, c.expectedChunkId, c.expectedDocId);
      const hRank = EvaluationBenchmarkService.findRank(hybOut.results, c.expectedChunkId, c.expectedDocId);

      const fTop5 = fRank > 0 && fRank <= 5;
      const sTop5 = sRank > 0 && sRank <= 5;
      const hTop5 = hRank > 0 && hRank <= 5;
      const hTop1 = hRank === 1;

      if (fTop5) fuzzyTop5Hits++;
      if (sTop5) semanticTop5Hits++;
      if (hTop5) hybridTop5Hits++;
      if (hTop1) hybridTop1Hits++;

      if (c.category === '跨语言(中查英)') {
        zhToEnTotal++;
        if (hTop5) zhToEnHits++;
      } else if (c.category === '跨语言(英查中)') {
        enToZhTotal++;
        if (hTop5) enToZhHits++;
      }

      caseResults.push({
        caseItem: c,
        fuzzyTop1Hit: fRank === 1,
        fuzzyTop5Hit: fTop5,
        semanticTop1Hit: sRank === 1,
        semanticTop5Hit: sTop5,
        hybridTop1Hit: hTop1,
        hybridTop5Hit: hTop5,
        hybridRank: hRank,
        latencyMs: elapsed
      });
    }

    const sortedLat = latencies.slice().sort((a: number, b: number) => a - b);
    let sumLat = 0;
    for (let i = 0; i < sortedLat.length; i++) {
      sumLat += sortedLat[i];
    }
    const avgLat = Math.round((sumLat / Math.max(1, sortedLat.length)) * 10) / 10;
    const p95Idx = Math.min(sortedLat.length - 1, Math.floor(sortedLat.length * 0.95));
    const p95Lat = sortedLat[p95Idx] || 1;

    const report: BenchmarkSummaryReport = {
      semanticAvailable: OnDeviceAIEngine.getInstance().isSemanticAvailable(),
      deviceModel: deviceInfo.productModel || 'unknown', systemVersion: deviceInfo.osFullName,
      sdkApiVersion: deviceInfo.sdkApiVersion, modelVersion: OnDeviceAIEngine.getInstance().getCapabilityStatus().modelVersion,
      totalCases: EvaluationBenchmarkService.BENCHMARK_CASES.length,
      fuzzyTop5Rate: Math.round((fuzzyTop5Hits * 100.0) / Math.max(1, answerableCount)),
      semanticTop5Rate: Math.round((semanticTop5Hits * 100.0) / Math.max(1, answerableCount)),
      hybridTop5Rate: Math.round((hybridTop5Hits * 100.0) / Math.max(1, answerableCount)),
      hybridTop1Rate: Math.round((hybridTop1Hits * 100.0) / Math.max(1, answerableCount)),
      zhToEnHitRate: Math.round((zhToEnHits * 100.0) / Math.max(1, zhToEnTotal)),
      enToZhHitRate: Math.round((enToZhHits * 100.0) / Math.max(1, enToZhTotal)),
      unanswerableSafeRate: Math.round((unanswerableSafe * 100.0) / Math.max(1, unanswerableTotal)),
      avgLatencyMs: avgLat,
      p95LatencyMs: p95Lat,
      caseResults: caseResults,
      executedAt: new Date().toISOString()
    };
    return report;
  }

  private static findRank(
    list: HybridSearchResult[],
    expectedChunkId: string,
    expectedDocId: string
  ): number {
    for (let i = 0; i < list.length; i++) {
      if (list[i].chunk.id === expectedChunkId && list[i].doc.id === expectedDocId) {
        return i + 1;
      }
    }
    return 0;
  }
}
