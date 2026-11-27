export type OfficeDocContainer = 'compound' | 'zip' | 'rtf' | 'html' | 'wordml' | 'mhtml' | 'old_word' | 'unknown';

// Bounded container identification only. No text is logged, no external links
// are opened, and a guessed container never bypasses its real parser checks.
export class OfficeFileSignature {
  public static detect(bytes: Uint8Array): OfficeDocContainer {
    const compound: number[] = [0xD0, 0xCF, 0x11, 0xE0, 0xA1, 0xB1, 0x1A, 0xE1];
    if (bytes.length >= 8 && compound.every((value: number, at: number) => bytes[at] === value)) return 'compound';
    if (bytes.length >= 4 && bytes[0] === 0x50 && bytes[1] === 0x4B &&
      ((bytes[2] === 3 && bytes[3] === 4) || (bytes[2] === 5 && bytes[3] === 6))) return 'zip';
    if (bytes.length >= 2 && bytes[0] === 0xDB && bytes[1] === 0xA5) return 'old_word';
    let start = 0, stride = 1, bigEndian = false;
    if (bytes.length >= 2 && bytes[0] === 0xFF && bytes[1] === 0xFE) { start = 2; stride = 2; }
    else if (bytes.length >= 2 && bytes[0] === 0xFE && bytes[1] === 0xFF) { start = 2; stride = 2; bigEndian = true; }
    else if (bytes.length >= 3 && bytes[0] === 0xEF && bytes[1] === 0xBB && bytes[2] === 0xBF) start = 3;
    let prefix = '';
    for (let at = start; at + stride <= Math.min(bytes.length, 4096); at += stride) {
      const value = stride === 1 ? bytes[at] : bigEndian ? bytes[at] * 256 + bytes[at + 1] : bytes[at] + bytes[at + 1] * 256;
      prefix += String.fromCharCode(value);
    }
    prefix = prefix.trimStart();
    if (/^\{\\rtf\d/i.test(prefix)) return 'rtf';
    if (/^(?:MIME-Version\s*:|From\s*:|Content-Type\s*:)/i.test(prefix) &&
      /(?:^|\r?\n)Content-Type\s*:\s*multipart\/related\b/i.test(prefix)) return 'mhtml';
    // Word HTML can start with an XML declaration, Office processing
    // instructions or comments. Each removal is bounded by the prefix size.
    for (let n = 0; n < 8; n++) {
      if (prefix.startsWith('<?')) {
        const end = prefix.indexOf('?>'); if (end < 0) return 'unknown';
        prefix = prefix.slice(end + 2).trimStart();
      } else if (prefix.startsWith('<!--')) {
        const end = prefix.indexOf('-->'); if (end < 0) return 'unknown';
        prefix = prefix.slice(end + 3).trimStart();
      } else break;
    }
    if (/^<(?:[A-Za-z_][\w.-]*:)?wordDocument\b/i.test(prefix)) return 'wordml';
    if (/^(?:<!doctype\s+html\b|<html\b|<head\b|<meta\b)/i.test(prefix)) return 'html';
    return 'unknown';
  }
}
