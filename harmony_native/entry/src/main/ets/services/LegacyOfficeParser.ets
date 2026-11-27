import { CompoundFile } from './CompoundFile';
import { OfficeFileSignature } from './OfficeFileSignature';

interface PptRecord { type: number; instance: number; container: boolean; body: number; end: number; }
interface LegacySlide { ref: number; blocks: string[]; }
interface LegacyPptBudget { characters: number; records: number; }

// Read-only implementations of MS-DOC/MS-PPT. No Office macros, programs,
// external relationships are executed. Deleted PPT records are not indexed.
export class LegacyOfficeParser {
  private static readonly TEXT_LIMIT: number = 4000000;
  private static utf16(bytes: Uint8Array, start: number, length: number): string {
    if (start < 0 || length < 0 || length % 2 !== 0 || start + length > bytes.length) throw new Error('invalid_legacy_text');
    const view = new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength), blocks: string[] = [];let part = '';
    for (let i = start; i < start + length; i += 2) { part += String.fromCharCode(view.getUint16(i,true));if (part.length >= 4096) {blocks.push(part);part = '';} }
    blocks.push(part);return blocks.join('');
  }
  private static clean(text: string): string {
    const fields: boolean[] = [], blocks: string[] = [];let part = '';
    for (let i = 0; i < text.length; i++) {
      const n = text.charCodeAt(i);
      if (n === 0x13) { if (fields.length >= 32) throw new Error('legacy_resource_limit');fields.push(false);continue; }
      if (n === 0x14) { if (fields.length) fields[fields.length - 1] = true;continue; }
      if (n === 0x15) { fields.pop();continue; }
      if (fields.some((visible: boolean) => !visible)) continue;
      if (n === 13 || n === 11 || n === 12) part += '\n';
      else if (n === 7 && text.charCodeAt(i + 1) === 7) { part += '\n';i++; }
      else if (n === 7 || n === 9) part += '\t';
      else if (n === 1 || n === 8) part += ' ';
      else if (n === 30) part += '\u2011';
      else if (n >= 32 || n === 10) part += text[i];
      if (part.length >= 4096) { blocks.push(part);part = ''; }
    }
    if (fields.length) throw new Error('invalid_legacy_fields');
    blocks.push(part);return blocks.join('').replace(/\n{3,}/g,'\n\n').trim();
  }

  public static word(bytes: Uint8Array): string {
    if (bytes.length > CompoundFile.LIMIT) throw new Error('legacy_resource_limit');
    const container = OfficeFileSignature.detect(bytes);
    if (container === 'rtf') throw new Error('doc_format_rtf');
    if (container === 'zip') throw new Error('doc_format_ooxml');
    if (container === 'html') throw new Error('doc_format_html');
    if (container === 'wordml') throw new Error('doc_format_wordml');
    if (container === 'mhtml') throw new Error('doc_format_mhtml');
    if (container === 'old_word') throw new Error('unsupported_old_doc');
    const cfb = new CompoundFile(bytes);
    if (cfb.has('EncryptedPackage') || cfb.has('EncryptionInfo')) throw new Error('password_required');
    const word = cfb.stream('WordDocument');if (word.length < 32) throw new Error('invalid_doc');
    const fib = new DataView(word.buffer), flags = fib.getUint16(10,true);
    const identifier = fib.getUint16(0,true), version = fib.getUint16(2,true);
    if ((identifier === 0xA5DC || identifier === 0xA5EC) && version < 0x00C1) throw new Error('unsupported_old_doc');
    if (fib.getUint16(0,true) !== 0xA5EC) throw new Error('invalid_doc');
    if (flags & 0x8100) throw new Error('password_required');
    if (fib.getUint16(2,true) < 0x00C1) throw new Error('unsupported_old_doc');
    if (word.length < 154) throw new Error('invalid_doc');
    const csw = fib.getUint16(32,true), lw = 34 + csw * 2;
    if (lw + 2 > word.length) throw new Error('invalid_doc');
    const cslw = fib.getUint16(lw,true), pairs = lw + 2 + cslw * 4;
    if (cslw < 4 || pairs + 2 + 34 * 8 > word.length || fib.getUint16(pairs,true) < 34) throw new Error('invalid_doc');
    const count = fib.getUint32(lw + 2 + 12,true);
    if (count > LegacyOfficeParser.TEXT_LIMIT) throw new Error('legacy_resource_limit');
    const table = cfb.stream(flags & 0x0200 ? '1Table' : '0Table');
    const fc = fib.getUint32(pairs + 2 + 33 * 8,true), length = fib.getUint32(pairs + 6 + 33 * 8,true);
    if (fc + length > table.length || length < 5) throw new Error('invalid_doc_piece_table');
    const tv = new DataView(table.buffer);let at = fc;
    while (at < fc + length && table[at] === 1) { if (at + 3 > fc + length) throw new Error('invalid_doc_piece_table');at += 3 + tv.getUint16(at + 1,true); }
    if (at + 5 > fc + length || table[at] !== 2) throw new Error('invalid_doc_piece_table');
    const plcLength = tv.getUint32(at + 1,true);at += 5;
    if (plcLength < 4 || (plcLength - 4) % 12 !== 0 || at + plcLength > fc + length) throw new Error('invalid_doc_piece_table');
    const pieces = (plcLength - 4) / 12;
    if (pieces > 100000 || tv.getUint32(at,true) !== 0 || tv.getUint32(at + pieces * 4,true) < count) throw new Error('invalid_doc_piece_table');
    const cp1252: number[] = [0x20AC,0x81,0x201A,0x192,0x201E,0x2026,0x2020,0x2021,0x2C6,0x2030,0x160,0x2039,0x152,0x8D,0x17D,0x8F,0x90,0x2018,0x2019,0x201C,0x201D,0x2022,0x2013,0x2014,0x2DC,0x2122,0x161,0x203A,0x153,0x9D,0x17E,0x178];
    const result: string[] = [];
    for (let i = 0; i < pieces; i++) {
      const begin = tv.getUint32(at + i * 4,true), end = tv.getUint32(at + (i + 1) * 4,true);
      if (end < begin) throw new Error('invalid_doc_piece_table');if (begin >= count) break;
      const encoded = tv.getUint32(at + (pieces + 1) * 4 + i * 8 + 2,true), compressed = (encoded & 0x40000000) !== 0;
      if (encoded & 0x80000000) throw new Error('invalid_doc_piece_table');
      const offset = (encoded & 0x3FFFFFFF) / (compressed ? 2 : 1), chars = Math.min(end,count) - begin;
      if (!Number.isInteger(offset) || offset + chars * (compressed ? 1 : 2) > word.length) throw new Error('invalid_doc_piece_table');
      if (!compressed) result.push(LegacyOfficeParser.utf16(word,offset,chars * 2));
      else { let part = '';for (let j = 0; j < chars; j++) { const b = word[offset + j];part += String.fromCharCode(b >= 0x80 && b < 0xA0 ? cp1252[b - 0x80] : b);if (part.length >= 4096) {result.push(part);part = '';} }result.push(part); }
    }
    return LegacyOfficeParser.clean(result.join(''));
  }

  private static record(view: DataView, at: number, end: number): PptRecord {
    if (at < 0 || at + 8 > end) throw new Error('invalid_ppt_record');
    const flags = view.getUint16(at,true), size = view.getUint32(at + 4,true);
    if (size > end - at - 8) throw new Error('invalid_ppt_record');
    return {type:view.getUint16(at + 2,true),instance:flags >>> 4,container:(flags & 15) === 15,body:at + 8,end:at + 8 + size};
  }
  private static text(bytes: Uint8Array, rec: PptRecord, budget: LegacyPptBudget): string {
    budget.characters += (rec.end - rec.body) / (rec.type === 4000 ? 2 : 1);
    if (budget.characters > LegacyOfficeParser.TEXT_LIMIT) throw new Error('legacy_resource_limit');
    if (rec.type === 4000) return LegacyOfficeParser.clean(LegacyOfficeParser.utf16(bytes,rec.body,rec.end - rec.body));
    let part = '';const blocks: string[] = [];
    for (let i = rec.body; i < rec.end; i++) { part += String.fromCharCode(bytes[i]);if (part.length >= 4096) {blocks.push(part);part = '';} }
    blocks.push(part);return LegacyOfficeParser.clean(blocks.join(''));
  }
  private static collect(bytes: Uint8Array, view: DataView, start: number, end: number, depth: number, blocks: string[], budget: LegacyPptBudget): void {
    if (depth > 32 || blocks.length > 50000) throw new Error('legacy_resource_limit');
    let at = start;
    while (at < end) {
      if (++budget.records > 100000) throw new Error('legacy_resource_limit');
      const rec = LegacyOfficeParser.record(view,at,end);
      if (rec.type === 4000 || rec.type === 4008) { const text = LegacyOfficeParser.text(bytes,rec,budget);if (text) blocks.push(text); }
      else if (rec.container) LegacyOfficeParser.collect(bytes,view,rec.body,rec.end,depth + 1,blocks,budget);
      at = rec.end;
    }
  }
  public static presentation(bytes: Uint8Array): string[] {
    const cfb = new CompoundFile(bytes);
    if (cfb.has('EncryptedPackage') || cfb.has('EncryptionInfo')) throw new Error('password_required');
    const user = cfb.stream('Current User');if (user.length < 20) throw new Error('invalid_ppt');
    const uv = new DataView(user.buffer), token = uv.getUint32(12,true);
    if (token === 0xF3D1C4DF) throw new Error('password_required');
    if (token !== 0xE391C05F) throw new Error('unsupported_old_ppt');
    const data = cfb.stream('PowerPoint Document'), view = new DataView(data.buffer);
    let edit = uv.getUint32(16,true), documentRef = -1, edits = 0, persistEntries = 0;
    const directory = new Map<number,number>(), seen = new Set<number>();
    while (edit !== 0) {
      if (++edits > 1024 || seen.has(edit)) throw new Error('invalid_ppt_edit_chain');seen.add(edit);
      const rec = LegacyOfficeParser.record(view,edit,data.length);
      if (rec.type !== 4085 || rec.end - rec.body < 28) throw new Error('invalid_ppt_edit_chain');
      if (rec.end - rec.body >= 32 && view.getUint32(rec.body + 28,true) !== 0) throw new Error('password_required');
      if (documentRef < 0) documentRef = view.getUint32(rec.body + 16,true);
      const ptr = LegacyOfficeParser.record(view,view.getUint32(rec.body + 12,true),data.length);
      if (ptr.type !== 6002 && ptr.type !== 6001) throw new Error('invalid_ppt_persist_directory');
      let at = ptr.body;
      while (at < ptr.end) {
        if (at + 4 > ptr.end) throw new Error('invalid_ppt_persist_directory');
        const packed = view.getUint32(at,true), first = packed & 0xFFFFF, count = packed >>> 20;at += 4;
        persistEntries += count;if (persistEntries > 100000) throw new Error('legacy_resource_limit');
        if (!count || !first || first + count > 0x100000 || at + count * 4 > ptr.end) throw new Error('invalid_ppt_persist_directory');
        for (let i = 0; i < count; i++) { const offset = view.getUint32(at + i * 4,true);if (offset + 8 > data.length) throw new Error('invalid_ppt_persist_directory');if (!directory.has(first + i)) directory.set(first + i,offset); }
        if (directory.size > 100000) throw new Error('legacy_resource_limit');at += count * 4;
      }
      edit = view.getUint32(rec.body + 8,true);
    }
    const docOffset = directory.get(documentRef);if (docOffset === undefined) throw new Error('invalid_ppt');
    const doc = LegacyOfficeParser.record(view,docOffset,data.length);if (doc.type !== 1000 || !doc.container) throw new Error('invalid_ppt');
    const slides: LegacySlide[] = [], budget: LegacyPptBudget = {characters:0,records:0};let at = doc.body, lists = 0;
    while (at < doc.end) {
      const rec = LegacyOfficeParser.record(view,at,doc.end);at = rec.end;
      if (rec.type !== 4080 || rec.instance !== 0) continue;
      if (!rec.container) throw new Error('invalid_ppt_slide_list');
      if (++lists > 1) throw new Error('invalid_ppt_slide_list');
      let cursor = rec.body;let current: LegacySlide | null = null;
      while (cursor < rec.end) {
        const child = LegacyOfficeParser.record(view,cursor,rec.end);cursor = child.end;
        if (child.type === 1011) {
          if (child.end - child.body < 20 || slides.length >= 1000) throw new Error('invalid_ppt_slide_list');
          current = {ref:view.getUint32(child.body,true),blocks:[]};slides.push(current);
        } else if ((child.type === 4000 || child.type === 4008) && current) {
          const text = LegacyOfficeParser.text(data,child,budget);if (text) current.blocks.push(text);
        }
      }
    }
    const result: string[] = [];let characters = 0;
    for (const slide of slides) {
      const offset = directory.get(slide.ref);if (offset === undefined) throw new Error('invalid_ppt_slide');
      const rec = LegacyOfficeParser.record(view,offset,data.length);if (rec.type !== 1006 || !rec.container) throw new Error('invalid_ppt_slide');
      LegacyOfficeParser.collect(data,view,rec.body,rec.end,0,slide.blocks,budget);
      const text = slide.blocks.join('\n');characters += text.length;
      if (characters > LegacyOfficeParser.TEXT_LIMIT) throw new Error('legacy_resource_limit');result.push(text);
    }
    if (!result.length) throw new Error('invalid_ppt_slide_list');return result;
  }
}
