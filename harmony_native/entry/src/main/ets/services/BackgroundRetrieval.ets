import { taskpool, process } from '@kit.ArkTS';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { ContentChunk, DocumentEntity, RetrievalMode } from '../models/DomainModels';
import { HybridRetrievalEngine, HybridSearchResponse, RetrievalSemanticContext } from './HybridRetrievalEngine';
import { chunkMetadata } from './ChunkSnapshot';

interface RetrievalReply { response: HybridSearchResponse; threadId: number; elapsedMs: number; }
interface PackedChunks { fragments: string[]; vectors: ArrayBuffer[]; dimensions: number[][]; }
interface RetrievalJob {
  id: number; query: string; chunks: ContentChunk[]; documents: DocumentEntity[];
  scope: string; historical: boolean; mode: RetrievalMode; semantic: RetrievalSemanticContext;
  accept: () => boolean;
  resolve: (response: HybridSearchResponse) => void;
  reject: (error: Error) => void;
}

@Concurrent
function retrieve(query: string, packed: PackedChunks, documents: DocumentEntity[], scope: string,
  historical: boolean, mode: RetrievalMode, semantic: RetrievalSemanticContext): RetrievalReply {
  const start = Date.now();
  const chunks: ContentChunk[] = [];
  for (let batch = 0; batch < packed.fragments.length; batch++) {
    const group = JSON.parse(packed.fragments[batch]) as ContentChunk[];
    const values = new Float64Array(packed.vectors[batch]); let position = 0;
    for (let index = 0; index < group.length; index++) {
      const length = packed.dimensions[batch][index];
      group[index].embedding = Array.from(values.subarray(position, position + length)); position += length;
      chunks.push(group[index]);
    }
    if (position !== values.length) throw new Error('invalid_retrieval_snapshot');
  }
  HybridRetrievalEngine.learnDocumentAbbreviations(chunks);
  const response = HybridRetrievalEngine.executeHybridSearch(query, chunks, documents, scope, historical, mode, semantic);
  return { response: response, threadId: process.tid, elapsedMs: Date.now() - start };
}

// One running task and one latest pending request. Logical cancellation does
// not release the CPU slot early, and superseded inputs never accumulate.
export class BackgroundRetrieval {
  private running: boolean = false;
  private pending: RetrievalJob | null = null;
  private async pack(job: RetrievalJob): Promise<PackedChunks> {
    const packed: PackedChunks = { fragments: [], vectors: [], dimensions: [] };
    for (let offset = 0; offset < job.chunks.length; offset += 100) {
      if (!job.accept()) throw new Error('retrieval_superseded');
      const group = job.chunks.slice(offset, offset + 100);
      const dimensions = group.map((chunk: ContentChunk) => chunk.embedding.length);
      const values = new Float64Array(dimensions.reduce((sum: number, length: number) => sum + length, 0));
      let position = 0;
      for (const chunk of group) { values.set(chunk.embedding, position); position += chunk.embedding.length; }
      packed.fragments.push(JSON.stringify(group.map((chunk: ContentChunk) => chunkMetadata(chunk))));
      packed.vectors.push(values.buffer as ArrayBuffer); packed.dimensions.push(dimensions);
      if (offset + 100 < job.chunks.length) await new Promise<void>((resolve: () => void) => { setTimeout(resolve, 0); });
    }
    return packed;
  }
  public search(id: number, query: string, chunks: ContentChunk[], documents: DocumentEntity[], scope: string,
    historical: boolean, mode: RetrievalMode, vector: number[], modelVersion: string, accept: () => boolean): Promise<HybridSearchResponse> {
    return new Promise<HybridSearchResponse>((resolve: (response: HybridSearchResponse) => void, reject: (error: Error) => void) => {
      if (this.pending) this.pending.reject(new Error('retrieval_superseded'));
      this.pending = { id: id, query: query, chunks: chunks, documents: documents, scope: scope, historical: historical,
        mode: mode, semantic: { vector: vector, modelVersion: modelVersion }, accept: accept, resolve: resolve, reject: reject };
      this.pump();
    });
  }
  public cancel(id: number): void {
    if (this.pending && this.pending.id === id) { this.pending.reject(new Error('retrieval_cancelled')); this.pending = null; }
  }
  private async pump(): Promise<void> {
    if (this.running || !this.pending) return;
    const job = this.pending; this.pending = null;
    if (!job.accept()) { job.reject(new Error('retrieval_superseded')); this.pump(); return; }
    this.running = true;
    try {
      const packed = await this.pack(job);
      if (!job.accept()) throw new Error('retrieval_superseded');
      const handedOff = Date.now();
      const task = new taskpool.Task(retrieve, job.query, packed, job.documents, job.scope, job.historical, job.mode, job.semantic);
      // Newly allocated buffers transfer ownership; model tensors and source
      // vectors remain with their original owners. Float64 preserves numbers.
      task.setTransferList(packed.vectors);
      const operation = taskpool.execute(task);
      const dispatchMs = Date.now() - handedOff;
      const reply = await operation as RetrievalReply;
      hilog.info(0x0F01, 'HCS_RETRIEVE', 'request=%{public}d tid=%{public}d dispatch=%{public}d worker=%{public}d',
        job.id, reply.threadId, dispatchMs, reply.elapsedMs);
      if (job.accept()) job.resolve(reply.response); else job.reject(new Error('retrieval_superseded'));
    } catch (_) { job.reject(new Error('retrieval_failed')); }
    finally { this.running = false; this.pump(); }
  }
}
