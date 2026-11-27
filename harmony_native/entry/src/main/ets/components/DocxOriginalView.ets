import { webview } from '@kit.ArkWeb';
import { fileIo as fs } from '@kit.CoreFileKit';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { LocalPreviewPolicy } from '../services/LocalPreviewPolicy';

// Renders the original DOCX layout with docx-preview in a local WebView.
// The document bytes never leave the device; the WebView fetches them through
// onInterceptRequest from the app sandbox.
@Component
export struct DocxOriginalView {
  @Prop @Watch('onPathChanged') filePath: string;
  @Prop @Watch('onDarkChanged') dark: boolean;
  @Prop @Watch('onHighlightChanged') highlightJson: string = '';
  @Prop @Watch('onFocusChanged') focusJson: string = '';
  private controller: webview.WebviewController = new webview.WebviewController();
  @State pageLoaded: boolean = false;

  private onPathChanged(): void {
    if (!this.filePath) return;
    try { this.controller.refresh(); } catch (_) { /* The page may not be attached yet. */ }
  }

  private onDarkChanged(): void {
    if (!this.pageLoaded) return;
    try { this.controller.runJavaScript('setDark(' + this.dark + ')'); } catch (_) { /* Ignore before load. */ }
  }

  private onHighlightChanged(): void { this.applyHighlights(); }

  private onFocusChanged(): void { this.applyFocus(); }

  private applyHighlights(): void {
    if (!this.pageLoaded) return;
    try { this.controller.runJavaScript('highlightTerms(' + (this.highlightJson || '[]') + ')'); } catch (_) { /* Ignore before load. */ }
  }

  private applyFocus(): void {
    if (!this.pageLoaded) return;
    try { this.controller.runJavaScript('focusText(' + (this.focusJson || '""') + ')'); } catch (_) { /* Ignore before load. */ }
  }

  private async supplyDocument(response: WebResourceResponse, path: string): Promise<void> {
    try {
      const size = (await fs.stat(path)).size;
      if (size <= 0 || size > 32 * 1024 * 1024) throw new Error('document_limit');
      const file = await fs.open(path, fs.OpenMode.READ_ONLY);
      const buffer = new ArrayBuffer(size);
      try {
        let offset = 0;
        while (offset < size) {
          const part = new ArrayBuffer(Math.min(256 * 1024, size - offset));const length = await fs.read(file.fd, part);
          if (!length) throw new Error('incomplete_document');
          new Uint8Array(buffer).set(new Uint8Array(part, 0, length), offset);offset += length;
        }
      } finally { await fs.close(file); }
      response.setResponseCode(200);response.setResponseData(buffer);
    } catch (_) { response.setResponseCode(404);response.setResponseData(''); }
    response.setResponseIsReady(true);
  }

  build() {
    Column() {
      Web({ src: $rawfile('docx/viewer.html'), controller: this.controller })
        .javaScriptAccess(true)
        .domStorageAccess(false)
        .fileAccess(false)
        .zoomAccess(false)
        .horizontalScrollBarAccess(false)
        .verticalScrollBarAccess(false)
        .backgroundColor('#EEF2F7')
        .width('100%')
        .height('100%')
        .onPageEnd(() => {
          this.pageLoaded = true;
          try { this.controller.runJavaScript('setDark(' + this.dark + ')'); } catch (_) { /* Ignore. */ }
          this.applyHighlights();
          this.applyFocus();
        })
        .onInterceptRequest((event) => {
          const url = event.request.getRequestUrl();
          if (!LocalPreviewPolicy.canRequest(url, 'docx', 'document.docx')) {
            const denied = new WebResourceResponse();denied.setResponseCode(403);denied.setResponseData('');denied.setResponseIsReady(true);return denied;
          }
          if (!LocalPreviewPolicy.isDocument(url, 'docx', 'document.docx')) return null;
          const response = new WebResourceResponse();
          response.setResponseIsReady(false);
          response.setResponseMimeType('application/vnd.openxmlformats-officedocument.wordprocessingml.document');
          response.setResponseEncoding('utf-8');
          response.setResponseHeader([
            { headerKey: 'Access-Control-Allow-Origin', headerValue: '*' },
            { headerKey: 'Cache-Control', headerValue: 'no-store' }
          ]);
          this.supplyDocument(response, this.filePath);
          return response;
        })
        .onOverrideUrlLoading((request) => !LocalPreviewPolicy.canNavigate(request.getRequestUrl(), 'docx'))
    }
    .width('100%')
    .height('100%')
  }
}
