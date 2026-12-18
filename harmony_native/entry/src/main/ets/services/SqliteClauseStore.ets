// 只读条款库：relationalStore 打开 ls_corpus.db + vectors.f32 sidecar。
// 两条入口共用同一校验：rawfile 资产（既有内置库）与已发布资料包目录（openExternal）。
// 启动核对元信息/行号连续性/FTS 映射/正文哈希/文档绑定/向量长度与单位范数/实际 BGE 模型哈希。
import { common } from '@kit.AbilityKit';
import { relationalStore } from '@kit.ArkData';
import { fileIo as fs, hash } from '@kit.CoreFileKit';
import { util } from '@kit.ArkTS';
import { ClauseLink, ClauseReader, ClauseRow, CorpusMeta, FtsHit, LinkType } from './Sag2Types';
import { VectorsSidecar, VECTOR_DIM, VECTOR_ROW_BYTES } from './VectorsSidecar';
import { buildMatchExpression, buildOrMatchExpression, tokenize, tokenizeToFtsColumn } from './TokenFlow';
import {
  ManifestDocument, MobileCorpusManifest, PARENT_SCHEMA_FULL, PARENT_SCHEMA_SINGLE_ROW, documentBinding
} from './CorpusPackageFormat';
import {
  ClauseEvidenceView, OriginalBindingView, ParentBlockView, ParentMemberView, PdfPageCandidates, PdfSpan,
  StructuredClauseReader,
  buildVirtualParentBlock, mergePageCandidates, sortParentMembers
} from './ParentEvidenceTypes';

export interface SqliteClauseStoreOptions {
  dbRawfilePath: string;
  vectorsRawfilePath: string;
  customDir: string;
  expectedModelSha256: string;
}

export interface ExternalSqliteClauseStoreOptions {
  customDir: string;
  expectedModelSha256: string;
  manifest: MobileCorpusManifest;
}

export interface StartupCheck {
  name: string;
  ok: boolean;
  detail: string;
}

export interface StartupReport {
  ok: boolean;
  articleCount: number;
  vectorDimension: number;
  maxNormDeviation: number;
  modelVerified: boolean;
  documentCount: number;
  parentSchema: string;
  checks: StartupCheck[];
}

export class SqliteClauseStore implements StructuredClauseReader {
  private store: relationalStore.RdbStore | null = null;
  private vectors: VectorsSidecar | null = null;
  private articleByRowid: Map<number, string> = new Map<number, string>();
  private rowidByArticle: Map<string, number> = new Map<string, number>();
  private metaInfo: CorpusMeta = {
    schema_version: '', article_count: 0, vector_dim: 0, bge_model_sha256: '', vectors_f32_sha256: '', built_at_utc: ''
  };
  private documents: ManifestDocument[] = [];
  private manifest: MobileCorpusManifest | null = null;
  private packageRoot: string = '';
  private hasParentTables: boolean = false;
  private parentSchemaValue: string = PARENT_SCHEMA_SINGLE_ROW;
  private opened: boolean = false;

  public isOpen(): boolean { return this.opened; }
  public meta(): CorpusMeta { return this.metaInfo; }
  public articleCount(): number { return this.articleByRowid.size; }
  public documentCount(): number { return this.documents.length; }
  public parentSchema(): string { return this.parentSchemaValue; }
  public documentsOfPackage(): ManifestDocument[] { return this.documents.slice(); }

  private static ensureDir(path: string): void {
    if (!fs.accessSync(path)) fs.mkdirSync(path);
  }

  private static async writeRawfile(context: common.UIAbilityContext, assetPath: string, target: string): Promise<Uint8Array> {
    const bytes: Uint8Array = await context.resourceManager.getRawFileContent(assetPath);
    const file = fs.openSync(target, fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY | fs.OpenMode.TRUNC);
    try {
      if (fs.writeSync(file.fd, bytes.buffer as ArrayBuffer) !== bytes.byteLength) throw new Error('asset_write_incomplete');
    } finally { fs.closeSync(file); }
    return bytes;
  }

  private static readFileBytes(path: string): Uint8Array {
    const stat = fs.statSync(path);
    if (stat.size <= 0 || stat.size > 256 * 1024 * 1024) throw new Error('vectors_size');
    const file = fs.openSync(path, fs.OpenMode.READ_ONLY);
    try {
      const buffer: ArrayBuffer = new ArrayBuffer(stat.size);
      const read: number = fs.readSync(file.fd, buffer, { offset: 0, length: stat.size });
      if (read !== stat.size) throw new Error('vectors_read_incomplete');
      return new Uint8Array(buffer, 0, read);
    } finally { fs.closeSync(file); }
  }

  private static sha256Text(text: string): string {
    const bytes: Uint8Array = new util.TextEncoder().encodeInto(text);
    const hasher = hash.createHash('sha256');
    hasher.update(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer);
    return hasher.digest().toLowerCase();
  }

  // 既有 rawfile 入口：把打包资产写到 databaseDir/rdb/<customDir> 后复用统一校验。
  public async open(context: common.UIAbilityContext, options: SqliteClauseStoreOptions): Promise<StartupReport> {
    if (this.opened) throw new Error('store_already_open');
    const rdbDir: string = context.databaseDir + '/rdb';
    SqliteClauseStore.ensureDir(rdbDir);
    const customDir: string = rdbDir + '/' + options.customDir;
    SqliteClauseStore.ensureDir(customDir);
    const dbPath: string = customDir + '/ls_corpus.db';
    const vectorsPath: string = customDir + '/vectors.f32';

    await SqliteClauseStore.writeRawfile(context, options.dbRawfilePath, dbPath);
    const vectorBytes: Uint8Array = await SqliteClauseStore.writeRawfile(context, options.vectorsRawfilePath, vectorsPath);
    return this.openResolved(context, options.customDir, dbPath, vectorsPath, vectorBytes,
      options.expectedModelSha256, null, false);
  }

  // 外部已发布资料包入口：直接打开沙箱中的只读 DB/vectors，不再复制。
  public async openExternal(context: common.UIAbilityContext, options: ExternalSqliteClauseStoreOptions): Promise<StartupReport> {
    if (this.opened) throw new Error('store_already_open');
    const root: string = context.databaseDir + '/rdb/' + options.customDir;
    const dbPath: string = root + '/ls_corpus.db';
    const vectorsPath: string = root + '/vectors.f32';
    if (!fs.accessSync(dbPath) || !fs.accessSync(vectorsPath)) throw new Error('package_files_missing');
    const vectorBytes: Uint8Array = SqliteClauseStore.readFileBytes(vectorsPath);
    return this.openResolved(context, options.customDir, dbPath, vectorsPath, vectorBytes,
      options.expectedModelSha256, options.manifest, true);
  }

  private async openResolved(context: common.UIAbilityContext, customDir: string, dbPath: string,
    vectorsPath: string, vectorBytes: Uint8Array, expectedModelSha256: string,
    manifest: MobileCorpusManifest | null, strictModel: boolean): Promise<StartupReport> {
    const checks: StartupCheck[] = [];
    this.packageRoot = context.databaseDir + '/rdb/' + customDir;
    this.manifest = manifest;
    this.documents = manifest === null ? [] : manifest.documents.slice();

    const config: relationalStore.StoreConfig = {
      name: 'ls_corpus.db', securityLevel: relationalStore.SecurityLevel.S1, customDir: customDir, isReadOnly: true
    };
    this.store = await relationalStore.getRdbStore(context, config);

    const meta: Map<string, string> = await this.readMetaMap();
    this.metaInfo = {
      schema_version: meta.get('schema_version') ?? '',
      article_count: Number(meta.get('article_count') ?? '0'),
      vector_dim: Number(meta.get('vector_dim') ?? '0'),
      bge_model_sha256: meta.get('bge_model_sha256') ?? '',
      vectors_f32_sha256: meta.get('vectors_f32_sha256') ?? '',
      built_at_utc: meta.get('built_at_utc') ?? ''
    };
    this.push(checks, 'schema_version', this.metaInfo.schema_version === 'ls-v2-1', this.metaInfo.schema_version);
    if (manifest !== null) {
      this.push(checks, 'corpus_schema_binding', this.metaInfo.schema_version === manifest.corpus_schema, this.metaInfo.schema_version);
    }
    this.push(checks, 'vector_dim_meta', this.metaInfo.vector_dim === VECTOR_DIM, String(this.metaInfo.vector_dim));
    this.push(checks, 'core_tables', await this.requiredTablesPresent(), 'corpus_meta/clauses/clauses_fts/clause_links');

    const clauses: number[] = await this.readClauseRange();
    const count: number = clauses[0];
    const lo: number = clauses[1];
    const hi: number = clauses[2];
    this.push(checks, 'article_count', count > 0 && count === this.metaInfo.article_count, count + ' vs ' + this.metaInfo.article_count);
    this.push(checks, 'rowid_contiguous', lo === 1 && hi === count, lo + '..' + hi);
    const ftsCount: number = await this.readFtsCount();
    this.push(checks, 'fts_row_count', ftsCount === count, ftsCount + ' vs ' + count);

    await this.verifyClauseContent(checks, manifest);
    await this.verifyParentTables(checks, manifest);

    this.push(checks, 'vectors_row_length', vectorBytes.byteLength === count * VECTOR_ROW_BYTES,
      vectorBytes.byteLength + ' vs ' + count * VECTOR_ROW_BYTES);
    this.vectors = new VectorsSidecar(vectorBytes, count);
    let maxDeviation: number = 0;
    try {
      maxDeviation = this.vectors.verifyAll();
      this.push(checks, 'vectors_unit_norm', true, 'max_deviation=' + maxDeviation.toFixed(8));
    } catch (error) {
      this.push(checks, 'vectors_unit_norm', false, String(error));
    }

    const vectorsHash: string = (await hash.hash(vectorsPath, 'sha256')).toLowerCase();
    this.push(checks, 'vectors_f32_sha256', vectorsHash === this.metaInfo.vectors_f32_sha256.toLowerCase(), vectorsHash);

    let modelVerified: boolean = false;
    if (expectedModelSha256.length > 0) {
      modelVerified = expectedModelSha256.toLowerCase() === this.metaInfo.bge_model_sha256.toLowerCase();
      this.push(checks, 'bge_model_sha256', modelVerified, expectedModelSha256.toLowerCase());
    } else {
      this.push(checks, 'bge_model_sha256', !strictModel, strictModel ? 'model hash required' : 'unverified: provider not wired on this host');
    }

    await this.loadRowidIndex();
    this.opened = true;

    let ok: boolean = true;
    for (const check of checks) {
      if (check.name === 'bge_model_sha256' && !strictModel) continue;
      if (!check.ok) ok = false;
    }
    if (!ok) { await this.close(); }
    return {
      ok: ok, articleCount: count, vectorDimension: VECTOR_DIM, maxNormDeviation: maxDeviation,
      modelVerified: modelVerified, documentCount: this.documents.length, parentSchema: this.parentSchemaValue, checks: checks
    };
  }

  private push(checks: StartupCheck[], name: string, ok: boolean, detail: string): void {
    checks.push({ name: name, ok: ok, detail: detail });
  }

  private async readMetaMap(): Promise<Map<string, string>> {
    if (this.store === null) throw new Error('store_not_open');
    const out: Map<string, string> = new Map<string, string>();
    const result: relationalStore.ResultSet = await this.store.querySql('SELECT key, value FROM corpus_meta');
    try {
      while (result.goToNextRow()) out.set(result.getString(0), result.getString(1));
    } finally { result.close(); }
    return out;
  }

  private async requiredTablesPresent(): Promise<boolean> {
    if (this.store === null) return false;
    const required: string[] = ['corpus_meta', 'clauses', 'clauses_fts', 'clause_links'];
    for (const name of required) {
      const result: relationalStore.ResultSet = await this.store.querySql(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", [name]);
      try {
        if (!result.goToNextRow()) return false;
      } finally { result.close(); }
    }
    return true;
  }

  private async tableExists(name: string): Promise<boolean> {
    if (this.store === null) throw new Error('store_not_open');
    const result: relationalStore.ResultSet = await this.store.querySql(
      "SELECT name FROM sqlite_master WHERE type='table' AND name=?", [name]);
    try { return result.goToNextRow(); } finally { result.close(); }
  }

  private async readClauseRange(): Promise<number[]> {
    if (this.store === null) throw new Error('store_not_open');
    const result: relationalStore.ResultSet = await this.store.querySql('SELECT COUNT(*) AS n, MIN(rowid) AS lo, MAX(rowid) AS hi FROM clauses');
    try {
      if (!result.goToNextRow()) return [0, 0, 0];
      return [result.getLong(0), result.getLong(1), result.getLong(2)];
    } finally { result.close(); }
  }

  private async readFtsCount(): Promise<number> {
    if (this.store === null) throw new Error('store_not_open');
    const result: relationalStore.ResultSet = await this.store.querySql('SELECT COUNT(*) AS n FROM clauses_fts');
    try { return result.goToNextRow() ? result.getLong(0) : 0; } finally { result.close(); }
  }

  private async verifyClauseContent(checks: StartupCheck[], manifest: MobileCorpusManifest | null): Promise<void> {
    if (this.store === null) throw new Error('store_not_open');
    let ftsMappingOk: boolean = true;
    let ftsDetail: string = '';
    let tokensOk: boolean = true;
    let tokensDetail: string = '';
    let textOk: boolean = true;
    let textDetail: string = '';
    let bindingOk: boolean = true;
    let bindingDetail: string = '';
    let pagesOk: boolean = true;
    let pagesDetail: string = '';
    let expectedRowid: number = 1;
    let rowidOk: boolean = true;
    const documentByPair: Map<string, ManifestDocument> = new Map<string, ManifestDocument>();
    if (manifest !== null) {
      for (const document of manifest.documents) documentByPair.set(document.doc_id + '\u0000' + document.version_id, document);
    }
    const seenPairs: Set<string> = new Set<string>();
    const result: relationalStore.ResultSet = await this.store.querySql(
      'SELECT c.rowid, c.article_id, c.doc_id, c.version_id, c.pdf_page_start, c.pdf_pages_all_json, ' +
      'c.text, c.sha256, f.article_id AS f_article, f.tokens AS f_tokens ' +
      'FROM clauses c LEFT JOIN clauses_fts f ON c.rowid = f.rowid ORDER BY c.rowid');
    try {
      while (result.goToNextRow()) {
        const rowid: number = result.getLong(0);
        if (rowid !== expectedRowid) rowidOk = false;
        expectedRowid++;
        const articleId: string = result.getString(1);
        const docId: string = result.getString(2);
        const versionId: string = result.getString(3);
        const pageStart: number = result.getLong(4);
        const pagesJson: string = result.getString(5);
        const text: string = result.getString(6);
        const storedSha: string = result.getString(7);
        const ftsArticle: string = result.isColumnNull(8) ? '' : result.getString(8);
        const tokens: string = result.isColumnNull(9) ? '' : result.getString(9);
        if (ftsArticle !== articleId) {
          if (ftsMappingOk) ftsDetail = 'rowid ' + rowid;
          ftsMappingOk = false;
        }
        if (!SqliteClauseStore.ftsTokensCoverText(tokens, text)) {
          if (tokensOk) tokensDetail = 'rowid ' + rowid;
          tokensOk = false;
        }
        if (SqliteClauseStore.sha256Text(text) !== storedSha.toLowerCase()) {
          if (textOk) textDetail = 'rowid ' + rowid;
          textOk = false;
        }
        const pair: string = docId + '\u0000' + versionId;
        if (manifest !== null) {
          const document: ManifestDocument | undefined = documentByPair.get(pair);
          if (document === undefined) {
            if (bindingOk) bindingDetail = 'rowid ' + rowid;
            bindingOk = false;
          } else {
            seenPairs.add(pair);
            const pages: number[] = SqliteClauseStore.parseIntArray(pagesJson);
            if (!SqliteClauseStore.pagesValid(pages, pageStart, document.pdf_page_count)) {
              if (pagesOk) pagesDetail = 'rowid ' + rowid;
              pagesOk = false;
            }
          }
        } else {
          const pages: number[] = SqliteClauseStore.parseIntArray(pagesJson);
          if (!SqliteClauseStore.pagesValid(pages, pageStart, 100000)) {
            if (pagesOk) pagesDetail = 'rowid ' + rowid;
            pagesOk = false;
          }
        }
      }
    } finally { result.close(); }
    this.push(checks, 'rowid_sequential', rowidOk, rowidOk ? 'ok' : 'gap');
    this.push(checks, 'fts_mapping', ftsMappingOk, ftsMappingOk ? 'rowid/article_id' : ftsDetail);
    this.push(checks, 'fts_tokens', tokensOk, tokensOk ? 'token stream' : tokensDetail);
    this.push(checks, 'clause_text_sha256', textOk, textOk ? 'all rows' : textDetail);
    this.push(checks, 'clause_pdf_pages', pagesOk, pagesOk ? 'all rows' : pagesDetail);
    if (manifest !== null) {
      let complete: boolean = true;
      for (const document of manifest.documents) {
        if (!seenPairs.has(document.doc_id + '\u0000' + document.version_id)) complete = false;
      }
      this.push(checks, 'clause_document_binding', bindingOk && complete, bindingOk ? 'documents=' + seenPairs.size : bindingDetail);
    }
  }

  private static pagesValid(pages: number[], pageStart: number, pageCount: number): boolean {
    if (pages.length === 0) return false;
    if (pages[0] !== pageStart) return false;
    for (let i: number = 0; i < pages.length; i++) {
      if (!Number.isInteger(pages[i])) return false;
      if (i > 0 && pages[i] <= pages[i - 1]) return false;
      if (pages[i] < 1 || pages[i] > pageCount) return false;
    }
    return true;
  }

  // 包内 FTS 行可携带上级章节上下文（电脑版索引行为）；只要求正文全部词元被覆盖。
  private static ftsTokensCoverText(storedTokens: string, text: string): boolean {
    if (storedTokens.length === 0) return false;
    const actual: Set<string> = new Set<string>();
    for (const token of storedTokens.split(' ')) if (token.length > 0) actual.add(token);
    const expected: string[] = tokenizeToFtsColumn(text).split(' ');
    for (const token of expected) {
      if (token.length > 0 && !actual.has(token)) return false;
    }
    return true;
  }

  private async verifyParentTables(checks: StartupCheck[], manifest: MobileCorpusManifest | null): Promise<void> {
    const blocksExist: boolean = await this.tableExists('ls_parent_blocks');
    const membersExist: boolean = await this.tableExists('ls_parent_members');
    const spansExist: boolean = await this.tableExists('ls_pdf_spans');
    this.hasParentTables = blocksExist && membersExist && spansExist;
    const declared: string = manifest === null
      ? (this.hasParentTables ? PARENT_SCHEMA_FULL : PARENT_SCHEMA_SINGLE_ROW)
      : manifest.parent_schema;
    this.parentSchemaValue = declared;
    if (declared === PARENT_SCHEMA_FULL) {
      this.push(checks, 'parent_tables', this.hasParentTables, blocksExist + '/' + membersExist + '/' + spansExist);
      if (!this.hasParentTables) return;
    } else if (!this.hasParentTables) {
      this.push(checks, 'parent_tables', true, 'single-row');
      return;
    }

    const range: number[] = await this.readClauseRange();
    const count: number = range[0];
    const memberCount: number = await this.scalarCount('SELECT COUNT(*) FROM ls_parent_members');
    this.push(checks, 'parent_members', memberCount === count, memberCount + ' vs ' + count);
    const ordinalBad: number = await this.scalarCount(
      'SELECT COUNT(*) FROM (SELECT parent_id FROM ls_parent_members GROUP BY parent_id ' +
      'HAVING MIN(ordinal) <> 0 OR COUNT(*) <> MAX(ordinal) + 1)');
    this.push(checks, 'parent_ordinals', ordinalBad === 0, String(ordinalBad));
    if (!(await this.tableExists('passages'))) {
      this.push(checks, 'parent_kind', true, 'passages unavailable');
    } else {
      const kindBad: number = await this.scalarCount(
        'SELECT COUNT(*) FROM ls_parent_members m JOIN passages p ON p.rowid = m.rowid WHERE m.kind <> p.kind');
      this.push(checks, 'parent_kind', kindBad === 0, String(kindBad));
    }
    const emptyBlocks: number = await this.scalarCount(
      'SELECT COUNT(*) FROM ls_parent_blocks b WHERE NOT EXISTS ' +
      '(SELECT 1 FROM ls_parent_members m WHERE m.parent_id = b.parent_id)');
    const firstMismatch: number = await this.scalarCount(
      'SELECT COUNT(*) FROM ls_parent_blocks b WHERE b.parent_id <> (' +
      'SELECT c.article_id FROM ls_parent_members m JOIN clauses c ON c.rowid = m.rowid ' +
      'WHERE m.parent_id = b.parent_id ORDER BY m.ordinal LIMIT 1)');
    const docMismatch: number = await this.scalarCount(
      'SELECT COUNT(*) FROM ls_parent_members m JOIN ls_parent_blocks b ON b.parent_id = m.parent_id ' +
      'JOIN clauses c ON c.rowid = m.rowid WHERE c.doc_id <> b.doc_id OR c.version_id <> b.version_id');
    this.push(checks, 'parent_block_binding', emptyBlocks === 0 && firstMismatch === 0 && docMismatch === 0,
      'empty=' + emptyBlocks + ' first=' + firstMismatch + ' doc=' + docMismatch);
    const headerBad: number = await this.scalarCount(
      'SELECT COUNT(*) FROM ls_parent_members m JOIN clauses c ON c.rowid = m.rowid ' +
      'LEFT JOIN clauses h ON h.rowid = m.table_header_rowid ' +
      'LEFT JOIN passages hp ON hp.rowid = m.table_header_rowid ' +
      'WHERE m.table_header_rowid IS NOT NULL AND (h.rowid IS NULL OR hp.kind <> \'table_header\' ' +
      'OR h.doc_id <> c.doc_id OR h.version_id <> c.version_id OR h.pdf_page_start > c.pdf_page_start)');
    this.push(checks, 'parent_table_headers', headerBad === 0, String(headerBad));

    if (this.store === null) throw new Error('store_not_open');
    const spanResult: relationalStore.ResultSet = await this.store.querySql(
      'SELECT s.rowid, s.page, s.start_utf16, s.end_utf16, c.text, c.pdf_pages_all_json FROM ls_pdf_spans s ' +
      'JOIN clauses c ON c.rowid = s.rowid');
    let spanBad: number = 0;
    try {
      while (spanResult.goToNextRow()) {
        const page: number = spanResult.getLong(1);
        const start: number = spanResult.getLong(2);
        const end: number = spanResult.getLong(3);
        const text: string = spanResult.getString(4);
        const pages: number[] = SqliteClauseStore.parseIntArray(spanResult.getString(5));
        if (start < 0 || end <= start || end > text.length || !pages.includes(page)) spanBad++;
      }
    } finally { spanResult.close(); }
    this.push(checks, 'parent_pdf_spans', spanBad === 0, String(spanBad));
  }

  private async scalarCount(sql: string): Promise<number> {
    if (this.store === null) throw new Error('store_not_open');
    const result: relationalStore.ResultSet = await this.store.querySql(sql);
    try { return result.goToNextRow() ? result.getLong(0) : 0; } finally { result.close(); }
  }

  private async loadRowidIndex(): Promise<void> {
    if (this.store === null) throw new Error('store_not_open');
    this.articleByRowid.clear();
    this.rowidByArticle.clear();
    const result: relationalStore.ResultSet = await this.store.querySql('SELECT rowid, article_id FROM clauses ORDER BY rowid');
    try {
      while (result.goToNextRow()) {
        const rowid: number = result.getLong(0);
        const articleId: string = result.getString(1);
        this.articleByRowid.set(rowid, articleId);
        this.rowidByArticle.set(articleId, rowid);
      }
    } finally { result.close(); }
  }

  public articleIdOf(rowid: number): string | null {
    const value: string | undefined = this.articleByRowid.get(rowid);
    return value === undefined ? null : value;
  }

  public rowidOf(articleId: string): number | null {
    const value: number | undefined = this.rowidByArticle.get(articleId);
    return value === undefined ? null : value;
  }

  public vectorAt(rowid: number): Float32Array {
    if (this.vectors === null) throw new Error('store_not_open');
    return this.vectors.vectorAt(rowid);
  }

  private static clauseFromResult(result: relationalStore.ResultSet, offset: number): ClauseRow {
    return {
      rowid: result.getLong(offset), article_id: result.getString(offset + 1), doc_id: result.getString(offset + 2),
      doc_title: result.getString(offset + 3), version_id: result.getString(offset + 4),
      article_no: result.getString(offset + 5), chapter: result.getString(offset + 6), text: result.getString(offset + 7),
      pdf_page_start: result.getLong(offset + 8), pdf_pages_all: SqliteClauseStore.parseIntArray(result.getString(offset + 9)),
      source_url: result.getString(offset + 10), sha256: result.getString(offset + 11), scope_tag: result.getString(offset + 12),
      defined_terms: SqliteClauseStore.parseStringArray(result.getString(offset + 13)),
      actions: SqliteClauseStore.parseStringArray(result.getString(offset + 14))
    };
  }

  public async clauseByRowid(rowid: number): Promise<ClauseRow | null> {
    if (this.store === null) throw new Error('store_not_open');
    const sql: string = 'SELECT rowid, article_id, doc_id, doc_title, version_id, article_no, chapter, text, ' +
      'pdf_page_start, pdf_pages_all_json, source_url, sha256, scope_tag, defined_terms_json, actions_json ' +
      'FROM clauses WHERE rowid = ?';
    const result: relationalStore.ResultSet = await this.store.querySql(sql, [rowid]);
    try {
      if (!result.goToNextRow()) return null;
      return SqliteClauseStore.clauseFromResult(result, 0);
    } finally { result.close(); }
  }

  private static parseIntArray(text: string): number[] {
    try { return JSON.parse(text) as number[]; } catch (_) { return []; }
  }

  private static parseStringArray(text: string): string[] {
    try { return JSON.parse(text) as string[]; } catch (_) { return []; }
  }

  // 精确短语 MATCH（AND 语义）：用逐词引号表达式，绑定单个参数，按 rowid 升序返回。
  public async ftsExact(terms: string[]): Promise<number[]> {
    if (this.store === null) throw new Error('store_not_open');
    const expression: string = buildMatchExpression(terms);
    if (expression.length === 0) return [];
    const result: relationalStore.ResultSet = await this.store.querySql(
      'SELECT rowid FROM clauses_fts WHERE tokens MATCH ? ORDER BY rowid', [expression]);
    const out: number[] = [];
    try { while (result.goToNextRow()) out.push(result.getLong(0)); } finally { result.close(); }
    return out;
  }

  // 全库 BM25 召回：OR 表达式，fts5 bm25() 升序（越小越相关）。
  public async ftsRanked(terms: string[], limit: number): Promise<FtsHit[]> {
    if (this.store === null) throw new Error('store_not_open');
    const expression: string = buildOrMatchExpression(terms);
    if (expression.length === 0) return [];
    const result: relationalStore.ResultSet = await this.store.querySql(
      'SELECT rowid, bm25(clauses_fts) AS score FROM clauses_fts WHERE tokens MATCH ? ORDER BY score ASC LIMIT ?',
      [expression, limit]);
    const out: FtsHit[] = [];
    try {
      while (result.goToNextRow()) out.push({ rowid: result.getLong(0), score: result.getDouble(1) });
    } finally { result.close(); }
    return out;
  }

  public queryTerms(query: string): string[] {
    return tokenize(query);
  }

  public async linksFrom(articleId: string): Promise<ClauseLink[]> {
    if (this.store === null) throw new Error('store_not_open');
    const result: relationalStore.ResultSet = await this.store.querySql(
      'SELECT from_id, to_id, link_type, bridge_term, df_count FROM clause_links WHERE from_id = ?', [articleId]);
    const out: ClauseLink[] = [];
    try {
      while (result.goToNextRow()) {
        out.push({ from_id: result.getString(0), to_id: result.getString(1), link_type: SqliteClauseStore.toLinkType(result.getString(2)),
          bridge_term: result.getString(3), df_count: result.getLong(4) });
      }
    } finally { result.close(); }
    return out;
  }

  private static toLinkType(value: string): LinkType {
    if (value === 'neighbor') return 'neighbor';
    if (value === 'reference') return 'reference';
    return 'term_bridge';
  }

  // 按 rowid 获取完整父块：成员按 ordinal 排序，表格行带跨页表头，全部属于同一原件版本。
  public async parentBlockByRowid(rowid: number): Promise<ParentBlockView | null> {
    const clause: ClauseRow | null = await this.clauseByRowid(rowid);
    if (clause === null) return null;
    if (!this.hasParentTables) return buildVirtualParentBlock(clause);
    if (this.store === null) throw new Error('store_not_open');
    const memberLookup: relationalStore.ResultSet = await this.store.querySql(
      'SELECT parent_id FROM ls_parent_members WHERE rowid = ?', [rowid]);
    let parentId: string = '';
    try {
      if (memberLookup.goToNextRow()) parentId = memberLookup.getString(0);
    } finally { memberLookup.close(); }
    if (parentId.length === 0) return buildVirtualParentBlock(clause);

    const blockResult: relationalStore.ResultSet = await this.store.querySql(
      'SELECT parent_id, doc_id, version_id, chapter_path, display_title, is_complete ' +
      'FROM ls_parent_blocks WHERE parent_id = ?', [parentId]);
    let block: ParentBlockView | null = null;
    try {
      if (blockResult.goToNextRow()) {
        block = {
          parentId: blockResult.getString(0), docId: blockResult.getString(1), versionId: blockResult.getString(2),
          chapterPath: blockResult.getString(3), displayTitle: blockResult.getString(4),
          isComplete: blockResult.getLong(5) === 1, virtual: false, members: []
        };
      }
    } finally { blockResult.close(); }
    if (block === null) return buildVirtualParentBlock(clause);

    const membersResult: relationalStore.ResultSet = await this.store.querySql(
      'SELECT m.rowid, m.ordinal, m.kind, m.table_header_rowid, c.article_id, c.doc_id, c.doc_title, ' +
      'c.version_id, c.article_no, c.chapter, c.text, c.pdf_page_start, c.pdf_pages_all_json, c.source_url, ' +
      'c.sha256, c.scope_tag, c.defined_terms_json, c.actions_json ' +
      'FROM ls_parent_members m JOIN clauses c ON c.rowid = m.rowid WHERE m.parent_id = ? ORDER BY m.ordinal', [parentId]);
    const members: ParentMemberView[] = [];
    const headerCache: Map<number, ClauseRow | null> = new Map<number, ClauseRow | null>();
    try {
      while (membersResult.goToNextRow()) {
        const memberRowid: number = membersResult.getLong(0);
        const headerRowid: number = membersResult.isColumnNull(3) ? -1 : membersResult.getLong(3);
        let header: ClauseRow | null = null;
        if (headerRowid >= 0) {
          if (headerCache.has(headerRowid)) {
            header = headerCache.get(headerRowid) as ClauseRow | null;
          } else {
            header = await this.clauseByRowid(headerRowid);
            headerCache.set(headerRowid, header);
          }
        }
        const memberClause: ClauseRow = {
          rowid: memberRowid, article_id: membersResult.getString(4), doc_id: membersResult.getString(5),
          doc_title: membersResult.getString(6), version_id: membersResult.getString(7),
          article_no: membersResult.getString(8), chapter: membersResult.getString(9), text: membersResult.getString(10),
          pdf_page_start: membersResult.getLong(11),
          pdf_pages_all: SqliteClauseStore.parseIntArray(membersResult.getString(12)),
          source_url: membersResult.getString(13), sha256: membersResult.getString(14), scope_tag: membersResult.getString(15),
          defined_terms: SqliteClauseStore.parseStringArray(membersResult.getString(16)),
          actions: SqliteClauseStore.parseStringArray(membersResult.getString(17))
        };
        members.push({
          rowid: memberRowid, articleId: memberClause.article_id, ordinal: membersResult.getLong(1),
          kind: membersResult.getString(2), tableHeaderRowid: headerRowid >= 0 ? headerRowid : null,
          clause: memberClause, tableHeader: header
        });
      }
    } finally { membersResult.close(); }
    block.members = sortParentMembers(members);

    return block;
  }

  public async spansByRowid(rowid: number): Promise<PdfSpan[]> {
    if (this.store === null) throw new Error('store_not_open');
    if (!this.hasParentTables) return [];
    const result: relationalStore.ResultSet = await this.store.querySql(
      'SELECT page, start_utf16, end_utf16 FROM ls_pdf_spans WHERE rowid = ? ORDER BY page, start_utf16', [rowid]);
    const out: PdfSpan[] = [];
    try {
      while (result.goToNextRow()) {
        out.push({ page: result.getLong(0), startUtf16: result.getLong(1), endUtf16: result.getLong(2) });
      }
    } finally { result.close(); }
    return out;
  }

  public async physicalPageCandidates(rowid: number): Promise<PdfPageCandidates | null> {
    const clause: ClauseRow | null = await this.clauseByRowid(rowid);
    if (clause === null) return null;
    const spans: PdfSpan[] = await this.spansByRowid(rowid);
    const pages: number[] = [];
    for (const span of spans) pages.push(span.page);
    return mergePageCandidates(clause.pdf_pages_all, pages);
  }

  // 按 doc_id + version_id 精确绑定原件；同 doc_id 的正常版与删证版不会混用。
  public originalFor(docId: string, versionId: string): OriginalBindingView | null {
    if (this.manifest === null) return null;
    const binding = documentBinding(this.manifest, docId, versionId);
    if (binding === null) return null;
    return {
      docId: binding.document.doc_id,
      versionId: binding.document.version_id,
      title: binding.document.title,
      relativePath: binding.document.original_path,
      absolutePath: this.packageRoot + '/' + binding.document.original_path,
      pdfPageCount: binding.document.pdf_page_count,
      sha256: binding.file.sha256
    };
  }

  // 查询层单入口：完整父块 + 原件 + 物理页候选 + 已证实跨度；single-row 下返回虚拟父块。
  public async clauseEvidenceByRowid(rowid: number): Promise<ClauseEvidenceView | null> {
    const clause: ClauseRow | null = await this.clauseByRowid(rowid);
    if (clause === null) return null;
    const parent: ParentBlockView | null = await this.parentBlockByRowid(rowid);
    const safeParent: ParentBlockView = parent === null ? buildVirtualParentBlock(clause) : parent;
    const pages: PdfPageCandidates | null = await this.physicalPageCandidates(rowid);
    const safePages: PdfPageCandidates = pages === null
      ? { mappedPages: [], spanPages: [], all: [] } : pages;
    return {
      clause: clause, parent: safeParent, original: this.originalFor(clause.doc_id, clause.version_id),
      pdfPages: safePages, spans: await this.spansByRowid(rowid)
    };
  }

  public async close(): Promise<void> {
    this.opened = false;
    this.articleByRowid.clear();
    this.rowidByArticle.clear();
    this.vectors = null;
    this.documents = [];
    this.manifest = null;
    this.hasParentTables = false;
    if (this.store !== null) { const store: relationalStore.RdbStore = this.store; this.store = null; await store.close(); }
  }
}
