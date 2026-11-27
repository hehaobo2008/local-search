import { ContentChunk } from '../models/DomainModels';

export function chunkMetadata(chunk: ContentChunk): ContentChunk {
  return {
    passageVersion: chunk.passageVersion, id: chunk.id, docId: chunk.docId, logicalDocId: chunk.logicalDocId,
    docTitle: chunk.docTitle, folderId: chunk.folderId, folderName: chunk.folderName, versionLabel: chunk.versionLabel,
    pageNumber: chunk.pageNumber, printedPageLabel: chunk.printedPageLabel, sectionTitle: chunk.sectionTitle,
    clauseNumber: chunk.clauseNumber, rawText: chunk.rawText, normalizedText: chunk.normalizedText,
    tableSummary: chunk.tableSummary, language: chunk.language, sourceType: chunk.sourceType, ocrConfidence: chunk.ocrConfidence,
    bboxRatio: chunk.bboxRatio, prevContext: chunk.prevContext, nextContext: chunk.nextContext, modalityType: chunk.modalityType,
    keyEntities: chunk.keyEntities, embedding: [], embeddingModelVersion: chunk.embeddingModelVersion, indexGenerationId: chunk.indexGenerationId
  };
}
