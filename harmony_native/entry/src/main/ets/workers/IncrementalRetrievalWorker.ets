import { worker, MessageEvents, process } from '@kit.ArkTS';
import { ContentChunk } from '../models/DomainModels';
import { HybridRetrievalEngine } from '../services/HybridRetrievalEngine';
import { IncrementalDraftIndex } from '../services/IncrementalDraftIndex';
import { RetrievalCommand, RetrievalReply } from '../services/IncrementalRetrievalProtocol';
import { chunkMetadata } from '../services/ChunkSnapshot';
const port = worker.workerPort;
let corpus: ContentChunk[] = [];
let snapshot: RetrievalCommand | null = null;
const index = new IncrementalDraftIndex();
port.onmessage = (event: MessageEvents) => {
  const command = event.data as RetrievalCommand;
  if (command.kind === 'close') { port.close(); return; }
  const started = Date.now();
  const reply: RetrievalReply = { id: command.id, ok: false, error: '', generation: command.generation, elapsedMs: 0, threadId: process.tid };
  try {
    if (command.kind === 'snapshot') {
      const chunks: ContentChunk[] = [];
      for (let batch = 0; batch < command.fragments.length; batch++) {
        const group = JSON.parse(command.fragments[batch]) as ContentChunk[];
        const data = new Float64Array(command.vectors[batch]); let offset = 0;
        for (let i = 0; i < group.length; i++) {
          const count = command.dimensions[batch][i]; group[i].embedding = Array.from(data.subarray(offset, offset + count)); offset += count;
          chunks.push(group[i]);
        }
        if (offset !== data.length) throw new Error('bad_snapshot');
      }
      corpus = chunks; command.fragments = []; command.vectors = []; command.dimensions = [];
      snapshot = command; HybridRetrievalEngine.resetCorpusCache();
      HybridRetrievalEngine.learnDocumentAbbreviations(corpus); index.build(corpus, command.documents);
    } else {
      if (!snapshot || snapshot.generation !== command.generation) throw new Error('stale_snapshot');
      if (command.kind === 'draft') {
        reply.prediction = index.update(command.query, command.scope, command.historical);
        HybridRetrievalEngine.prepareIncrementalQuery(command.query, corpus, snapshot.documents);
      }
      else {
        // Display building adds derived headings to chunks: each query gets a
        // metadata copy, while immutable source vectors stay resident/reused.
        const copies = corpus.map((chunk: ContentChunk) => { const copy = chunkMetadata(chunk); copy.embedding = chunk.embedding; return copy; });
        reply.response = HybridRetrievalEngine.executeHybridSearch(command.query, copies, snapshot.documents,
          command.scope, command.historical, command.mode, command.semantic);
      }
    }
    reply.ok = true;
  } catch (_) { reply.error = 'incremental_retrieval_failed'; }
  reply.elapsedMs = Date.now() - started; port.postMessage(reply);
};
