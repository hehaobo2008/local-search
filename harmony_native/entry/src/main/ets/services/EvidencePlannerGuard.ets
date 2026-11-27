import { EvidenceCorpus, EvidenceOutcome, EvidenceToolReply, EvidenceWindow } from './LocalEvidencePrototype';

interface PlannerCandidate { source_id: string; title: string; version: string; location: string; section: string; }
interface PlannerAction { action: string; query?: string; source_ids?: string[]; kind?: string; stop_reason?: string; }

// Stage and literal-span policy only, not a semantic support verifier.
// No test oracle or entity dictionary. execute() still authorizes tools.
export class EvidencePlannerGuard {
  private queries: string[] = [];
  private queryKeys: string[] = [];
  private expansions: string[] = [];
  private candidates: PlannerCandidate[] = [];
  private stage: string = 'identify';
  private lastRead: string[] = [];
  private expandedSources: string[] = [];
  private originalQuery: string;
  private subject: string = '';

  public constructor(originalQuery: string = '') { this.originalQuery = originalQuery; }

  private explicitSubjects(): string[] {
    const subjects: string[] = [];
    const pattern = /(?:演示)?作业\s*(?:[「『“"]([^」』”"]{1,24})[」』”"]|([\u4e00-\u9fffA-Za-z0-9_-]{1,24}?))(?=的?(?:负责人|分类|资格|资质|例外)|需要|在条件|可任职|[，。；：?？\s]|(?:和|与|或|及|、)(?:演示)?作业)/g;
    let match = pattern.exec(this.originalQuery);
    while (match !== null) {
      const subject = (match[1] || match[2]).trim();
      const unspecified = !match[1] && (/^(?:应由|应当由|由谁|谁负责|谁来|谁能|需要|什么|哪种|哪位|哪项)/.test(subject) || /^(?:应|由|的|谁|这|那|该|某|本)$/.test(subject) || /负责人|资质|资格/.test(subject));
      if (subject && !unspecified && !subjects.includes(subject)) subjects.push(subject);
      match = pattern.exec(this.originalQuery);
    }
    return subjects;
  }

  private subjectFromQuery(query: string): string {
    const match = /^(.{1,64}?)\s*分类(?:条款|规定|要求)?$/.exec(query.trim());
    return match ? match[1].trim().replace(/的$/, '') : '';
  }

  private explicitConditionConflict(outcome: EvidenceOutcome): boolean {
    const mentions = this.originalQuery.match(/条件[A-Za-z0-9]+/g) || [];
    if (mentions.length !== 1) return false;
    const match = /条件([A-Za-z0-9]{1,8})(?:明确)?不满足/.exec(this.originalQuery);
    if (!match) return false;
    return outcome.windows.some(window => window.quote.includes('仅在条件' + match[1] + '满足'));
  }

  private discoveredGrades(outcome: EvidenceOutcome): string[] {
    const grades: string[] = [];
    for (const window of outcome.windows) {
      const pattern = /(?:属于|归为|划为|分类为)\s*([^\s，。；：]{1,16}级)/g;
      let match = pattern.exec(window.quote);
      while (match !== null) {
        if (!grades.includes(match[1])) grades.push(match[1]);
        match = pattern.exec(window.quote);
      }
    }
    return grades;
  }

  private queryKey(query: string): string {
    return query.normalize('NFKC').toLowerCase().replace(/[\s，。？！、；：,.?!;:"'“”‘’（）()\[\]{}]/g, '');
  }

  public record(raw: string, reply: EvidenceToolReply): void {
    if (!reply.ok) return;
    const action = JSON.parse(raw) as PlannerAction;
    if (action.action === 'search') {
      if (!this.queries.length) this.subject = this.subjectFromQuery(action.query || '');
      this.queries.push(action.query || ''); this.queryKeys.push(this.queryKey(action.query || ''));
      this.candidates = JSON.parse(reply.payload) as PlannerCandidate[];
      this.stage = this.queries.length === 1 ? 'read_classification' : 'read_requirement';
    }
    if (action.action === 'read') {
      this.lastRead = action.source_ids || [];
      this.stage = this.queries.length <= 1 ? 'check_classification' : 'check_requirement';
    }
    if (action.action === 'expand') for (const id of action.source_ids || []) this.expansions.push(id + ':' + action.kind);
    if (action.action === 'expand') {
      const windows = JSON.parse(reply.payload) as EvidenceWindow[];
      this.expandedSources = windows.map(window => window.sourceId);
      this.stage = 'finish';
    }
  }

  private readable(outcome: EvidenceOutcome): PlannerCandidate[] {
    if (!this.stage.startsWith('read_')) return [];
    const unread = this.candidates.filter(candidate => !outcome.windows.some(window => window.sourceId === candidate.source_id));
    const grades = this.discoveredGrades(outcome);
    const matching = unread.filter(candidate => this.stage === 'read_classification' ? candidate.section.includes('分类') : grades.some(grade => candidate.section.includes(grade)));
    // Metadata is a selection hint, never evidence: read() still returns raw
    // text, and literal/semantic checks can reject misleading headings.
    return matching.length ? matching : unread;
  }

  private exceptionWindowPresent(outcome: EvidenceOutcome, corpus: EvidenceCorpus): boolean {
    const references: string[] = [];
    for (const window of outcome.windows.filter(row => this.lastRead.includes(row.sourceId))) {
      const terms = window.quote.match(/特殊情形[A-Za-z0-9]+/g) || [];
      for (const term of terms) if (!references.includes(term)) references.push(term);
    }
    return outcome.windows.some(window => this.expandedSources.includes(window.sourceId) &&
      corpus.chunks.some(chunk => chunk.id === window.chunkId && chunk.sectionTitle.includes('例外')) &&
      (!references.length || references.some(term => window.quote.includes(term))));
  }

  public expandable(outcome: EvidenceOutcome, corpus: EvidenceCorpus, kind: string = 'neighbor'): string[] {
    const readChunks = outcome.windows.map(window => window.chunkId);
    return outcome.windows.filter(window => (this.stage !== 'check_requirement' || this.lastRead.includes(window.sourceId)) &&
      !this.expansions.includes(window.sourceId + ':' + kind) &&
      corpus.links.some(link => link.from === window.chunkId && link.kind === kind && !readChunks.includes(link.to)))
      .map(window => window.sourceId);
  }

  // Call after the session's strict schema preflight; this never grants access.
  public preflight(raw: string, outcome: EvidenceOutcome, corpus: EvidenceCorpus): string {
    const action = JSON.parse(raw) as PlannerAction;
    if (this.stage === 'identify' && action.action === 'search' &&
      (!(action.query || '').includes('分类') || /负责人|资格|资质|例外/.test(action.query || ''))) return 'classification_query_only';
    if (this.stage === 'identify' && action.action === 'search' && this.originalQuery) {
      const subject = this.subjectFromQuery(action.query || '');
      if (!subject || !this.originalQuery.includes(subject)) return 'query_subject_must_be_literal_question_span';
    }
    const grades = this.discoveredGrades(outcome);
    if (this.stage === 'check_classification' && action.action === 'search' && grades.length &&
      !grades.some(grade => (action.query || '').includes(grade))) return 'use_grade_quoted_in_evidence';
    if (this.stage === 'identify' && action.action === 'stop' && action.stop_reason === 'need_context' && this.explicitSubjects().length === 1) return 'explicit_subject_already_in_question';
    if (action.action === 'search' && this.queryKeys.includes(this.queryKey(action.query || ''))) return 'duplicate_query';
    if (action.action === 'read') {
      if ((action.source_ids || []).some(id => outcome.windows.some(window => window.sourceId === id))) return 'already_read';
      if ((action.source_ids || []).some(id => !this.candidates.some(candidate => candidate.source_id === id))) return 'not_in_candidates';
      if ((action.source_ids || []).some(id => !this.readable(outcome).some(candidate => candidate.source_id === id))) return 'not_in_stage_candidates';
    }
    if (action.action === 'expand' && (action.source_ids || []).some(id => !this.expandable(outcome, corpus, action.kind).includes(id))) return 'no_unread_link';
    if (action.action === 'stop' && action.stop_reason === 'complete' && !outcome.windows.length) return 'no_read_evidence';
    if (action.action === 'stop' && action.stop_reason === 'no_support' && !this.queries.length) return 'search_required';
    // Sampling grammar is advisory: enforce the same capabilities on the host
    // even if a caller bypasses constrained decoding.
    if (action.action === 'stop') {
      if (action.stop_reason === 'need_context' && this.stage !== 'identify') return 'clarification_stage_only';
      if (action.stop_reason === 'complete' && this.stage !== 'finish') return 'planning_steps_incomplete';
      if (action.stop_reason === 'complete' && !this.exceptionWindowPresent(outcome, corpus)) return 'exception_window_required';
      return '';
    }
    if (action.action === 'search') {
      if (this.stage !== 'identify' && this.stage !== 'check_classification') return 'search_stage_only';
      if (this.stage === 'identify') {
        const subjects = this.explicitSubjects();
        if (this.originalQuery && subjects.length !== 1) return 'one_explicit_subject_required';
        if (subjects.length === 1 && this.subjectFromQuery(action.query || '') !== subjects[0]) return 'use_explicit_question_subject';
      } else {
        if (!this.subject || !outcome.windows.some(window => window.quote.includes(this.subject))) return 'subject_not_in_read_evidence';
        if (this.explicitConditionConflict(outcome)) return 'explicit_condition_conflict';
      }
    }
    if (action.action === 'read' && (!this.stage.startsWith('read_') || (action.source_ids || []).length !== 1)) return 'read_stage_or_count';
    if (action.action === 'expand') {
      if (this.stage !== 'check_requirement' || action.kind !== 'neighbor' || (action.source_ids || []).length !== 1) return 'expand_stage_or_count';
      if (!outcome.windows.some(window => this.lastRead.includes(window.sourceId) && grades.some(grade => window.quote.includes(grade)))) return 'requirement_not_in_read_evidence';
    }
    return '';
  }

  public state(outcome: EvidenceOutcome, corpus: EvidenceCorpus): string {
    const grades = this.discoveredGrades(outcome);
    return JSON.stringify({ stage: this.stage, searched: this.queries, explicit_subject_spans: this.explicitSubjects(), query_subject: this.subject,
      subject_grounded: !!this.subject && outcome.windows.some(window => window.quote.includes(this.subject)),
      explicit_condition_conflict: this.explicitConditionConflict(outcome),
      requirement_grounded: outcome.windows.some(window => this.lastRead.includes(window.sourceId) && grades.some(grade => window.quote.includes(grade))),
      unread_candidates: this.readable(outcome),
      exception_window_present: this.exceptionWindowPresent(outcome, corpus),
      literal_grade_terms: this.discoveredGrades(outcome),
      read_evidence: outcome.windows.map(window => ({ source_id: window.sourceId, version: window.version, location: window.location, quote: window.quote })),
      expandable_neighbor: this.expandable(outcome, corpus), searches_used: outcome.searches, windows_used: outcome.windows.length });
  }
}
