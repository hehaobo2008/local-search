// Presentation text stays untouched; only insignificant sentence-final stops
// share a computation. Keep digits, decimal points, names, operators and quotes.
export class SearchInputPolicy {
  public static core(value: string): string {
    let text = value.trim().replace(/。+$/u, '').trimEnd();
    if (/[\u3400-\u9fff]\.+$/u.test(text)) text = text.replace(/\.+$/, '').trimEnd();
    return text;
  }
  public static settleMs(previousInterval: number): number {
    return Math.max(850, Math.min(1500, Math.round(previousInterval * 2.2)));
  }
}
