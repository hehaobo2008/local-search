// `.lsbundle` 导入服务：授权 URI → 沙箱暂存 → ZIP 路径/长度/SHA-256 校验 → 语料深度校验 → 原子发布。
// 失败、重复、取消或中断都不会切换活动包；旧语料继续可查。发布目录只增不删。
import { common } from '@kit.AbilityKit';
import { fileIo as fs, hash } from '@kit.CoreFileKit';
import { zlib } from '@kit.BasicServicesKit';
import { pdfService } from '@kit.PDFKit';
import { hilog } from '@kit.PerformanceAnalysisKit';
import {
  DB_ENTRY, MAX_MANIFEST_BYTES, ManifestDocument, ManifestEntryBinding, MobileCorpusManifest,
  PackageEntryMatch, ZipByteReader, ZipDirectory, decodeUtf8Strict, formatImportError, matchManifestEntries,
  parseZipPackage, validateManifestText, validatePdfEnvelope
} from './CorpusPackageFormat';
import {
  CorpusPackageRecord, CorpusPackageRegistry, PACKAGE_ROOT_NAME, PublishedOriginalRef, manifestFromRecord
} from './CorpusPackageRegistry';
import { SqliteClauseStore, StartupReport } from './SqliteClauseStore';
import { BundledModelIdentity } from './BundledModelIdentity';

const MAX_ARCHIVE_BYTES: number = 512 * 1024 * 1024;
const COPY_CHUNK_BYTES: number = 1024 * 1024;
const PDF_TAIL_BYTES: number = 2048;

export class CorpusImportCancellation {
  private cancelled: boolean = false;
  public cancel(): void { this.cancelled = true; }
  public isCancelled(): boolean { return this.cancelled; }
}

export interface CorpusPackageImportOptions {
  expectedModelSha256?: string;
  activate?: boolean;
  cancellation?: CorpusImportCancellation;
}

export interface CorpusPackageImportResult {
  ok: boolean;
  code: string;
  detail: string;
  cancelled: boolean;
  duplicate: boolean;
  packageId: string;
  archiveSha256: string;
  customDir: string;
  packageDir: string;
  manifest: MobileCorpusManifest | null;
  documents: ManifestDocument[];
  fileCount: number;
  bytes: number;
  startup: StartupReport | null;
}

interface CopyResult {
  sha256: string;
  bytes: number;
}

class SandboxZipByteReader implements ZipByteReader {
  private fd: number;
  private fileSize: number;

  public constructor(fd: number, fileSize: number) {
    this.fd = fd;
    this.fileSize = fileSize;
  }

  public size(): number { return this.fileSize; }

  public read(offset: number, length: number): Uint8Array {
    if (offset < 0 || length <= 0 || offset + length > this.fileSize) throw new Error('zip_truncated');
    fs.lseek(this.fd, offset, fs.WhenceType.SEEK_SET);
    const buffer: ArrayBuffer = new ArrayBuffer(length);
    const got: number = fs.readSync(this.fd, buffer, { offset: 0, length: length });
    if (got !== length) throw new Error('zip_truncated');
    return new Uint8Array(buffer, 0, got);
  }
}

function emptyResult(code: string, detail: string, cancelled: boolean): CorpusPackageImportResult {
  return {
    ok: false, code: code, detail: detail, cancelled: cancelled, duplicate: false,
    packageId: '', archiveSha256: '', customDir: '', packageDir: '', manifest: null,
    documents: [], fileCount: 0, bytes: 0, startup: null
  };
}

export class CorpusPackageImporter {
  private context: common.UIAbilityContext;
  private registry: CorpusPackageRegistry;

  public constructor(context: common.UIAbilityContext) {
    this.context = context;
    this.registry = new CorpusPackageRegistry(context);
    this.registry.cleanupStaging();
  }

  public listPublished(): CorpusPackageRecord[] { return this.registry.listPublished(); }
  public activePackage(): CorpusPackageRecord | null { return this.registry.active(); }
  public activatePackage(packageId: string): boolean { return this.registry.activate(packageId); }
  public originalFor(docId: string, versionId: string): PublishedOriginalRef | null {
    return this.registry.originalFor(docId, versionId);
  }

  // 总控接线：导入并（默认）切换活动包。返回稳定 code 与可继续打开所用的 customDir。
  public async importPackage(uri: string, options?: CorpusPackageImportOptions): Promise<CorpusPackageImportResult> {
    const opts: CorpusPackageImportOptions = options === undefined ? {} : options;
    const cancellation: CorpusImportCancellation = opts.cancellation === undefined ? new CorpusImportCancellation() : opts.cancellation;
    const activate: boolean = opts.activate === undefined ? true : opts.activate;
    const cleanUri: string = uri.split('?')[0];
    if (!/\.lsbundle$/i.test(cleanUri)) return emptyResult('package_extension_invalid', cleanUri, false);

    const nonce: number = Math.floor(Math.random() * 1000000);
    const stagingName: string = 'stg-' + Date.now() + '-' + nonce;
    const stagingRoot: string = this.registry.packageRoot() + '/' + stagingName;
    const unpackDir: string = stagingRoot + '/unpack';
    const sourceCopy: string = stagingRoot + '/source.lsbundle';
    let packageId: string = '';
    let actualBytes: number = 0;
    try {
      this.registry.ensureRoot();
      fs.mkdirSync(unpackDir, true);
      const expectedModel: string = opts.expectedModelSha256 !== undefined && opts.expectedModelSha256.length > 0
        ? opts.expectedModelSha256.toLowerCase()
        : await BundledModelIdentity.sha256(this.context);
      const copied: CopyResult = await this.copyToSandbox(uri, sourceCopy, cancellation);
      packageId = copied.sha256;
      actualBytes = copied.bytes;

      const duplicateRecord: CorpusPackageRecord | null = this.registry.readRecord(packageId);
      if (duplicateRecord !== null) {
        if (activate) this.registry.activate(packageId);
        return {
          ok: true, code: '', detail: '', cancelled: false, duplicate: true,
          packageId: packageId, archiveSha256: packageId, customDir: this.registry.customDir(packageId),
          packageDir: this.registry.packageDir(packageId), manifest: manifestFromRecord(duplicateRecord),
          documents: duplicateRecord.documents, fileCount: duplicateRecord.files.length,
          bytes: duplicateRecord.total_bytes > 0 ? duplicateRecord.total_bytes : actualBytes, startup: null
        };
      }

      const sourceFd: number = fs.openSync(sourceCopy, fs.OpenMode.READ_ONLY).fd;
      let directory: ZipDirectory;
      try {
        directory = parseZipPackage(new SandboxZipByteReader(sourceFd, actualBytes));
      } finally { fs.closeSync(sourceFd); }
      if (cancellation.isCancelled()) throw new Error('import_cancelled');

      await zlib.decompressFile(sourceCopy, unpackDir);
      if (cancellation.isCancelled()) throw new Error('import_cancelled');

      const manifestText: string = CorpusPackageImporter.readUtf8File(unpackDir + '/manifest.json', MAX_MANIFEST_BYTES);
      const validation = validateManifestText(manifestText);
      if (!validation.ok || validation.manifest === null) throw new Error(validation.code);
      const manifest: MobileCorpusManifest = validation.manifest;
      this.assertNoVersionConflict(packageId, manifest);

      const matched: PackageEntryMatch = matchManifestEntries(directory.entries, manifest);
      if (!matched.ok) throw new Error(matched.code);

      for (const binding of matched.bindings) {
        if (cancellation.isCancelled()) throw new Error('import_cancelled');
        await this.verifyExtractedFile(unpackDir + '/' + binding.file.path, binding);
      }
      for (const document of manifest.documents) {
        if (cancellation.isCancelled()) throw new Error('import_cancelled');
        await CorpusPackageImporter.verifyPdf(unpackDir + '/' + document.original_path, document.pdf_page_count);
      }
      if (cancellation.isCancelled()) throw new Error('import_cancelled');

      const store: SqliteClauseStore = new SqliteClauseStore();
      const relativeDir: string = PACKAGE_ROOT_NAME + '/' + stagingName + '/unpack';
      let startup: StartupReport;
      try {
        startup = await store.openExternal(this.context, {
          customDir: relativeDir, expectedModelSha256: expectedModel, manifest: manifest
        });
      } finally { await store.close(); }
      if (!startup.ok) {
        let failed: string = 'package_corpus_invalid';
        for (const check of startup.checks) {
          if (!check.ok) { failed = 'package_corpus_' + check.name; break; }
        }
        throw new Error(failed);
      }

      const record: CorpusPackageRecord = {
        package_id: packageId,
        archive_sha256: packageId,
        published_at: new Date().toISOString(),
        parent_schema: manifest.parent_schema,
        source_revision: manifest.source_revision,
        documents: manifest.documents,
        files: manifest.files,
        total_bytes: actualBytes
      };
      this.registry.writeRecord(unpackDir, record);
      const finalDir: string = this.registry.packageDir(packageId);
      fs.renameSync(unpackDir, finalDir);
      if (activate && !this.registry.activate(packageId)) throw new Error('package_activate_failed');
      return {
        ok: true, code: '', detail: '', cancelled: false, duplicate: false,
        packageId: packageId, archiveSha256: packageId, customDir: this.registry.customDir(packageId),
        packageDir: finalDir, manifest: manifest, documents: manifest.documents,
        fileCount: manifest.files.length, bytes: actualBytes, startup: startup
      };
    } catch (error) {
      const code: string = formatImportError(error as Error);
      const cancelled: boolean = code === 'import_cancelled' || cancellation.isCancelled();
      if (code !== 'import_cancelled') {
        hilog.warn(0x0000, 'HCS.Import', 'package import rejected code=%{public}s', code);
      }
      return emptyResult(cancelled ? 'import_cancelled' : code, String((error as Error).message || '').slice(0, 160), cancelled);
    } finally {
      try { if (fs.accessSync(stagingRoot)) fs.rmdirSync(stagingRoot); } catch (_) { /* 残留暂存由下次启动清理 */ }
    }
  }

  public async importFromUri(uri: string, options?: CorpusPackageImportOptions): Promise<CorpusPackageImportResult> {
    return this.importPackage(uri, options);
  }

  // 打开已发布包：优先使用真实模型哈希，避免调用方漏传时跳过模型校验。
  public async openPublishedStore(packageId: string, expectedModelSha256?: string): Promise<SqliteClauseStore | null> {
    const record: CorpusPackageRecord | null = this.registry.readRecord(packageId);
    if (record === null) return null;
    const model: string = expectedModelSha256 !== undefined && expectedModelSha256.length > 0
      ? expectedModelSha256.toLowerCase() : await BundledModelIdentity.sha256(this.context);
    const store: SqliteClauseStore = new SqliteClauseStore();
    const report: StartupReport = await store.openExternal(this.context, {
      customDir: this.registry.customDir(packageId), expectedModelSha256: model, manifest: manifestFromRecord(record)
    });
    if (!report.ok) { await store.close(); return null; }
    return store;
  }

  public async openActiveStore(expectedModelSha256?: string): Promise<SqliteClauseStore | null> {
    const active = this.registry.active();
    if (active === null) return null;
    return this.openPublishedStore(active.package_id, expectedModelSha256);
  }

  private assertNoVersionConflict(packageId: string, manifest: MobileCorpusManifest): void {
    for (const record of this.registry.listPublished()) {
      if (record.package_id === packageId) continue;
      for (const existing of record.documents) {
        for (const incoming of manifest.documents) {
          if (existing.doc_id === incoming.doc_id && existing.version_id === incoming.version_id) {
            throw new Error('package_version_conflict');
          }
        }
      }
    }
  }

  private async copyToSandbox(uri: string, target: string, cancellation: CorpusImportCancellation): Promise<CopyResult> {
    const input = fs.openSync(uri, fs.OpenMode.READ_ONLY);
    let output = -1;
    let copied: number = 0;
    try {
      const stat = fs.statSync(input.fd);
      if (stat.size <= 0) throw new Error('package_empty');
      if (stat.size > MAX_ARCHIVE_BYTES) throw new Error('package_too_large');
      output = fs.openSync(target, fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY | fs.OpenMode.TRUNC).fd;
      const hasher = hash.createHash('sha256');
      const buffer: ArrayBuffer = new ArrayBuffer(COPY_CHUNK_BYTES);
      let chunkIndex: number = 0;
      while (true) {
        if (cancellation.isCancelled()) throw new Error('import_cancelled');
        const read: number = fs.readSync(input.fd, buffer, { offset: 0, length: COPY_CHUNK_BYTES });
        if (read <= 0) break;
        copied += read;
        if (copied > MAX_ARCHIVE_BYTES) throw new Error('package_too_large');
        hasher.update(buffer.slice(0, read));
        CorpusPackageImporter.writeAll(output, buffer, read);
        chunkIndex++;
        if ((chunkIndex & 7) === 0) await new Promise<void>((resolve: () => void) => { setTimeout(resolve, 0); });
      }
      fs.fsyncSync(output);
      const digest: string = hasher.digest().toLowerCase();
      if (!/^[0-9a-f]{64}$/.test(digest)) throw new Error('package_hash_invalid');
      return { sha256: digest, bytes: copied };
    } finally {
      fs.closeSync(input);
      if (output >= 0) fs.closeSync(output);
    }
  }

  private static writeAll(fd: number, buffer: ArrayBuffer, length: number): void {
    let written: number = 0;
    while (written < length) {
      const part: ArrayBuffer = buffer.slice(written, length);
      const count: number = fs.writeSync(fd, part);
      if (count <= 0) throw new Error('package_write_incomplete');
      written += count;
    }
  }

  private static readUtf8File(path: string, maxBytes: number): string {
    const stat = fs.statSync(path);
    if (stat.size <= 0 || stat.size > maxBytes) throw new Error('manifest_too_large');
    const file = fs.openSync(path, fs.OpenMode.READ_ONLY);
    try {
      const buffer: ArrayBuffer = new ArrayBuffer(stat.size);
      const read: number = fs.readSync(file.fd, buffer, { offset: 0, length: stat.size });
      if (read !== stat.size) throw new Error('manifest_truncated');
      return decodeUtf8Strict(new Uint8Array(buffer, 0, read));
    } finally { fs.closeSync(file); }
  }

  private async verifyExtractedFile(path: string, binding: ManifestEntryBinding): Promise<void> {
    const stat = fs.lstatSync(path);
    if (stat.isSymbolicLink()) throw new Error('package_entry_symlink');
    if (!stat.isFile()) throw new Error('package_entry_not_file');
    if (stat.size !== binding.file.bytes) throw new Error('package_entry_length');
    const digest: string = (await hash.hash(path, 'sha256')).toLowerCase();
    if (digest !== binding.file.sha256) throw new Error('package_entry_sha256');
  }

  private static async verifyPdf(path: string, expectedPages: number): Promise<void> {
    const stat = fs.statSync(path);
    if (stat.size < 32 || stat.size > 256 * 1024 * 1024) throw new Error('package_pdf_invalid');
    const file = fs.openSync(path, fs.OpenMode.READ_ONLY);
    try {
      const head: ArrayBuffer = new ArrayBuffer(8);
      fs.lseek(file.fd, 0, fs.WhenceType.SEEK_SET);
      const headRead: number = fs.readSync(file.fd, head, { offset: 0, length: 8 });
      const tailLength: number = Math.min(PDF_TAIL_BYTES, stat.size);
      const tail: ArrayBuffer = new ArrayBuffer(tailLength);
      fs.lseek(file.fd, stat.size - tailLength, fs.WhenceType.SEEK_SET);
      const tailRead: number = fs.readSync(file.fd, tail, { offset: 0, length: tailLength });
      const envelope: string = validatePdfEnvelope(new Uint8Array(head, 0, headRead), new Uint8Array(tail, 0, tailRead));
      if (envelope !== '') throw new Error('package_pdf_invalid');
    } finally { fs.closeSync(file); }
    const document = new pdfService.PdfDocument();
    let pageCount: number = -1;
    try {
      const parsed = document.loadDocument(path);
      if (parsed !== pdfService.ParseResult.PARSE_SUCCESS) throw new Error('package_pdf_invalid');
      pageCount = document.getPageCount();
    } catch (_) {
      throw new Error('package_pdf_invalid');
    } finally { document.releaseDocument(); }
    if (pageCount !== expectedPages) throw new Error('package_pdf_page_count');
  }
}
