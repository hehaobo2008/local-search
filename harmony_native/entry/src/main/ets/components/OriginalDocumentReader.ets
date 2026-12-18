import { image } from '@kit.ImageKit';
import { DocumentProcessingService } from '../services/DocumentProcessingService';
import { AppIcon } from './VectorIcons';
import { UserMark, MarkType } from '../models/DomainModels';
import { MarkOverlayService, SavedMarkBox } from '../services/MarkOverlayService';
import { NativePdfReader, NativeTextRange } from './NativePdfReader';

class PageSource implements IDataSource {
  private count: number;
  constructor(count: number) { this.count = count; }
  totalCount(): number { return this.count; }
  getData(index: number): number { return index + 1; }
  registerDataChangeListener(_listener: DataChangeListener): void {}
  unregisterDataChangeListener(_listener: DataChangeListener): void {}
}

@Component
struct OriginalPage {
  @Prop path: string = '';
  @Prop page: number = 1;
  @Prop pdf: boolean = true;
  @Prop target: string = '';
  @Prop targetContext: string = '';
  @Prop targetOffset: number = -1;
  @Prop fitPage: boolean = false;
  @Prop @Watch('refreshSavedMarks') savedMarks: UserMark[] = [];
  onSelectPassage: (page: number) => void = () => {};
  onMarkTap: (id: string) => void = () => {};
  @State savedBoxes: SavedMarkBox[] = [];
  private overlayRequest: number = 0;
  @State pixels: image.PixelMap | null = null;
  @State boxes: number[][] = [];
  @State ratio: number = 0.707;
  @State error: boolean = false;
  @State availableWidth: number = 0;
  @State availableHeight: number = 0;
  private request: number = 0;
  private alive: boolean = true;
  private async refreshSavedMarks(): Promise<void> {
    const request = ++this.overlayRequest;
    if (!this.pixels) return;
    const boxes = await MarkOverlayService.locate(this.path, this.page, this.pdf, this.savedMarks);
    if (this.alive && request === this.overlayRequest) this.savedBoxes = boxes;
  }

  aboutToAppear(): void { this.alive = true; this.load(); }
  aboutToDisappear(): void {
    this.alive = false; this.request++;
    if (this.pixels) { this.pixels.release(); this.pixels = null; }
  }
  private async load(): Promise<void> {
    const request = ++this.request;
    this.error = false;
    try {
      const pixels = await DocumentProcessingService.render(this.path, this.page - 1, this.pdf);
      const info = await pixels.getImageInfo();
      if (!this.alive || request !== this.request) { await pixels.release(); return; }
      if (info.size.width < 16 || info.size.height < 16) { await pixels.release(); throw new Error('invalid_page'); }
      this.ratio = info.size.width / info.size.height; this.pixels = pixels;
      await this.refreshSavedMarks();
      if (this.target) {
        const boxes = await DocumentProcessingService.locate(this.path, this.page - 1, this.target, this.pdf, this.targetContext, this.targetOffset);
        if (this.alive && request === this.request) this.boxes = boxes;
      }
    } catch (_) { if (this.alive && request === this.request) this.error = true; }
  }
  build() {
    Column() {
      Stack({ alignContent: Alignment.TopStart }) {
        if (this.pixels) {
          Image(this.pixels).width('100%').height('100%').objectFit(ImageFit.Fill)
          ForEach(this.boxes, (box: number[]) => {
            Row().width((box[2] * 100) + '%').height((box[3] * 100) + '%')
              .position({ x: (box[0] * 100) + '%', y: (box[1] * 100) + '%' })
              .backgroundColor('rgba(255,205,32,0.36)').hitTestBehavior(HitTestMode.None)
          })
          ForEach(this.savedBoxes, (box: SavedMarkBox) => {
            Row().width((box.bounds[2] * 100) + '%').height((box.bounds[3] * 100) + '%')
              .position({ x: (box.bounds[0] * 100) + '%', y: (box.bounds[1] * 100) + '%' })
              .backgroundColor(box.color).onClick(() => { this.onMarkTap(box.markId); })
          })
        } else if (this.error) {
          Button('重试加载第 ' + this.page + ' 页').onClick(() => { this.load(); })
        } else { LoadingProgress().width(28).height(28).align(Alignment.Center) }
      }.width(this.fitPage && this.availableHeight > 0 ? Math.min(this.availableWidth, this.availableHeight * this.ratio) : '100%')
        .aspectRatio(this.ratio).backgroundColor('#FFFFFF')
        .gesture(LongPressGesture().onAction(() => { this.onSelectPassage(this.page); }))
    }.width('100%').height(this.fitPage ? '100%' : 'auto').justifyContent(FlexAlign.Center)
      .onAreaChange((_old: Area, area: Area) => {
        if (this.fitPage) { this.availableWidth = Number(area.width); this.availableHeight = Number(area.height); }
      })
  }
}

@Component
export struct OriginalDocumentReader {
  @Prop path: string = '';
  @Prop title: string = '';
  @Prop pageCount: number = 1;
  @Prop initialPage: number = 1;
  @Prop pageDirection: string = 'vertical';
  @Prop matchPage: number = 0;
  @Prop matchText: string = '';
  @Prop matchContext: string = '';
  @Prop matchOffset: number = -1;
  @Prop matchBoxes: number[][] = [];
  @Prop matchState: string = '';
  @Prop pdf: boolean = true;
  @Prop dark: boolean = false;
  @Prop favorite: boolean = false;
  @Prop savedMarks: UserMark[] = [];
  onFavorite: () => void = () => {};
  onSelectPassage: (page: number) => void = () => {};
  onMarkTap: (id: string) => void = () => {};
  onBack: () => void = () => {};
  onRangeAction: (range: NativeTextRange, type: MarkType) => void = () => {};
  onPageChange: (page: number) => void = () => {};
  onMatchResolved: (page: number, found: boolean) => void = () => {};
  @State current: number = 1;
  @State nativeJumpPage: number = 1;
  @State nativeJumpRequest: number = 0;
  private source: PageSource = new PageSource(0);
  private scroller: Scroller = new Scroller();
  private swiper: SwiperController = new SwiperController();
  aboutToAppear(): void {
    this.current = Math.max(1, Math.min(this.pageCount, this.initialPage));
    this.source = new PageSource(this.pageCount);
  }
  private go(page: number): void {
    const next = Math.max(1, Math.min(this.pageCount, page));
    if (this.pdf) { this.nativeJumpPage = next; this.nativeJumpRequest++; }
    else if (this.pageDirection === 'vertical') this.scroller.scrollToIndex(next - 1, false, ScrollAlign.START);
    else this.swiper.changeIndex(next - 1, false);
    this.current = next; this.onPageChange(next);
  }
  build() {
    Column({ space: 12 }) {
      Row({ space: 12 }) {
        AppIcon({ name: 'back', iconSize: 22, iconColor: this.dark ? '#FFFFFF' : '#18243B' })
          .padding(8).onClick(() => { this.onBack(); })
        Text(this.title).fontSize(16).fontWeight(FontWeight.Medium).fontColor(this.dark ? '#FFFFFF' : '#18243B')
          .layoutWeight(1).maxLines(1).textOverflow({ overflow: TextOverflow.Ellipsis })
        Button({ type: ButtonType.Circle }) {
          AppIcon({ name: 'bookmark', iconSize: 22, iconColor: this.favorite ? '#8B5CF6' : this.dark ? '#CBD5E1' : '#64748B', isFilled: this.favorite })
        }.width(36).height(36).backgroundColor(Color.Transparent).accessibilityText(this.favorite ? '取消收藏资料' : '收藏资料').onClick(() => { this.onFavorite(); })
        if (!this.pdf) {
          Button({ type: ButtonType.Circle }) { AppIcon({ name: 'edit', iconSize: 20, iconColor: '#2563EB' }) }
            .width(36).height(36).backgroundColor(Color.Transparent).accessibilityText('选段批注').onClick(() => { this.onSelectPassage(this.current); })
        }
      }.width('100%').padding({ left: 16, right: 24, top: 20 })
      if (this.matchText) {
        Row({ space: 8 }) {
          Text(this.matchState === 'found'
            ? '已定位到逐字摘录，高亮落在该版本原件 · 第 ' + this.matchPage + ' 页'
            : this.matchState === 'miss'
              ? '未定位到逐字摘录，已打开第 ' + this.matchPage + ' 页原页供核对'
              : this.matchState === 'pending'
                ? '正在定位逐字摘录…'
                : '命中原文已高亮 · 第 ' + this.matchPage + ' 页')
            .fontSize(12)
            .fontColor(this.matchState === 'miss' ? '#B45309' : this.dark ? '#FDE68A' : '#92400E')
            .layoutWeight(1)
          if (this.current !== this.matchPage) {
            Text('返回命中').fontSize(12).fontColor('#2563EB').padding(8).onClick(() => { this.go(this.matchPage); })
          }
        }.width('100%').padding({ left: 24, right: 24 })
      }
      if (this.pdf) {
        NativePdfReader({ path: this.path, initialPage: this.initialPage, pageDirection: this.pageDirection,
          focusPage: this.nativeJumpPage, jumpRequest: this.nativeJumpRequest, matchPage: this.matchPage, matchText: this.matchText,
          matchContext: this.matchContext, matchOffset: this.matchOffset, matchBoxes: this.matchBoxes, savedMarks: this.savedMarks,
          onRangeAction: this.onRangeAction, onMarkTap: this.onMarkTap, onMatchResolved: this.onMatchResolved,
          onPageChange: (page: number) => { this.current = page; this.onPageChange(page); } })
          .width('100%').layoutWeight(1)
      } else if (this.pageDirection === 'vertical') {
        List({ space: 12, scroller: this.scroller, initialIndex: Math.max(0, this.initialPage - 1) }) {
          LazyForEach(this.source, (page: number) => {
            ListItem() {
              OriginalPage({ path: this.path, page: page, pdf: this.pdf, target: page === this.matchPage ? this.matchText : '', savedMarks: this.savedMarks,
                targetContext: this.matchContext, targetOffset: this.matchOffset, onSelectPassage: this.onSelectPassage, onMarkTap: this.onMarkTap })
            }
          }, (page: number) => page.toString())
        }.width('100%').layoutWeight(1).padding({ left: 12, right: 12 }).cachedCount(1).scrollBar(BarState.Off)
          .onScrollIndex((_first: number, _last: number, center: number) => { this.current = center + 1; this.onPageChange(this.current); })
      } else {
        Swiper(this.swiper) {
          LazyForEach(this.source, (page: number) => {
            OriginalPage({ path: this.path, page: page, pdf: this.pdf, target: page === this.matchPage ? this.matchText : '', fitPage: true, savedMarks: this.savedMarks,
              targetContext: this.matchContext, targetOffset: this.matchOffset, onSelectPassage: this.onSelectPassage, onMarkTap: this.onMarkTap })
          }, (page: number) => page.toString())
        }.width('100%').layoutWeight(1).padding({ left: 12, right: 12 }).index(this.initialPage - 1).loop(false).indicator(false).cachedCount(1)
          .onChange((index: number) => { this.current = index + 1; this.onPageChange(this.current); })
      }
      Row({ space: 12 }) {
        Text(this.current + ' / ' + this.pageCount + ' 页').fontSize(13).fontColor(this.dark ? '#CBD5E1' : '#64748B').layoutWeight(1).textAlign(TextAlign.Center)
      }.width('100%').padding({ left: 24, right: 24, bottom: 16 })
    }.width('100%').height('100%')
  }
}
