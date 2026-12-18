// SAG2 两轮离线取证控制流：
// ① 立即返回首批可核对原文（512 维 BGE + FTS5 + RRF 粗排，带完整有序父块、表头、显式引用、原件与物理页）；
// ② 模型按需加载后在同一查询内核对，总调用至多两轮（初判 + 动态补查后的联合判定）；
// ③ 授权 ID、版本冲突、相近操作、缺适用条件与未闭合引用都只能待核对；
// ④ 无模型、超时、低内存或取消时保留父块原文；切换查询按代次丢弃旧结果。
// 依赖只读 ClauseReader 与注入式 LocalLlmBridge，因此可在主机侧镜像验收。

import {
  AnswerGroup, AnswerGroupResult, AnswerItem, AnswerMode, AnswerSummary, AnswerSummaryStatus, AnswerTimings,
  ClauseLink, ClauseReader, ClauseRow, ExplicitReferenceView, ParentMemberView,
  QueryEmbedder, Sag2Decision, Sag2Status
} from './Sag2Types';
import {
  buildVirtualParentBlock, ParentBlockView, ParentMemberView as StoredParentMember, StructuredClauseReader
} from './ParentEvidenceTypes';
import { LocalLlmBridge, Sag2DecideRequest, Sag2DecideResponse, Sag2PromptCandidate } from './LocalLlmBridge';
import { Sag2Validation, ValidatorCandidate, ValidatorContext, validateSag2Decision } from './Sag2DecisionValidator';
import { RrfEntry, rrfFuse } from './RrfFusion';
import { SearchRuntimeBudget } from './SearchRuntimeBudget';
import { DEFAULT_MODEL_TIER, MODEL_MAX_DECISIONS } from './ModelRuntimeProfile';
import { ScopeCandidate, ScopeVerdict, assessScopeCompleteness } from './Sag2ScopeCompleteness';

export interface Sag2FlowOptions {
  hop1Top: number;
  hop2Top: number;
  decisionTokenBudget: number;
  maxHops: number;
  snippetCodepoints: number;
  maxDecisions: number;
  modelTier: string;
}

export interface SummarySink {
  onChunk(text: string): void;
  onDone(text: string): void;
}

export interface Sag2AnswerHooks {
  onFirst?: (first: AnswerGroupResult) => void;
  onUpdate?: (last: AnswerGroupResult) => void;
}

export interface Sag2FlowMetrics {
  candidates: number;
  cards: number;
  decisionCalls: number;
  firstTokenMs: number;
  peakRssKib: number;
  modelLoadMs: number;
  superseded: number;
  tier: string;
  notice: string;
}

interface PoolEntry {
  sourceId: string;
  rowid: number;
  hop: number;
  clause: ClauseRow | null;
  parent: ParentBlockView | null;
  promptComplete: boolean;
}

interface DecideOutcome {
  ok: boolean;
  code: string;
  decision: Sag2Decision | null;
}

interface RawDecision {
  status?: string;
  selected_ids?: string[];
  bridge_query?: string;
  missing_aspect?: string;
}

const STATUS_SET: string[] = ['COMPLETE', 'NEED_HOP', 'PARTIAL', 'NO_SUPPORT'];
const FIVE_LABEL_LABELS: string[] = ['SUPPORT', 'REFUTE', 'NO_RULE', 'NEED_FACT', 'IRRELEVANT'];
const DIRECT_FIVE_LABELS: string[] = ['SUPPORT', 'REFUTE'];
export function defaultSag2Options(modelTier: string = DEFAULT_MODEL_TIER): Sag2FlowOptions {
  return {
    hop1Top: 6, hop2Top: 4, decisionTokenBudget: 50, maxHops: 2, snippetCodepoints: 320,
    maxDecisions: MODEL_MAX_DECISIONS, modelTier: modelTier
  };
}
const FIRST_BATCH_NOTE: string = '模型尚未核对；当前只展示检索命中的完整父块、表头与原件位置';
const NAVIGATION_ONLY: string[] = ['heading', 'contents', 'optical', 'page_header', 'page_footer', 'table_header'];
const PROMPT_EVIDENCE_CHARS: number = 760;

export class Sag2RetrievalFlow {
  private reader: ClauseReader;
  private embedder: QueryEmbedder;
  private bridge: LocalLlmBridge;
  private options: Sag2FlowOptions;
  private budget: SearchRuntimeBudget;
  private structured: StructuredClauseReader | null;
  private generation: number = 0;
  private queryDecisionCalls: number = 0;
  private metrics: Sag2FlowMetrics = {
    candidates: 0, cards: 0, decisionCalls: 0, firstTokenMs: -1, peakRssKib: -1,
    modelLoadMs: 0, superseded: 0, tier: DEFAULT_MODEL_TIER, notice: ''
  };

  public constructor(reader: ClauseReader, embedder: QueryEmbedder, bridge: LocalLlmBridge,
    options: Sag2FlowOptions = defaultSag2Options(),
    budget: SearchRuntimeBudget = SearchRuntimeBudget.getInstance(), structured: StructuredClauseReader | null = null) {
    this.reader = reader;
    this.embedder = embedder;
    this.bridge = bridge;
    this.options = options;
    this.budget = budget;
    this.structured = structured;
  }

  public lastMetrics(): Sag2FlowMetrics { return this.metrics; }

  public cancel(reason: string = 'superseded'): void {
    if (reason.length === 0) return;
    this.generation++;
    this.metrics.superseded++;
    this.bridge.cancel();
  }

  public async prepareModel(tier?: string): Promise<void> {
    const chosen: string = tier === undefined ? this.options.modelTier : tier;
    await this.bridge.loadTier(chosen);
  }

  public async unloadModel(): Promise<void> {
    await this.bridge.unloadModel();
  }

  public onMemoryPressure(): void {
    if (!this.budget.isFastMode()) return;
    this.bridge.cancel();
    this.bridge.unloadModel().catch((): void => {});
  }

  private isCurrent(ticket: number): boolean {
    return this.generation === ticket;
  }

  // 只做首批原文：不加载模型，供页面先行显示候选。
  public async answerFirst(query: string): Promise<AnswerGroupResult> {
    const ticket = ++this.generation;
    const timings: AnswerTimings = {};
    this.queryDecisionCalls = 0;
    const pool: PoolEntry[] = [];
    const bySource: Map<string, PoolEntry> = new Map<string, PoolEntry>();
    const usedRowids: Set<number> = new Set<number>();

    const t1 = Date.now();
    const hop1Rowids: number[] = await this.retrieveHop1(query);
    timings.hop1_retrieve = Date.now() - t1;
    if (!this.isCurrent(ticket)) return this.supersededResult(query, timings);
    await this.addCandidates(pool, bySource, usedRowids, hop1Rowids, 1, this.options.hop1Top);
    if (pool.length === 0) {
      return this.emptyResult(query, 'no_support', timings, '未检索到可核对原文');
    }
    const first: AnswerGroupResult = await this.buildFirstBatch(query, pool, timings);
    return first;
  }

  // 一次查询的完整结果：先通过 hooks.onFirst 返回首批原文，再在同一代次内用模型更新。
  public async answer(query: string, hooks: Sag2AnswerHooks | null = null): Promise<AnswerGroupResult> {
    const started: number = Date.now();
    const ticket = ++this.generation;
    const timings: AnswerTimings = {};
    this.queryDecisionCalls = 0;
    this.metrics.firstTokenMs = -1;
    this.metrics.candidates = 0;
    const pool: PoolEntry[] = [];
    const bySource: Map<string, PoolEntry> = new Map<string, PoolEntry>();
    const usedRowids: Set<number> = new Set<number>();

    const t1: number = Date.now();
    const hop1Rowids: number[] = await this.retrieveHop1(query);
    timings.hop1_retrieve = Date.now() - t1;
    if (!this.isCurrent(ticket)) return this.supersededResult(query, timings);
    await this.addCandidates(pool, bySource, usedRowids, hop1Rowids, 1, this.options.hop1Top);
    if (pool.length === 0) {
      const empty: AnswerGroupResult = this.emptyResult(query, 'no_support', timings, '未检索到可核对原文');
      return this.finishAnswer(empty, timings, hooks, started);
    }

    const first: AnswerGroupResult = await this.buildFirstBatch(query, pool, timings);
    if (!this.isCurrent(ticket)) return this.supersededResult(query, timings);
    timings.first_candidates = Date.now() - started;
    this.emitFirst(hooks, first);

    if (this.budget.isFastMode()) {
      first.notice = '低内存：保留已找到的完整父块与原文位置，暂停模型核对';
      return this.finishAnswer(first, timings, hooks, started);
    }
    if (!this.bridge.available()) {
      first.notice = '无模型：显示已找到的完整父块与原文位置，未经模型核对';
      return this.finishAnswer(first, timings, hooks, started);
    }

    const loadStarted: number = Date.now();
    await this.bridge.loadTier(this.options.modelTier);
    timings.model_load_ms = Date.now() - loadStarted;
    if (!this.isCurrent(ticket)) return this.supersededResult(query, timings);
    if (!this.bridge.status().loaded || this.budget.isFastMode()) {
      first.notice = '模型未加载：保留已找到的完整父块与原文位置，未经模型核对';
      return this.finishAnswer(first, timings, hooks, started);
    }

    const d1: number = Date.now();
    const initial: DecideOutcome = await this.decide(ticket, 'initial', query, '', pool, 1);
    timings.hop1_decide = Date.now() - d1;
    if (!this.isCurrent(ticket)) return this.supersededResult(query, timings);
    if (this.budget.isFastMode()) {
      first.notice = '低内存，已保留原文待核对';
      return this.finishAnswer(first, timings, hooks, started);
    }
    if (!initial.ok || initial.decision === null) {
      first.notice = '模型核对未完成（' + initial.code + '）；保留首批原文待核对';
      return this.finishAnswer(first, timings, hooks, started);
    }
    if (initial.decision.status === 'NO_SUPPORT') {
      const empty: AnswerGroupResult = this.emptyResult(query, 'no_support', timings, '当前资料包未找到能回答所问的直接依据');
      return this.finishAnswer(empty, timings, hooks, started);
    }

    let finalDecision: Sag2Decision = initial.decision;
    let hopCount: number = 1;
    if (initial.decision.status === 'NEED_HOP' && this.options.maxHops >= 2 &&
      this.queryDecisionCalls < this.options.maxDecisions) {
      const t2: number = Date.now();
      const seedIds: string[] = initial.decision.selected_ids;
      const seeds: PoolEntry[] = pool.filter((entry: PoolEntry): boolean => seedIds.includes(entry.sourceId));
      const hop2Rowids: number[] = await this.retrieveHop2(initial.decision.bridge_query, seeds, usedRowids);
      await this.addCandidates(pool, bySource, usedRowids, hop2Rowids, 2, this.options.hop2Top);
      timings.hop2_retrieve = Date.now() - t2;
      hopCount = 2;
      if (!this.isCurrent(ticket)) return this.supersededResult(query, timings);
      const supplemental: PoolEntry[] = pool.filter((entry: PoolEntry): boolean => entry.hop === 2);
      if (supplemental.length > 0) {
        const d2: number = Date.now();
        const jointPool: PoolEntry[] = seeds.concat(supplemental).concat(
          pool.filter((entry: PoolEntry): boolean => entry.hop === 1 && !seedIds.includes(entry.sourceId)));
        const joint: DecideOutcome = await this.decide(ticket, 'joint', query, initial.decision.bridge_query, jointPool, hopCount);
        timings.hop2_decide = Date.now() - d2;
        if (!this.isCurrent(ticket)) return this.supersededResult(query, timings);
        if (!joint.ok || joint.decision === null || this.budget.isFastMode()) {
          const fallback: AnswerGroupResult = await this.buildFirstBatch(query, pool, timings);
          fallback.notice = '联合核对未完成，已保留两轮内的原文待核对';
          return this.finishAnswer(fallback, timings, hooks, started);
        }
        finalDecision = joint.decision;
      }
    }

    if (finalDecision.status === 'NO_SUPPORT') {
      const empty: AnswerGroupResult = this.emptyResult(query, 'no_support', timings, '当前资料包未找到能回答所问的直接依据');
      return this.finishAnswer(empty, timings, hooks, started);
    }
    const result: AnswerGroupResult = await this.buildDecisionResult(query, finalDecision, pool, bySource, timings);
    if (!this.isCurrent(ticket)) return this.supersededResult(query, timings);
    result.notice = this.resultNotice(finalDecision, result);
    return this.finishAnswer(result, timings, hooks, started);
  }

  private emitFirst(hooks: Sag2AnswerHooks | null, first: AnswerGroupResult): void {
    if (hooks === null || hooks.onFirst === undefined) return;
    try { hooks.onFirst(first); } catch (_) { /* 页面渲染失败不阻断原文保留。 */ }
  }

  private finishAnswer(result: AnswerGroupResult, timings: AnswerTimings,
    hooks: Sag2AnswerHooks | null, started: number): AnswerGroupResult {
    let cards: number = 0;
    for (const group of result.groups) cards += group.items.length;
    const bridgeMetrics = this.bridge.metrics();
    this.metrics.decisionCalls = this.queryDecisionCalls;
    this.metrics.peakRssKib = bridgeMetrics.peakRssKib;
    this.metrics.tier = this.bridge.status().tier;
    this.metrics.notice = result.notice ?? '';
    timings.card_count = cards;
    timings.candidate_count = this.metrics.candidates;
    timings.decision_calls = this.queryDecisionCalls;
    timings.first_token_ms = this.metrics.firstTokenMs;
    timings.peak_rss_kib = this.metrics.peakRssKib;
    timings.total_to_cards = Date.now() - started;
    if (hooks !== null && hooks.onUpdate !== undefined) {
      try { hooks.onUpdate(result); } catch (_) { /* 更新失败不影响已返回的原文。 */ }
    }
    return result;
  }

  // 先证据后总结：只对 COMPLETE 组做短总结，PARTIAL 组保留原文并跳过。
  public async summarizeInto(result: AnswerGroupResult, sink: SummarySink | null): Promise<void> {
    if (this.budget.isFastMode() || !this.bridge.available()) {
      for (const group of result.groups) group.summary = this.makeSummary('skipped', '', []);
      if (sink !== null) sink.onDone('');
      return;
    }
    const started: number = Date.now();
    for (const group of result.groups) {
      if (group.completeness !== 'COMPLETE') {
        group.summary = this.makeSummary('skipped', '', []);
        continue;
      }
      const parts: string[] = [];
      for (const item of group.items) parts.push('[' + item.source_id + '] ' + item.snippet);
      try {
        const text: string = await this.bridge.summarize(result.query, parts.join('\n'), SearchRuntimeBudget.ANSWER_RESERVE_TOKENS);
        if (text.length > 0 && /\[S[1-9][0-9]?\]/.test(text)) {
          group.summary = this.makeSummary('done', text, this.citedIds(text, group));
          if (sink !== null) sink.onChunk(text);
        } else {
          group.summary = this.makeSummary('skipped', '', []);
        }
      } catch (_) {
        group.summary = this.makeSummary('error', '', []);
      }
    }
    result.timings_ms.summary_total = Date.now() - started;
    if (sink !== null) sink.onDone(result.groups.length > 0 ? result.groups[0].summary.text : '');
  }

  private makeSummary(status: AnswerSummaryStatus, text: string, cited: string[]): AnswerSummary {
    return { status: status, text: text, cited_ids: cited };
  }

  private citedIds(text: string, group: AnswerGroup): string[] {
    const out: string[] = [];
    const pattern: RegExp = /\[(S[1-9][0-9]?)\]/g;
    let match: RegExpExecArray | null = pattern.exec(text);
    while (match !== null) {
      const id: string = match[1];
      let present: boolean = false;
      for (const item of group.items) if (item.source_id === id) present = true;
      if (present && !out.includes(id)) out.push(id);
      match = pattern.exec(text);
    }
    return out;
  }

  private async addCandidates(pool: PoolEntry[], bySource: Map<string, PoolEntry>, used: Set<number>,
    order: number[], hop: number, count: number): Promise<void> {
    const end: number = pool.length + count;
    for (const rowid of order) {
      if (pool.length >= end) break;
      if (used.has(rowid)) continue;
      const row: ClauseRow | null = await this.reader.clauseByRowid(rowid);
      if (row === null || row.text.trim().length === 0) continue;
      const sourceId: string = 'S' + (pool.length + 1);
      const entry: PoolEntry = { sourceId: sourceId, rowid: rowid, hop: hop, clause: row, parent: null, promptComplete: false };
      const parent: ParentBlockView = await this.parentBlockOf(entry, row);
      const member: StoredParentMember | undefined = parent.members.find((value: StoredParentMember): boolean => value.rowid === rowid);
      if (member === undefined || NAVIGATION_ONLY.includes(member.kind)) continue;
      for (const value of parent.members) used.add(value.rowid);
      pool.push(entry);
      bySource.set(sourceId, entry);
    }
  }

  private async rowOf(entry: PoolEntry): Promise<ClauseRow | null> {
    if (entry.clause !== null) return entry.clause;
    const row: ClauseRow | null = await this.reader.clauseByRowid(entry.rowid);
    if (row !== null) entry.clause = row;
    return row;
  }

  private async retrieveHop1(query: string): Promise<number[]> {
    const terms: string[] = this.reader.queryTerms(query);
    const lexicalOrder: string[] = [];
    try {
      const hits = await this.reader.ftsRanked(terms, 60);
      for (const hit of hits) lexicalOrder.push(String(hit.rowid));
    } catch (_) { /* 词法不可用时仅用语义 */ }
    const denseOrder: string[] = await this.retrieveDenseOrder(query);
    const fused: RrfEntry[] = rrfFuse(lexicalOrder, denseOrder, 60, Math.max(30, this.options.hop1Top));
    const out: number[] = [];
    for (const entry of fused) out.push(Number(entry.id));
    return out;
  }

  private async retrieveDenseOrder(query: string): Promise<string[]> {
    try {
      const queryVector: number[] = await this.embedder.getEmbedding('为这个句子生成表示以用于检索相关文章：' + query);
      if (queryVector.length !== 512) return [];
      const total: number = this.reader.articleCount();
      const scored: number[] = [];
      for (let rowid: number = 1; rowid <= total; rowid++) scored.push(rowid);
      const scoreOf: Map<number, number> = new Map<number, number>();
      for (const rowid of scored) {
        const vector: Float32Array = this.reader.vectorAt(rowid);
        let dot: number = 0;
        for (let i: number = 0; i < 512; i++) dot += queryVector[i] * vector[i];
        scoreOf.set(rowid, dot);
      }
      scored.sort((a: number, b: number): number => (scoreOf.get(b) ?? 0) - (scoreOf.get(a) ?? 0));
      const order: string[] = [];
      for (const rowid of scored) { if ((scoreOf.get(rowid) ?? 0) > 0) order.push(String(rowid)); }
      return order;
    } catch (_) {
      return [];
    }
  }

  // 动态补查：优先同原件、同版本、同适用范围的显式引用边，再用检索词回查全库。
  private async retrieveHop2(bridgeQuery: string, pool: PoolEntry[], used: Set<number>): Promise<number[]> {
    const order: number[] = [];
    const seen: Set<number> = new Set<number>();
    for (const entry of pool) {
      if (order.length >= this.options.hop2Top) break;
      const from: ClauseRow | null = await this.rowOf(entry);
      if (from === null) continue;
      let links: ClauseLink[] = [];
      try { links = await this.reader.linksFrom(from.article_id); } catch (_) { links = []; }
      for (const link of links) {
        if (order.length >= this.options.hop2Top) break;
        if (link.link_type !== 'reference') continue;
        const rowid: number | null = this.reader.rowidOf(link.to_id);
        if (rowid === null || used.has(rowid) || seen.has(rowid)) continue;
        const target: ClauseRow | null = await this.reader.clauseByRowid(rowid);
        if (target === null) continue;
        if (target.doc_id !== from.doc_id || target.version_id !== from.version_id ||
          target.scope_tag !== from.scope_tag) continue;
        seen.add(rowid);
        order.push(rowid);
      }
    }
    if (order.length < this.options.hop2Top) {
      try {
        const hits = await this.reader.ftsRanked(this.reader.queryTerms(bridgeQuery), 30);
        for (const hit of hits) {
          if (!used.has(hit.rowid) && !seen.has(hit.rowid)) { seen.add(hit.rowid); order.push(hit.rowid); }
        }
      } catch (_) { /* 词法不可用时仅用显式引用。 */ }
    }
    return order;
  }

  private async decide(ticket: number, stage: string, query: string, bridgeQuery: string,
    pool: PoolEntry[], hop: number): Promise<DecideOutcome> {
    const promptCandidates: Sag2PromptCandidate[] = [];
    const candidatesMeta: ValidatorCandidate[] = [];
    let remaining: number = Math.min(PROMPT_EVIDENCE_CHARS,
      SearchRuntimeBudget.CONTEXT_TOKEN_BUDGET - query.length - bridgeQuery.length - 760);
    for (const entry of pool) entry.promptComplete = false;
    for (const entry of pool) {
      if (remaining < 48) break;
      const row: ClauseRow | null = await this.rowOf(entry);
      if (row === null) continue;
      const parent: ParentBlockView = await this.parentBlockOf(entry, row);
      const passages: string[] = [parent.chapterPath];
      const includedHeaders: Set<number> = new Set<number>();
      for (const member of parent.members) {
        const header: ClauseRow | null = member.tableHeader;
        if (header !== null && !includedHeaders.has(header.rowid)) {
          passages.push(header.text);
          includedHeaders.add(header.rowid);
        }
        if (!includedHeaders.has(member.rowid)) passages.push(member.clause.text);
        if (member.kind === 'table_header') includedHeaders.add(member.rowid);
      }
      const parentText: string = passages.join('\n');
      const cost: number = parentText.length + 8;
      if (cost > remaining && promptCandidates.length > 0) continue;
      entry.promptComplete = cost <= remaining;
      const text: string = entry.promptComplete ? parentText :
        ('以下是父块节选，完整性待核对\n' + row.text).slice(0, Math.min(280, remaining - 8));
      remaining -= text.length + 8;
      promptCandidates.push({ sourceId: entry.sourceId, articleNo: row.article_no, docTitle: row.doc_title,
        versionId: row.version_id, hop: entry.hop, snippet: text });
      candidatesMeta.push({ sourceId: entry.sourceId, docId: row.doc_id, versionId: row.version_id, scopeTag: row.scope_tag });
    }
    if (promptCandidates.length === 0) return { ok: false, code: 'context_budget', decision: null };
    const request: Sag2DecideRequest = { stage: stage, query: query, bridgeQuery: bridgeQuery,
      candidates: promptCandidates, tokenBudget: this.options.decisionTokenBudget };
    this.queryDecisionCalls++;
    const response: Sag2DecideResponse = await this.bridge.decide(request);
    if (!this.isCurrent(ticket)) return { ok: false, code: 'superseded', decision: null };
    if (this.metrics.firstTokenMs < 0 && response.firstTokenMs !== undefined) this.metrics.firstTokenMs = response.firstTokenMs;
    if (response.degraded !== undefined && response.degraded.length > 0 &&
      response.raw.length === 0) {
      return { ok: false, code: response.degraded, decision: null };
    }
    const parsed: Sag2Decision | null = this.parseDecision(response.raw);
    if (parsed === null) return { ok: false, code: 'malformed_decision', decision: null };
    const context: ValidatorContext = { authorizedIds: promptCandidates.map((candidate: Sag2PromptCandidate): string => candidate.sourceId),
      candidates: candidatesMeta, hop: hop, maxHops: this.options.maxHops, tokenCount: response.tokenCount,
      tokenBudget: this.options.decisionTokenBudget, truncated: response.truncated || response.cancelled === true };
    const validation: Sag2Validation = validateSag2Decision(parsed, context);
    if (!validation.ok) return { ok: false, code: validation.code, decision: null };
    return { ok: true, code: '', decision: parsed };
  }

  private parseDecision(raw: string): Sag2Decision | null {
    let view: RawDecision;
    try { view = JSON.parse(raw) as RawDecision; } catch (_) { return null; }
    if (view === null || view === undefined) return null;
    const status: string = view.status ?? '';
    if (STATUS_SET.includes(status)) {
      const selected: string[] = view.selected_ids ?? [];
      if (!Array.isArray(selected)) return null;
      return { status: status as Sag2Status, selected_ids: selected, roles: this.extractRoles(raw),
        bridge_query: view.bridge_query ?? '', missing_aspect: view.missing_aspect ?? '' };
    }
    return this.parseFiveLabel(raw);
  }

  private extractRoles(raw: string): Map<string, string> {
    const roles: Map<string, string> = new Map<string, string>();
    const pattern: RegExp = /"(S[1-9][0-9]?)"\s*:\s*"((?:[^"\\]|\\.)*)"/g;
    let match: RegExpExecArray | null = pattern.exec(raw);
    while (match !== null) { roles.set(match[1], match[2]); match = pattern.exec(raw); }
    return roles;
  }

  private parseFiveLabel(raw: string): Sag2Decision | null {
    if (!/^\s*\{/.test(raw) || /"status"\s*:/.test(raw)) return null;
    const entries: RegExp = /"Q([1-9][0-9]?)"\s*:\s*\{([^{}]*)\}/g;
    const selected: string[] = [];
    const roles: Map<string, string> = new Map<string, string>();
    const seenIds: Set<string> = new Set<string>();
    const seenQuestions: Set<string> = new Set<string>();
    const missing: string[] = [];
    let directOnly: boolean = true;
    let questions: number = 0;
    let match: RegExpExecArray | null = entries.exec(raw);
    while (match !== null) {
      questions++;
      if (questions > 16) return null;
      const question: string = match[1];
      if (seenQuestions.has(question)) return null;
      seenQuestions.add(question);
      const body: string = match[2];
      const keyPattern: RegExp = /"[^"]+"\s*:/g;
      let keyCount: number = 0;
      let keyMatch: RegExpExecArray | null = keyPattern.exec(body);
      while (keyMatch !== null) { keyCount++; keyMatch = keyPattern.exec(body); }
      if (keyCount !== 2) return null;
      const labelMatch: RegExpExecArray | null = /"label"\s*:\s*"([A-Z_]+)"/.exec(body);
      const proofMatch: RegExpExecArray | null = /"proof"\s*:\s*\[([^\]]*)\]/.exec(body);
      if (labelMatch === null || proofMatch === null) return null;
      const label: string = labelMatch[1];
      if (!FIVE_LABEL_LABELS.includes(label)) return null;
      const role: string = this.fiveLabelRole(label);
      if (role.length === 0) return null;
      if (!DIRECT_FIVE_LABELS.includes(label)) {
        directOnly = false;
        missing.push('Q' + question + ' ' + role);
      }
      const proofText: string = proofMatch[1].trim();
      const parts: string[] = proofText.length === 0 ? [] : proofText.split(',');
      for (const part of parts) {
        const token: string = part.trim();
        if (!/^[1-9][0-9]?$/.test(token)) return null;
        const number: number = Number(token);
        if (!Number.isInteger(number) || number < 1) return null;
        const id: string = 'S' + number;
        if (!seenIds.has(id)) {
          seenIds.add(id);
          selected.push(id);
        }
        roles.set(id, role);
      }
      match = entries.exec(raw);
    }
    if (questions === 0) return null;
    let status: Sag2Status = 'NO_SUPPORT';
    let missingAspect: string = '';
    if (selected.length === 0) {
      status = 'NO_SUPPORT';
    } else if (directOnly) {
      status = 'COMPLETE';
    } else {
      status = 'PARTIAL';
      missingAspect = missing.join('；');
      if (missingAspect.length === 0) missingAspect = '子问待补充';
    }
    return { status: status, selected_ids: selected, roles: roles, bridge_query: '',
      missing_aspect: missingAspect };
  }

  private fiveLabelRole(label: string): string {
    if (label === 'SUPPORT') return '支持';
    if (label === 'REFUTE') return '明示否定';
    if (label === 'NO_RULE') return '缺规则';
    if (label === 'NEED_FACT') return '缺现场条件';
    if (label === 'IRRELEVANT') return '无关';
    return '';
  }

  private async buildFirstBatch(query: string, pool: PoolEntry[], timings: AnswerTimings): Promise<AnswerGroupResult> {
    const groups: AnswerGroup[] = [];
    const byGroup: Map<string, AnswerItem[]> = new Map<string, AnswerItem[]>();
    const order: string[] = [];
    for (const entry of pool) {
      const item: AnswerItem | null = await this.itemFor(entry, '待核对');
      if (item === null) continue;
      const key: string = item.doc_id + '|' + item.version_id + '|' + (item.scope_tag ?? '');
      let bucket: AnswerItem[] | undefined = byGroup.get(key);
      if (bucket === undefined) { bucket = []; byGroup.set(key, bucket); order.push(key); }
      bucket.push(item);
    }
    let index: number = 0;
    for (const key of order) {
      index++;
      const items: AnswerItem[] = byGroup.get(key) as AnswerItem[];
      groups.push({ group_id: 'G' + index, scenario_label: this.labelOf(items[0]),
        completeness: 'PARTIAL', missing_note: FIRST_BATCH_NOTE, items: items,
        summary: this.makeSummary('idle', '', []) });
    }
    timings.candidate_count = pool.length;
    this.metrics.candidates = pool.length;
    const result: AnswerGroupResult = { mode: groups.length > 0 ? 'group' : 'no_support', query: query,
      groups: groups, timings_ms: timings,
      notice: '已返回首批原文候选；模型核对会在同一查询内更新' };
    return result;
  }

  private async buildDecisionResult(query: string, decision: Sag2Decision, pool: PoolEntry[],
    bySource: Map<string, PoolEntry>, timings: AnswerTimings): Promise<AnswerGroupResult> {
    const selected: string[] = decision.selected_ids.length > 0
      ? decision.selected_ids : pool.map((entry: PoolEntry): string => entry.sourceId);
    const scopeCandidates: ScopeCandidate[] = await this.scopeCandidates(pool.filter(
      (entry: PoolEntry): boolean => selected.includes(entry.sourceId)));
    const verdict: ScopeVerdict = assessScopeCompleteness(decision.status, selected, scopeCandidates);
    const groups: AnswerGroup[] = [];
    const byGroup: Map<string, AnswerItem[]> = new Map<string, AnswerItem[]>();
    const order: string[] = [];
    for (const sourceId of selected) {
      const entry: PoolEntry | undefined = bySource.get(sourceId);
      if (entry === undefined) continue;
      const item: AnswerItem | null = await this.itemFor(entry, decision.roles.get(sourceId) ?? '证据');
      if (item === null) continue;
      const key: string = item.doc_id + '|' + item.version_id + '|' + (item.scope_tag ?? '');
      let bucket: AnswerItem[] | undefined = byGroup.get(key);
      if (bucket === undefined) { bucket = []; byGroup.set(key, bucket); order.push(key); }
      bucket.push(item);
    }
    let index: number = 0;
    for (const key of order) {
      index++;
      const items: AnswerItem[] = byGroup.get(key) as AnswerItem[];
      const notes: string[] = verdict.notes.slice();
      if (decision.status === 'PARTIAL' && decision.missing_aspect.length > 0) {
        if (!notes.includes(decision.missing_aspect)) notes.push(decision.missing_aspect);
      }
      if (verdict.completeness === 'PARTIAL' && notes.length === 0) {
        notes.push('证据链尚未完整衔接，需人工核对');
      }
      const group: AnswerGroup = { group_id: 'G' + index, scenario_label: this.labelOf(items[0]),
        completeness: verdict.completeness, items: items, summary: this.makeSummary('idle', '', []) };
      if (verdict.completeness === 'PARTIAL') group.missing_note = notes.join('；');
      groups.push(group);
    }
    let mode: AnswerMode = 'no_support';
    if (groups.length === 1 && groups[0].items.length === 1 && groups[0].completeness === 'COMPLETE') mode = 'single';
    else if (groups.length >= 1) mode = 'group';
    return { mode: mode, query: query, groups: groups, timings_ms: timings };
  }

  private async scopeCandidates(pool: PoolEntry[]): Promise<ScopeCandidate[]> {
    const out: ScopeCandidate[] = [];
    for (const entry of pool) {
      const row: ClauseRow | null = await this.rowOf(entry);
      if (row === null) continue;
      const parent: ParentBlockView = await this.parentBlockOf(entry, row);
      const refs: ExplicitReferenceView[] = await this.referencesOf(row.article_id);
      let tableHeaderMissing: boolean = false;
      for (const member of parent.members) {
        if (member.kind === 'table_row' && member.tableHeader === null) {
          tableHeaderMissing = true;
        }
      }
      const targets: string[] = [];
      for (const ref of refs) targets.push(ref.to_article_id);
      out.push({ sourceId: entry.sourceId, articleId: row.article_id, docId: row.doc_id,
        versionId: row.version_id, scopeTag: row.scope_tag, chapterPath: parent.chapterPath,
        parentId: parent.parentId, parentComplete: parent.isComplete && entry.promptComplete,
        tableHeaderMissing: tableHeaderMissing, referenceTargets: targets });
    }
    return out;
  }

  private async itemFor(entry: PoolEntry, role: string): Promise<AnswerItem | null> {
    const row: ClauseRow | null = await this.rowOf(entry);
    if (row === null) return null;
    const parent: ParentBlockView = await this.parentBlockOf(entry, row);
    const refs: ExplicitReferenceView[] = await this.referencesOf(row.article_id);
    const snippet: string = this.snippet(row.text);
    if (snippet.length === 0 || !row.text.includes(snippet) ||
      !parent.members.some((member): boolean => member.articleId === row.article_id && member.clause.text === row.text)) {
      return null;
    }
    const members: ParentMemberView[] = [];
    for (const member of parent.members) {
      const clause: ClauseRow = member.clause;
      const header: ClauseRow | null = member.tableHeader;
      members.push({
        rowid: clause.rowid, ordinal: member.ordinal, kind: member.kind, article_id: clause.article_id,
        article_no: clause.article_no, chapter: clause.chapter, text: clause.text, pdf_page_start: clause.pdf_page_start,
        pdf_pages_all: clause.pdf_pages_all, table_header_rowid: header === null ? 0 : header.rowid,
        table_header_article_no: header === null ? '' : header.article_no,
        table_header_text: header === null ? '' : header.text
      });
    }
    const original = this.structured?.originalFor(row.doc_id, row.version_id);
    return {
      source_id: entry.sourceId, role_tag: role, article_id: row.article_id, doc_id: row.doc_id,
      doc_title: row.doc_title, version_id: row.version_id, article_no: row.article_no, snippet: snippet,
      full_text: row.text, hop: entry.hop, chapter: row.chapter, pdf_page_start: row.pdf_page_start,
      source_url: row.source_url, truncated: snippet.length < row.text.length, scope_tag: row.scope_tag,
      pdf_pages_all: row.pdf_pages_all, original_path: original?.absolutePath ?? '', parent_id: parent.parentId,
      parent_chapter_path: parent.chapterPath, parent_is_complete: parent.isComplete,
      parent_members: members, explicit_references: refs
    };
  }

  private async parentBlockOf(entry: PoolEntry, row: ClauseRow): Promise<ParentBlockView> {
    if (entry.parent !== null) return entry.parent;
    const view: ParentBlockView | null = this.structured === null ? null : await this.structured.parentBlockByRowid(row.rowid);
    const parent: ParentBlockView = view ?? buildVirtualParentBlock(row);
    entry.parent = parent;
    return parent;
  }

  private async referencesOf(articleId: string): Promise<ExplicitReferenceView[]> {
    try {
      const refs: ExplicitReferenceView[] = [];
      for (const link of await this.reader.linksFrom(articleId)) {
        if (link.link_type !== 'reference') continue;
        const rowid: number = this.reader.rowidOf(link.to_id) ?? 0;
        refs.push({ from_article_id: articleId, to_article_id: link.to_id, to_rowid: rowid,
          link_type: 'reference', bridge_term: link.bridge_term, resolved: rowid > 0 });
      }
      return refs;
    } catch (_) {
      return [];
    }
  }

  private labelOf(item: AnswerItem): string {
    return item.doc_title + ' · ' + item.version_id + ' · ' + item.article_no;
  }

  private resultNotice(decision: Sag2Decision, result: AnswerGroupResult): string {
    if (decision.status === 'NEED_HOP') return '模型仍要求补查；已保留两轮内找到的原文待核对';
    if (decision.status === 'PARTIAL') return '模型标注待核对；已保留可回查原文';
    if (result.mode === 'no_support') return '没有可回查的授权原文';
    return '';
  }

  private supersededResult(query: string, timings: AnswerTimings): AnswerGroupResult {
    timings.superseded = 1;
    timings.decision_calls = this.queryDecisionCalls;
    this.metrics.superseded++;
    return this.emptyResult(query, 'no_support', timings, '查询已被新请求替换，旧结果未提交');
  }

  private emptyResult(query: string, mode: AnswerMode, timings: AnswerTimings, notice: string): AnswerGroupResult {
    const result: AnswerGroupResult = { mode: mode, query: query, groups: [], timings_ms: timings };
    if (notice.length > 0) result.notice = notice;
    this.metrics.notice = notice;
    return result;
  }

  private snippet(text: string): string {
    const points: string[] = Array.from(text);
    if (points.length <= this.options.snippetCodepoints) return text;
    return points.slice(0, this.options.snippetCodepoints).join('');
  }
}
