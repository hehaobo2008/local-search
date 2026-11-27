import { DocumentEntity, RetrievalMode } from '../models/DomainModels';
import { HybridSearchResponse, RetrievalSemanticContext } from './HybridRetrievalEngine';
import { DraftPrediction } from './IncrementalDraftIndex';
export interface RetrievalCommand {
  id: number; kind: string; generation: string; query: string; scope: string; historical: boolean;
  mode: RetrievalMode; semantic: RetrievalSemanticContext; fragments: string[];
  vectors: ArrayBuffer[]; dimensions: number[][]; documents: DocumentEntity[];
}
export interface RetrievalReply {
  id: number; ok: boolean; error: string; generation: string; elapsedMs: number; threadId: number;
  response?: HybridSearchResponse; prediction?: DraftPrediction;
}
