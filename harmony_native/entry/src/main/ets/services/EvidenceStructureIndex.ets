import { ContentChunk } from '../models/DomainModels';

export interface EvidenceLink { from: string; to: string; kind: string; }

// Only deterministic local links. This is not a knowledge graph or an LLM
// relation extractor. Table cell/header geometry is not present in ContentChunk.
export class EvidenceStructureIndex {
  public static build(chunks: ContentChunk[]): EvidenceLink[] {
    const groups = new Map<string, ContentChunk[]>();
    for (const chunk of chunks) {
      const key = JSON.stringify([chunk.docId, chunk.indexGenerationId]);
      const group = groups.get(key) || []; group.push(chunk); groups.set(key, group);
    }
    const links: EvidenceLink[] = [];
    groups.forEach((group: ContentChunk[]) => {
      // Same-page ties retain ingestion order; do not interpret arbitrary IDs
      // as sortable physical positions or manufacture a Word physical page.
      group.sort((a: ContentChunk, b: ContentChunk) => a.pageNumber - b.pageNumber);
      const clauses = new Map<string, ContentChunk[]>();
      for (const chunk of group) {
        const clause = chunk.clauseNumber.replace(/\s/g, '');
        if (clause) { const matches = clauses.get(clause) || []; matches.push(chunk); clauses.set(clause, matches); }
      }
      for (let i = 0; i < group.length; i++) {
        const chunk = group[i];
        if (i > 0) links.push({ from: chunk.id, to: group[i - 1].id, kind: 'neighbor' });
        if (i + 1 < group.length) links.push({ from: chunk.id, to: group[i + 1].id, kind: 'neighbor' });
        const references = chunk.rawText.match(/第\s*\d+\s*条/g) || [];
        for (const reference of references) {
          const matches = clauses.get(reference.replace(/\s/g, '')) || [];
          if (matches.length === 1 && matches[0].id !== chunk.id) links.push({ from: chunk.id, to: matches[0].id, kind: 'reference' });
        }
        // Expand a contiguous run of the same existing section heading only.
        // Do not join two distant sections merely because their titles match.
        if (chunk.sectionTitle) {
          for (const direction of [-1, 1]) for (let at = i + direction; at >= 0 && at < group.length; at += direction) {
            if (group[at].sectionTitle !== chunk.sectionTitle) break;
            if (Math.abs(at - i) > 5) break;
            links.push({ from: chunk.id, to: group[at].id, kind: 'parent' });
          }
        }
      }
    });
    return links;
  }
}
