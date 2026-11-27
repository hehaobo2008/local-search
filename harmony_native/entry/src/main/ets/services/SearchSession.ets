import { HybridSearchResponse } from './HybridRetrievalEngine';
import { searchNow } from './SearchClock';

export interface SearchProgress {
  requestId: number;
  stage: string;
  completed: number;
  total: number;
  reason: string;
  elapsedMs: number;
}

// A session owns the single visible commit. Cancellation is logical: it never
// implies that native inference has stopped. All late continuations must use
// isActive(), including progress, semantic retrieval and model-load callbacks.
export class SearchSession {
  public readonly deadline: number;
  private readonly started: number;
  private timer: number = -1;
  private terminal: boolean = false;
  private fallback: HybridSearchResponse | null = null;
  public readonly requestId: number;
  private isCurrent: () => boolean;
  private onProgress: (progress: SearchProgress) => void;
  private onCommit: (response: HybridSearchResponse, ceApplied: boolean) => void;
  private onTerminal: (reason: string) => void;

  constructor(requestId: number,
    isCurrent: () => boolean,
    onProgress: (progress: SearchProgress) => void,
    onCommit: (response: HybridSearchResponse, ceApplied: boolean) => void,
    onTerminal: (reason: string) => void,
    budgetMs: number = 4000) {
    this.requestId = requestId;
    this.isCurrent = isCurrent;
    this.onProgress = onProgress;
    this.onCommit = onCommit;
    this.onTerminal = onTerminal;
    this.started = searchNow();
    this.deadline = budgetMs > 0 ? this.started + budgetMs : Number.MAX_SAFE_INTEGER;
    this.emit('submitted');
    if (budgetMs > 0) this.timer = setTimeout(() => this.expire(), budgetMs);
  }

  private emit(stage: string, completed: number = 0, total: number = 0, reason: string = ''): void {
    this.onProgress({ requestId: this.requestId, stage: stage, completed: completed, total: total,
      reason: reason, elapsedMs: searchNow() - this.started });
  }

  public isActive(): boolean { return !this.terminal && this.isCurrent(); }

  public stage(stage: string, completed: number = 0, total: number = 0): void {
    if (!this.isActive()) return;
    if (searchNow() >= this.deadline) { this.expire(); return; }
    this.emit(stage, completed, total);
  }

  public prepareFallback(response: HybridSearchResponse): void {
    if (this.isActive()) this.fallback = response;
  }

  public useFallback(reason: string = 'user_fast_mode'): boolean {
    return this.isActive() && this.fallback !== null ? this.commit(this.fallback, false, reason) : false;
  }

  public complete(response: HybridSearchResponse, ceApplied: boolean = false, reason: string = ''): boolean {
    if (!this.isActive()) return false;
    if (searchNow() >= this.deadline) { this.expire(); return false; }
    return this.commit(response, ceApplied, reason);
  }

  private commit(response: HybridSearchResponse, ceApplied: boolean, reason: string): boolean {
    if (!this.isActive()) return false;
    // Set the latch BEFORE callbacks: a callback can synchronously cancel or
    // submit a new search. It must never re-enter this commit.
    this.terminal = true;
    clearTimeout(this.timer);
    this.emit('committing');
    if (!this.isCurrent()) {
      this.fallback = null;
      this.emit('superseded', 0, 0, 'superseded');
      this.onTerminal('superseded');
      return false;
    }
    this.onCommit(response, ceApplied);
    this.emit(reason ? 'degraded' : 'completed', 0, 0, reason);
    this.fallback = null;
    this.onTerminal(reason || 'completed');
    return true;
  }

  private expire(): void {
    if (!this.isActive()) return;
    if (this.fallback) this.commit(this.fallback, false, 'search_timeout');
    else this.cancel('failed', 'retrieval_timeout');
  }

  public fail(reason: string): void {
    if (!this.isActive()) return;
    if (this.fallback) this.commit(this.fallback, false, reason);
    else this.cancel('failed', reason);
  }

  public cancel(stage: string = 'cancelled', reason: string = 'cancelled'): void {
    if (this.terminal) return;
    this.terminal = true;
    clearTimeout(this.timer);
    this.fallback = null;
    this.emit(stage, 0, 0, reason);
    this.onTerminal(reason);
  }
}
