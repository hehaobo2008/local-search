export interface LoadOptions {
  n_ctx?: number;
  n_threads?: number;
  n_batch?: number;
  n_gpu_layers?: number;
  seed?: number;
  use_mmap?: boolean;
  use_mlock?: boolean;
  kv_cache_q8?: boolean;
  use_extra_buffers?: boolean;
  evict_file_cache?: boolean;
  backend?: string;
}

export interface DecideOptions {
  max_tokens?: number;
  token_budget?: number;
  temperature?: number;
  enforce_json?: boolean;
}

export interface DecideResult {
  text: string;
  valid_json: boolean;
  truncated: boolean;
  cancelled: boolean;
  prompt_tokens: number;
  output_tokens: number;
  first_token_ms: number;
  elapsed_ms: number;
  finish_reason: string;
  error: string;
}

export interface StreamOptions {
  max_tokens?: number;
  temperature?: number;
}

export interface StreamResult {
  text: string;
  output_tokens: number;
  cancelled: boolean;
  elapsed_ms: number;
  finish_reason: string;
  error: string;
}

export interface EngineStatus {
  state: string;
  backend: string;
  loaded: boolean;
  busy: boolean;
}

export interface LoadedInfo {
  backend: string;
  elapsed_ms: number;
  cache_advice_result: number;
}

export interface ProcessMemory {
  rss_kib: number;
  peak_rss_kib: number;
}

export function loadModel(path: string, options?: LoadOptions): Promise<LoadedInfo>;
export function decideJson(prompt: string, gbnf: string, options?: DecideOptions): Promise<DecideResult>;
export function streamSummary(
  prompt: string,
  onToken: (token: string) => void,
  options?: StreamOptions
): Promise<StreamResult>;
export function unload(): Promise<void>;
export function cancel(): void;
export function getStatus(): EngineStatus;
export function getProcessMemory(): ProcessMemory;
