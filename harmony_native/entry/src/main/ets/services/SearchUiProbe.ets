import { FrameCallback } from '@kit.ArkUI';
import { process } from '@kit.ArkTS';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { searchNow } from './SearchClock';

// Called by Index on the actual UI event loop. No query, document text or
// document title is recorded. Frame-idle is distinct from physical presentation.
export class SearchUiProbe {
  private timer: number = -1;
  private requestId: number = 0;
  private lastTick: number = 0;
  private intervals: number[] = [];

  public start(requestId: number): void {
    this.finish('replaced');
    this.requestId = requestId;
    this.lastTick = searchNow();
    this.intervals = [];
    this.timer = setInterval(() => {
      const tick = searchNow();
      this.intervals.push(tick - this.lastTick);
      this.lastTick = tick;
      if (this.intervals.length === 40) this.report('sampling');
    }, 50);
  }

  public finish(reason: string): void {
    if (this.timer < 0) return;
    clearInterval(this.timer);
    this.timer = -1;
    // Include the final partial interval only when it exceeds 50ms; otherwise
    // short queries would create fake zero-latency heartbeat samples.
    const tail = searchNow() - this.lastTick;
    if (tail > 50) this.intervals.push(tail);
    this.report(reason);
  }

  private report(reason: string): void {
    hilog.info(0x0F01, 'HCS_UI', 'request=%{public}d tid=%{public}d terminal=%{public}s intervals=%{public}s',
      this.requestId, process.tid, reason, JSON.stringify(this.intervals));
    this.intervals = [];
  }
}

export class SearchFrameProbe extends FrameCallback {
  private requestId: number;
  private phase: string;
  private submittedAt: number;
  private accept: () => boolean;

  constructor(requestId: number, phase: string, submittedAt: number, accept: () => boolean) {
    super();
    this.requestId = requestId;
    this.phase = phase;
    this.submittedAt = submittedAt;
    this.accept = accept;
  }

  onIdle(timeLeftInNano: number): void {
    if (!this.accept()) return;
    hilog.info(0x0F01, 'HCS_UI', 'request=%{public}d phase=%{public}s frame_idle_elapsed=%{public}d at=%{public}d',
      this.requestId, this.phase, searchNow() - this.submittedAt, searchNow());
  }
}
