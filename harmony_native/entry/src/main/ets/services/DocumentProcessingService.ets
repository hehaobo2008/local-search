import { fileIo as fs } from '@kit.CoreFileKit';
import { pdfService } from '@kit.PDFKit';
import { image } from '@kit.ImageKit';
import { textRecognition } from '@kit.CoreVisionKit';
import { taskpool, util } from '@kit.ArkTS';
import { zlib } from '@kit.BasicServicesKit';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { TextAnchorMatcher } from './TextAnchorMatcher';
import { LegacyOfficeParser } from './LegacyOfficeParser';
import { safeImportErrorCode } from './DocumentImportStatus';
import { WordPreviewBlock, WordPreviewContent } from './WordPreviewContent';

export interface ExtractedPage {
  pageNumber: number;
  text: string;
  source: string;
  boxes: number[][];
  lines: string[];
  error: string;
}

// Runs off the UI thread. Each call processes a single PDF page/image.
@Concurrent
async function extractPage(path: string, pageIndex: number, isPdf: boolean): Promise<string> {
  let document: pdfService.PdfDocument | null = null;
  let page: pdfService.PdfPage | null = null;
  let pixels: image.PixelMap | null = null;
  let source: image.ImageSource | null = null;
  let file: fs.File | null = null;
  const result: ExtractedPage = { pageNumber: pageIndex + 1, text: '', source: 'text_layer', boxes: [], lines: [], error: '' };
  let phase = 'reading';
  try {
    if (isPdf) {
      document = new pdfService.PdfDocument();
      const parsed = document.loadDocument(path);
      if (parsed !== pdfService.ParseResult.PARSE_SUCCESS) throw new Error(parsed === pdfService.ParseResult.PARSE_ERROR_PASSWORD ? 'password_required' : 'corrupted');
      page = document.getPage(pageIndex);
      result.text = page.getTextContent();
      if (result.text.trim()) return JSON.stringify(result);
      const scale = Math.min(2, 1800 / Math.max(page.getWidth(), page.getHeight()));
      const matrix = new pdfService.PdfMatrix();
      matrix.x = 0; matrix.y = 0; matrix.width = Math.max(1, Math.ceil(page.getWidth() * scale)); matrix.height = Math.max(1, Math.ceil(page.getHeight() * scale)); matrix.rotate = 0;
      pixels = page.getCustomPagePixelMap(matrix, false, false);
    } else {
      file = fs.openSync(path, fs.OpenMode.READ_ONLY);
      source = image.createImageSource(file.fd);
      const info = await source.getImageInfo();
      const scale = Math.min(1, 1800 / Math.max(info.size.width, info.size.height));
      pixels = await source.createPixelMap({ desiredSize: { width: Math.max(1, Math.round(info.size.width * scale)), height: Math.max(1, Math.round(info.size.height * scale)) } });
    }
    result.source = 'ocr';
    phase = 'ocr';
    const recognized = await textRecognition.recognizeText({ pixelMap: pixels });
    result.text = recognized.value;
    const size = (await pixels.getImageInfo()).size;
    for (const block of recognized.blocks) {
      for (const line of block.lines) {
        if (!line.value.trim() || !line.cornerPoints.length) continue;
        const xs = line.cornerPoints.map((p: textRecognition.PixelPoint) => p.x);
        const ys = line.cornerPoints.map((p: textRecognition.PixelPoint) => p.y);
        const left = Math.max(0, Math.min(...xs) / size.width);
        const top = Math.max(0, Math.min(...ys) / size.height);
        result.lines.push(line.value);
        result.boxes.push([left, top, Math.min(1 - left, (Math.max(...xs) - Math.min(...xs)) / size.width), Math.min(1 - top, (Math.max(...ys) - Math.min(...ys)) / size.height)]);
      }
    }
    if (!result.text.trim()) result.error = 'no_text';
  } catch (error) {
    const message = (error as Error).message || '';
    result.error = message === 'password_required' ? 'password_required'
      : phase === 'ocr' ? 'ocr_failed'
      : isPdf ? 'page_processing_failed' : 'image_read_failed';
    // No document text, query or vector is written to the log.
    hilog.error(0x0000, 'HCS.OCR', 'extract failed type=%{public}s phase=%{public}s msg=%{public}s',
      isPdf ? 'pdf' : 'image', phase, message.slice(0, 80));
  } finally {
    if (pixels) await pixels.release();
    if (source) source.release();
    if (file) fs.closeSync(file);
    if (page) page.release();
    if (document) document.releaseDocument();
  }
  return JSON.stringify(result);
}

@Concurrent
function pdfPageCount(path: string): number {
  const document = new pdfService.PdfDocument();
  try {
    const parsed = document.loadDocument(path);
    if (parsed !== pdfService.ParseResult.PARSE_SUCCESS) throw new Error(parsed === pdfService.ParseResult.PARSE_ERROR_PASSWORD ? 'password_required' : 'corrupted');
    return document.getPageCount();
  } finally { document.releaseDocument(); }
}

@Concurrent
async function extractWord(path: string, workDir: string): Promise<string> {
  // Validate ZIP central directory before extraction: bound expanded bytes and reject paths escaping the sandbox.
  const file = fs.openSync(path, fs.OpenMode.READ_ONLY);
  let bytes: Uint8Array;
  try {
    const size = fs.statSync(file.fd).size;
    if (size > 32 * 1024 * 1024) throw new Error('docx_resource_limit');
    const buffer = new ArrayBuffer(size);
    fs.readSync(file.fd, buffer);
    bytes = new Uint8Array(buffer);
  } finally { fs.closeSync(file); }
  const view = new DataView(bytes.buffer);
  let end = -1;
  for (let i = bytes.length - 22; i >= Math.max(0, bytes.length - 65557); i--) {
    if (view.getUint32(i, true) === 0x06054b50) { end = i; break; }
  }
  if (end < 0) throw new Error('invalid_docx');
  const count = view.getUint16(end + 10, true);
  let cursor = view.getUint32(end + 16, true);
  let expanded = 0;
  let bodyEntries = 0;
  if (count > 4096) throw new Error('docx_resource_limit');
  const decoder = util.TextDecoder.create('utf-8');
  for (let i = 0; i < count; i++) {
    if (cursor + 46 > bytes.length || view.getUint32(cursor, true) !== 0x02014b50) throw new Error('invalid_docx');
    expanded += view.getUint32(cursor + 24, true);
    const length = view.getUint16(cursor + 28, true);
    const name = decoder.decodeToString(bytes.slice(cursor + 46, cursor + 46 + length));
    if (expanded > 64 * 1024 * 1024 || /(^[/\\]|(^|[/\\])\.\.([/\\]|$)|:)/.test(name)) throw new Error('unsafe_docx');
    if (name === 'word/document.xml') bodyEntries++;
    cursor += 46 + length + view.getUint16(cursor + 30, true) + view.getUint16(cursor + 32, true);
  }
  if (bodyEntries !== 1) throw new Error('invalid_docx');
  await zlib.decompressFile(path, workDir);
  const xml = fs.readTextSync(workDir + '/word/document.xml');
  const rows = xml.replace(/<w:tr\b[^>]*>[\s\S]*?<\/w:tr>/g, (row: string): string => {
    const cells = row.match(/<w:tc\b[^>]*>[\s\S]*?<\/w:tc>/g) || [];
    return cells.map((cell: string) => cell.replace(/<\/w:p>/g, ' ').replace(/<[^>]+>/g, '').trim()).join('\t') + '\n';
  });
  return rows.replace(/<w:tab\b[^>]*\/>/g, '\t').replace(/<w:br\b[^>]*\/>/g, '\n')
    .replace(/<\/w:p>/g, '\n').replace(/<\/w:tc>/g, '\t').replace(/<\/w:tr>/g, '\n')
    .replace(/<[^>]+>/g, '').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&apos;/g, "'").replace(/&amp;/g, '&');
}

@Concurrent
async function extractPresentation(path: string, workDir: string): Promise<string> {
  const file = fs.openSync(path, fs.OpenMode.READ_ONLY);
  let bytes: Uint8Array;
  try {
    const size = fs.statSync(file.fd).size;
    if (size > 32 * 1024 * 1024) throw new Error('pptx_resource_limit');
    const buffer = new ArrayBuffer(size); fs.readSync(file.fd, buffer); bytes = new Uint8Array(buffer);
  } finally { fs.closeSync(file); }
  const view = new DataView(bytes.buffer);
  let end = -1;
  for (let i = bytes.length - 22; i >= Math.max(0, bytes.length - 65557); i--) {
    if (view.getUint32(i, true) === 0x06054b50) { end = i; break; }
  }
  if (end < 0) throw new Error('invalid_pptx');
  const count = view.getUint16(end + 10, true);
  let cursor = view.getUint32(end + 16, true);
  let expanded = 0;
  if (count > 4096) throw new Error('pptx_resource_limit');
  const decoder = util.TextDecoder.create('utf-8');
  for (let i = 0; i < count; i++) {
    if (cursor + 46 > bytes.length || view.getUint32(cursor, true) !== 0x02014b50) throw new Error('invalid_pptx');
    expanded += view.getUint32(cursor + 24, true);
    const length = view.getUint16(cursor + 28, true);
    const name = decoder.decodeToString(bytes.slice(cursor + 46, cursor + 46 + length));
    if (expanded > 64 * 1024 * 1024 || /(^[/\\]|(^|[/\\])\.\.([/\\]|$)|:)/.test(name)) throw new Error('unsafe_pptx');
    cursor += 46 + length + view.getUint16(cursor + 30, true) + view.getUint16(cursor + 32, true);
  }
  await zlib.decompressFile(path, workDir);
  const presentation = fs.readTextSync(workDir + '/ppt/presentation.xml');
  const relationships = fs.readTextSync(workDir + '/ppt/_rels/presentation.xml.rels');
  const slides = new Map<string, string>();
  for (const rel of relationships.match(/<Relationship\b[^>]*\/?\s*>/g) || []) {
    const id = rel.match(/\bId="([^"]+)"/);
    const target = rel.match(/\bTarget="([^"]+)"/);
    if (id && target && /\/slide"/.test(rel) && !/TargetMode="External"/.test(rel)) {
      const name = target[1].replace(/^\/ppt\//, '');
      if (!/^slides\/slide\d+\.xml$/.test(name)) throw new Error('invalid_pptx_slide');
      slides.set(id[1], name);
    }
  }
  const pages: string[] = [];
  let total = 0;
  for (const element of presentation.match(/<p:sldId\b[^>]*\/?\s*>/g) || []) {
    const id = element.match(/\br:id="([^"]+)"/);
    const name = id ? slides.get(id[1]) : undefined;
    if (!name || pages.length >= 1000) throw new Error('invalid_pptx_slide');
    const xml = fs.readTextSync(workDir + '/ppt/' + name);
    const text = (xml.match(/<a:t(?:\s[^>]*)?>[\s\S]*?<\/a:t>|<\/a:p>|<a:br\b[^>]*\/>/g) || [])
      .map((part: string) => part.startsWith('<a:t') ? part.replace(/<[^>]+>/g, '') : '\n').join('')
      .replace(/&#x([0-9a-fA-F]+);/g, (_match: string, hex: string) => String.fromCodePoint(parseInt(hex, 16)))
      .replace(/&#(\d+);/g, (_match: string, dec: string) => String.fromCodePoint(parseInt(dec, 10)))
      .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&apos;/g, "'").replace(/&amp;/g, '&').trim();
    total += text.length;
    if (total > 4000000) throw new Error('pptx_resource_limit');
    pages.push(text);
  }
  if (!pages.length) throw new Error('invalid_pptx');
  return JSON.stringify(pages);
}

@Concurrent
async function extractSpreadsheet(path: string, workDir: string): Promise<string> {
  const decode = (text: string): string => text
    .replace(/&#x([0-9a-fA-F]+);/g, (_match: string, hex: string) => String.fromCodePoint(parseInt(hex, 16)))
    .replace(/&#(\d+);/g, (_match: string, dec: string) => String.fromCodePoint(parseInt(dec, 10)))
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&apos;/g, "'")
    .replace(/&amp;/g, '&');
  // Same ZIP guard as DOCX: bounded expansion and no path escapes.
  const file = fs.openSync(path, fs.OpenMode.READ_ONLY);
  let bytes: Uint8Array;
  try {
    const size = fs.statSync(file.fd).size;
    if (size > 32 * 1024 * 1024) throw new Error('xlsx_resource_limit');
    const buffer = new ArrayBuffer(size);
    fs.readSync(file.fd, buffer);
    bytes = new Uint8Array(buffer);
  } finally { fs.closeSync(file); }
  const view = new DataView(bytes.buffer);
  let end = -1;
  for (let i = bytes.length - 22; i >= Math.max(0, bytes.length - 65557); i--) {
    if (view.getUint32(i, true) === 0x06054b50) { end = i; break; }
  }
  if (end < 0) throw new Error('invalid_xlsx');
  const count = view.getUint16(end + 10, true);
  let cursor = view.getUint32(end + 16, true);
  let expanded = 0;
  if (count > 4096) throw new Error('xlsx_resource_limit');
  const decoder = util.TextDecoder.create('utf-8');
  for (let i = 0; i < count; i++) {
    if (cursor + 46 > bytes.length || view.getUint32(cursor, true) !== 0x02014b50) throw new Error('invalid_xlsx');
    expanded += view.getUint32(cursor + 24, true);
    const length = view.getUint16(cursor + 28, true);
    const name = decoder.decodeToString(bytes.slice(cursor + 46, cursor + 46 + length));
    if (expanded > 64 * 1024 * 1024 || /(^[/\\]|(^|[/\\])\.\.([/\\]|$)|:)/.test(name)) throw new Error('unsafe_xlsx');
    cursor += 46 + length + view.getUint16(cursor + 30, true) + view.getUint16(cursor + 32, true);
  }
  await zlib.decompressFile(path, workDir);
  const shared: string[] = [];
  const sharedPath = workDir + '/xl/sharedStrings.xml';
  if (fs.accessSync(sharedPath)) {
    const xml = fs.readTextSync(sharedPath);
    for (const item of xml.match(/<si\b[^>]*>[\s\S]*?<\/si>/g) || []) {
      // Phonetic runs duplicate text and must not be indexed.
      const clean = item.replace(/<rPh\b[\s\S]*?<\/rPh>/g, '');
      const pieces = clean.match(/<t\b[^>]*>[\s\S]*?<\/t>/g) || [];
      shared.push(pieces.map((piece: string) => decode(piece.replace(/<[^>]+>/g, ''))).join(''));
    }
  }
  const sheetDir = workDir + '/xl/worksheets';
  if (!fs.accessSync(sheetDir)) throw new Error('invalid_xlsx');
  const sheets = fs.listFileSync(sheetDir).filter((name: string) => /^sheet\d+\.xml$/.test(name))
    .sort((a: string, b: string) => parseInt(a.slice(5), 10) - parseInt(b.slice(5), 10));
  if (!sheets.length) throw new Error('invalid_xlsx');
  const lines: string[] = [];
  let total = 0;
  for (let s = 0; s < sheets.length; s++) {
    lines.push('工作表 ' + (s + 1));
    const xml = fs.readTextSync(sheetDir + '/' + sheets[s]);
    for (const row of xml.match(/<row\b[^>]*>[\s\S]*?<\/row>/g) || []) {
      const cells: string[] = [];
      for (const cell of row.match(/<c\b[^>]*>[\s\S]*?<\/c>/g) || []) {
        const typeMatch = cell.match(/\bt="([^"]*)"/);
        const type = typeMatch ? typeMatch[1] : '';
        let value = '';
        if (type === 'inlineStr') {
          const pieces = cell.match(/<t\b[^>]*>[\s\S]*?<\/t>/g) || [];
          value = pieces.map((piece: string) => decode(piece.replace(/<[^>]+>/g, ''))).join('');
        } else {
          const cached = cell.match(/<v\b[^>]*>([\s\S]*?)<\/v>/);
          if (cached) {
            const raw = decode(cached[1]);
            value = type === 's' ? (shared[parseInt(raw, 10)] || '') : raw;
          }
        }
        value = value.replace(/[\r\n\t]+/g, ' ').trim();
        if (value) cells.push(value);
      }
      const line = cells.join(' | ');
      if (!line) continue;
      lines.push(line);
      total += line.length + 1;
      if (total > 4000000 || lines.length > 200000) break;
    }
    if (total > 4000000 || lines.length > 200000) break;
  }
  return lines.join('\n');
}

@Concurrent
async function renderOriginal(path: string, index: number, pdf: boolean): Promise<image.PixelMap> {
  if (!pdf) {
    const file = fs.openSync(path, fs.OpenMode.READ_ONLY);
    const source = image.createImageSource(file.fd);
    try {
      const info = await source.getImageInfo();
      const scale = Math.min(1, 1600 / Math.max(info.size.width, info.size.height));
      return await source.createPixelMap({ desiredSize: { width: Math.max(1, Math.round(info.size.width * scale)), height: Math.max(1, Math.round(info.size.height * scale)) } });
    } finally { source.release(); fs.closeSync(file); }
  }
  const document = new pdfService.PdfDocument();
  try {
    if (document.loadDocument(path) !== pdfService.ParseResult.PARSE_SUCCESS) throw new Error('无法打开原件');
    const page = document.getPage(index);
    try {
      const scale = Math.min(2, 1600 / Math.max(page.getWidth(), page.getHeight()));
      const matrix = new pdfService.PdfMatrix();
      matrix.x = 0; matrix.y = 0; matrix.width = Math.max(1, Math.ceil(page.getWidth() * scale)); matrix.height = Math.max(1, Math.ceil(page.getHeight() * scale)); matrix.rotate = 0;
      return page.getCustomPagePixelMap(matrix, false, true);
    } finally { page.release(); }
  } finally { document.releaseDocument(); }
}

// Read character geometry only; never add annotations or save the source document.
@Concurrent
async function locateOriginal(path: string, index: number, target: string, pdf: boolean, context: string, offset: number): Promise<string> {
  const needle = target.replace(/\s+/g, '');
  if (!needle) return '[]';
  const chars: string[] = [];
  const boxes: number[][] = [];
  if (pdf) {
    const document = new pdfService.PdfDocument();
    try {
      if (document.loadDocument(path) !== pdfService.ParseResult.PARSE_SUCCESS) return '[]';
      const page = document.getPage(index);
      try {
        const width = page.getWidth(); const height = page.getHeight();
        for (const object of page.getGraphicsObjects()) {
          if (object.type !== pdfService.GraphicsObjectType.OBJECT_TEXT) continue;
          const text = object as pdfService.TextObject;
          for (let i = 0; i < Math.min(text.charUnicodes.length, text.charRects.length); i++) {
            const character = String.fromCodePoint(text.charUnicodes[i]);
            if (/\s/.test(character)) continue;
            const rect = text.charRects[i];
            const left = Math.min(rect.left, rect.right) / width;
            const top = 1 - Math.max(rect.top, rect.bottom) / height;
            chars.push(character);
            boxes.push([left, top, Math.abs(rect.right - rect.left) / width, Math.abs(rect.top - rect.bottom) / height]);
          }
        }
      } finally { page.release(); }
    } finally { document.releaseDocument(); }
  }
  let start = TextAnchorMatcher.find(chars.join(''), target, context, offset);
  if (start < 0) {
    // Scanned pages have no character layer. Resolve the same passage against OCR lines.
    chars.splice(0); boxes.splice(0);
    let pixels: image.PixelMap;
    if (pdf) {
      const document = new pdfService.PdfDocument();
      try {
        if (document.loadDocument(path) !== pdfService.ParseResult.PARSE_SUCCESS) return '[]';
        const page = document.getPage(index);
        try {
          const scale = Math.min(2, 1600 / Math.max(page.getWidth(), page.getHeight()));
          const matrix = new pdfService.PdfMatrix();
          matrix.x = 0; matrix.y = 0; matrix.width = Math.ceil(page.getWidth() * scale); matrix.height = Math.ceil(page.getHeight() * scale); matrix.rotate = 0;
          pixels = page.getCustomPagePixelMap(matrix, false, false);
        } finally { page.release(); }
      } finally { document.releaseDocument(); }
    } else {
      const file = fs.openSync(path, fs.OpenMode.READ_ONLY);
      const source = image.createImageSource(file.fd);
      try { pixels = await source.createPixelMap(); } finally { source.release(); fs.closeSync(file); }
    }
    try {
      const size = (await pixels.getImageInfo()).size;
      const recognized = await textRecognition.recognizeText({ pixelMap: pixels });
      for (const block of recognized.blocks) {
        for (const line of block.lines) {
          if (!line.cornerPoints.length) continue;
          const xs = line.cornerPoints.map((point: textRecognition.PixelPoint) => point.x);
          const ys = line.cornerPoints.map((point: textRecognition.PixelPoint) => point.y);
          const box = [Math.min(...xs) / size.width, Math.min(...ys) / size.height,
            (Math.max(...xs) - Math.min(...xs)) / size.width, (Math.max(...ys) - Math.min(...ys)) / size.height];
          for (const character of line.value.replace(/\s+/g, '')) { chars.push(character); boxes.push(box); }
        }
      }
      start = TextAnchorMatcher.find(chars.join(''), target, context, offset);
    } finally { await pixels.release(); }
  }
  if (start < 0) return '[]';
  const characterStart = Array.from(chars.join('').slice(0, start)).length;
  const lines: number[][] = [];
  for (const box of boxes.slice(characterStart, characterStart + Array.from(needle).length)) {
    if (box[2] <= 0 || box[3] <= 0) continue;
    const last = lines.length ? lines[lines.length - 1] : null;
    if (last && Math.abs((last[1] + last[3] / 2) - (box[1] + box[3] / 2)) < Math.min(last[3], box[3]) * 0.5 && box[0] <= last[0] + last[2] + 0.025) {
      const right = Math.max(last[0] + last[2], box[0] + box[2]);
      const bottom = Math.max(last[1] + last[3], box[1] + box[3]);
      last[0] = Math.min(last[0], box[0]); last[1] = Math.min(last[1], box[1]);
      last[2] = right - last[0]; last[3] = bottom - last[1];
    } else lines.push(box.slice());
  }
  return JSON.stringify(lines);
}

@Concurrent
function extractLegacyOffice(path: string, format: string): string {
  const file = fs.openSync(path,fs.OpenMode.READ_ONLY);
  try {
    const size = fs.statSync(file.fd).size;
    if (size > 32 * 1024 * 1024) throw new Error('legacy_resource_limit');
    if (size < 8) throw new Error('invalid_compound_file');
    const buffer = new ArrayBuffer(size);
    if (fs.readSync(file.fd,buffer) !== size) throw new Error('truncated_compound_stream');
    return format === 'doc' ? LegacyOfficeParser.word(new Uint8Array(buffer))
      : JSON.stringify(LegacyOfficeParser.presentation(new Uint8Array(buffer)));
  } finally { fs.closeSync(file); }
}

@Concurrent
function prepareWordPreview(text: string): string {
  return JSON.stringify(WordPreviewContent.blocks(text));
}

export class DocumentProcessingService {
  public static async wordPreview(path: string, workDir: string): Promise<WordPreviewBlock[]> {
    const text = await DocumentProcessingService.legacyWord(path, workDir);
    if (!text.trim()) throw new Error('no_text');
    const serialized = await taskpool.execute(new taskpool.Task(prepareWordPreview, text)) as string;
    return JSON.parse(serialized) as WordPreviewBlock[];
  }
  private static ocrInit: Promise<void> | null = null;

  private static ensureOcr(): Promise<void> {
    if (!DocumentProcessingService.ocrInit) {
      DocumentProcessingService.ocrInit = textRecognition.init()
        .then(() => {})
        .catch((error: Error) => {
          hilog.error(0x0000, 'HCS.OCR', 'ocr init failed: %{public}s', (error.message || '').slice(0, 80));
        });
    }
    return DocumentProcessingService.ocrInit;
  }

  public static async locate(path: string, index: number, text: string, pdf: boolean, context: string = '', offset: number = -1): Promise<number[][]> {
    const serialized = await taskpool.execute(new taskpool.Task(locateOriginal, path, index, text, pdf, context, offset)) as string;
    return JSON.parse(serialized) as number[][];
  }
  public static async render(path: string, index: number, pdf: boolean): Promise<image.PixelMap> {
    return await taskpool.execute(new taskpool.Task(renderOriginal, path, index, pdf)) as image.PixelMap;
  }
  public static async countPages(path: string): Promise<number> {
    return await taskpool.execute(new taskpool.Task(pdfPageCount, path)) as number;
  }
  public static async extract(path: string, page: number, pdf: boolean): Promise<ExtractedPage> {
    if (!pdf) await DocumentProcessingService.ensureOcr();
    const serialized = await taskpool.execute(new taskpool.Task(extractPage, path, page, pdf)) as string;
    return JSON.parse(serialized) as ExtractedPage;
  }
  public static async word(path: string, workDir: string): Promise<string> {
    return await taskpool.execute(new taskpool.Task(extractWord, path, workDir)) as string;
  }
  public static async legacyWord(path: string, workDir: string = ''): Promise<string> {
    try {
      return await taskpool.execute(new taskpool.Task(extractLegacyOffice,path,'doc')) as string;
    } catch (error) {
      // A DOC suffix does not guarantee an OLE container. Reuse the fully
      // validated DOCX path when the signature identifies a ZIP container.
      if (workDir && safeImportErrorCode((error as Error).message) === 'doc_format_ooxml') {
        return await DocumentProcessingService.word(path, workDir);
      }
      throw error as Error;
    }
  }
  public static async legacyPresentation(path: string): Promise<string[]> {
    return JSON.parse(await taskpool.execute(new taskpool.Task(extractLegacyOffice,path,'ppt')) as string) as string[];
  }
  public static async spreadsheet(path: string, workDir: string): Promise<string> {
    return await taskpool.execute(new taskpool.Task(extractSpreadsheet, path, workDir)) as string;
  }
  public static async presentation(path: string, workDir: string): Promise<string[]> {
    return JSON.parse(await taskpool.execute(new taskpool.Task(extractPresentation, path, workDir)) as string) as string[];
  }
}
