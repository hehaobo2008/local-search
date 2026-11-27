import {
  PcBridgeCandidate,
  PcBridgeError,
  PcBridgeHealth,
  PcBridgeSearchResult,
  PcBridgeTopK,
  PcBridgeTransport,
  PC_BRIDGE_DEFAULT_TOP_K,
  PC_BRIDGE_MAX_QUERY_CODEPOINTS,
  parseHealthResponse,
  parseSearchResponse
} from '../models/PcBridgeModels';

export type PcBridgeControllerStatus =
  'idle' | 'checking_health' | 'health_ready' | 'health_not_ready' |
  'searching' | 'ready' | 'empty' | 'cancelled' | 'error' | 'disposed';

export interface PcBridgeControllerState {
  status: PcBridgeControllerStatus;
  busy: boolean;
  health: PcBridgeHealth | null;
  candidates: PcBridgeCandidate[];
  error: PcBridgeError | null;
  notice: string;
  lastQuery: string;
  lastTopK: PcBridgeTopK;
}

export class PcBridgeController {
  private readonly transport: PcBridgeTransport;
  private sequence: number = 0;
  private disposed: boolean = false;
  private status: PcBridgeControllerStatus = 'idle';
  private busyState: boolean = false;
  private healthState: PcBridgeHealth | null = null;
  private candidateState: PcBridgeCandidate[] = [];
  private errorState: PcBridgeError | null = null;
  private noticeState: string = '';
  private lastQueryState: string = '';
  private lastTopKState: PcBridgeTopK = PC_BRIDGE_DEFAULT_TOP_K;

  constructor(transport: PcBridgeTransport) {
    this.transport = transport;
  }

  public snapshot(): PcBridgeControllerState {
    return {
      status: this.status,
      busy: this.busyState,
      health: this.healthState,
      candidates: this.candidateState.slice(),
      error: this.errorState,
      notice: this.noticeState,
      lastQuery: this.lastQueryState,
      lastTopK: this.lastTopKState
    };
  }

  public isDisposed(): boolean {
    return this.disposed;
  }

  public async health(): Promise<PcBridgeHealth | null> {
    if (this.disposed) return null;
    const sequence = ++this.sequence;
    this.busyState = true;
    this.status = 'checking_health';
    this.errorState = null;
    this.noticeState = '';
    try {
      const raw = await this.transport.health();
      if (!this.isCurrent(sequence)) return null;
      const health = parseHealthResponse(raw);
      if (!this.isCurrent(sequence)) return null;
      this.healthState = health;
      this.status = health.search_ready ? 'health_ready' : 'health_not_ready';
      this.noticeState = health.search_ready
        ? '电脑端 BGE 服务可用，手机 localhost 需授权调试转发'
        : '电脑端服务已响应但未就绪';
      return health;
    } catch (error) {
      if (!this.isCurrent(sequence)) return null;
      this.errorState = error instanceof PcBridgeError
        ? error
        : new PcBridgeError('NETWORK_ERROR',
          error instanceof Error ? error.message : '电脑端请求失败');
      this.status = 'error';
      this.noticeState = '电脑端 health 检查失败；未使用本地回退';
      return null;
    } finally {
      if (this.isCurrent(sequence)) this.busyState = false;
    }
  }

  public async search(query: string, topK: PcBridgeTopK = PC_BRIDGE_DEFAULT_TOP_K):
    Promise<PcBridgeSearchResult | null> {
    if (this.disposed) return null;
    const sequence = ++this.sequence;
    this.busyState = true;
    this.status = 'searching';
    this.candidateState = [];
    this.errorState = null;
    this.noticeState = '';
    if (typeof query !== 'string' || query.trim().length === 0
      || Array.from(query).length > PC_BRIDGE_MAX_QUERY_CODEPOINTS) {
      this.busyState = false;
      this.status = 'error';
      this.errorState = new PcBridgeError('INVALID_QUERY', '查询为空或超过 1000 码点');
      this.noticeState = '查询不符合要求';
      this.lastQueryState = '';
      return null;
    }
    if (topK !== 4 && topK !== 7) {
      this.busyState = false;
      this.status = 'error';
      this.errorState = new PcBridgeError('INVALID_TOP_K', 'TopK 只能是 4 或 7');
      this.noticeState = 'TopK 不符合要求';
      this.lastQueryState = '';
      return null;
    }
    this.lastQueryState = query;
    this.lastTopKState = topK;
    try {
      const raw = await this.transport.search(query, topK);
      if (!this.isCurrent(sequence)) return null;
      const result = parseSearchResponse(raw, query, topK);
      if (!this.isCurrent(sequence)) return null;
      this.candidateState = result.candidates;
      this.status = result.candidates.length === 0 ? 'empty' : 'ready';
      this.noticeState = '电脑端 BGE 候选，需核对原文';
      return result;
    } catch (error) {
      if (!this.isCurrent(sequence)) return null;
      this.errorState = error instanceof PcBridgeError
        ? error
        : new PcBridgeError('NETWORK_ERROR',
          error instanceof Error ? error.message : '电脑端请求失败');
      this.status = 'error';
      this.noticeState = '电脑端搜索失败；未使用本地回退';
      return null;
    } finally {
      if (this.isCurrent(sequence)) this.busyState = false;
    }
  }

  public cancel(reason: string = 'cancelled'): void {
    if (this.disposed) return;
    this.sequence++;
    this.stopTransportWait();
    this.busyState = false;
    this.status = 'cancelled';
    this.noticeState = '已停止手机端等待；电脑端计算可能继续';
    this.errorState = null;
  }

  public clear(): void {
    if (this.disposed) return;
    this.sequence++;
    this.stopTransportWait();
    this.busyState = false;
    this.status = 'idle';
    this.candidateState = [];
    this.errorState = null;
    this.noticeState = '';
    this.lastQueryState = '';
    this.lastTopKState = PC_BRIDGE_DEFAULT_TOP_K;
  }

  public async retry(): Promise<PcBridgeSearchResult | null> {
    if (this.disposed) return null;
    if (this.lastQueryState.trim().length === 0) {
      this.noticeState = '没有可重试查询';
      return null;
    }
    return this.search(this.lastQueryState, this.lastTopKState);
  }

  public dispose(): void {
    if (this.disposed) return;
    this.sequence++;
    this.disposed = true;
    this.busyState = false;
    this.status = 'disposed';
    this.candidateState = [];
    this.healthState = null;
    this.errorState = null;
    this.noticeState = '';
    this.lastQueryState = '';
    this.lastTopKState = PC_BRIDGE_DEFAULT_TOP_K;
    try {
      this.transport.dispose();
    } catch (_) {
    }
  }

  private isCurrent(sequence: number): boolean {
    return !this.disposed && sequence === this.sequence;
  }

  private stopTransportWait(): void {
    try {
      this.transport.cancel();
    } catch (_) {
    }
  }
}