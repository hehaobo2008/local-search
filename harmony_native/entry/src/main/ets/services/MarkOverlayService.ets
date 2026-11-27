import { UserMark } from '../models/DomainModels';
import { DocumentProcessingService } from './DocumentProcessingService';

export interface SavedMarkBox { bounds: number[]; color: string; markId: string; }

export class MarkOverlayService {
  public static colorFor(mark: UserMark): string {
    if (mark.type === 'annotation') return '#3B82F6';
    if (mark.type === 'snippet_favorite' || mark.type === 'file_favorite') return '#8B5CF6';
    if (mark.type === 'personal_note') return '#10B981';
    return /^#[0-9a-fA-F]{6}$/.test(mark.color) ? mark.color : '#F59E0B';
  }
  public static async locate(path: string, page: number, pdf: boolean, marks: UserMark[]): Promise<SavedMarkBox[]> {
    const result: SavedMarkBox[] = [];
    for (const mark of marks) {
      if (mark.pageNumber !== page || mark.anchorStatus !== 'valid' || !mark.selectedText) continue;
      try {
        const boxes = mark.pageBoxes?.length ? mark.pageBoxes : await DocumentProcessingService.locate(path, page - 1, mark.selectedText, pdf, mark.sourceText || '', mark.selectionStart === undefined ? -1 : mark.selectionStart);
        const color = '#55' + MarkOverlayService.colorFor(mark).slice(1);
        for (const box of boxes) result.push({ bounds: box, color: color, markId: mark.id });
      } catch (_) { /* A failed anchor must never paint an invented region. */ }
    }
    return result;
  }
}
