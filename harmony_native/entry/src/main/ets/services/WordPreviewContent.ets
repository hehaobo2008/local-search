export interface WordPreviewBlock { id: string; text: string; cells: string[]; table: boolean; }
export interface WordPreviewSegment { text: string; hit: boolean; }

// Presentation of the full decoded main body. This does not claim Word's page
// geometry, pictures or original typography, and never constructs executable HTML.
export class WordPreviewContent {
  public static blocks(text: string): WordPreviewBlock[] {
    if (text.length > 4000000) throw new Error('legacy_resource_limit');
    const blocks: WordPreviewBlock[] = [];
    for (const line of text.split('\n')) {
      // Bound a visible native Text item, without dropping a long paragraph.
      const count = Math.max(1, Math.ceil(line.length / 8192));
      for (let at = 0; at < count; at++) {
        const value = line.slice(at * 8192, (at + 1) * 8192);
        const cells = value.split('\t');
        const table = cells.length > 1 && cells.length <= 32;
        blocks.push({ id: 'body_' + blocks.length, text: value, cells: table ? cells : [], table: table });
      }
    }
    return blocks;
  }

  public static segments(text: string, terms: string[], focus: string): WordPreviewSegment[] {
    const needles: string[] = [];
    for (const candidate of terms.concat(focus.split('\n'))) {
      const value = candidate.trim().toLowerCase();
      if (value.length >= 2 && value.length <= 8192 && !needles.includes(value)) needles.push(value);
      if (needles.length >= 20) break;
    }
    const lower = text.toLowerCase(), result: WordPreviewSegment[] = [];
    let cursor = 0;
    while (cursor < text.length) {
      let start = text.length, length = 0;
      for (const term of needles) {
        const at = lower.indexOf(term, cursor);
        if (at >= 0 && (at < start || (at === start && term.length > length))) { start = at; length = term.length; }
      }
      if (start > cursor) result.push({ text: text.slice(cursor, start), hit: false });
      if (!length) break;
      result.push({ text: text.slice(start, start + length), hit: true }); cursor = start + length;
    }
    return result;
  }

  public static focusIndex(blocks: WordPreviewBlock[], terms: string[], focus: string): number {
    const target = focus.trim().split('\n').find((line: string) => line.trim().length >= 4) || '';
    if (target) {
      const at = blocks.findIndex((block: WordPreviewBlock) => block.text.includes(target.trim()));
      if (at >= 0) return at;
    }
    for (const term of terms) {
      if (term.trim().length < 2) continue;
      const at = blocks.findIndex((block: WordPreviewBlock) => block.text.toLowerCase().includes(term.trim().toLowerCase()));
      if (at >= 0) return at;
    }
    return 0;
  }
}
