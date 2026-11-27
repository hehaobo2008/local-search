// Pure presentation labels for import progress. No SDK, AppStorage, UI or
// persistence access: callers own lifecycle, pausing and progress percentages.
export class ImportProgressPresentation {
  private static readonly UNIT_LIMIT: number = 999999;

  private static normalized(format: string): string {
    return format.trim().toLowerCase().replace(/^\./, '');
  }

  private static bounded(value: number, minimum: number, maximum: number): number {
    if (!Number.isFinite(value)) return minimum;
    const whole: number = Math.floor(value);
    if (whole < minimum) return minimum;
    if (whole > maximum) return maximum;
    return whole;
  }

  private static pagePair(page: number, totalPages: number): string {
    const total: number = ImportProgressPresentation.bounded(totalPages, 1, ImportProgressPresentation.UNIT_LIMIT);
    return ImportProgressPresentation.bounded(page, 1, total) + ' / ' + total;
  }

  public static extracting(format: string, page: number, totalPages: number): string {
    const kind: string = ImportProgressPresentation.normalized(format);
    if (kind === 'doc' || kind === 'docx') return '正在读取 Word 正文';
    if (kind === 'xlsx') return '正在读取表格内容';
    if (kind === 'ppt' || kind === 'pptx') {
      return '正在读取第 ' + ImportProgressPresentation.pagePair(page, totalPages) + ' 张幻灯片';
    }
    if (kind === 'pdf' || kind.startsWith('pdf_') || kind === 'image') {
      return '正在处理第 ' + ImportProgressPresentation.pagePair(page, totalPages) + ' 页';
    }
    return '正在处理文档内容';
  }

  public static embedding(format: string, page: number, totalPages: number, completed: number, totalSegments: number): string {
    const kind: string = ImportProgressPresentation.normalized(format);
    const total: number = ImportProgressPresentation.bounded(totalSegments, 0, ImportProgressPresentation.UNIT_LIMIT);
    if (kind === 'doc' || kind === 'docx') {
      return total === 0 ? '正在准备正文片段' :
        '正在整理正文片段 ' + ImportProgressPresentation.bounded(completed, 0, total) + ' / ' + total;
    }
    if (kind === 'xlsx') {
      return total === 0 ? '正在准备表格片段' :
        '正在整理表格片段 ' + ImportProgressPresentation.bounded(completed, 0, total) + ' / ' + total;
    }
    const pageLabel: string = ImportProgressPresentation.pagePair(page, totalPages);
    const segments: string = ImportProgressPresentation.bounded(completed, 0, total) + ' / ' + total;
    if (kind === 'ppt' || kind === 'pptx') {
      return total === 0 ? '正在准备第 ' + pageLabel + ' 张幻灯片' :
        '正在整理第 ' + pageLabel + ' 张幻灯片 · 片段 ' + segments;
    }
    if (kind === 'pdf' || kind.startsWith('pdf_') || kind === 'image') {
      return total === 0 ? '正在准备第 ' + pageLabel + ' 页索引' :
        '正在建立第 ' + pageLabel + ' 页索引 · 片段 ' + segments;
    }
    return total === 0 ? '正在准备文档片段' : '正在整理文档片段 ' + segments;
  }

  public static pausing(format: string): string {
    const kind: string = ImportProgressPresentation.normalized(format);
    if (kind === 'doc' || kind === 'docx' || kind === 'xlsx') return '正在保存当前片段，随后暂停';
    return '正在保存当前处理进度，随后暂停';
  }
}
