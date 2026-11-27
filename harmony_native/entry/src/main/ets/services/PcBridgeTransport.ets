import { http } from '@kit.NetworkKit';
import {
  PcBridgeSearchRequest,
  PcBridgeTopK,
  PcBridgeTransport,
  PcBridgeTransportError,
  PC_BRIDGE_ENDPOINT,
  PC_BRIDGE_MAX_REDIRECTS,
  PC_BRIDGE_MAX_RESPONSE_BYTES,
  utf8ByteLength
} from '../models/PcBridgeModels';

const PC_BRIDGE_URL: string = 'http://' + PC_BRIDGE_ENDPOINT;
const PC_BRIDGE_TIMEOUT_MS: number = 60000;

export class PcBridgeHttpTransport implements PcBridgeTransport {
  private active: http.HttpRequest | null = null;
  private disposed: boolean = false;

  public health(): Promise<string> {
    return this.requestJson(http.RequestMethod.GET, '/health', null);
  }

  public search(query: string, topK: PcBridgeTopK): Promise<string> {
    const body: PcBridgeSearchRequest = { query: query, top_k: topK };
    return this.requestJson(http.RequestMethod.POST, '/search',
      JSON.stringify(body));
  }

  public cancel(): void {
    const current = this.active;
    this.active = null;
    if (current !== null) {
      try {
        current.destroy();
      } catch (_) {
      }
    }
  }

  public dispose(): void {
    this.disposed = true;
    this.cancel();
  }

  private async requestJson(method: http.RequestMethod, path: string,
    payload: string | null): Promise<string> {
    if (this.disposed) {
      throw new PcBridgeTransportError('DISPOSED', '电脑端传输已释放');
    }
    this.cancel();
    let request: http.HttpRequest | null = null;
    try {
      request = http.createHttp();
      this.active = request;
      const options: http.HttpRequestOptions = {
        method: method,
        header: { 'Content-Type': 'application/json' },
        connectTimeout: PC_BRIDGE_TIMEOUT_MS,
        readTimeout: PC_BRIDGE_TIMEOUT_MS,
        expectDataType: http.HttpDataType.STRING,
        usingCache: false,
        maxLimit: PC_BRIDGE_MAX_RESPONSE_BYTES,
        maxRedirects: PC_BRIDGE_MAX_REDIRECTS
      };
      if (payload !== null) options.extraData = payload;
      const response = await request.request(PC_BRIDGE_URL + path, options);
      if (this.disposed) {
        throw new PcBridgeTransportError('DISPOSED', '电脑端传输已释放');
      }
      const status: number = response.responseCode;
      // SDK API 23+ supports maxRedirects; 0 disables redirects.
      // A 3xx response is still rejected defensively.
      if (status >= 300 && status < 400) {
        throw new PcBridgeTransportError('REDIRECT_REJECTED', '电脑端响应重定向，已拒绝');
      }
      if (status !== 200) {
        throw new PcBridgeTransportError('HTTP_STATUS',
          '电脑端 HTTP 状态 ' + status);
      }
      const result = response.result;
      if (typeof result !== 'string') {
        throw new PcBridgeTransportError('INVALID_RESULT_TYPE',
          '电脑端响应不是字符串');
      }
      if (utf8ByteLength(result) > PC_BRIDGE_MAX_RESPONSE_BYTES) {
        throw new PcBridgeTransportError('RESPONSE_TOO_LARGE',
          '电脑端响应超过 512KB UTF-8');
      }
      return result;
    } catch (error) {
      if (error instanceof PcBridgeTransportError) throw error;
      throw new PcBridgeTransportError('NETWORK_ERROR', '电脑端 HTTP 请求失败');
    } finally {
      if (this.active === request) this.active = null;
      if (request !== null) {
        try {
          request.destroy();
        } catch (_) {
        }
      }
    }
  }
}