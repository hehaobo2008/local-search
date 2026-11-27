import { backgroundTaskManager } from '@kit.BackgroundTasksKit';

// One platform quota per actual background transition, shared by the import
// owner. A Worker alone cannot keep the application runnable in background.
export class ImportBackgroundGuard {
  private static instance: ImportBackgroundGuard;
  private foreground: boolean = true;
  private owners: number = 0;
  private requestId: number = -1;
  private timer: number = -1;
  private attempted: boolean = false;
  private expired: boolean = false;
  private waiters: (() => void)[] = [];

  public static getInstance(): ImportBackgroundGuard {
    if (!ImportBackgroundGuard.instance) ImportBackgroundGuard.instance = new ImportBackgroundGuard();
    return ImportBackgroundGuard.instance;
  }

  public begin(): void { this.owners++; this.acquire(); }
  public end(): void { this.owners = Math.max(0, this.owners - 1); if (!this.owners) this.release(); }
  public canRun(): boolean { return this.foreground || (this.requestId >= 0 && !this.expired); }

  public setForeground(value: boolean): void {
    this.foreground = value;
    if (value) {
      this.release(); this.attempted = false; this.expired = false;
      const waiters = this.waiters; this.waiters = [];
      for (const resolve of waiters) resolve();
    } else this.acquire();
  }

  private acquire(): void {
    if (this.foreground || !this.owners || this.attempted || this.requestId >= 0) return;
    this.attempted = true; this.expired = true;
    try {
      const info = backgroundTaskManager.requestSuspendDelay('完成用户发起的本地资料整理并保存进度', () => {
        this.expired = true; this.release();
      });
      this.requestId = info.requestId;
      if (this.requestId < 0 || info.actualDelayTime <= 15000) { this.release(); return; }
      this.expired = false;
      // Stop starting inference early enough to persist the current batch before
      // the system's hard deadline. Never renew quota in a loop.
      this.timer = setTimeout(() => { this.expired = true; }, info.actualDelayTime - 15000);
    } catch (_) { this.release(); }
  }

  private release(): void {
    if (this.timer >= 0) clearTimeout(this.timer); this.timer = -1;
    const id = this.requestId; this.requestId = -1;
    if (id >= 0) { try { backgroundTaskManager.cancelSuspendDelay(id); } catch (_) {} }
  }

  public waitForForeground(): Promise<void> {
    if (this.canRun()) return Promise.resolve();
    this.release();
    return new Promise<void>((resolve: () => void) => { this.waiters.push(resolve); });
  }
}
