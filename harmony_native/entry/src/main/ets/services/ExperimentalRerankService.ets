import { common } from '@kit.AbilityKit';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { HybridSearchResult } from '../models/DomainModels';
import { HybridRetrievalEngine, HybridSearchResponse } from './HybridRetrievalEngine';
import { RerankReviewer, RerankScore } from './BackgroundTextReviewer';
import { SearchExperimentConfig } from './SearchExperimentConfig';
import { searchNow } from './SearchClock';
import { ReviewPassage } from './ReviewWorkerProtocol';

export interface RerankItemDiagnostic {
  chunkId: string;
  docId: string;
  before: number;
  after: number;
  ceScore: number;
  hybridNormalized: number;
  fused: number;
}

export interface RerankDiagnostics {
  requestId: number;
  status: string; // applied | skipped | cancelled | failed | timeout | empty
  window: number;
  scored: number;
  elapsedMs: number;
  loadMs: number;
  scoreMs: number;
  uiGapMaxMs: number;
  score8Ms: number;
  score12Ms: number;
  score28Ms: number;
  encodeMs: number;
  inferMs: number;
  cacheHits?: number;
  queueMs?: number; // Separate from execution elapsedMs; monotonic clock.
  message: string;
  items: RerankItemDiagnostic[];
}

export interface RerankOutcome {
  diagnostics: RerankDiagnostics;
  results: HybridSearchResult[];
  truncated: boolean;
}

interface PendingRerank {
  requestId: number;
  start: () => void;
  cancel: () => void;
}

export class ExperimentalRerankService {
  private static running: boolean = false;
  private static nativeInFlight: Set<Promise<number>> = new Set<Promise<number>>();
  private static pending: PendingRerank | null = null;

  private static drain(): void {
    if (ExperimentalRerankService.running || ExperimentalRerankService.nativeInFlight.size) return;
    const pending = ExperimentalRerankService.pending;
    ExperimentalRerankService.pending = null;
    if (pending) pending.start();
  }

  private static trackNative(native: Promise<number>): Promise<number> {
    ExperimentalRerankService.nativeInFlight.add(native);
    const ended = () => {
      ExperimentalRerankService.nativeInFlight.delete(native);
      ExperimentalRerankService.drain();
    };
    native.then(ended, ended);
    return native;
  }

  public static cancelRequest(requestId: number): void {
    const pending = ExperimentalRerankService.pending;
    if (pending && pending.requestId === requestId) {
      ExperimentalRerankService.pending = null;
      pending.cancel();
    }
  }

  public static rerank(query: string, response: HybridSearchResponse, requestId: number,
    reviewer: RerankReviewer, context: common.UIAbilityContext, isCurrent: () => boolean, isTouched: () => boolean,
    onProgress: (stage: string, completed: number, total: number) => void = () => {},
    deadline: number = searchNow() + SearchExperimentConfig.CE_TOTAL_TIMEOUT_MS): Promise<RerankOutcome> {
    const enqueuedAt = searchNow();
    return new Promise<RerankOutcome>((resolve: (outcome: RerankOutcome) => void) => {
      let finished = false;
      const fallback = (status: string, message: string) => {
        if (finished) return;
        finished = true;
        clearTimeout(timer);
        resolve({ results: response.results, truncated: response.truncated, diagnostics: {
          requestId: requestId, status: status, message: message, window: 0, scored: 0, elapsedMs: 0,
          loadMs: 0, scoreMs: 0, uiGapMaxMs: 0, score8Ms: 0, score12Ms: 0, score28Ms: 0,
          encodeMs: 0, inferMs: 0, queueMs: Math.max(0, searchNow() - enqueuedAt), items: [] } });
      };
      const remaining = deadline - searchNow();
      const timer = remaining <= 2147483647 ? setTimeout(() => {
        if (ExperimentalRerankService.pending?.requestId === requestId) ExperimentalRerankService.pending = null;
        fallback('timeout', 'ce_queue_timeout');
      }, Math.max(0, remaining)) : -1;
      const job: PendingRerank = { requestId: requestId,
        cancel: (): void => { fallback('cancelled', 'ce_superseded_in_queue'); },
        start: (): void => {
          if (finished) return;
          clearTimeout(timer);
          if (!isCurrent() || isTouched()) { fallback('cancelled', 'ce_stale_before_start'); return; }
          if (searchNow() >= deadline) { fallback('timeout', 'ce_queue_timeout'); return; }
          const queueMs = Math.max(0, searchNow() - enqueuedAt);
          ExperimentalRerankService.run(query, response, requestId, reviewer, context, isCurrent, isTouched, onProgress, deadline)
            .then((outcome: RerankOutcome) => { if (!finished) {
              finished = true; outcome.diagnostics.queueMs = queueMs;
              try { hilog.info(0x0F01, 'HCS_CE', 'request=%{public}d queueMs=%{public}d executionMs=%{public}d',
                requestId, queueMs, outcome.diagnostics.elapsedMs); } catch (_) {}
              resolve(outcome);
            } },
              (): void => { fallback('failed', 'ce_scheduler_error'); });
        } };
      if (!ExperimentalRerankService.running && !ExperimentalRerankService.nativeInFlight.size) job.start();
      else {
        if (ExperimentalRerankService.pending) ExperimentalRerankService.pending.cancel();
        ExperimentalRerankService.pending = job;
        onProgress('queued', 0, Math.min(SearchExperimentConfig.CE_WINDOW, response.candidatePool.length));
      }
    });
  }

  private static timeoutPair(score: Promise<number>, ms: number): Promise<number> {
    if (ms <= 0 || ms > 2147483647) return score;
    return new Promise<number>((resolve: (value: number) => void, reject: (reason: Error) => void) => {
      let settled = false;
      const timer = setTimeout(() => {
        if (settled) return;
        settled = true;
        reject(new Error('ce_pair_timeout'));
      }, ms);
      score.then((value: number) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        resolve(value);
      }).catch((error: Error) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        reject(error);
      });
    });
  }

  /**
   * Fixed Top28 rerank. This method has no adaptive trigger and never deletes
   * results. It returns a new visible list; the caller decides whether the
   * request is still current and whether the user has touched the list.
   */
  private static async run(
    query: string,
    response: HybridSearchResponse,
    requestId: number,
    reviewer: RerankReviewer,
    context: common.UIAbilityContext,
    isCurrent: () => boolean,
    isTouched: () => boolean,
    onProgress: (stage: string, completed: number, total: number) => void,
    deadline: number
  ): Promise<RerankOutcome> {
    const started = searchNow();
    let loadMs = 0;
    let scoreMs = 0;
    let score8Ms = 0;
    let score12Ms = 0;
    let score28Ms = 0;
    let encodeMs = 0;
    let inferMs = 0;
    let cacheHits = 0;
    const empty: RerankDiagnostics = {
      requestId: requestId, status: 'skipped', window: 0, scored: 0, elapsedMs: 0,
      loadMs: 0, scoreMs: 0, uiGapMaxMs: 0, score8Ms: 0, score12Ms: 0, score28Ms: 0, encodeMs: 0, inferMs: 0, message: 'ce_disabled_or_empty', items: []
    };
    if (!SearchExperimentConfig.isCeRerankEnabled()) {
      return { diagnostics: empty, results: response.results, truncated: response.truncated };
    }
    if (!response.displayContext) {
      empty.status = 'failed';
      empty.message = 'display_context_missing';
      return { diagnostics: empty, results: response.results, truncated: response.truncated };
    }
    if (ExperimentalRerankService.running || ExperimentalRerankService.nativeInFlight.size) {
      empty.message = ExperimentalRerankService.nativeInFlight.size ? 'ce_native_busy' : 'ce_busy';
      return { diagnostics: empty, results: response.results, truncated: response.truncated };
    }
    const pool = response.candidatePool;
    if (pool.length === 0) {
      empty.status = 'empty';
      empty.message = 'candidate_pool_empty';
      return { diagnostics: empty, results: response.results, truncated: response.truncated };
    }
    ExperimentalRerankService.running = true;
    let uiGapMax = 0;
    let lastUiTick = searchNow();
    const uiTimer = setInterval(() => {
      const now = searchNow();
      const gap = now - lastUiTick - 50;
      if (gap > uiGapMax) uiGapMax = gap;
      lastUiTick = now;
    }, 50);
    const window = Math.min(SearchExperimentConfig.CE_WINDOW, pool.length);
    const beforeRank = new Map<string, number>();
    for (let i = 0; i < pool.length; i++) beforeRank.set(pool[i].id, i);
    const scored: number[] = new Array<number>(window).fill(Number.NaN);
    let completed = 0;
    const items: RerankItemDiagnostic[] = [];
    try {
      // A stuck model load must not hold the experiment slot forever. The
      // underlying load promise is not cancellable; its result is discarded.
      onProgress('loading_model', 0, window);
      if (!isCurrent() || isTouched() || searchNow() >= deadline) throw new Error('ce_cancelled_before_load');
      await ExperimentalRerankService.timeoutPair(
        ExperimentalRerankService.trackNative((reviewer.prepareRerank ? reviewer.prepareRerank(context) : reviewer.load(context)).then(() => 0)),
        Math.max(1, deadline - searchNow())
      );
      const plan = reviewer.planRerank ? await reviewer.planRerank(query, pool.slice(0, window).map((item): ReviewPassage => ({ passage: item.chunk.rawText, title: item.doc.title, section: item.chunk.sectionTitle || '' }))) : [];
      const lanes = reviewer.scoreOnLane ? Math.max(1, Math.min(2, reviewer.parallelism || 1)) : 1;
      if (plan.length && (plan.length !== window || plan.some((lane: number) => lane !== -1 && (lane < 0 || lane >= lanes)))) throw new Error('invalid_review_plan');
      loadMs = searchNow() - started;
      const scoreStarted = searchNow();
      onProgress('reranking', 0, window);
      const pending = Array.from({ length: window }, (_value: number, index: number) => index);
      let failure = '';
      const runLane = async (lane: number): Promise<void> => {
        while (!failure && pending.length && isCurrent() && !isTouched()) {
          const position = pending.findIndex((index: number) => !plan.length || plan[index] === -1 || plan[index] === lane);
          if (position < 0) return;
          const index = pending.splice(position, 1)[0]; const result = pool[index];
          try {
            if (searchNow() > deadline) throw new Error('ce_total_timeout');
            let detail: RerankScore | null = null;
            const operation = reviewer.scoreOnLane
              ? reviewer.scoreOnLane(lane, query, result.chunk.rawText, result.doc.title, result.chunk.sectionTitle || '')
                .then((reply: RerankScore) => { detail = reply; return reply.score; })
              : reviewer.scoreRerank(query, result.chunk.rawText, result.doc.title, result.chunk.sectionTitle || '');
            const score = await ExperimentalRerankService.timeoutPair(ExperimentalRerankService.trackNative(operation),
              deadline === Number.MAX_SAFE_INTEGER ? 0 : Math.max(1, Math.min(SearchExperimentConfig.CE_PAIR_TIMEOUT_MS, deadline - searchNow())));
            if (!Number.isFinite(score) || score < 0 || score > 1) throw new Error('invalid_review_score');
            scored[index] = score; completed++;
            if (detail ? (detail as RerankScore).cacheHit : reviewer.lastCacheHit) cacheHits++;
            encodeMs += detail ? (detail as RerankScore).encodeMs : reviewer.lastEncodeMs || 0;
            inferMs += detail ? (detail as RerankScore).inferMs : reviewer.lastInferMs || 0;
            onProgress('reranking', completed, window);
            const elapsed = searchNow() - scoreStarted;
            if (completed === 8) score8Ms = elapsed;
            if (completed === 12) score12Ms = elapsed;
            if (completed === 28) score28Ms = elapsed;
          } catch (error) { failure = (error as Error).message || 'ce_predict_error'; }
        }
      };
      const jobs: Promise<void>[] = [];
      for (let lane = 0; lane < lanes; lane++) jobs.push(runLane(lane));
      // Wait for every lane's current call. A fast result or one failed lane
      // must not release the other lane's native ownership slot.
      await Promise.all(jobs);
      if (failure) throw new Error(failure);
      if (!isCurrent() || isTouched()) {
        return {
          diagnostics: {
            requestId: requestId, status: 'cancelled', window: window, scored: completed,
            elapsedMs: searchNow() - started, loadMs: loadMs, scoreMs: searchNow() - scoreStarted,
            uiGapMaxMs: uiGapMax, score8Ms: score8Ms, score12Ms: score12Ms, score28Ms: score28Ms, encodeMs: encodeMs, inferMs: inferMs, message: 'request_or_interaction_changed_after_scores', items: items
          },
          results: response.results, truncated: response.truncated
        };
      }

      if (completed !== window) throw new Error('ce_incomplete_window');

      const fused: number[] = [];
      let topHybrid = pool[0].finalScore;
      let bottomHybrid = pool[0].finalScore;
      for (let i = 0; i < window; i++) {
        if (pool[i].finalScore > topHybrid) topHybrid = pool[i].finalScore;
        if (pool[i].finalScore < bottomHybrid) bottomHybrid = pool[i].finalScore;
      }
      for (let i = 0; i < window; i++) {
        const norm = (pool[i].finalScore - bottomHybrid) / Math.max(1e-9, topHybrid - bottomHybrid);
        fused.push((1 - SearchExperimentConfig.CE_ALPHA) * norm + SearchExperimentConfig.CE_ALPHA * scored[i]);
      }
      const ranking: number[] = [];
      for (let i = 0; i < window; i++) ranking.push(i);
      ranking.sort((a: number, b: number) => {
        if (Math.abs(fused[b] - fused[a]) > 1e-9) return fused[b] - fused[a];
        return a - b;
      });
      const ranked: HybridSearchResult[] = [];
      for (let i = 0; i < window; i++) {
        const idx = ranking[i];
        const r = pool[idx];
        r.experimentCeScore = scored[idx];
        r.experimentRankBefore = idx;
        r.experimentRankAfter = i;
        ranked.push(r);
        items.push({
          chunkId: r.chunk.id, docId: r.doc.id, before: beforeRank.get(r.id) || 0, after: i,
          ceScore: scored[idx],
          hybridNormalized: (r.finalScore - bottomHybrid) / Math.max(1e-9, topHybrid - bottomHybrid),
          fused: fused[idx]
        });
      }
      for (let i = window; i < pool.length; i++) ranked.push(pool[i]);
      const displayed = HybridRetrievalEngine.buildDisplayResults(ranked, response.parsedQuery, response.displayContext, 'ceRankPreserve');
      const diagnostics: RerankDiagnostics = {
        requestId: requestId, status: 'applied', window: window, scored: completed,
        elapsedMs: searchNow() - started, loadMs: loadMs, scoreMs: searchNow() - scoreStarted,
        uiGapMaxMs: uiGapMax, score8Ms: score8Ms, score12Ms: score12Ms, score28Ms: score28Ms, encodeMs: encodeMs, inferMs: inferMs, cacheHits: cacheHits, message: 'fixed_top28_50_50', items: items
      };
      try {
        hilog.info(0x0F01, 'HCS_CE', 'request=%{public}d pairCacheHits=%{public}d computed=%{public}d', requestId, cacheHits, scored.length - cacheHits);
        hilog.info(0x0F01, 'HCS_CE', 'request=%{public}d window=%{public}d scored=%{public}d elapsed=%{public}dms load=%{public}dms score=%{public}dms score8=%{public}dms score12=%{public}dms score28=%{public}dms encode=%{public}dms infer=%{public}dms uiGap=%{public}dms status=applied',
          requestId, window, scored.length, diagnostics.elapsedMs, loadMs, diagnostics.scoreMs, score8Ms, score12Ms, score28Ms, encodeMs, inferMs, uiGapMax);
        for (const item of items) {
          hilog.info(0x0F01, 'HCS_CE', 'chunk=%{public}s before=%{public}d after=%{public}d ce=%{public}s fused=%{public}s',
            item.chunkId, item.before, item.after, item.ceScore.toFixed(4), item.fused.toFixed(4));
        }
      } catch (ignored) {
      }
      return { diagnostics: diagnostics, results: displayed.results, truncated: displayed.truncated };
    } catch (error) {
      const err = error as Error;
      scoreMs = Math.max(0, searchNow() - started - loadMs);
      const status = err.message === 'ce_pair_timeout' || err.message === 'ce_total_timeout' ? 'timeout' : 'failed';
      const diagnostics: RerankDiagnostics = {
        requestId: requestId, status: status, window: window, scored: completed,
        elapsedMs: searchNow() - started, loadMs: loadMs, scoreMs: scoreMs, uiGapMaxMs: uiGapMax, score8Ms: score8Ms, score12Ms: score12Ms, score28Ms: score28Ms, encodeMs: encodeMs, inferMs: inferMs, message: err.message, items: items
      };
      try {
        hilog.error(0x0F01, 'HCS_CE', 'request=%{public}d status=%{public}s scored=%{public}d message=%{public}s',
          requestId, status, completed, err.message);
      } catch (ignored) {
      }
      return { diagnostics: diagnostics, results: response.results, truncated: response.truncated };
    } finally {
      clearInterval(uiTimer);
      ExperimentalRerankService.running = false;
      ExperimentalRerankService.drain();
    }
  }
}
