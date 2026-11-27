import { worker, MessageEvents } from '@kit.ArkTS';
import { application } from '@kit.AbilityKit';
import { process } from '@kit.ArkTS';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { BundledTextReviewer } from '../services/BundledTextReviewer';
import { ReviewCommand, ReviewReply } from '../services/ReviewWorkerProtocol';
import { searchNow } from '../services/SearchClock';
import { ReviewPaddingGraph } from '../services/ReviewPaddingGraph';

const port = worker.workerPort;
let reviewer = new BundledTextReviewer();
const buckets: Map<number, BundledTextReviewer> = new Map<number, BundledTextReviewer>();
let padding = false, filesDirectory = '', threads = 4, bigCores = false, originalGraph = '';
let busy = false;
let closeRequested = false;
let nativeLoaded = false;

port.onmessage = async (event: MessageEvents) => {
  const command = event.data as ReviewCommand;
  if (command.kind === 'close') {
    closeRequested = true;
    if (!busy) port.close();
    return;
  }
  const started = searchNow();
  const reply: ReviewReply = { id: command.id, ok: false, score: 0, encodeMs: 0, inferMs: 0,
    threadId: process.tid, startedAt: started, endedAt: started, error: '' };
  if (busy) { reply.error = 'ce_native_busy'; port.postMessage(reply); return; }
  busy = true;
  hilog.info(0x0F01, 'HCS_CE', 'native_started op=%{public}d kind=%{public}s tid=%{public}d at=%{public}d',
    command.id, command.kind, process.tid, started);
  try {
    if (command.kind === 'plan') {
      const context = await application.createModuleContext(application.getApplicationContext(), 'entry');
      await reviewer.loadVocabulary(context.resourceManager);
      reply.lengths = (command.passages || []).map((item) => reviewer.rerankTokenLength(command.query, item.passage, item.title, item.section));
    } else if (command.kind === 'load') {
      // Stage context and resources are obtained inside this worker. No UI
      // context, model, tensor or 121 MB model buffer is sent by postMessage.
      const context = await application.createModuleContext(application.getApplicationContext(), 'entry');
      threads = command.cpuThreads === 1 || command.cpuThreads === 2 || command.cpuThreads === 6 || command.cpuThreads === 8 ? command.cpuThreads : 4;
      padding = command.paddingBuckets === true; filesDirectory = command.filesDir; bigCores = command.preferBigCores === true;
      if (padding) {
        originalGraph = await reviewer.prepareGraphFile(context.resourceManager, filesDirectory);
        const initial = command.initialPaddingSize === 128 || command.initialPaddingSize === 256 ? command.initialPaddingSize : 64;
        const path = await ReviewPaddingGraph.prepare(originalGraph, initial);
        await reviewer.loadResources(context.resourceManager, filesDirectory, threads, bigCores, { path: path, sequenceSize: initial });
        buckets.set(initial, reviewer);
      } else await reviewer.loadResources(context.resourceManager, filesDirectory, threads, bigCores);
      nativeLoaded = true;
    } else if (command.kind === 'score') {
      if (padding) {
        const length = reviewer.rerankTokenLength(command.query, command.passage, command.title, command.section);
        const size = length <= 64 ? 64 : length <= 128 ? 128 : 256;
        let selected = buckets.get(size);
        if (!selected) {
          const context = await application.createModuleContext(application.getApplicationContext(), 'entry');
          const path = await ReviewPaddingGraph.prepare(originalGraph, size);
          selected = new BundledTextReviewer();
          await selected.loadResources(context.resourceManager, filesDirectory, threads, bigCores, { path: path, sequenceSize: size });
          buckets.set(size, selected);
        }
        reviewer = selected;
      }
      reply.score = await reviewer.scoreRerank(command.query, command.passage, command.title, command.section);
      reply.encodeMs = reviewer.lastEncodeMs;
      reply.inferMs = reviewer.lastInferMs;
    } else throw new Error('ce_invalid_command');
    reply.ok = true;
  } catch (_) {
    // Native error strings may contain file paths. Only a fixed code leaves
    // the worker; queries and passages are never included in diagnostics.
    reply.error = command.kind === 'load' ? 'ce_model_error' : 'ce_predict_error';
  } finally {
    busy = false;
    // Counts successfully loaded objects still owned by this worker. This is
    // neither a PSS measurement nor proof that a failed native load allocated 0.
    reply.loadedModelCount = buckets.size || (nativeLoaded ? 1 : 0);
    reply.loadedSequenceSizes = padding ? Array.from(buckets.keys()).sort((a: number, b: number) => a - b) : nativeLoaded ? [256] : [];
    reply.cpuThreads = threads;
    reply.endedAt = searchNow();
    port.postMessage(reply);
    if (closeRequested) port.close();
  }
};
