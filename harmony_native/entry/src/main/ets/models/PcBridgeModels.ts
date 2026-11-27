export type PcBridgeTopK = 4 | 7;

export type PcBridgeModelState = 'not_loaded' | 'loading' | 'ready' | 'error';

export interface PcBridgeConcurrency {
  max_workers: number;
  queue_size: number;
}

export interface PcBridgeHealth {
  schema_version: string;
  status: string;
  service: string;
  backend_kind: string;
  endpoint: string;
  export_run: string;
  model_state: PcBridgeModelState;
  model_load_error_code: string | null;
  search_ready: boolean;
  model_artifacts_available: boolean;
  node_available: boolean;
  fusion_script_available: boolean;
  runs_root_available: boolean;
  export_available: boolean;
  service_shutting_down: boolean;
  bge_on_pc: boolean;
  device_run: boolean;
  generated_answer: boolean;
  concurrency: PcBridgeConcurrency;
  uptime_ms: number;
  note: string;
}

export interface PcBridgeBackend {
  kind: string;
  bge_on_pc: boolean;
  device_run: boolean;
  generated_answer: boolean;
  reranker: boolean;
  gate: boolean;
  endpoint: string;
  export_run: string;
  model_onnx_sha256: string;
  tokenizer_json_sha256: string;
  query_text_sha256: string;
  query_vector_sha256: string;
  manifest_sha256: string;
  corpus_sha256: string;
  npz_sha256: string;
  ids_json_sha256: string;
  vectors_f32_sha256: string;
  rrf_k: number;
  candidate_limit: number;
  snippet_codepoints_per_item: number;
  snippet_codepoints_total: number;
}

export interface PcBridgeCandidate {
  article_id: string;
  doc_id: string;
  doc_title: string;
  version_id: string;
  article_no: string;
  chapter: string;
  anchor: string;
  pdf_page_start: number;
  pdf_pages_all: number[];
  source_url: string;
  sha256: string;
  snippet: string;
  snippet_codepoints: number;
  total_codepoints: number;
  truncated: boolean;
  full_text: string;
  fused_score: number;
  lexical_rank: number | null;
  dense_rank: number | null;
  lexical_contribution: number;
  dense_contribution: number;
  lexical_score: number | null;
  dense_score: number | null;
}

export interface PcBridgeCounts {
  lexical: number;
  dense: number;
  fused: number;
  visible: number;
}

export interface PcBridgeTimings {
  request_total: number;
  model_load: number;
  model_reused: boolean;
  query_encode: number;
  fusion: number;
  projection: number;
}

export interface PcBridgeSearchResult {
  schema_version: string;
  status: string;
  query: string;
  top_k: PcBridgeTopK;
  backend: PcBridgeBackend;
  candidates: PcBridgeCandidate[];
  counts: PcBridgeCounts;
  timings_ms: PcBridgeTimings;
  request_id: string;
  note: string;
}

export interface PcBridgeTransport {
  health(): Promise<string>;
  search(query: string, topK: PcBridgeTopK): Promise<string>;
  cancel(): void;
  dispose(): void;
}

export interface PcBridgeSearchRequest {
  query: string;
  top_k: PcBridgeTopK;
}

export const PC_BRIDGE_ENDPOINT: string = '127.0.0.1:18765';
export const PC_BRIDGE_EXPORT_RUN: string = 'export_review_02';
export const PC_BRIDGE_MAX_RESPONSE_BYTES: number = 512 * 1024;
export const PC_BRIDGE_MAX_QUERY_CODEPOINTS: number = 1000;
export const PC_BRIDGE_DEFAULT_TOP_K: PcBridgeTopK = 4;
export const PC_BRIDGE_MAX_REDIRECTS: number = 0;

export function utf8ByteLength(value: string): number {
  let bytes = 0;
  for (let index = 0; index < value.length; index++) {
    const code = value.charCodeAt(index);
    if (code < 0x80) {
      bytes += 1;
    } else if (code < 0x800) {
      bytes += 2;
    } else if (code >= 0xD800 && code <= 0xDBFF) {
      if (index + 1 < value.length) {
        const next = value.charCodeAt(index + 1);
        if (next >= 0xDC00 && next <= 0xDFFF) {
          bytes += 4;
          index++;
        } else {
          bytes += 3;
        }
      } else {
        bytes += 3;
      }
    } else {
      bytes += 3;
    }
  }
  return bytes;
}

const HASH_RE: RegExp = /^[0-9a-f]{64}$/;
const MAX_SNIPPET_CODEPOINTS: number = 400;
const RRF_K: number = 60;
const CANDIDATE_LIMIT: number = 50;

export class PcBridgeError extends Error {
  public readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = 'PcBridgeError';
    this.code = code;
  }
}

export class PcBridgeTransportError extends PcBridgeError {
  constructor(code: string, message: string) {
    super(code, message);
    this.name = 'PcBridgeTransportError';
  }
}

function protocol(message: string): never {
  throw new PcBridgeError('PROTOCOL_ERROR', message);
}

function requireObject(value: Object, label: string): void {
  if (!value || Array.isArray(value) || typeof value !== 'object') {
    protocol(label + ' 必须是对象');
  }
}

function requireString(value: string, label: string): string {
  if (typeof value !== 'string' || value.length === 0) {
    protocol(label + ' 必须是非空字符串');
  }
  return value;
}

function requireText(value: string, label: string): string {
  if (typeof value !== 'string') {
    protocol(label + ' 必须是字符串');
  }
  return value;
}

function requireBool(value: boolean, label: string): boolean {
  if (typeof value !== 'boolean') {
    protocol(label + ' 必须是布尔值');
  }
  return value;
}

function requireFinite(value: number, label: string, minimum?: number): number {
  if (!Number.isFinite(value)) {
    protocol(label + ' 必须是有限数');
  }
  if (minimum !== undefined && value < minimum) {
    protocol(label + ' 不能小于最小值');
  }
  return value;
}

function requireInt(value: number, label: string, minimum: number, maximum?: number): number {
  if (!Number.isInteger(value) || value < minimum) {
    protocol(label + ' 必须是范围内整数');
  }
  if (maximum !== undefined && value > maximum) {
    protocol(label + ' 不能超过最大值');
  }
  return value;
}

function requireHash(value: string, label: string): string {
  if (typeof value !== 'string' || !HASH_RE.test(value)) {
    protocol(label + ' 必须是 64 位小写十六进制 hash');
  }
  return value;
}

function requireNullableRank(value: number | null, label: string): number | null {
  if (value === null) return null;
  return requireInt(value, label, 1, CANDIDATE_LIMIT);
}

function requireNullableFinite(value: number | null, label: string): number | null {
  if (value === null) return null;
  return requireFinite(value, label);
}

function requireCodePoints(value: string, label: string): number {
  requireText(value, label);
  return Array.from(value).length;
}

function requireModelState(value: PcBridgeModelState): PcBridgeModelState {
  if (value !== 'not_loaded' && value !== 'loading'
    && value !== 'ready' && value !== 'error') {
    protocol('model_state 非法');
  }
  return value;
}

function validateCandidate(candidate: PcBridgeCandidate): PcBridgeCandidate {
  requireObject(candidate, 'candidate');
  const articleId = requireString(candidate.article_id, 'candidate.article_id');
  const docId = requireString(candidate.doc_id, 'candidate.doc_id');
  const docTitle = requireString(candidate.doc_title, 'candidate.doc_title');
  const versionId = requireString(candidate.version_id, 'candidate.version_id');
  const articleNo = requireString(candidate.article_no, 'candidate.article_no');
  const chapter = requireString(candidate.chapter, 'candidate.chapter');
  const anchor = requireString(candidate.anchor, 'candidate.anchor');
  const sourceUrl = requireString(candidate.source_url, 'candidate.source_url');
  const sha256 = requireHash(candidate.sha256, 'candidate.sha256');
  const pageStart = requireInt(candidate.pdf_page_start, 'candidate.pdf_page_start', 0);
  if (!Array.isArray(candidate.pdf_pages_all)) {
    protocol('candidate.pdf_pages_all 必须是数组');
  }
  const pages: number[] = [];
  for (let index = 0; index < candidate.pdf_pages_all.length; index++) {
    pages.push(requireInt(candidate.pdf_pages_all[index],
      'candidate.pdf_pages_all[' + index + ']', 0));
  }
  const snippet = requireString(candidate.snippet, 'candidate.snippet');
  const fullText = requireString(candidate.full_text, 'candidate.full_text');
  const snippetCodepoints = requireInt(candidate.snippet_codepoints,
    'candidate.snippet_codepoints', 0, MAX_SNIPPET_CODEPOINTS);
  const totalCodepoints = requireInt(candidate.total_codepoints,
    'candidate.total_codepoints', snippetCodepoints);
  const truncated = requireBool(candidate.truncated, 'candidate.truncated');
  if (requireCodePoints(snippet, 'candidate.snippet') !== snippetCodepoints) {
    protocol('candidate.snippet 码点数不一致');
  }
  if (requireCodePoints(fullText, 'candidate.full_text') !== totalCodepoints) {
    protocol('candidate.full_text 码点数不一致');
  }
  if (!fullText.startsWith(snippet)) {
    protocol('candidate.snippet 不是 full_text 前缀');
  }
  if (truncated !== (snippetCodepoints < totalCodepoints)) {
    protocol('candidate.truncated 标记不一致');
  }
  const fusedScore = requireFinite(candidate.fused_score, 'candidate.fused_score');
  const lexicalRank = requireNullableRank(candidate.lexical_rank,
    'candidate.lexical_rank');
  const denseRank = requireNullableRank(candidate.dense_rank,
    'candidate.dense_rank');
  const lexicalContribution = requireFinite(candidate.lexical_contribution,
    'candidate.lexical_contribution', 0);
  const denseContribution = requireFinite(candidate.dense_contribution,
    'candidate.dense_contribution', 0);
  const lexicalScore = requireNullableFinite(candidate.lexical_score,
    'candidate.lexical_score');
  const denseScore = requireNullableFinite(candidate.dense_score,
    'candidate.dense_score');
  return {
    article_id: articleId,
    doc_id: docId,
    doc_title: docTitle,
    version_id: versionId,
    article_no: articleNo,
    chapter: chapter,
    anchor: anchor,
    pdf_page_start: pageStart,
    pdf_pages_all: pages,
    source_url: sourceUrl,
    sha256: sha256,
    snippet: snippet,
    snippet_codepoints: snippetCodepoints,
    total_codepoints: totalCodepoints,
    truncated: truncated,
    full_text: fullText,
    fused_score: fusedScore,
    lexical_rank: lexicalRank,
    dense_rank: denseRank,
    lexical_contribution: lexicalContribution,
    dense_contribution: denseContribution,
    lexical_score: lexicalScore,
    dense_score: denseScore
  };
}

function validateBackend(backend: PcBridgeBackend, topK: PcBridgeTopK): PcBridgeBackend {
  requireObject(backend, 'backend');
  if (requireString(backend.kind, 'backend.kind') !== 'pc_bge_cpu') {
    protocol('backend.kind 非法');
  }
  if (requireBool(backend.bge_on_pc, 'backend.bge_on_pc') !== true
    || requireBool(backend.device_run, 'backend.device_run') !== false
    || requireBool(backend.generated_answer, 'backend.generated_answer') !== false
    || requireBool(backend.reranker, 'backend.reranker') !== false
    || requireBool(backend.gate, 'backend.gate') !== false) {
    protocol('backend 身份字段非法');
  }
  if (requireString(backend.endpoint, 'backend.endpoint') !== PC_BRIDGE_ENDPOINT) {
    protocol('backend.endpoint 非法');
  }
  if (requireString(backend.export_run, 'backend.export_run') !== PC_BRIDGE_EXPORT_RUN) {
    protocol('backend.export_run 非法');
  }
  const modelHash = requireHash(backend.model_onnx_sha256, 'backend.model_onnx_sha256');
  const tokenizerHash = requireHash(backend.tokenizer_json_sha256,
    'backend.tokenizer_json_sha256');
  const queryTextHash = requireHash(backend.query_text_sha256,
    'backend.query_text_sha256');
  const queryVectorHash = requireHash(backend.query_vector_sha256,
    'backend.query_vector_sha256');
  const manifestHash = requireHash(backend.manifest_sha256,
    'backend.manifest_sha256');
  const corpusHash = requireHash(backend.corpus_sha256, 'backend.corpus_sha256');
  const npzHash = requireHash(backend.npz_sha256, 'backend.npz_sha256');
  const idsHash = requireHash(backend.ids_json_sha256, 'backend.ids_json_sha256');
  const vectorsHash = requireHash(backend.vectors_f32_sha256,
    'backend.vectors_f32_sha256');
  if (requireInt(backend.rrf_k, 'backend.rrf_k', 0) !== RRF_K) {
    protocol('backend.rrf_k 非法');
  }
  if (requireInt(backend.candidate_limit, 'backend.candidate_limit', 0) !== CANDIDATE_LIMIT) {
    protocol('backend.candidate_limit 非法');
  }
  if (requireInt(backend.snippet_codepoints_per_item,
    'backend.snippet_codepoints_per_item', 0) !== MAX_SNIPPET_CODEPOINTS) {
    protocol('backend.snippet_codepoints_per_item 非法');
  }
  if (requireInt(backend.snippet_codepoints_total,
    'backend.snippet_codepoints_total', 0) !== topK * MAX_SNIPPET_CODEPOINTS) {
    protocol('backend.snippet_codepoints_total 非法');
  }
  return {
    kind: 'pc_bge_cpu',
    bge_on_pc: true,
    device_run: false,
    generated_answer: false,
    reranker: false,
    gate: false,
    endpoint: PC_BRIDGE_ENDPOINT,
    export_run: PC_BRIDGE_EXPORT_RUN,
    model_onnx_sha256: modelHash,
    tokenizer_json_sha256: tokenizerHash,
    query_text_sha256: queryTextHash,
    query_vector_sha256: queryVectorHash,
    manifest_sha256: manifestHash,
    corpus_sha256: corpusHash,
    npz_sha256: npzHash,
    ids_json_sha256: idsHash,
    vectors_f32_sha256: vectorsHash,
    rrf_k: RRF_K,
    candidate_limit: CANDIDATE_LIMIT,
    snippet_codepoints_per_item: MAX_SNIPPET_CODEPOINTS,
    snippet_codepoints_total: topK * MAX_SNIPPET_CODEPOINTS
  };
}

function validateCounts(counts: PcBridgeCounts, visible: number): PcBridgeCounts {
  requireObject(counts, 'counts');
  const lexical = requireInt(counts.lexical, 'counts.lexical', 0);
  const dense = requireInt(counts.dense, 'counts.dense', 0);
  const fused = requireInt(counts.fused, 'counts.fused', 0);
  const visibleCount = requireInt(counts.visible, 'counts.visible', 0);
  if (visibleCount !== visible) {
    protocol('counts.visible 与候选数不一致');
  }
  return {
    lexical: lexical,
    dense: dense,
    fused: fused,
    visible: visibleCount
  };
}

function validateTimings(timings: PcBridgeTimings): PcBridgeTimings {
  requireObject(timings, 'timings_ms');
  return {
    request_total: requireInt(timings.request_total, 'timings_ms.request_total', 0),
    model_load: requireInt(timings.model_load, 'timings_ms.model_load', 0),
    model_reused: requireBool(timings.model_reused, 'timings_ms.model_reused'),
    query_encode: requireInt(timings.query_encode, 'timings_ms.query_encode', 0),
    fusion: requireInt(timings.fusion, 'timings_ms.fusion', 0),
    projection: requireInt(timings.projection, 'timings_ms.projection', 0)
  };
}

export function parseHealthResponse(raw: string): PcBridgeHealth {
  if (utf8ByteLength(raw) > PC_BRIDGE_MAX_RESPONSE_BYTES) {
    throw new PcBridgeError('RESPONSE_TOO_LARGE', 'health 响应超过 512KB UTF-8');
  }
  let parsed: PcBridgeHealth;
  try {
    parsed = JSON.parse(raw) as PcBridgeHealth;
  } catch (error) {
    throw new PcBridgeError('INVALID_JSON', 'health 响应不是有效 JSON');
  }
  requireObject(parsed, 'health');
  if (parsed.schema_version !== 'step08-bridge-health-1') {
    protocol('health.schema_version 非法');
  }
  if (parsed.status !== 'ok') protocol('health.status 非法');
  if (parsed.service !== 'pc_bge_bridge') protocol('health.service 非法');
  if (parsed.backend_kind !== 'pc_bge_cpu') protocol('health.backend_kind 非法');
  if (parsed.endpoint !== PC_BRIDGE_ENDPOINT) protocol('health.endpoint 非法');
  if (parsed.export_run !== PC_BRIDGE_EXPORT_RUN) protocol('health.export_run 非法');
  const modelState = requireModelState(parsed.model_state);
  if (parsed.model_load_error_code !== null
    && typeof parsed.model_load_error_code !== 'string') {
    protocol('health.model_load_error_code 非法');
  }
  const searchReady = requireBool(parsed.search_ready, 'health.search_ready');
  const modelArtifacts = requireBool(parsed.model_artifacts_available,
    'health.model_artifacts_available');
  const nodeAvailable = requireBool(parsed.node_available, 'health.node_available');
  const scriptAvailable = requireBool(parsed.fusion_script_available,
    'health.fusion_script_available');
  const runsAvailable = requireBool(parsed.runs_root_available,
    'health.runs_root_available');
  const exportAvailable = requireBool(parsed.export_available, 'health.export_available');
  const shuttingDown = requireBool(parsed.service_shutting_down,
    'health.service_shutting_down');
  if (requireBool(parsed.bge_on_pc, 'health.bge_on_pc') !== true
    || requireBool(parsed.device_run, 'health.device_run') !== false
    || requireBool(parsed.generated_answer, 'health.generated_answer') !== false) {
    protocol('health 身份字段非法');
  }
  requireObject(parsed.concurrency, 'health.concurrency');
  const maxWorkers = requireInt(parsed.concurrency.max_workers,
    'health.concurrency.max_workers', 1);
  const queueSize = requireInt(parsed.concurrency.queue_size,
    'health.concurrency.queue_size', 1);
  const uptimeMs = requireInt(parsed.uptime_ms, 'health.uptime_ms', 0);
  const note = requireText(parsed.note, 'health.note');
  const expectedReady = modelState === 'ready'
    && modelArtifacts && nodeAvailable && scriptAvailable
    && runsAvailable && exportAvailable && !shuttingDown;
  if (searchReady !== expectedReady) {
    protocol('health.search_ready 与依赖状态不一致');
  }
  return {
    schema_version: 'step08-bridge-health-1',
    status: 'ok',
    service: 'pc_bge_bridge',
    backend_kind: 'pc_bge_cpu',
    endpoint: PC_BRIDGE_ENDPOINT,
    export_run: PC_BRIDGE_EXPORT_RUN,
    model_state: modelState,
    model_load_error_code: parsed.model_load_error_code,
    search_ready: searchReady,
    model_artifacts_available: modelArtifacts,
    node_available: nodeAvailable,
    fusion_script_available: scriptAvailable,
    runs_root_available: runsAvailable,
    export_available: exportAvailable,
    service_shutting_down: shuttingDown,
    bge_on_pc: true,
    device_run: false,
    generated_answer: false,
    concurrency: {
      max_workers: maxWorkers,
      queue_size: queueSize
    },
    uptime_ms: uptimeMs,
    note: note
  };
}

export function parseSearchResponse(raw: string, query: string,
  topK: PcBridgeTopK): PcBridgeSearchResult {
  if (utf8ByteLength(raw) > PC_BRIDGE_MAX_RESPONSE_BYTES) {
    throw new PcBridgeError('RESPONSE_TOO_LARGE', 'search 响应超过 512KB UTF-8');
  }
  let parsed: PcBridgeSearchResult;
  try {
    parsed = JSON.parse(raw) as PcBridgeSearchResult;
  } catch (error) {
    throw new PcBridgeError('INVALID_JSON', 'search 响应不是有效 JSON');
  }
  requireObject(parsed, 'search');
  if (parsed.schema_version !== 'step08-bridge-result-1') {
    protocol('search.schema_version 非法');
  }
  if (parsed.status !== 'ok') protocol('search.status 非法');
  if (parsed.query !== query) protocol('search.query 与请求不一致');
  if (parsed.top_k !== topK) protocol('search.top_k 与请求不一致');
  if (!Array.isArray(parsed.candidates)) {
    protocol('search.candidates 必须是数组');
  }
  if (parsed.candidates.length > topK) {
    protocol('search.candidates 超过 TopK');
  }
  const candidates: PcBridgeCandidate[] = [];
  const ids = new Set<string>();
  let snippetTotal = 0;
  for (let index = 0; index < parsed.candidates.length; index++) {
    const candidate = validateCandidate(parsed.candidates[index]);
    if (ids.has(candidate.article_id)) protocol('search.candidates 存在重复 article_id');
    ids.add(candidate.article_id);
    snippetTotal += candidate.snippet_codepoints;
    candidates.push(candidate);
  }
  if (snippetTotal > topK * MAX_SNIPPET_CODEPOINTS) {
    protocol('search 候选片段总预算超限');
  }
  const backend = validateBackend(parsed.backend, topK);
  const counts = validateCounts(parsed.counts, candidates.length);
  const timings = validateTimings(parsed.timings_ms);
  const requestId = requireString(parsed.request_id, 'search.request_id');
  if (!requestId.startsWith('req_')) protocol('search.request_id 非法');
  const note = requireText(parsed.note, 'search.note');
  return {
    schema_version: 'step08-bridge-result-1',
    status: 'ok',
    query: query,
    top_k: topK,
    backend: backend,
    candidates: candidates,
    counts: counts,
    timings_ms: timings,
    request_id: requestId,
    note: note
  };
}