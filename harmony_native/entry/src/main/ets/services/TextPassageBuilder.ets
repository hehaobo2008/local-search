export interface TextPassage { text: string; box: number[]; }

// PDF newlines usually describe physical line wrapping, rather than paragraphs.
export class TextPassageBuilder {
  public static readonly VERSION: string = 'pdf-passages-v1';
  public static build(text: string, lines: string[] = [], boxes: number[][] = []): TextPassage[] {
    const source = lines.length ? lines : text.replace(/\r/g, '').split('\n');
    const result: TextPassage[] = [];
    let buffer = ''; let bounds: number[][] = [];
    for (let i = 0; i < source.length; i++) {
      const line = source[i].replace(/\r/g, '').trim();
      if (!line) {
        if (buffer.length >= 80) { result.push({ text: buffer, box: TextPassageBuilder.union(bounds) }); buffer = ''; bounds = []; }
        continue;
      }
      const heading = /^(?:[一二三四五六七八九十]+[、．.]|第.{1,8}[章节]|\d+[、．.])/.test(line);
      if (buffer && (buffer.length + line.length > 360 || heading && buffer.length >= 80)) {
        result.push({ text: buffer, box: TextPassageBuilder.union(bounds) }); buffer = ''; bounds = [];
      }
      const separator = buffer && /[A-Za-z0-9]$/.test(buffer) && /^[A-Za-z0-9]/.test(line) ? ' ' : '';
      buffer += separator + line;
      if (boxes[i] && boxes[i].length === 4) bounds.push(boxes[i]);
      if (buffer.length >= 160 && /[。！？.!?；;]$/.test(buffer)) {
        result.push({ text: buffer, box: TextPassageBuilder.union(bounds) }); buffer = ''; bounds = [];
      }
    }
    if (buffer) result.push({ text: buffer, box: TextPassageBuilder.union(bounds) });
    return result;
  }
  private static union(boxes: number[][]): number[] {
    if (!boxes.length) return [];
    const left = Math.min(...boxes.map((b: number[]) => b[0]));
    const top = Math.min(...boxes.map((b: number[]) => b[1]));
    const right = Math.max(...boxes.map((b: number[]) => b[0] + b[2]));
    const bottom = Math.max(...boxes.map((b: number[]) => b[1] + b[3]));
    return [left, top, right - left, bottom - top];
  }
}

