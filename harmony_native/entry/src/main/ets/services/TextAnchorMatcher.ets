export class TextAnchorMatcher {
  public static find(text: string, target: string, context: string = '', offset: number = -1): number {
    const needle = target.replace(/\s+/g, '');
    if (!needle) return -1;
    if (!context) return text.indexOf(needle);
    const normalized = context.replace(/\s+/g, '');
    const contextStart = text.indexOf(normalized);
    if (contextStart < 0) return -1;
    if (offset >= 0) {
      const start = contextStart + context.slice(0, offset).replace(/\s+/g, '').length;
      return text.slice(start, start + needle.length) === needle ? start : -1;
    }
    const relative = normalized.indexOf(needle);
    return relative < 0 ? -1 : contextStart + relative;
  }
}
