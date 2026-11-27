import { common } from '@kit.AbilityKit';
import { worker, MessageEvents } from '@kit.ArkTS';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { EmbeddingCommand, EmbeddingReply } from './EmbeddingWorkerProtocol';

// The engine owns one instance and serializes requests. A caller timeout does
// not clear this slot or terminate a live native operation.
export class BackgroundTextEmbedding {
  private thread: worker.ThreadWorker | null = null;
  private sequence: number = 0;
  private pendingId: number = 0;
  private resolvePending: ((reply: EmbeddingReply) => void) | null = null;
  private rejectPending: ((error: Error) => void) | null = null;
  private loaded: boolean = false;
  private faulted: boolean = false;
  public lastThreadId: number = -1;

  private fail(reason: string): void {
    this.faulted = true;
    const reject = this.rejectPending;
    this.resolvePending = null; this.rejectPending = null;
    if (reject) reject(new Error(reason));
  }

  private ensureThread(): worker.ThreadWorker {
    if (this.faulted) throw new Error('embedding_worker_faulted');
    if (this.thread) return this.thread;
    const thread = new worker.ThreadWorker('../workers/EmbeddingWorker.ets', { name: 'HCSEmbedding' });
    this.thread = thread;
    thread.onmessage = (event: MessageEvents) => {
      const reply = event.data as EmbeddingReply;
      if (reply.id !== this.pendingId || !this.resolvePending) return;
      const resolve = this.resolvePending;
      const reject = this.rejectPending;
      this.resolvePending = null; this.rejectPending = null;
      this.lastThreadId = reply.threadId;
      if (reply.ok) resolve(reply);
      else if (reject) reject(new Error(reply.error));
    };
    thread.onerror = () => this.fail('embedding_worker_error');
    thread.onmessageerror = () => this.fail('embedding_worker_message_error');
    thread.onexit = () => { this.fail('embedding_worker_exited'); this.thread = null; this.loaded = false; };
    return thread;
  }

  private send(kind: string, text: string = ''): Promise<EmbeddingReply> {
    if (this.resolvePending) return Promise.reject(new Error('embedding_native_busy'));
    const thread = this.ensureThread();
    const command: EmbeddingCommand = { id: ++this.sequence, kind: kind, text: text };
    return new Promise<EmbeddingReply>((resolve: (reply: EmbeddingReply) => void, reject: (error: Error) => void) => {
      this.pendingId = command.id; this.resolvePending = resolve; this.rejectPending = reject;
      try { thread.postMessage(command); } catch (_) { this.fail('embedding_worker_send_failed'); }
    });
  }

  public async load(_context: common.UIAbilityContext): Promise<void> {
    if (this.loaded) return;
    const reply = await this.send('load');
    this.loaded = true;
    hilog.info(0x0F01, 'HCS_EMBED', 'loaded tid=%{public}d elapsed=%{public}d', reply.threadId, reply.elapsedMs);
  }

  public async getEmbedding(text: string): Promise<number[]> {
    if (!this.loaded) throw new Error('embedding_not_loaded');
    return (await this.send('encode', text)).vector;
  }
}
