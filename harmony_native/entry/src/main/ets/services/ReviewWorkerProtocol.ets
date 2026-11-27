export interface ReviewPassage { passage: string; title: string; section: string; }
export interface ReviewCommand {
  id: number;
  kind: string; // load | score | close
  filesDir: string;
  cpuThreads?: number;
  preferBigCores?: boolean;
  paddingBuckets?: boolean;
  initialPaddingSize?: number;
  passages?: ReviewPassage[];
  query: string;
  passage: string;
  title: string;
  section: string;
}

export interface ReviewReply {
  id: number;
  ok: boolean;
  score: number;
  encodeMs: number;
  inferMs: number;
  threadId: number;
  startedAt: number;
  endedAt: number;
  error: string;
  lengths?: number[];
  loadedModelCount?: number;
  loadedSequenceSizes?: number[];
  cpuThreads?: number;
}
