import { worker, MessageEvents } from '@kit.ArkTS';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { ContentChunk, DocumentEntity, RetrievalMode } from '../models/DomainModels';
import { HybridSearchResponse } from './HybridRetrievalEngine';
import { chunkMetadata } from './ChunkSnapshot';
import { DraftPrediction } from './IncrementalDraftIndex';
import { RetrievalCommand, RetrievalReply } from './IncrementalRetrievalProtocol';
interface RetrievalJob {
  command: RetrievalCommand; chunks: ContentChunk[]; documents: DocumentEntity[];
  accept: () => boolean; resolve: (reply: RetrievalReply) => void; reject: (error: Error) => void;
}

// A resident full-corpus index and one latest pending request. Editing a query
// never retransfers or retokenizes the corpus. Final search still sees all data.
export class IncrementalRetrieval {
  private thread: worker.ThreadWorker | null = null;
  private generation: string = '';
  private sequence: number = 0;
  private lifetime: number = 0;
  private pending: RetrievalJob | null = null;
  private running: boolean = false;
  private resolveOperation: ((reply: RetrievalReply) => void) | null = null;
  private rejectOperation: ((error: Error) => void) | null = null;
  private operationId: number = 0;
  private closing: boolean = false;
  private closed: Promise<void> | null = null;
  private resolveClosed: (() => void) | null = null;
  private faulted: boolean = false;
  private idleTimer: number = -1;
  private ensureThread(): worker.ThreadWorker {
    if (this.faulted) throw new Error('retrieval_worker_faulted');
    if (this.thread) return this.thread;
    const thread = new worker.ThreadWorker('../workers/IncrementalRetrievalWorker.ets', { name: 'HCSIncremental' });
    this.thread = thread;
    thread.onmessage = (event: MessageEvents) => {
      const reply = event.data as RetrievalReply;
      if (reply.id !== this.operationId) return;
      const resolve = this.resolveOperation, reject = this.rejectOperation;
      this.resolveOperation = null; this.rejectOperation = null;
      if (reply.ok && resolve) resolve(reply); else if (reject) reject(new Error(reply.error));
    };
    thread.onerror = () => { this.faulted = true; if (this.rejectOperation) this.rejectOperation(new Error('retrieval_worker_failed')); this.resolveOperation = null; this.rejectOperation = null; };
    thread.onmessageerror = () => { this.faulted = true; if (this.rejectOperation) this.rejectOperation(new Error('retrieval_message_failed')); this.resolveOperation = null; this.rejectOperation = null; };
    thread.onexit = () => {
      if (this.thread !== thread) return;
      if (this.rejectOperation) this.rejectOperation(new Error('retrieval_worker_exited'));
      this.resolveOperation = null; this.rejectOperation = null; this.thread = null; this.generation = ''; this.closing = false;
      const resolve = this.resolveClosed; this.closed = null; this.resolveClosed = null; if (resolve) resolve();
    };
    return thread;
  }
  private post(command: RetrievalCommand): Promise<RetrievalReply> {
    const thread = this.ensureThread(); command.id = ++this.sequence;
    return new Promise<RetrievalReply>((resolve: (reply: RetrievalReply) => void, reject: (error: Error) => void) => {
      this.operationId = command.id; this.resolveOperation = resolve; this.rejectOperation = reject;
      try { thread.postMessage(command, command.vectors); }
      catch (_) { this.resolveOperation = null; this.rejectOperation = null; reject(new Error('retrieval_send_failed')); }
    });
  }
  private command(kind: string, query: string, generation: string, scope: string, historical: boolean,
    mode: RetrievalMode, vector: number[], model: string): RetrievalCommand {
    return { id: 0, kind: kind, generation: generation, query: query, scope: scope, historical: historical, mode: mode,
      semantic: { vector: vector, modelVersion: model }, fragments: [], vectors: [], dimensions: [], documents: [] };
  }
  private enqueue(command: RetrievalCommand, chunks: ContentChunk[], docs: DocumentEntity[], accept: () => boolean): Promise<RetrievalReply> {
    return new Promise<RetrievalReply>((resolve: (reply: RetrievalReply) => void, reject: (error: Error) => void) => {
      if (this.pending) this.pending.reject(new Error('retrieval_superseded'));
      this.pending = { command: command, chunks: chunks, documents: docs, accept: accept, resolve: resolve, reject: reject }; this.pump();
    });
  }
  public async draft(query: string, chunks: ContentChunk[], docs: DocumentEntity[], generation: string,
    scope: string, historical: boolean, accept: () => boolean): Promise<DraftPrediction> {
    const reply = await this.enqueue(this.command('draft', query, generation, scope, historical, 'fuzzy_only', [], ''), chunks, docs, accept);
    if (!reply.prediction) throw new Error('missing_draft'); return reply.prediction;
  }
  public async search(id: number, query: string, chunks: ContentChunk[], docs: DocumentEntity[], scope: string,
    historical: boolean, mode: RetrievalMode, vector: number[], model: string, accept: () => boolean,
    generation: string): Promise<HybridSearchResponse> {
    const reply = await this.enqueue(this.command('search', query, generation, scope, historical, mode, vector, model), chunks, docs, accept);
    if (!reply.response) throw new Error('missing_response'); return reply.response;
  }
  public cancel(id: number): void {
    if (this.pending && !this.pending.accept()) { this.pending.reject(new Error('retrieval_cancelled')); this.pending = null; }
  }
  private async snapshot(job: RetrievalJob, lifetime: number): Promise<void> {
    if (this.generation === job.command.generation) return;
    const command = this.command('snapshot', '', job.command.generation, '', false, 'hybrid', [], '');
    command.documents = job.documents;
    for (let offset = 0; offset < job.chunks.length; offset += 100) {
      if (this.lifetime !== lifetime) throw new Error('retrieval_closed');
      const group = job.chunks.slice(offset, offset + 100);
      const dimensions = group.map((chunk: ContentChunk) => chunk.embedding.length);
      const values = new Float64Array(dimensions.reduce((sum: number, size: number) => sum + size, 0));
      let cursor = 0; for (const chunk of group) { values.set(chunk.embedding, cursor); cursor += chunk.embedding.length; }
      command.fragments.push(JSON.stringify(group.map((chunk: ContentChunk) => chunkMetadata(chunk))));
      command.dimensions.push(dimensions); command.vectors.push(values.buffer as ArrayBuffer);
      if (offset + 100 < job.chunks.length) await new Promise<void>((resolve: () => void) => { setTimeout(resolve, 0); });
    }
    if (this.lifetime !== lifetime) throw new Error('retrieval_closed');
    const reply = await this.post(command); this.generation = job.command.generation;
    hilog.info(0x0F01, 'HCS_INCREMENTAL', 'snapshot chunks=%{public}d workerMs=%{public}d', job.chunks.length, reply.elapsedMs);
  }
  private async pump(): Promise<void> {
    if (this.running || !this.pending) return;
    this.running = true; clearTimeout(this.idleTimer);
    const job = this.pending; this.pending = null; const lifetime = this.lifetime;
    try {
      if (this.closed) await this.closed;
      if (!job.accept()) throw new Error('retrieval_superseded');
      await this.snapshot(job, lifetime);
      if (!job.accept() || lifetime !== this.lifetime) throw new Error('retrieval_superseded');
      const reply = await this.post(job.command);
      if (!job.accept() || lifetime !== this.lifetime) throw new Error('retrieval_superseded');
      if (reply.prediction) hilog.info(0x0F01, 'HCS_INCREMENTAL', 'draft added=%{public}d reused=%{public}d probes=%{public}d refine=%{public}d matches=%{public}d',
        reply.prediction.added, reply.prediction.reusedTerms, reply.prediction.newProbes, reply.prediction.prefixRefinements, reply.prediction.count);
      job.resolve(reply);
    } catch (error) { job.reject(error as Error); }
    finally {
      this.running = false;
      if (this.closing) this.sendClose(); else this.idleTimer = setTimeout(() => this.closeWhenIdle(), 90000);
      this.pump();
    }
  }
  public closeWhenIdle(): void {
    clearTimeout(this.idleTimer); this.lifetime++; this.generation = '';
    if (this.pending) { this.pending.reject(new Error('retrieval_closed')); this.pending = null; }
    if (!this.thread) return;
    this.closing = true;
    if (!this.closed) this.closed = new Promise<void>((resolve: () => void) => { this.resolveClosed = resolve; });
    if (!this.running && !this.resolveOperation) this.sendClose();
  }
  private sendClose(): void { if (this.thread) this.thread.postMessage(this.command('close', '', '', '', false, 'hybrid', [], '')); }
}
