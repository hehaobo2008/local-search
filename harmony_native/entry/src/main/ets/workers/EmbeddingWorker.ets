import { worker, MessageEvents, process } from '@kit.ArkTS';
import { application } from '@kit.AbilityKit';
import { BundledTextEmbedding } from '../services/BundledTextEmbedding';
import { EmbeddingCommand, EmbeddingReply } from '../services/EmbeddingWorkerProtocol';
import { searchNow } from '../services/SearchClock';

const port = worker.workerPort;
const encoder = new BundledTextEmbedding();
let busy = false;
port.onmessage = async (event: MessageEvents) => {
  const command = event.data as EmbeddingCommand;
  const started = searchNow();
  const reply: EmbeddingReply = { id: command.id, ok: false, vector: [], threadId: process.tid, elapsedMs: 0, error: '' };
  if (busy) { reply.error = 'embedding_native_busy'; port.postMessage(reply); return; }
  busy = true;
  try {
    if (command.kind === 'load') {
      const context = await application.createModuleContext(application.getApplicationContext(), 'entry');
      await encoder.loadResources(context.resourceManager);
    } else if (command.kind === 'encode') reply.vector = await encoder.getEmbedding(command.text);
    else throw new Error('embedding_invalid_command');
    reply.ok = true;
  } catch (_) { reply.error = command.kind === 'load' ? 'embedding_model_error' : 'embedding_predict_error'; }
  finally { busy = false; reply.elapsedMs = searchNow() - started; port.postMessage(reply); }
};
