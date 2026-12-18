// 已发布资料包目录与活动指针。所有写入都在应用沙箱 databaseDir/rdb/ls_packages 内。
// 发布使用“暂存目录完成校验 → rename 成正式目录 → 原子更新 active.json”的顺序；旧的已验证包永不删除。
import { common } from '@kit.AbilityKit';
import { fileIo as fs } from '@kit.CoreFileKit';
import { util } from '@kit.ArkTS';
import {
  ManifestDocument, ManifestFile, MobileCorpusManifest, PACKAGE_FORMAT, CORPUS_SCHEMA
} from './CorpusPackageFormat';

export const PACKAGE_ROOT_NAME: string = 'ls_packages';
export const ACTIVE_POINTER_NAME: string = 'active.json';
export const PACKAGE_RECORD_NAME: string = 'package-record.json';

export interface CorpusPackageRecord {
  package_id: string;
  archive_sha256: string;
  published_at: string;
  parent_schema: string;
  source_revision: string;
  documents: ManifestDocument[];
  files: ManifestFile[];
  total_bytes: number;
}

export interface ActivePackagePointer {
  package_id: string;
  previous_package_id: string;
  updated_at: string;
}

export interface PublishedOriginalRef {
  packageId: string;
  docId: string;
  versionId: string;
  title: string;
  relativePath: string;
  absolutePath: string;
  pdfPageCount: number;
  sha256: string;
}

interface RecordDraft {
  package_id?: string;
  archive_sha256?: string;
  published_at?: string;
  parent_schema?: string;
  source_revision?: string;
  documents?: ManifestDocument[];
  files?: ManifestFile[];
  total_bytes?: number;
}

function isSafePackageId(packageId: string): boolean {
  return /^[0-9a-f]{64}$/.test(packageId);
}

export function manifestFromRecord(record: CorpusPackageRecord): MobileCorpusManifest {
  return {
    format: PACKAGE_FORMAT,
    corpus_schema: CORPUS_SCHEMA,
    parent_schema: record.parent_schema,
    source_revision: record.source_revision,
    documents: record.documents,
    files: record.files
  };
}

export class CorpusPackageRegistry {
  private rootDir: string;

  public constructor(context: common.UIAbilityContext) {
    this.rootDir = context.databaseDir + '/rdb/' + PACKAGE_ROOT_NAME;
  }

  public packageRoot(): string { return this.rootDir; }

  public ensureRoot(): void {
    if (!fs.accessSync(this.rootDir)) fs.mkdirSync(this.rootDir, true);
  }

  public customDir(packageId: string): string {
    if (!isSafePackageId(packageId)) throw new Error('package_id_invalid');
    return PACKAGE_ROOT_NAME + '/' + packageId;
  }

  public packageDir(packageId: string): string {
    if (!isSafePackageId(packageId)) throw new Error('package_id_invalid');
    return this.rootDir + '/' + packageId;
  }

  public packageExists(packageId: string): boolean {
    if (!isSafePackageId(packageId)) return false;
    return fs.accessSync(this.packageDir(packageId));
  }

  // 启动清理未完成的暂存目录；只处理本服务自己的 stg- 前缀。
  public cleanupStaging(): void {
    if (!fs.accessSync(this.rootDir)) return;
    try {
      for (const name of fs.listFileSync(this.rootDir)) {
        if (name.startsWith('stg-') || name.startsWith('.staging-')) {
          try { fs.rmdirSync(this.rootDir + '/' + name); } catch (_) { /* 下次启动继续清理 */ }
        }
      }
    } catch (_) { /* 目录不可读时不阻塞启动 */ }
  }

  public readRecord(packageId: string): CorpusPackageRecord | null {
    if (!this.packageExists(packageId)) return null;
    const path: string = this.packageDir(packageId) + '/' + PACKAGE_RECORD_NAME;
    if (!fs.accessSync(path)) return null;
    try {
      const stat = fs.statSync(path);
      if (stat.size <= 0 || stat.size > 256 * 1024) return null;
      const draft = JSON.parse(fs.readTextSync(path)) as RecordDraft;
      if (draft.package_id !== packageId || typeof draft.archive_sha256 !== 'string' || draft.archive_sha256 !== packageId) return null;
      if (!Array.isArray(draft.documents) || draft.documents.length === 0) return null;
      if (!Array.isArray(draft.files) || draft.files.length < 3) return null;
      if (typeof draft.parent_schema !== 'string' || typeof draft.source_revision !== 'string') return null;
      return {
        package_id: packageId,
        archive_sha256: draft.archive_sha256,
        published_at: typeof draft.published_at === 'string' ? draft.published_at : '',
        parent_schema: draft.parent_schema,
        source_revision: draft.source_revision,
        documents: draft.documents,
        files: draft.files,
        total_bytes: typeof draft.total_bytes === 'number' ? draft.total_bytes : 0
      };
    } catch (_) { return null; }
  }

  public listPublished(): CorpusPackageRecord[] {
    if (!fs.accessSync(this.rootDir)) return [];
    const records: CorpusPackageRecord[] = [];
    try {
      for (const name of fs.listFileSync(this.rootDir)) {
        if (!isSafePackageId(name)) continue;
        const record = this.readRecord(name);
        if (record !== null) records.push(record);
      }
    } catch (_) { return records; }
    records.sort((a: CorpusPackageRecord, b: CorpusPackageRecord): number => b.published_at.localeCompare(a.published_at));
    return records;
  }

  // record 先写临时文件再 rename，确保读到的是完整 JSON。
  public writeRecord(packageDir: string, record: CorpusPackageRecord): void {
    const path: string = packageDir + '/' + PACKAGE_RECORD_NAME;
    const temp: string = path + '.tmp';
    const bytes: Uint8Array = new util.TextEncoder().encodeInto(JSON.stringify(record, null, 2) + '\n');
    const file = fs.openSync(temp, fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY | fs.OpenMode.TRUNC);
    try {
      if (fs.writeSync(file.fd, bytes.buffer as ArrayBuffer) !== bytes.byteLength) throw new Error('package_record_write');
      fs.fsyncSync(file.fd);
    } finally { fs.closeSync(file); }
    fs.renameSync(temp, path);
  }

  public readActivePointer(): ActivePackagePointer | null {
    const path: string = this.rootDir + '/' + ACTIVE_POINTER_NAME;
    if (!fs.accessSync(path)) return null;
    try {
      const stat = fs.statSync(path);
      if (stat.size <= 0 || stat.size > 64 * 1024) return null;
      const draft = JSON.parse(fs.readTextSync(path)) as ActivePackagePointer;
      if (typeof draft.package_id !== 'string' || !isSafePackageId(draft.package_id)) return null;
      return {
        package_id: draft.package_id,
        previous_package_id: typeof draft.previous_package_id === 'string' ? draft.previous_package_id : '',
        updated_at: typeof draft.updated_at === 'string' ? draft.updated_at : ''
      };
    } catch (_) { return null; }
  }

  public active(): CorpusPackageRecord | null {
    const pointer = this.readActivePointer();
    if (pointer === null) return null;
    return this.readRecord(pointer.package_id);
  }

  // 原子切换活动包；返回 false 表示目标包不存在或记录不完整，现有活动包保持不变。
  public activate(packageId: string): boolean {
    const record = this.readRecord(packageId);
    if (record === null) return false;
    this.ensureRoot();
    const previous = this.readActivePointer();
    const pointer: ActivePackagePointer = {
      package_id: packageId,
      previous_package_id: previous === null ? '' : previous.package_id,
      updated_at: new Date().toISOString()
    };
    const path: string = this.rootDir + '/' + ACTIVE_POINTER_NAME;
    const temp: string = path + '.tmp';
    const bytes: Uint8Array = new util.TextEncoder().encodeInto(JSON.stringify(pointer, null, 2) + '\n');
    const file = fs.openSync(temp, fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY | fs.OpenMode.TRUNC);
    try {
      if (fs.writeSync(file.fd, bytes.buffer as ArrayBuffer) !== bytes.byteLength) throw new Error('active_pointer_write');
      fs.fsyncSync(file.fd);
    } finally { fs.closeSync(file); }
    fs.renameSync(temp, path);
    return true;
  }

  // 跨包按 doc_id + version_id 找到原件；同一文档的正常版与删证版可分别选择。
  public originalFor(docId: string, versionId: string): PublishedOriginalRef | null {
    for (const record of this.listPublished()) {
      for (const document of record.documents) {
        if (document.doc_id === docId && document.version_id === versionId) {
          return {
            packageId: record.package_id,
            docId: document.doc_id,
            versionId: document.version_id,
            title: document.title,
            relativePath: document.original_path,
            absolutePath: this.packageDir(record.package_id) + '/' + document.original_path,
            pdfPageCount: document.pdf_page_count,
            sha256: this.originalSha(record, document)
          };
        }
      }
    }
    return null;
  }

  public originalSha(record: CorpusPackageRecord, document: ManifestDocument): string {
    for (const file of record.files) {
      if (file.path === document.original_path) return file.sha256;
    }
    return '';
  }
}