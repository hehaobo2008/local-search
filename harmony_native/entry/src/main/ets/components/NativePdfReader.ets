import { PdfView, pdfViewManager, pdfService } from '@kit.PDFKit';
import { pasteboard } from '@kit.BasicServicesKit';
import { FrameCallback } from '@kit.ArkUI';
import { UserMark, MarkType } from '../models/DomainModels';
import { MarkOverlayService } from '../services/MarkOverlayService';
import { DocumentProcessingService } from '../services/DocumentProcessingService';
import { ReaderFrameQueue } from '../services/ReaderFrameQueue';
import { ReaderViewportProbe } from '../services/ReaderViewportProbe';
import { ReaderViewport, ReaderViewportTransform } from '../services/ReaderViewportTransform';

export interface NativeTextRange { text: string; pageNumber: number; boxes: number[][]; }
interface NativePaint { page: number; rect: pdfService.PdfRect; color: string; id: string; }
interface ViewPaint { x: number; y: number; width: number; height: number; color: string; id: string; }
interface SelectionGlyph { text: string; rect: pdfService.PdfRect; }
class ReaderVsyncCallback extends FrameCallback {
  private callback: () => void;
  constructor(callback: () => void) { super(); this.callback = callback; }
  onFrame(_time: number): void { this.callback(); }
}

@Component
export struct NativePdfReader {
  @Prop path: string = '';
  @Prop initialPage: number = 1;
  @Prop pageDirection: string = 'vertical';
  @Prop focusPage: number = 1;
  @Prop @Watch('jump') jumpRequest: number = 0;
  @Prop matchPage: number = 0;
  @Prop matchText: string = '';
  @Prop matchContext: string = '';
  @Prop matchOffset: number = -1;
  @Prop matchBoxes: number[][] = [];
  @Prop @Watch('refreshMarks') savedMarks: UserMark[] = [];
  onPageChange: (page: number) => void = () => {};
  onRangeAction: (range: NativeTextRange, type: MarkType) => void = () => {};
  onMarkTap: (id: string) => void = () => {};
  onMatchResolved: (page: number, found: boolean) => void = () => {};
  @State selectedText: string = '';
  @State paints: ViewPaint[] = [];
  @State loadError: boolean = false;
  @State menuTop: number = 8;
  @State viewHeight: number = 0;
  @State startHandleX: number = 0;
  @State startHandleY: number = 0;
  @State endHandleX: number = 0;
  @State endHandleY: number = 0;
  private controller: pdfViewManager.PdfController = new pdfViewManager.PdfController();
  private document: pdfService.PdfDocument | null = null;
  private selectedRange: NativeTextRange | null = null;
  private nativePaints: NativePaint[] = [];
  private currentPage: number = 1;
  private ready: boolean = false;
  private alive: boolean = true;
  private generation: number = 0;
  private glyphs: SelectionGlyph[] = [];
  private selectionStart: number = 0;
  private selectionEnd: number = 0;
  private handleOriginX: number = 0;
  private handleOriginY: number = 0;
  private multiTouchSequence: boolean = false;
  private multiTouchRelease: number = -1;
  private pinchStartZoom: number = 1;
  private pinchScale: number = 1;
  private scrollPosition: pdfViewManager.ScrollParam | null = null;
  private panOrigin: pdfViewManager.ScrollParam | null = null;
  private fingers: Map<number, TouchObject> = new Map();
  private pinchDistance: number = 0;
  private viewLeft: number = 0;
  private viewTop: number = 0;
  private viewWidth: number = 0;
  private pinchCenterX: number = 0;
  private pinchCenterY: number = 0;
  private pinchAnchorPoint: pdfService.PdfPoint | null = null;
  private pinchAnchorPage: number = 0;
  private pinchBaseViewport: ReaderViewport | null = null;
  private pendingViewport: ReaderViewport | null = null;
  private pinchStartX: number = 0;
  private pinchStartY: number = 0;
  private frameQueue: ReaderFrameQueue | null = null;
  private pendingZoom: number | null = null;
  private pendingPan: number[] = [];
  private searchHighlights: pdfViewManager.PageRects[] = [];
  private lastTouchEvent: string = '';
  private matchReported: boolean = false;

  aboutToAppear(): void {
    this.alive = true;
    this.frameQueue = new ReaderFrameQueue((callback: () => void) => {
      this.getUIContext().postFrameCallback(new ReaderVsyncCallback(callback));
    }, () => { this.renderFrame(); });
    this.load();
  }
  aboutToDisappear(): void {
    this.alive = false; this.generation++; this.ready = false;
    this.frameQueue?.dispose(); this.frameQueue = null; this.fingers.clear();
    if (this.multiTouchRelease >= 0) clearTimeout(this.multiTouchRelease);
    this.controller.releaseDocument();
    if (this.document) { this.document.releaseDocument(); this.document = null; }
  }
  private async load(): Promise<void> {
    try {
      const result = await this.controller.loadDocument(this.path, '', this.initialPage - 1);
      if (!this.alive) return;
      if (result !== pdfService.ParseResult.PARSE_SUCCESS) throw new Error('pdf_load_failed');
      this.document = new pdfService.PdfDocument();
      if (this.document.loadDocument(this.path) !== pdfService.ParseResult.PARSE_SUCCESS) throw new Error('pdf_geometry_failed');
      this.controller.setDisplayDirection(this.pageDirection === 'vertical' ? pdfViewManager.DisplayDirection.VERTICAL : pdfViewManager.DisplayDirection.HORIZONTAL);
      this.controller.setPageContinuous(this.pageDirection === 'vertical');
      this.controller.registerPageChangedListener((index: number) => {
        this.currentPage = index + 1; this.onPageChange(this.currentPage); this.refreshMarks();
      });
      this.controller.registerScrollListener((position: pdfViewManager.ScrollParam) => {
        this.scrollPosition = position; this.requestFrame();
      });
      this.controller.registerScaleChangedListener(() => {
        this.requestFrame();
      });
      this.ready = true; this.currentPage = this.initialPage;
      await this.refreshMarks();
    } catch (_) { if (this.alive) this.loadError = true; }
  }
  private jump(): void { if (this.ready) this.controller.goToPage(this.focusPage - 1); }
  private rect(box: number[], width: number, height: number): pdfService.PdfRect {
    const rect = new pdfService.PdfRect();
    rect.left = box[0] * width; rect.right = (box[0] + box[2]) * width;
    rect.top = (1 - box[1]) * height; rect.bottom = (1 - box[1] - box[3]) * height;
    return rect;
  }
  private async refreshMarks(): Promise<void> {
    if (!this.ready || !this.document) return;
    const request = ++this.generation;
    const result: NativePaint[] = [];
    const highlight: pdfViewManager.PageRects[] = [];
    let matchChecked: boolean = false;
    let matchFound: boolean = false;
    const pageCount = this.document.getPageCount();
    for (let pageNumber = Math.max(1, this.currentPage - 1); pageNumber <= Math.min(pageCount, this.currentPage + 1); pageNumber++) {
      if (!this.alive || request !== this.generation || !this.document) return;
      const page = this.document.getPage(pageNumber - 1);
      const width = page.getWidth(); const height = page.getHeight(); page.release();
      const saved = await MarkOverlayService.locate(this.path, pageNumber, true, this.savedMarks);
      for (const box of saved) result.push({ page: pageNumber - 1, rect: this.rect(box.bounds, width, height), color: box.color, id: box.markId });
      if (pageNumber === this.matchPage && this.matchText) {
        const boxes = this.matchBoxes.length ? this.matchBoxes : await DocumentProcessingService.locate(this.path, pageNumber - 1, this.matchText, true, this.matchContext, this.matchOffset);
        highlight.push(new pdfViewManager.PageRects(pageNumber - 1, boxes.map((box: number[]) => this.rect(box, width, height))));
        matchChecked = true;
        matchFound = boxes.length > 0;
      }
    }
    if (!this.alive || request !== this.generation) return;
    this.nativePaints = result;
    this.searchHighlights = highlight;
    this.paintNativeSelection(); this.requestFrame();
    if (matchChecked && !this.matchReported) {
      this.matchReported = true;
      this.onMatchResolved(this.matchPage, matchFound);
    }
  }
  private requestFrame(): void { this.frameQueue?.request(); }
  private renderFrame(): void {
    if (!this.ready || !this.alive) return;
    const zoom = this.pendingZoom; this.pendingZoom = null;
    if (zoom !== null && Math.abs(this.controller.getPageZoom() - zoom) > 0.001) this.controller.setPageZoom(zoom);
    if (this.pendingPan.length) {
      const pan = this.pendingPan; this.pendingPan = [];
      this.controller.setViewOffset(pan[0], pan[1], this.pinchDistance === 0);
    }
    this.pendingViewport = null;
    this.project();
    if (ReaderViewportProbe.enabled && this.selectedRange && this.pinchAnchorPoint) {
      const projected = this.controller.pdfPointToViewPoint(this.pinchAnchorPage, this.pinchAnchorPoint);
      const glyph = this.paints.find((paint: ViewPaint) => paint.id === '__selection__');
      ReaderViewportProbe.record({ gesture: ReaderViewportProbe.gesture, time: Date.now(), zoom: this.controller.getPageZoom(),
        glyphWidth: glyph ? this.getUIContext().vp2px(glyph.width) : 0,
        anchorErrorX: projected.x - this.pinchCenterX, anchorErrorY: projected.y - this.pinchCenterY });
    }
  }
  private paintNativeSelection(): void {
    if (!this.ready || !this.document) return;
    if (this.selectedRange && this.selectedText) {
      const page = this.document.getPage(this.selectedRange.pageNumber - 1);
      const width = page.getWidth(); const height = page.getHeight(); page.release();
      const regions = new pdfViewManager.PageRects(this.selectedRange.pageNumber - 1,
        this.selectedRange.boxes.map((box: number[]) => this.rect(box, width, height)));
      regions.pageIndex = this.selectedRange.pageNumber - 1;
      regions.rectArray = this.selectedRange.boxes.map((box: number[]) => this.rect(box, width, height));
      this.controller.setHighlightRects([regions], 0x883B82F6);
    } else this.controller.setHighlightRects(this.searchHighlights, 0x55FFCD20);
  }
  private project(): void {
    if (!this.ready) return;
    const result: ViewPaint[] = [];
    for (const paint of this.nativePaints) {
      try {
        const view = this.controller.pdfRectToViewRect(paint.page, paint.rect);
        result.push({ x: this.getUIContext().px2vp(view.left), y: this.getUIContext().px2vp(view.top),
          width: this.getUIContext().px2vp(Math.abs(view.right - view.left)), height: this.getUIContext().px2vp(Math.abs(view.bottom - view.top)), color: paint.color, id: paint.id });
      } catch (_) { /* Offscreen geometry may not yet be laid out. */ }
    }
    if (this.selectedRange && this.selectedText && this.document) {
      const page = this.document.getPage(this.selectedRange.pageNumber - 1);
      const width = page.getWidth(); const height = page.getHeight(); page.release();
      const selected: pdfViewManager.ViewRect[] = [];
      for (const box of this.selectedRange.boxes) {
        const view = this.controller.pdfRectToViewRect(this.selectedRange.pageNumber - 1, this.rect(box, width, height));
        selected.push(view);
        // The visible selection is painted by PdfView in PDF coordinates.
        // This transparent geometry also anchors fixed-size ArkUI handles.
        result.push({ x: this.getUIContext().px2vp(view.left), y: this.getUIContext().px2vp(view.top), width: this.getUIContext().px2vp(view.right - view.left), height: this.getUIContext().px2vp(view.bottom - view.top), color: '#00000000', id: '__selection__' });
      }
      if (selected.length) {
        this.startHandleX = this.getUIContext().px2vp(selected[0].left);
        this.startHandleY = this.getUIContext().px2vp(Math.min(selected[0].top, selected[0].bottom));
        this.endHandleX = this.getUIContext().px2vp(selected[selected.length - 1].right);
        this.endHandleY = this.getUIContext().px2vp(Math.max(selected[selected.length - 1].top, selected[selected.length - 1].bottom));
        this.menuTop = Math.max(8, Math.min(Math.max(8, this.viewHeight - 40), this.getUIContext().px2vp(Math.min(selected[0].top, selected[0].bottom)) - 44));
      }
    }
    this.paints = result;
  }
  private selectAt(event: GestureEvent): void {
    if (!this.ready || !this.document || !event.fingerList.length || this.multiTouchSequence) return;
    const finger = event.fingerList[0];
    const view: pdfViewManager.Point = { x: this.getUIContext().vp2px(finger.localX), y: this.getUIContext().vp2px(finger.localY) };
    const index = this.controller.getPageIndexFromViewPoint(view);
    if (index < 0 || index >= this.document.getPageCount()) return;
    const point = this.controller.viewPointToPDFPoint(index, view);
    const page = this.document.getPage(index);
    this.glyphs = [];
    try {
      for (const object of page.getGraphicsObjects()) {
        if (object.type !== pdfService.GraphicsObjectType.OBJECT_TEXT) continue;
        const text = object as pdfService.TextObject;
        for (let i = 0; i < Math.min(text.charUnicodes.length, text.charRects.length); i++) {
          this.glyphs.push({ text: String.fromCodePoint(text.charUnicodes[i]), rect: text.charRects[i] });
        }
      }
    } finally { page.release(); }
    const hit = this.glyphs.findIndex((glyph: SelectionGlyph) => point.x >= Math.min(glyph.rect.left, glyph.rect.right) &&
      point.x <= Math.max(glyph.rect.left, glyph.rect.right) && point.y >= Math.min(glyph.rect.top, glyph.rect.bottom) && point.y <= Math.max(glyph.rect.top, glyph.rect.bottom));
    if (hit < 0) return;
    this.selectionStart = hit; this.selectionEnd = hit;
    this.selectedRange = { text: '', pageNumber: index + 1, boxes: [] };
    this.applyGlyphRange(); this.paintNativeSelection(); this.requestFrame();
  }
  private dragRange(start: boolean, event: GestureEvent): void {
    if (!this.selectedRange || !this.glyphs.length || !this.document || this.multiTouchSequence) return;
    const point = this.controller.viewPointToPDFPoint(this.selectedRange.pageNumber - 1, {
      x: this.getUIContext().vp2px(this.handleOriginX + event.offsetX), y: this.getUIContext().vp2px(this.handleOriginY + event.offsetY)
    });
    let nearest = 0; let distance = Number.MAX_VALUE;
    for (let index = 0; index < this.glyphs.length; index++) {
      const rect = this.glyphs[index].rect;
      const dx = Math.max(0, Math.min(rect.left, rect.right) - point.x, point.x - Math.max(rect.left, rect.right));
      const dy = Math.max(0, Math.min(rect.top, rect.bottom) - point.y, point.y - Math.max(rect.top, rect.bottom));
      const score = dx * dx + dy * dy * 4;
      if (score < distance) { nearest = index; distance = score; }
    }
    if (start) this.selectionStart = Math.min(nearest, this.selectionEnd);
    else this.selectionEnd = Math.max(nearest, this.selectionStart);
    this.applyGlyphRange();
    this.paintNativeSelection(); this.requestFrame();
  }
  private beginHandleDrag(start: boolean): void {
    if (!this.selectedRange || !this.document || !this.selectedRange.boxes.length) return;
    const page = this.document.getPage(this.selectedRange.pageNumber - 1);
    const width = page.getWidth(); const height = page.getHeight(); page.release();
    const boxes = this.selectedRange.boxes;
    const view = this.controller.pdfRectToViewRect(this.selectedRange.pageNumber - 1,
      this.rect(start ? boxes[0] : boxes[boxes.length - 1], width, height));
    this.handleOriginX = this.getUIContext().px2vp((view.left + view.right) / 2);
    this.handleOriginY = this.getUIContext().px2vp((view.top + view.bottom) / 2);
  }
  private applyGlyphRange(): void {
    if (!this.document || !this.selectedRange) return;
    const glyphs = this.glyphs.slice(this.selectionStart, this.selectionEnd + 1);
    const page = this.document.getPage(this.selectedRange.pageNumber - 1);
    const width = page.getWidth(); const height = page.getHeight(); page.release();
    this.selectedText = glyphs.map((glyph: SelectionGlyph) => glyph.text).join('');
    this.selectedRange = { text: this.selectedText, pageNumber: this.selectedRange.pageNumber,
      boxes: glyphs.map((glyph: SelectionGlyph) => [Math.min(glyph.rect.left, glyph.rect.right) / width, 1 - Math.max(glyph.rect.top, glyph.rect.bottom) / height,
        Math.abs(glyph.rect.right - glyph.rect.left) / width, Math.abs(glyph.rect.top - glyph.rect.bottom) / height]) };
  }
  private action(type: MarkType): void {
    if (!this.selectedRange || !this.selectedText) {
      this.getUIContext().getPromptAction().showToast({ message: '请在同一页内选择文字' }); return;
    }
    this.onRangeAction(this.selectedRange, type);
    this.selectedText = '';
    this.paintNativeSelection(); this.requestFrame();
  }
  private tapPage(event: ClickEvent): void {
    if (this.multiTouchSequence) return;
    if (this.selectedText) {
      this.selectedText = ''; this.selectedRange = null; this.paintNativeSelection(); this.requestFrame(); return;
    }
    const paint = this.paints.find((box: ViewPaint) => event.x >= box.x && event.x <= box.x + box.width && event.y >= box.y && event.y <= box.y + box.height);
    if (paint) this.onMarkTap(paint.id);
  }
  private observeTouches(event: TouchEvent): void {
    const key = event.timestamp + ':' + event.type + ':' + event.changedTouches.map((point: TouchObject) => point.id).join(',');
    if (key === this.lastTouchEvent) return;
    this.lastTouchEvent = key;
    if (event.type === TouchType.Cancel) {
      this.fingers.clear(); this.pinchDistance = 0; this.endPinch(); return;
    }
    for (const point of event.touches) {
      if (event.type !== TouchType.Up || this.fingers.has(point.id)) this.fingers.set(point.id, point);
    }
    for (const point of event.changedTouches) {
      if (event.type !== TouchType.Up || this.fingers.has(point.id)) this.fingers.set(point.id, point);
    }
    if (this.fingers.size >= 2) {
      if (this.multiTouchRelease >= 0) clearTimeout(this.multiTouchRelease);
      this.multiTouchSequence = true;
      if (this.ready) {
            const points = Array.from(this.fingers.values());
        const distance = Math.hypot(points[0].windowX - points[1].windowX, points[0].windowY - points[1].windowY);
        this.pinchCenterX = this.getUIContext().vp2px((points[0].windowX + points[1].windowX) / 2 - this.viewLeft);
        this.pinchCenterY = this.getUIContext().vp2px((points[0].windowY + points[1].windowY) / 2 - this.viewTop);
        if (this.pinchDistance === 0) { this.beginPinch(); this.pinchDistance = Math.max(1, distance); }
        this.zoomPinch(distance / this.pinchDistance);
      }
    }
    // Up carries the final pointer position too. Consume that distance before
    // removing either pointer, otherwise fast inverse pinches accumulate zoom.
    if (event.type === TouchType.Up) for (const point of event.changedTouches) this.fingers.delete(point.id);
    if (this.fingers.size < 2 && this.multiTouchSequence && (event.type === TouchType.Up || event.type === TouchType.Cancel)) {
      this.pinchDistance = 0; this.endPinch();
    }
  }
  private beginPinch(): void {
    if (!this.ready) return;
    this.multiTouchSequence = true;
    ReaderViewportProbe.begin();
    this.pinchStartZoom = this.pendingZoom === null ? this.controller.getPageZoom() : this.pendingZoom;
    const position = this.scrollPosition;
    const viewport: ReaderViewport | null = position ? { offsetX: position.offsetX, offsetY: position.offsetY,
      pdfWidth: position.pdfWidth, pdfHeight: position.pdfHeight, viewWidth: position.viewWidth, viewHeight: position.viewHeight } : null;
    this.pinchBaseViewport = this.pendingViewport || viewport || this.initialViewport();
    this.pinchStartX = this.pinchCenterX; this.pinchStartY = this.pinchCenterY;
    this.pinchScale = 1;
    if (this.selectedRange) {
      this.pinchAnchorPage = this.selectedRange.pageNumber - 1;
      this.pinchAnchorPoint = this.controller.viewPointToPDFPoint(this.pinchAnchorPage, { x: this.pinchCenterX, y: this.pinchCenterY });
    }
  }
  private zoomPinch(scale: number): void {
    if (!this.ready || !Number.isFinite(scale)) return;
    this.pinchScale = scale;
    if (this.ready) {
      this.pendingZoom = Math.max(0.5, Math.min(6, this.pinchStartZoom * scale));
      if (this.pinchBaseViewport) {
        this.pendingViewport = ReaderViewportTransform.zoom(this.pinchBaseViewport,
          this.pinchStartX, this.pinchStartY, this.pinchCenterX, this.pinchCenterY, this.pendingZoom / this.pinchStartZoom);
        this.pendingPan = [this.pendingViewport.offsetX, this.pendingViewport.offsetY];
      }
    }
    this.requestFrame();
  }
  private initialViewport(): ReaderViewport | null {
    if (!this.document || !this.viewWidth || !this.viewHeight) return null;
    try {
      const indices = [0, Math.max(0, this.currentPage - 1), this.document.getPageCount() - 1];
      let left = Number.MAX_VALUE; let top = Number.MAX_VALUE;
      let right = -Number.MAX_VALUE; let bottom = -Number.MAX_VALUE;
      for (const index of indices) {
        const page = this.document.getPage(index);
        const width = page.getWidth(); const height = page.getHeight(); page.release();
        const view = this.controller.pdfRectToViewRect(index, this.rect([0, 0, 1, 1], width, height));
        left = Math.min(left, view.left, view.right); top = Math.min(top, view.top, view.bottom);
        right = Math.max(right, view.left, view.right); bottom = Math.max(bottom, view.top, view.bottom);
      }
      const width = right - left; const height = bottom - top;
      const viewWidth = this.getUIContext().vp2px(this.viewWidth); const viewHeight = this.getUIContext().vp2px(this.viewHeight);
      if (width <= 0 || height <= 0) return null;
      return { pdfWidth: width, pdfHeight: height, viewWidth: viewWidth, viewHeight: viewHeight,
        offsetX: width > viewWidth ? Math.max(0, Math.min(1, -left / (width - viewWidth))) : 0,
        offsetY: height > viewHeight ? Math.max(0, Math.min(1, -top / (height - viewHeight))) : 0 };
    } catch (_) { return null; }
  }
  private endPinch(): void {
    if (this.multiTouchRelease >= 0) clearTimeout(this.multiTouchRelease);
    this.multiTouchRelease = setTimeout(() => { this.multiTouchSequence = false; this.multiTouchRelease = -1; }, 160);
    this.requestFrame();
  }
  private beginPagePan(): void {
    const viewport = this.initialViewport();
    const position = this.scrollPosition;
    this.panOrigin = position;
    if (!position && viewport) {
      this.panOrigin = { offsetX: viewport.offsetX, offsetY: viewport.offsetY, pdfWidth: viewport.pdfWidth,
        pdfHeight: viewport.pdfHeight, viewWidth: viewport.viewWidth, viewHeight: viewport.viewHeight };
    }
  }
  private endPagePan(event: GestureEvent): void {
    if (this.multiTouchSequence || this.pageDirection !== 'horizontal' || this.controller.getPageZoom() > 1.1 || !this.document) return;
    if (Math.abs(event.offsetX) > this.viewWidth * 0.18 && Math.abs(event.offsetX) > Math.abs(event.offsetY)) {
      this.pendingPan = [];
      this.controller.goToPage(Math.max(0, Math.min(this.document.getPageCount() - 1, this.currentPage - 1 + (event.offsetX < 0 ? 1 : -1))));
    }
  }
  private panSelection(event: GestureEvent): void {
    if (!this.panOrigin || this.multiTouchSequence || !this.ready) return;
    const x = this.panOrigin.offsetX - this.getUIContext().vp2px(event.offsetX) / Math.max(1, this.panOrigin.pdfWidth - this.panOrigin.viewWidth);
    const y = this.panOrigin.offsetY - this.getUIContext().vp2px(event.offsetY) / Math.max(1, this.panOrigin.pdfHeight - this.panOrigin.viewHeight);
    this.pendingPan = [Math.max(0, Math.min(1, x)), Math.max(0, Math.min(1, y))];
    this.requestFrame();
  }
  build() {
    Column({ space: 8 }) {
      if (this.loadError) { Text('原文暂时无法打开，请返回重试').fontColor('#D97706').padding(24) }
      Stack({ alignContent: Alignment.TopStart }) {
        PdfView({ controller: this.controller, pageFit: pdfService.PageFit.FIT_WIDTH, showScroll: false, isContinuous: this.pageDirection === 'vertical' })
          .width('100%').height('100%')
        ForEach(this.paints, (paint: ViewPaint) => {
          Row().id(paint.id === '__selection__' ? 'pdf-selected-glyph' : 'pdf-saved-mark')
            .position({ x: paint.x, y: paint.y }).width(paint.width).height(paint.height).backgroundColor(paint.color).hitTestBehavior(HitTestMode.None)
        })
        // Own selection and navigation gestures from the first long press.
        // Letting PdfView also select leaves a second, stale highlight underneath.
          Row().width('100%').height('100%').backgroundColor(Color.Transparent).hitTestBehavior(HitTestMode.Default)
            .onTouch((event: TouchEvent) => { this.observeTouches(event); })
            .onClick((event: ClickEvent) => { this.tapPage(event); })
            .gesture(GestureGroup(GestureMode.Exclusive,
              LongPressGesture({ repeat: false, duration: 400 }).onAction((event: GestureEvent) => { this.selectAt(event); }),
              PanGesture({ fingers: 1 }).onActionStart(() => { this.beginPagePan(); })
                .onActionUpdate((event: GestureEvent) => { this.panSelection(event); })
                .onActionEnd((event: GestureEvent) => { this.endPagePan(event); })))
        if (this.selectedText && this.selectedRange) {
          Stack({ alignContent: Alignment.TopStart }) {
            Row().width(12).height(12).borderRadius(6).backgroundColor('#2563EB').position({ x: 16, y: 0 })
            Row().width(2).height(14).backgroundColor('#2563EB').position({ x: 27, y: 11 })
          }
            .id('pdf-selection-start').width(32).height(38).position({ x: this.startHandleX - 28, y: this.startHandleY - 12 }).accessibilityText('拖动选文起点')
            .onTouch((event: TouchEvent) => { this.observeTouches(event); })
            .hitTestBehavior(HitTestMode.Default).gesture(PanGesture().onActionStart(() => { this.beginHandleDrag(true); })
              .onActionUpdate((event: GestureEvent) => { this.dragRange(true, event); }))
          Stack({ alignContent: Alignment.TopStart }) {
            Row().width(2).height(14).backgroundColor('#2563EB').position({ x: 1, y: 0 })
            Row().width(12).height(12).borderRadius(6).backgroundColor('#2563EB').position({ x: 2, y: 13 })
          }
            .id('pdf-selection-end').width(32).height(38).position({ x: this.endHandleX - 2, y: this.endHandleY - 13 }).accessibilityText('拖动选文终点')
            .onTouch((event: TouchEvent) => { this.observeTouches(event); })
            .hitTestBehavior(HitTestMode.Default).gesture(PanGesture().onActionStart(() => { this.beginHandleDrag(false); })
              .onActionUpdate((event: GestureEvent) => { this.dragRange(false, event); }))
        }
      if (this.selectedText) {
        Row({ space: 2 }) {
          Button('复制').fontSize(11).height(22).padding(2).borderRadius(10).layoutWeight(1).responseRegion({ x: 0, y: -10, width: '100%', height: 42 }).onClick(() => {
            pasteboard.getSystemPasteboard().setData(pasteboard.createData(pasteboard.MIMETYPE_TEXT_PLAIN, this.selectedText));
            this.getUIContext().getPromptAction().showToast({ message: '已复制选文' });
          })
          Button('收藏').fontColor('#8B5CF6').backgroundColor('#F3E8FF').fontSize(11).height(22).padding(2).borderRadius(10).layoutWeight(1).responseRegion({ x: 0, y: -10, width: '100%', height: 42 }).onClick(() => { this.action('snippet_favorite'); })
          Button('批注').fontColor('#2563EB').backgroundColor('#DBEAFE').fontSize(11).height(22).padding(2).borderRadius(10).layoutWeight(1).responseRegion({ x: 0, y: -10, width: '100%', height: 42 }).onClick(() => { this.action('annotation'); })
          Button('笔记').fontColor('#047857').backgroundColor('#D1FAE5').fontSize(11).height(22).padding(2).borderRadius(10).layoutWeight(1).responseRegion({ x: 0, y: -10, width: '100%', height: 42 }).onClick(() => { this.action('personal_note'); })
        }.width('46%').padding(2).backgroundColor('#FFFFFF').borderRadius(14).shadow({ radius: 8, color: '#22000000', offsetY: 2 })
          .position({ x: '3%', y: this.menuTop })
      }
      }.width('100%').layoutWeight(1).clip(true).onTouch((event: TouchEvent) => { this.observeTouches(event); })
        .onAreaChange((_old: Area, area: Area) => {
          this.viewWidth = Number(area.width); this.viewHeight = Number(area.height);
          this.viewLeft = Number(area.globalPosition.x); this.viewTop = Number(area.globalPosition.y); this.requestFrame();
        })
    }.width('100%').height('100%')
  }
}
