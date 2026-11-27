export interface EmbeddingCommand { id: number; kind: string; text: string; }
export interface EmbeddingReply {
  id: number;
  ok: boolean;
  vector: number[];
  threadId: number;
  elapsedMs: number;
  error: string;
}
