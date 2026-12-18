// 父块、原件与物理页候选的查询视图。纯类型与纯函数，供 SqliteClauseStore 与主机镜像测试复用。
// 契约：contracts/mobile_parent_layout.sql 与 mobile_corpus_package.md 的“父块和表格”“原件页和引文”。
import { ClauseReader, ClauseRow } from './Sag2Types';

export interface PdfSpan {
  page: number;
  startUtf16: number;
  endUtf16: number;
}

export interface ParentMemberView {
  rowid: number;
  articleId: string;
  ordinal: number;
  kind: string;
  tableHeaderRowid: number | null;
  clause: ClauseRow;
  tableHeader: ClauseRow | null;
}

export interface ParentBlockView {
  parentId: string;
  docId: string;
  versionId: string;
  chapterPath: string;
  displayTitle: string;
  isComplete: boolean;
  virtual: boolean;
  members: ParentMemberView[];
}

export interface OriginalBindingView {
  docId: string;
  versionId: string;
  title: string;
  relativePath: string;
  absolutePath: string;
  pdfPageCount: number;
  sha256: string;
}

export interface PdfPageCandidates {
  mappedPages: number[];
  spanPages: number[];
  all: number[];
}

export interface ClauseEvidenceView {
  clause: ClauseRow;
  parent: ParentBlockView;
  original: OriginalBindingView | null;
  pdfPages: PdfPageCandidates;
  spans: PdfSpan[];
}

// 查询层可选扩展接口：在既有 ClauseReader 上增加父块、原件与物理页查询。
export interface StructuredClauseReader extends ClauseReader {
  parentBlockByRowid(rowid: number): Promise<ParentBlockView | null>;
  physicalPageCandidates(rowid: number): Promise<PdfPageCandidates | null>;
  originalFor(docId: string, versionId: string): OriginalBindingView | null;
  clauseEvidenceByRowid(rowid: number): Promise<ClauseEvidenceView | null>;
}

// single-row 兼容：无父块表时，按单段构造虚拟父块，成员序号固定为 0，仍可回查原文。
export function buildVirtualParentBlock(clause: ClauseRow): ParentBlockView {
  const member: ParentMemberView = {
    rowid: clause.rowid,
    articleId: clause.article_id,
    ordinal: 0,
    kind: 'passage',
    tableHeaderRowid: null,
    clause: clause,
    tableHeader: null
  };
  return {
    parentId: clause.article_id,
    docId: clause.doc_id,
    versionId: clause.version_id,
    chapterPath: clause.chapter,
    displayTitle: clause.article_no.length > 0 ? clause.article_no : clause.chapter,
    isComplete: true,
    virtual: true,
    members: [member]
  };
}

export function sortParentMembers(members: ParentMemberView[]): ParentMemberView[] {
  return members.slice().sort((a: ParentMemberView, b: ParentMemberView): number => a.ordinal - b.ordinal);
}

// 物理页候选：保留映射页的原顺序，再并集跨度页，整体按页号升序去重。
export function mergePageCandidates(mapped: number[], spanPages: number[]): PdfPageCandidates {
  const mappedPages: number[] = [];
  const seen: Set<number> = new Set<number>();
  for (const page of mapped) {
    if (Number.isInteger(page) && page >= 1 && !seen.has(page)) { seen.add(page); mappedPages.push(page); }
  }
  const spans: number[] = [];
  const spanSeen: Set<number> = new Set<number>();
  for (const page of spanPages) {
    if (Number.isInteger(page) && page >= 1 && !spanSeen.has(page)) { spanSeen.add(page); spans.push(page); }
  }
  spans.sort((a: number, b: number): number => a - b);
  const all: number[] = [];
  const allSeen: Set<number> = new Set<number>();
  for (const page of mappedPages) {
    if (!allSeen.has(page)) { allSeen.add(page); all.push(page); }
  }
  for (const page of spans) {
    if (!allSeen.has(page)) { allSeen.add(page); all.push(page); }
  }
  all.sort((a: number, b: number): number => a - b);
  return { mappedPages: mappedPages, spanPages: spans, all: all };
}

// 返回空字符串表示有序成员合法；否则返回稳定错误码。
export function validateParentOrdinals(members: ParentMemberView[]): string {
  if (members.length === 0) return 'parent_members_empty';
  const sorted: ParentMemberView[] = sortParentMembers(members);
  for (let i: number = 0; i < sorted.length; i++) {
    if (sorted[i].ordinal !== i) return 'parent_ordinal_noncontiguous';
  }
  return '';
}

export function validateParentBlockIdentity(block: ParentBlockView): string {
  if (block.members.length === 0) return 'parent_members_empty';
  const sorted: ParentMemberView[] = sortParentMembers(block.members);
  if (sorted[0].articleId !== block.parentId) return 'parent_first_member_mismatch';
  for (const member of sorted) {
    if (member.clause.doc_id !== block.docId || member.clause.version_id !== block.versionId) {
      return 'parent_member_document_mismatch';
    }
  }
  return validateParentOrdinals(sorted);
}