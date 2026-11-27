import { common } from '@kit.AbilityKit';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { PcBridgeCandidate, PcBridgeError, PcBridgeTopK } from '../models/PcBridgeModels';
import { LocalClauseSearch, LocalHit, LocalRun } from './LocalClauseSearch';

export interface LocalClauseHealth { search_ready: boolean }
interface LocalClauseState {
  status: string; busy: boolean; health: LocalClauseHealth | null; candidates: PcBridgeCandidate[];
  error: PcBridgeError | null; notice: string; lastQuery: string;
}

export class LocalClauseController {
  private engine: LocalClauseSearch = new LocalClauseSearch();
  private activity: Promise<void> | null = null;
  private sequence: number = 0;
  private disposed: boolean = false;
  private state: LocalClauseState = {status: 'idle', busy: false, health: null,
    candidates: [], error: null, notice: '', lastQuery: ''};
  public snapshot(): LocalClauseState { return this.state; }
  public isDisposed(): boolean { return this.disposed; }
  private current(ticket: number): boolean { return !this.disposed && this.sequence === ticket; }
  private async waitForSlot(): Promise<void> {
    if (this.activity !== null) await this.activity;
  }
  private updateActivity(work: Promise<void>): void {
    this.activity = work;
  }
  public async health(ctx: common.UIAbilityContext): Promise<void> {
    if (this.disposed) return;
    const ticket = ++this.sequence;
    this.state.busy = true; this.state.status = 'checking_health'; this.state.error = null;
    try {
      await this.waitForSlot();
      if (!this.current(ticket)) return;
      const task: Promise<number> = this.engine.check(ctx);
      this.updateActivity(task.then((): void => {}).catch((): void => {}));
      const count = await task;
      if (!this.current(ticket)) return;
      this.state.health = {search_ready: count > 0};
      this.state.status = count > 0 ? 'health_ready' : 'health_not_ready';
      this.state.notice = '已在手机上生成 ' + count + ' 条公开语料向量';
    } catch (_) {
      if (!this.current(ticket)) return;
      this.state.health = {search_ready: false}; this.state.status = 'error';
      this.state.error = new PcBridgeError('LOCAL_MODEL_CHECK_FAILED','手机本地模型未就绪');
    } finally { if (this.current(ticket)) this.state.busy = false; }
  }
  private card(hit: LocalHit, neural: boolean): PcBridgeCandidate {
    const row = hit.row;
    const cp: string[] = Array.from(row.text);
    const preview: string = cp.slice(0, 175).join('');
    return {
      article_id: row.article_id, doc_id: row.doc_id, doc_title: row.doc_title, version_id: row.version_id,
      article_no: row.article_no, chapter: row.chapter, anchor: row.anchor, pdf_page_start: row.pdf_page_start,
      pdf_pages_all: row.pdf_pages_all, source_url: row.source_url, sha256: row.sha256,
      snippet: preview, snippet_codepoints: Math.min(175, cp.length), total_codepoints: cp.length,
      truncated: cp.length > 175, full_text: row.text, fused_score: hit.fusion,
      lexical_rank: hit.lexicalRank, dense_rank: neural ? hit.denseRank : null,
      lexical_contribution: hit.lexicalPart, dense_contribution: neural ? hit.densePart : 0,
      lexical_score: hit.lexical, dense_score: neural ? hit.semantic : null
    };
  }
  public async search(ctx: common.UIAbilityContext, raw: string, k: PcBridgeTopK): Promise<void> {
    if (this.disposed) return;
    const ticket = ++this.sequence;
    const q: string = raw.trim();
    this.state.candidates = []; this.state.error = null;
    if (!q || Array.from(q).length > 1000) {
      this.state.busy = false; this.state.status = 'error';
      this.state.error = new PcBridgeError('INVALID_QUERY','请输入 1 至 1000 个字符');
      return;
    }
    this.state.lastQuery = q; this.state.busy = true; this.state.status = 'searching';
    try {
      await this.waitForSlot();
      if (!this.current(ticket)) return;
      const task: Promise<LocalRun> = this.engine.search(ctx, q, k);
      this.updateActivity(task.then((): void => {}).catch((): void => {}));
      const r: LocalRun = await task;
      if (!this.current(ticket)) return;
      this.state.candidates = r.hits.map((h: LocalHit): PcBridgeCandidate => this.card(h, r.neural));
      this.state.health = { search_ready: r.neural };
      this.state.status = this.state.candidates.length > 0 ? 'ready' : 'empty';
      this.state.notice = r.neural ? '本机 BGE + BM25 · ' + r.dimension + ' 维 · 索引 ' + r.indexed + '/12'
        : '语义模型未就绪 · 本次仅本机关键词检索';
      const log: string = 'neural=' + r.neural + ' dim=' + r.dimension + ' norm=' + r.queryNorm.toFixed(6)
        + ' corpus=' + r.indexed + '/12 index_ms=' + r.indexMs + ' embed_ms=' + r.embedMs
        + ' total_ms=' + r.totalMs + ' ids=' + r.hits.map((h: LocalHit): string => h.row.article_id).join(',');
      hilog.info(0x5303, 'LS_NATIVE_UI', '%{public}s', log);
    } catch (_) {
      if (!this.current(ticket)) return;
      this.state.status = 'error'; this.state.error = new PcBridgeError('LOCAL_SEARCH_FAILED','手机本地检索失败，请重试');
    } finally { if (this.current(ticket)) this.state.busy = false; }
  }
  public cancel(_reason: string = 'cancelled'): void {
    if (this.disposed) return;
    this.sequence++; this.state.busy = false; this.state.status = 'cancelled';
    this.state.notice = '已取消本次显示';
  }
  public clear(): void {
    if (this.disposed) return;
    const h = this.state.health;
    this.sequence++;
    this.state = {status: 'idle', busy: false, health: h, candidates: [], error: null, notice: '', lastQuery: ''};
  }
  public dispose(): void { this.clear(); this.disposed = true; }
}
