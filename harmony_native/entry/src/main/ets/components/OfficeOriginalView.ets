import { webview } from '@kit.ArkWeb';
import { fileIo as fs } from '@kit.CoreFileKit';
import { LocalPreviewPolicy } from '../services/LocalPreviewPolicy';

@Component
export struct OfficeOriginalView {
  @Prop filePath: string = '';
  @Prop format: string = 'xlsx';
  @Prop @Watch('applyDark') dark: boolean = false;
  @Prop initialPage: number = 1;
  @Prop @Watch('applyPage') requestedPage: number = 1;
  @Prop @Watch('applyZoom') zoom: number = 1;
  @Prop highlightJson: string = '[]';
  @Prop focusJson: string = '""';
  onPageChange: (page: number, count: number) => void = () => {};
  private controller: webview.WebviewController = new webview.WebviewController();
  private pageLoaded: boolean = false;

  private run(code: string): void {
    if (this.pageLoaded) { try { this.controller.runJavaScript(code); } catch (_) {} }
  }
  private applyDark(): void { this.run('setDark(' + this.dark + ')'); }
  private applyPage(): void { this.run('setPage(' + this.requestedPage + ')'); }
  private applyZoom(): void { this.run('setZoom(' + this.zoom + ')'); }

  private async supplyDocument(response: WebResourceResponse, path: string): Promise<void> {
    try {
      const size = (await fs.stat(path)).size;
      if (size <= 0 || size > 32 * 1024 * 1024) throw new Error('document_limit');
      const file = await fs.open(path, fs.OpenMode.READ_ONLY);
      const buffer = new ArrayBuffer(size);
      try {
        let offset = 0;
        while (offset < size) {
          const part = new ArrayBuffer(Math.min(256 * 1024, size - offset));
          const length = await fs.read(file.fd, part);
          if (!length) throw new Error('incomplete_document');
          new Uint8Array(buffer).set(new Uint8Array(part, 0, length), offset); offset += length;
        }
      } finally { await fs.close(file); }
      response.setResponseCode(200); response.setResponseData(buffer);
    } catch (_) { response.setResponseCode(404); response.setResponseData(''); }
    response.setResponseIsReady(true);
  }

  build() {
    Web({ src: $rawfile('office/viewer.html'), controller: this.controller })
      .javaScriptAccess(true).domStorageAccess(false).fileAccess(false)
      .zoomAccess(true).horizontalScrollBarAccess(false).verticalScrollBarAccess(false)
      .backgroundColor(this.dark ? '#0B1120' : '#EEF2F7')
      .onPageEnd(() => {
        this.pageLoaded = true;
        this.applyDark();
        this.run('highlightTerms(' + this.highlightJson + ')');
        this.run('loadDocument(' + JSON.stringify(this.format) + ',' + this.initialPage + ')');
        this.applyZoom();
      })
      .onTitleReceive((event) => {
        const match = event.title.match(/^HCS_PAGE:(\d+):(\d+)$/);
        if (match) this.onPageChange(Number(match[1]), Number(match[2]));
      })
      .onInterceptRequest((event) => {
        const url = event.request.getRequestUrl();
        if (!LocalPreviewPolicy.canRequest(url, 'office', 'document.bin')) {
          const denied = new WebResourceResponse();denied.setResponseCode(403);denied.setResponseData('');denied.setResponseIsReady(true);return denied;
        }
        if (!LocalPreviewPolicy.isDocument(url, 'office', 'document.bin')) return null;
        const response = new WebResourceResponse();
        response.setResponseIsReady(false);
        response.setResponseMimeType('application/octet-stream');
        response.setResponseHeader([{ headerKey: 'Cache-Control', headerValue: 'no-store' },
          { headerKey: 'Access-Control-Allow-Origin', headerValue: '*' }]);
        this.supplyDocument(response, this.filePath);
        return response;
      })
      .onOverrideUrlLoading((request) => {
        const url = request.getRequestUrl();
        return !LocalPreviewPolicy.canNavigate(url, 'office');
      })
      .width('100%').height('100%')
  }
}
