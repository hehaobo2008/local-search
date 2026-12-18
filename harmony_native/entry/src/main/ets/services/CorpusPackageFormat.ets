// `.lsbundle` 冻结格式的纯逻辑：ZIP 目录解析、清单校验与条目匹配。
// 不依赖鸿蒙 Kit，可在主机侧用 Node 镜像执行；文件 IO、解压与发布由 CorpusPackageImporter 负责。
// 契约来源：contracts/mobile_corpus_package.md 与 mobile_corpus_package.schema.json。

export const PACKAGE_FORMAT: string = 'ls-package-1';
export const CORPUS_SCHEMA: string = 'ls-v2-1';
export const PARENT_SCHEMA_FULL: string = 'ls-parents-1';
export const PARENT_SCHEMA_SINGLE_ROW: string = 'single-row';
export const MANIFEST_ENTRY: string = 'manifest.json';
export const DB_ENTRY: string = 'ls_corpus.db';
export const VECTORS_ENTRY: string = 'vectors.f32';

export const MAX_ZIP_ENTRIES: number = 1024;
export const MAX_ZIP_PATH_CHARS: number = 512;
export const MAX_EXPANDED_BYTES: number = 512 * 1024 * 1024;
export const MAX_ENTRY_BYTES: number = 256 * 1024 * 1024;
export const MAX_MANIFEST_BYTES: number = 1024 * 1024;
export const MAX_DOCUMENTS: number = 64;

const HEX40: RegExp = /^[0-9a-f]{40}$/;
const HEX64: RegExp = /^[0-9a-f]{64}$/;
const ORIGINAL_PATH: RegExp = /^originals\/[0-9a-f]{64}\.pdf$/;
const CONTROL_CHARS: RegExp = /[\u0000-\u001f\u007f]/;

export interface ManifestDocument {
  doc_id: string;
  version_id: string;
  title: string;
  original_path: string;
  pdf_page_count: number;
}

export interface ManifestFile {
  path: string;
  bytes: number;
  sha256: string;
}

export interface MobileCorpusManifest {
  format: string;
  corpus_schema: string;
  parent_schema: string;
  source_revision: string;
  documents: ManifestDocument[];
  files: ManifestFile[];
}

export interface ManifestValidationResult {
  ok: boolean;
  code: string;
  manifest: MobileCorpusManifest | null;
}

interface ManifestDocumentDraft {
  doc_id?: string;
  version_id?: string;
  title?: string;
  original_path?: string;
  pdf_page_count?: number;
}

interface ManifestFileDraft {
  path?: string;
  bytes?: number;
  sha256?: string;
}

interface ManifestDraft {
  format?: string;
  corpus_schema?: string;
  parent_schema?: string;
  source_revision?: string;
  documents?: ManifestDocumentDraft[];
  files?: ManifestFileDraft[];
}

export interface ZipEntry {
  name: string;
  method: number;
  flags: number;
  compressedSize: number;
  uncompressedSize: number;
  localHeaderOffset: number;
  externalAttributes: number;
}

export interface ZipTailInfo {
  entryCount: number;
  centralDirectorySize: number;
  centralDirectoryOffset: number;
  commentLength: number;
}

export interface ZipByteReader {
  size(): number;
  read(offset: number, length: number): Uint8Array;
}

export interface ZipDirectory {
  entries: ZipEntry[];
  tail: ZipTailInfo;
}

export interface ManifestEntryBinding {
  file: ManifestFile;
  entry: ZipEntry;
}

export interface PackageEntryMatch {
  ok: boolean;
  code: string;
  manifestEntry: ZipEntry | null;
  bindings: ManifestEntryBinding[];
}

export interface DocumentBinding {
  document: ManifestDocument;
  file: ManifestFile;
}

function fail(code: string): ManifestValidationResult {
  return { ok: false, code: code, manifest: null };
}

function isObjectValue(value: object | null | undefined): boolean {
  return value !== null && value !== undefined && typeof value === 'object' && !Array.isArray(value);
}

function hasOnlyKeys(value: object, allowed: string[]): boolean {
  const keys: string[] = Object.keys(value);
  for (const key of keys) {
    if (!allowed.includes(key)) return false;
  }
  return true;
}

function isNonEmptyString(value: string | undefined): boolean {
  return value !== undefined && typeof value === 'string' && value.length > 0;
}

function validOriginalPath(value: string | undefined): boolean {
  return value !== undefined && typeof value === 'string' && ORIGINAL_PATH.test(value);
}

function validFileSha(value: string | undefined): boolean {
  return value !== undefined && typeof value === 'string' && HEX64.test(value);
}

function validFileBytes(value: number | undefined): boolean {
  return value !== undefined && typeof value === 'number' && Number.isInteger(value) && value >= 1;
}

// 严格 UTF-8 解码：拒绝孤立的续字节、过长编码、代理区码点与截断序列。
export function decodeUtf8Strict(bytes: Uint8Array): string {
  let out: string = '';
  let i: number = 0;
  while (i < bytes.length) {
    const first: number = bytes[i];
    let codePoint: number = 0;
    let need: number = 0;
    if (first <= 0x7f) {
      codePoint = first;
      need = 0;
    } else if (first >= 0xc2 && first <= 0xdf) {
      codePoint = first & 0x1f;
      need = 1;
    } else if (first >= 0xe0 && first <= 0xef) {
      codePoint = first & 0x0f;
      need = 2;
    } else if (first >= 0xf0 && first <= 0xf4) {
      codePoint = first & 0x07;
      need = 3;
    } else {
      throw new Error('utf8_invalid');
    }
    if (i + need >= bytes.length) throw new Error('utf8_truncated');
    for (let k: number = 1; k <= need; k++) {
      const next: number = bytes[i + k];
      if ((next & 0xc0) !== 0x80) throw new Error('utf8_invalid');
      codePoint = (codePoint << 6) | (next & 0x3f);
    }
    if (need === 2 && codePoint < 0x800) throw new Error('utf8_overlong');
    if (need === 3 && codePoint < 0x10000) throw new Error('utf8_overlong');
    if (codePoint >= 0xd800 && codePoint <= 0xdfff) throw new Error('utf8_surrogate');
    if (codePoint > 0x10ffff) throw new Error('utf8_range');
    out += String.fromCodePoint(codePoint);
    i += need + 1;
  }
  return out;
}

// 返回空字符串表示路径安全；否则返回稳定错误码。
export function validateZipEntryPath(path: string): string {
  if (path.length === 0) return 'zip_entry_path_empty';
  if (path.length > MAX_ZIP_PATH_CHARS) return 'zip_entry_path_too_long';
  if (path.endsWith('/')) return 'zip_entry_directory';
  if (path.startsWith('/') || path.startsWith('\\')) return 'zip_entry_path_absolute';
  if (path.indexOf('\\') >= 0) return 'zip_entry_path_separator';
  if (/^[A-Za-z]:/.test(path)) return 'zip_entry_path_drive';
  if (CONTROL_CHARS.test(path)) return 'zip_entry_path_control';
  if (path.normalize('NFC') !== path) return 'zip_entry_path_encoding';
  const parts: string[] = path.split('/');
  for (const part of parts) {
    if (part.length === 0) return 'zip_entry_path_empty_segment';
    if (part === '.' || part === '..') return 'zip_entry_path_traversal';
  }
  return '';
}

function readU16(bytes: Uint8Array, offset: number): number {
  return bytes[offset] | (bytes[offset + 1] << 8);
}

function readU32(bytes: Uint8Array, offset: number): number {
  return (bytes[offset] | (bytes[offset + 1] << 8) | (bytes[offset + 2] << 16)) + bytes[offset + 3] * 0x1000000;
}

export function findEndOfCentralDirectory(tail: Uint8Array, tailStart: number, fileSize: number): ZipTailInfo {
  if (fileSize < 22 || tail.length < 22) throw new Error('zip_truncated');
  let end: number = -1;
  const lowest: number = Math.max(0, tail.length - 22 - 65535);
  for (let i: number = tail.length - 22; i >= lowest; i--) {
    if (tail[i] === 0x50 && tail[i + 1] === 0x4b && tail[i + 2] === 0x05 && tail[i + 3] === 0x06) {
      const commentLength: number = readU16(tail, i + 20);
      if (i + 22 + commentLength === tail.length) {
        end = i;
        break;
      }
    }
  }
  if (end < 0) throw new Error('zip_eocd_missing');
  const diskNumber: number = readU16(tail, end + 4);
  const centralDisk: number = readU16(tail, end + 6);
  const entriesOnDisk: number = readU16(tail, end + 8);
  const entryCount: number = readU16(tail, end + 10);
  const cdSize: number = readU32(tail, end + 12);
  const cdOffset: number = readU32(tail, end + 16);
  const commentLength: number = readU16(tail, end + 20);
  if (diskNumber !== 0 || centralDisk !== 0 || entriesOnDisk !== entryCount) throw new Error('zip_multidisk');
  if (entryCount === 0xffff || cdSize === 0xffffffff || cdOffset === 0xffffffff) throw new Error('zip64_unsupported');
  if (entryCount === 0) throw new Error('zip_empty');
  if (entryCount > MAX_ZIP_ENTRIES) throw new Error('zip_entry_limit');
  const absoluteCdOffset: number = cdOffset;
  if (absoluteCdOffset + cdSize > tailStart) throw new Error('zip_cd_range');
  if (absoluteCdOffset < 0) throw new Error('zip_cd_range');
  return { entryCount: entryCount, centralDirectorySize: cdSize, centralDirectoryOffset: absoluteCdOffset,
    commentLength: commentLength };
}

export function parseCentralDirectory(bytes: Uint8Array, tail: ZipTailInfo, fileSize: number): ZipEntry[] {
  const entries: ZipEntry[] = [];
  const names: Set<string> = new Set<string>();
  const folded: Set<string> = new Set<string>();
  let cursor: number = 0;
  let expanded: number = 0;
  for (let index: number = 0; index < tail.entryCount; index++) {
    if (cursor + 46 > bytes.length) throw new Error('zip_cd_truncated');
    if (!(bytes[cursor] === 0x50 && bytes[cursor + 1] === 0x4b && bytes[cursor + 2] === 0x01 && bytes[cursor + 3] === 0x02)) {
      throw new Error('zip_cd_invalid');
    }
    const flags: number = readU16(bytes, cursor + 8);
    const method: number = readU16(bytes, cursor + 10);
    const compressedSize: number = readU32(bytes, cursor + 20);
    const uncompressedSize: number = readU32(bytes, cursor + 24);
    const nameLength: number = readU16(bytes, cursor + 28);
    const extraLength: number = readU16(bytes, cursor + 30);
    const commentLength: number = readU16(bytes, cursor + 32);
    const diskStart: number = readU16(bytes, cursor + 34);
    const externalAttributes: number = readU32(bytes, cursor + 38);
    const localHeaderOffset: number = readU32(bytes, cursor + 42);
    if (cursor + 46 + nameLength + extraLength + commentLength > bytes.length) throw new Error('zip_cd_truncated');
    if ((flags & 0x0001) !== 0) throw new Error('zip_entry_encrypted');
    if (method !== 0 && method !== 8) throw new Error('zip_entry_method');
    if (diskStart !== 0) throw new Error('zip_entry_disk');
    if ((externalAttributes >>> 16 & 0xf000) === 0xa000) throw new Error('zip_entry_symlink');
    const nameBytes: Uint8Array = bytes.slice(cursor + 46, cursor + 46 + nameLength);
    let name: string = '';
    try {
      name = decodeUtf8Strict(nameBytes);
    } catch (_) {
      throw new Error('zip_entry_name_utf8');
    }
    const pathError: string = validateZipEntryPath(name);
    if (pathError !== '') throw new Error(pathError);
    if (names.has(name)) throw new Error('zip_entry_duplicate');
    const foldedName: string = name.toLowerCase();
    if (folded.has(foldedName)) throw new Error('zip_entry_duplicate');
    names.add(name);
    folded.add(foldedName);
    if (uncompressedSize < 1) throw new Error('zip_entry_empty');
    if (uncompressedSize > MAX_ENTRY_BYTES) throw new Error('zip_entry_too_large');
    expanded += uncompressedSize;
    if (expanded > MAX_EXPANDED_BYTES) throw new Error('zip_expanded_limit');
    if (localHeaderOffset >= fileSize) throw new Error('zip_entry_offset');
    entries.push({
      name: name, method: method, flags: flags, compressedSize: compressedSize,
      uncompressedSize: uncompressedSize, localHeaderOffset: localHeaderOffset,
      externalAttributes: externalAttributes
    });
    cursor += 46 + nameLength + extraLength + commentLength;
  }
  if (cursor !== bytes.length) throw new Error('zip_cd_trailing');
  return entries;
}

export function validateLocalHeaders(entries: ZipEntry[], reader: ZipByteReader, tail: ZipTailInfo): void {
  const ordered: ZipEntry[] = entries.slice().sort((a: ZipEntry, b: ZipEntry): number => a.localHeaderOffset - b.localHeaderOffset);
  let previousEnd: number = 0;
  for (const entry of ordered) {
    if (entry.localHeaderOffset < previousEnd) throw new Error('zip_entry_overlap');
    const local: Uint8Array = reader.read(entry.localHeaderOffset, 30);
    if (!(local[0] === 0x50 && local[1] === 0x4b && local[2] === 0x03 && local[3] === 0x04)) throw new Error('zip_local_invalid');
    const localFlags: number = readU16(local, 6);
    const localMethod: number = readU16(local, 8);
    const localCompressed: number = readU32(local, 18);
    const localUncompressed: number = readU32(local, 22);
    const nameLength: number = readU16(local, 26);
    const extraLength: number = readU16(local, 28);
    if (localFlags !== entry.flags || localMethod !== entry.method) throw new Error('zip_local_mismatch');
    if ((localFlags & 0x0008) === 0) {
      if (localCompressed !== entry.compressedSize || localUncompressed !== entry.uncompressedSize) throw new Error('zip_local_mismatch');
    }
    if (entry.localHeaderOffset + 30 + nameLength + extraLength > reader.size()) throw new Error('zip_local_range');
    const localNameBytes: Uint8Array = reader.read(entry.localHeaderOffset + 30, nameLength);
    let localName: string = '';
    try {
      localName = decodeUtf8Strict(localNameBytes);
    } catch (_) {
      throw new Error('zip_local_invalid');
    }
    if (localName !== entry.name) throw new Error('zip_local_name_mismatch');
    const dataStart: number = entry.localHeaderOffset + 30 + nameLength + extraLength;
    const dataEnd: number = dataStart + entry.compressedSize;
    if (dataEnd > reader.size() || dataEnd > tail.centralDirectoryOffset) throw new Error('zip_local_range');
    previousEnd = dataEnd;
  }
}

export function parseZipPackage(reader: ZipByteReader): ZipDirectory {
  const fileSize: number = reader.size();
  if (fileSize < 22) throw new Error('zip_truncated');
  const tailLength: number = Math.min(fileSize, 22 + 65535);
  const tailStart: number = fileSize - tailLength;
  const tailBytes: Uint8Array = reader.read(tailStart, tailLength);
  if (tailBytes.length !== tailLength) throw new Error('zip_truncated');
  const tail: ZipTailInfo = findEndOfCentralDirectory(tailBytes, tailStart, fileSize);
  if (tail.centralDirectorySize < 46 || tail.centralDirectorySize > 16 * 1024 * 1024) throw new Error('zip_cd_size');
  const centralBytes: Uint8Array = reader.read(tail.centralDirectoryOffset, tail.centralDirectorySize);
  if (centralBytes.length !== tail.centralDirectorySize) throw new Error('zip_cd_truncated');
  const entries: ZipEntry[] = parseCentralDirectory(centralBytes, tail, fileSize);
  validateLocalHeaders(entries, reader, tail);
  return { entries: entries, tail: tail };
}

function validDocumentDraft(value: ManifestDocumentDraft): boolean {
  if (!isNonEmptyString(value.doc_id) || (value.doc_id as string).length > 256) return false;
  if (!isNonEmptyString(value.version_id) || (value.version_id as string).length > 128) return false;
  if (!isNonEmptyString(value.title) || (value.title as string).length > 512) return false;
  if (!validOriginalPath(value.original_path)) return false;
  if (value.pdf_page_count === undefined || typeof value.pdf_page_count !== 'number' ||
    !Number.isInteger(value.pdf_page_count) || value.pdf_page_count < 1 || value.pdf_page_count > 100000) return false;
  return true;
}

function validFileDraft(value: ManifestFileDraft): boolean {
  if (!isNonEmptyString(value.path)) return false;
  const path: string = value.path as string;
  if (path !== DB_ENTRY && path !== VECTORS_ENTRY && !ORIGINAL_PATH.test(path)) return false;
  if (!validFileBytes(value.bytes)) return false;
  if (!validFileSha(value.sha256)) return false;
  return true;
}

// 清单校验严格按 JSON Schema：拒绝未知字段、重复文档组合、未引用的原件与缺失的核心文件。
export function validateManifestText(text: string): ManifestValidationResult {
  if (text.length === 0) return fail('manifest_empty');
  if (text.length > MAX_MANIFEST_BYTES) return fail('manifest_too_large');
  let raw: ManifestDraft;
  try {
    raw = JSON.parse(text) as ManifestDraft;
  } catch (_) {
    return fail('manifest_invalid_json');
  }
  if (!isObjectValue(raw as object)) return fail('manifest_not_object');
  if (!hasOnlyKeys(raw as object, ['format', 'corpus_schema', 'parent_schema', 'source_revision', 'documents', 'files'])) {
    return fail('manifest_unknown_field');
  }
  if (raw.format !== PACKAGE_FORMAT) return fail('manifest_format');
  if (raw.corpus_schema !== CORPUS_SCHEMA) return fail('manifest_corpus_schema');
  if (raw.parent_schema !== PARENT_SCHEMA_FULL && raw.parent_schema !== PARENT_SCHEMA_SINGLE_ROW) return fail('manifest_parent_schema');
  if (typeof raw.source_revision !== 'string' || !HEX40.test(raw.source_revision)) return fail('manifest_source_revision');
  if (!Array.isArray(raw.documents) || raw.documents.length < 1 || raw.documents.length > MAX_DOCUMENTS) {
    return fail('manifest_documents_missing');
  }
  if (!Array.isArray(raw.files) || raw.files.length < 3) return fail('manifest_files_missing');

  const documents: ManifestDocument[] = [];
  const pairs: Set<string> = new Set<string>();
  const originals: Set<string> = new Set<string>();
  for (const draft of raw.documents) {
    if (!isObjectValue(draft as object)) return fail('manifest_document_invalid');
    if (!hasOnlyKeys(draft as object, ['doc_id', 'version_id', 'title', 'original_path', 'pdf_page_count'])) {
      return fail('manifest_document_unknown_field');
    }
    if (!validDocumentDraft(draft)) return fail('manifest_document_invalid');
    const document: ManifestDocument = {
      doc_id: draft.doc_id as string, version_id: draft.version_id as string, title: draft.title as string,
      original_path: draft.original_path as string, pdf_page_count: draft.pdf_page_count as number
    };
    const pair: string = document.doc_id + '\u0000' + document.version_id;
    if (pairs.has(pair)) return fail('manifest_document_duplicate');
    pairs.add(pair);
    if (originals.has(document.original_path)) return fail('manifest_document_original_duplicate');
    originals.add(document.original_path);
    documents.push(document);
  }

  const files: ManifestFile[] = [];
  const paths: Set<string> = new Set<string>();
  for (const draft of raw.files) {
    if (!isObjectValue(draft as object)) return fail('manifest_file_invalid');
    if (!hasOnlyKeys(draft as object, ['path', 'bytes', 'sha256'])) return fail('manifest_file_unknown_field');
    if (!validFileDraft(draft)) return fail('manifest_file_invalid');
    const file: ManifestFile = { path: draft.path as string, bytes: draft.bytes as number, sha256: draft.sha256 as string };
    if (paths.has(file.path)) return fail('manifest_file_duplicate');
    paths.add(file.path);
    files.push(file);
  }
  if (!paths.has(DB_ENTRY) || !paths.has(VECTORS_ENTRY)) return fail('manifest_files_required');
  for (const originalPath of originals) {
    if (!paths.has(originalPath)) return fail('manifest_original_file_missing');
  }
  for (const file of files) {
    if (ORIGINAL_PATH.test(file.path) && !originals.has(file.path)) return fail('manifest_original_unreferenced');
    if (ORIGINAL_PATH.test(file.path)) {
      const base: string = file.path.substring('originals/'.length, file.path.length - '.pdf'.length);
      if (base !== file.sha256) return fail('manifest_original_name_hash');
    }
  }
  const manifest: MobileCorpusManifest = {
    format: PACKAGE_FORMAT, corpus_schema: CORPUS_SCHEMA, parent_schema: raw.parent_schema as string,
    source_revision: raw.source_revision, documents: documents, files: files
  };
  return { ok: true, code: '', manifest: manifest };
}

// 清单与 ZIP 中央目录一一对应：拒绝额外条目、缺失条目与长度不一致。
export function matchManifestEntries(entries: ZipEntry[], manifest: MobileCorpusManifest): PackageEntryMatch {
  const byName: Map<string, ZipEntry> = new Map<string, ZipEntry>();
  for (const entry of entries) byName.set(entry.name, entry);
  const manifestEntry: ZipEntry | undefined = byName.get(MANIFEST_ENTRY);
  if (manifestEntry === undefined) return { ok: false, code: 'package_manifest_entry_missing', manifestEntry: null, bindings: [] };
  const allowed: Set<string> = new Set<string>();
  allowed.add(MANIFEST_ENTRY);
  const bindings: ManifestEntryBinding[] = [];
  for (const file of manifest.files) {
    if (!allowed.add(file.path)) return { ok: false, code: 'manifest_file_duplicate', manifestEntry: manifestEntry, bindings: [] };
    const entry: ZipEntry | undefined = byName.get(file.path);
    if (entry === undefined) return { ok: false, code: 'package_entry_missing', manifestEntry: manifestEntry, bindings: [] };
    if (entry.uncompressedSize !== file.bytes) return { ok: false, code: 'package_entry_length', manifestEntry: manifestEntry, bindings: [] };
    bindings.push({ file: file, entry: entry });
  }
  for (const entry of entries) {
    if (!allowed.has(entry.name)) return { ok: false, code: 'package_entry_extra', manifestEntry: manifestEntry, bindings: [] };
  }
  return { ok: true, code: '', manifestEntry: manifestEntry, bindings: bindings };
}

export function findDocument(documents: ManifestDocument[], docId: string, versionId: string): ManifestDocument | null {
  for (const document of documents) {
    if (document.doc_id === docId && document.version_id === versionId) return document;
  }
  return null;
}

export function findDocumentFile(manifest: MobileCorpusManifest, document: ManifestDocument): ManifestFile | null {
  for (const file of manifest.files) {
    if (file.path === document.original_path) return file;
  }
  return null;
}

export function documentBinding(manifest: MobileCorpusManifest, docId: string, versionId: string): DocumentBinding | null {
  const document: ManifestDocument | null = findDocument(manifest.documents, docId, versionId);
  if (document === null) return null;
  const file: ManifestFile | null = findDocumentFile(manifest, document);
  if (file === null) return null;
  return { document: document, file: file };
}

// PDF 文件头尾粗检；页数由设备 PDFKit 或主机镜像另行核对。
export function validatePdfEnvelope(head: Uint8Array, tail: Uint8Array): string {
  if (head.length < 8) return 'pdf_truncated';
  if (!(head[0] === 0x25 && head[1] === 0x50 && head[2] === 0x44 && head[3] === 0x46 && head[4] === 0x2d)) {
    return 'pdf_signature';
  }
  const text: string = decodeAscii(tail);
  if (text.indexOf('%%EOF') < 0) return 'pdf_eof_missing';
  return '';
}

function decodeAscii(bytes: Uint8Array): string {
  let out: string = '';
  for (let i: number = 0; i < bytes.length; i++) out += String.fromCharCode(bytes[i]);
  return out;
}

export function formatImportError(error: Error): string {
  const message: string = error.message || '';
  const token: string = message.split(':')[0].trim();
  if (/^[a-z][a-z0-9_]{0,63}$/.test(token)) return token;
  return 'package_import_failed';
}