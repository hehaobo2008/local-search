import { common } from '@kit.AbilityKit';
import { hilog, hidebug } from '@kit.PerformanceAnalysisKit';
import { BackgroundTextReviewer, RerankReviewer, RerankScore } from './BackgroundTextReviewer';
import { LocalSearchMemory } from './LocalSearchMemory';
import { searchNow } from './SearchClock';
import { ReviewPassage } from './ReviewWorkerProtocol';

// Two independent sessions with dynamic work stealing in the caller. Each
// lane owns its tensors. All 28 slots are assembled before fusion/commit.
export class ParallelTextReviewer implements RerankReviewer {
  private lanes: BackgroundTextReviewer[];
  private context: common.UIAbilityContext | null = null;
  private constrainedPadding: boolean;
  public parallelism: number = 2;
  public lastEncodeMs: number = 0;
  public lastInferMs: number = 0;
  public lastCacheHit: boolean = false;
  public constructor(memory: LocalSearchMemory | null = LocalSearchMemory.getInstance(), threadsPerLane: number = 4, paddingBuckets: boolean = false, constrainedPadding: boolean = false) {
    this.constrainedPadding = constrainedPadding && paddingBuckets;
    this.lanes = [new BackgroundTextReviewer(memory, threadsPerLane, false, paddingBuckets), new BackgroundTextReviewer(memory, threadsPerLane, false, paddingBuckets)];
    // First extraction/loading completes before the second starts: avoid both
    // writing the same model .tmp and concurrent cold weight-allocation spikes.
    this.lanes[1].setLoadPrerequisite(async () => { if (this.context) await this.lanes[0].load(this.context); });
  }
  public async planRerank(query: string, passages: ReviewPassage[]): Promise<number[]> {
    if (!this.constrainedPadding) return [];
    const lengths = await this.lanes[0].planPairs(query, passages);
    if (lengths.length !== passages.length) throw new Error('review_plan_incomplete');
    const sizes = lengths.map((length: number) => length <= 64 ? 64 : length <= 128 ? 128 : 256);
    const mixed = this.parallelism > 1 && sizes.includes(64) && sizes.some((size: number) => size > 64);
    const plan = sizes.map((size: number) => this.parallelism === 1 ? 0 : mixed ? (size === 64 ? 0 : 1) : -1);
    for (let lane = 0; lane < this.parallelism; lane++) {
      const assigned = sizes.filter((size: number, index: number) => plan[index] === -1 || plan[index] === lane);
      if (assigned.length) {
        await this.lanes[lane].configurePaddingSizes(Array.from(new Set<number>(assigned)));
        this.lanes[lane].setInitialPaddingSize(Math.min(...assigned));
      }
    }
    return plan;
  }
  public async prepareRerank(context: common.UIAbilityContext): Promise<void> {
    this.context = context;
    this.parallelism = 2;
    try {
      // KB. Keep at least ~1.8 GiB available after allowing a second session's
      // measured ~0.6 GiB working set. This changes scheduling, never candidates.
      if (Number(hidebug.getSystemMemInfo().availableMem) < 2500000) this.parallelism = 1;
    } catch (_) { /* No new permission or UI prompt; keep the bounded two lanes. */ }
    if (this.constrainedPadding && this.parallelism === 1) {
      this.lanes[1].closeWhenIdle();await this.lanes[1].waitClosed();
    }
    await Promise.all(this.lanes.map((lane: BackgroundTextReviewer) => lane.prepareRerank(context)));
    hilog.info(0x0F01, 'HCS_PARALLEL', 'ready lanes=%{public}d', this.parallelism);
  }
  public async load(context: common.UIAbilityContext): Promise<void> { this.context = context; await this.lanes[0].load(context); }
  public async preload(context: common.UIAbilityContext, shouldWarm: () => boolean): Promise<void> {
    this.context = context; await this.lanes[0].preload(context, shouldWarm);
  }
  public async scoreOnLane(lane: number, query: string, passage: string, title: string, section: string): Promise<RerankScore> {
    const owner = this.lanes[lane];
    const started = searchNow();
    const score = await owner.scoreRerank(query, passage, title, section);
    const result: RerankScore = { score: score, lane: lane, encodeMs: owner.lastEncodeMs, inferMs: owner.lastInferMs,
      cacheHit: owner.lastCacheHit, startedAt: owner.lastCacheHit ? started : owner.lastNativeStarted,
      endedAt: owner.lastCacheHit ? searchNow() : owner.lastNativeEnded };
    hilog.info(0x0F01, 'HCS_PARALLEL', 'pair lane=%{public}d elapsed=%{public}d encode=%{public}d infer=%{public}d cache=%{public}s start=%{public}d end=%{public}d',
      lane, searchNow() - started, result.encodeMs, result.inferMs, String(result.cacheHit), result.startedAt, result.endedAt);
    return result;
  }
  public async scoreRerank(query: string, passage: string, title: string, section: string): Promise<number> {
    const result = await this.scoreOnLane(0, query, passage, title, section);
    this.lastEncodeMs = result.encodeMs; this.lastInferMs = result.inferMs; this.lastCacheHit = result.cacheHit; return result.score;
  }
  public closeWhenIdle(): void { this.lanes.forEach((lane: BackgroundTextReviewer) => lane.closeWhenIdle()); }
  public async waitClosed(): Promise<void> { await Promise.all(this.lanes.map((lane: BackgroundTextReviewer) => lane.waitClosed())); }
}
