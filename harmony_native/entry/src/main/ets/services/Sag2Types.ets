// LS v2 SAG2 类型契约。结构对齐 contracts/answer_group.schema.json 与 contracts/sag2_decision.gbnf。
// 仅约束结构与字段类型；授权、同版适用范围与内容充分性由运行时的 Sag2DecisionValidator 校验。

export type Sag2Status = 'COMPLETE' | 'NEED_HOP' | 'PARTIAL' | 'NO_SUPPORT';
export type AnswerMode = 'single' | 'group' | 'no_support';
export type AnswerCompleteness = 'COMPLETE' | 'PARTIAL';
export type AnswerSummaryStatus = 'idle' | 'streaming' | 'done' | 'skipped' | 'error';
export type LinkType = 'neighbor' | 'reference' | 'term_bridge';

export interface ClauseRow {
  rowid: number;
  article_id: string;
  doc_id: string;
  doc_title: string;
  version_id: string;
  article_no: string;
  chapter: string;
  text: string;
  pdf_page_start: number;
  pdf_pages_all: number[];
  source_url: string;
  sha256: string;
  scope_tag: string;
  defined_terms: string[];
  actions: string[];
}

export interface ClauseLink {
  from_id: string;
  to_id: string;
  link_type: LinkType;
  bridge_term: string;
  df_count: number;
}

export interface CorpusMeta {
  schema_version: string;
  article_count: number;
  vector_dim: number;
  bge_model_sha256: string;
  vectors_f32_sha256: string;
  built_at_utc: string;
}

// 授权候选：sourceId 是组内编号 S1..S99 的运行期映射，rowid 是语料库唯一定位键。
export interface CandidateRef {
  sourceId: string;
  rowid: number;
  hop: number;
}

// SAG2 一跳决策（sag2_decision.gbnf）。roles 为 sourceId -> 角色标签。
export interface Sag2Decision {
  status: Sag2Status;
  selected_ids: string[];
  roles: Map<string, string>;
  bridge_query: string;
  missing_aspect: string;
}

// 父块成员：与 clauses 一对一，ordinal 从 0 连续递增；text 为原件逐字原文。
export interface ParentMemberView {
  rowid: number;
  ordinal: number;
  kind: string;
  article_id: string;
  article_no: string;
  chapter: string;
  text: string;
  pdf_page_start: number;
  pdf_pages_all: number[];
  table_header_rowid: number;
  table_header_article_no: string;
  table_header_text: string;
}

// 显式原文引用边。resolved=false 时只有引用关系，没有可回查的下一环原文。
export interface ExplicitReferenceView {
  from_article_id: string;
  to_article_id: string;
  to_rowid: number;
  link_type: LinkType;
  bridge_term: string;
  resolved: boolean;
}

export interface AnswerItem {
  source_id: string;
  role_tag: string;
  article_id: string;
  doc_id: string;
  doc_title: string;
  version_id: string;
  article_no: string;
  snippet: string;
  full_text: string;
  hop?: number;
  chapter?: string;
  pdf_page_start?: number;
  source_url?: string;
  truncated?: boolean;
  // 导入接口带回的父块、原件与逐字回查信息；不属于冻结契约必填项。
  scope_tag?: string;
  pdf_pages_all?: number[];
  original_path?: string;
  parent_id?: string;
  parent_chapter_path?: string;
  parent_is_complete?: boolean;
  parent_members?: ParentMemberView[];
  explicit_references?: ExplicitReferenceView[];
}

export interface AnswerSummary {
  status: AnswerSummaryStatus;
  text: string;
  cited_ids: string[];
}

export interface AnswerGroup {
  group_id: string;
  scenario_label: string;
  completeness: AnswerCompleteness;
  missing_note?: string;
  items: AnswerItem[];
  summary: AnswerSummary;
}

export interface AnswerTimings {
  hop1_retrieve?: number;
  hop1_decide?: number;
  hop2_retrieve?: number;
  hop2_decide?: number;
  total_to_cards?: number;
  first_candidates?: number;
  summary_total?: number;
  // 运行时取证记录：候选数、出卡数、决策调用次数、首 token 与进程峰值内存。
  candidate_count?: number;
  card_count?: number;
  decision_calls?: number;
  first_token_ms?: number;
  peak_rss_kib?: number;
  model_load_ms?: number;
  superseded?: number;
}

export interface AnswerGroupResult {
  mode: AnswerMode;
  query: string;
  groups: AnswerGroup[];
  timings_ms: AnswerTimings;
  notice?: string;
}

export interface FtsHit {
  rowid: number;
  score: number;
}

// 只读条款访问抽象：SqliteClauseStore 实现，测试可注入夹具实现。
export interface ClauseReader {
  articleCount(): number;
  articleIdOf(rowid: number): string | null;
  rowidOf(articleId: string): number | null;
  vectorAt(rowid: number): Float32Array;
  clauseByRowid(rowid: number): Promise<ClauseRow | null>;
  ftsExact(terms: string[]): Promise<number[]>;
  ftsRanked(terms: string[], limit: number): Promise<FtsHit[]>;
  queryTerms(query: string): string[];
  linksFrom(articleId: string): Promise<ClauseLink[]>;
}

// 查询向量编码抽象：生产实现为 BundledTextEmbedding（BGE .so）。
export interface QueryEmbedder {
  getEmbedding(text: string): Promise<number[]>;
}

// 单条候选的检索打分记录。lexical=FTS/BM25，dense=BGE 余弦，fusion=RRF。
export interface ScoredCandidate {
  rowid: number;
  article_id: string;
  lexical: number;
  dense: number;
  fusion: number;
  lexicalRank: number;
  denseRank: number;
}
