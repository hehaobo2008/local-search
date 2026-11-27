/** Coalesce input and native viewport notifications without re-entering a frame. */
export class ReaderFrameQueue {
  private queued: boolean = false;
  private active: boolean = true;
  private schedule: (callback: () => void) => void;
  private flush: () => void;
  constructor(schedule: (callback: () => void) => void, flush: () => void) {
    this.schedule = schedule; this.flush = flush;
  }
  request(): void {
    if (!this.active || this.queued) return;
    this.queued = true;
    this.schedule(() => {
      this.queued = false;
      if (this.active) this.flush();
    });
  }
  dispose(): void { this.active = false; }
}
