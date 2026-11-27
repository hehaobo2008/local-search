import { common } from '@kit.AbilityKit';
import { fileIo as fs } from '@kit.CoreFileKit';
import { DocumentProcessingService } from '../services/DocumentProcessingService';
import { describeImportFailure } from '../services/DocumentImportStatus';
import { WordPreviewBlock, WordPreviewSegment, WordPreviewContent } from '../services/WordPreviewContent';

class WordPreviewSource implements IDataSource {
  public items: WordPreviewBlock[] = [];
  private listeners: DataChangeListener[] = [];
  totalCount(): number { return this.items.length; }
  getData(index: number): WordPreviewBlock { return this.items[index]; }
  registerDataChangeListener(listener: DataChangeListener): void { this.listeners.push(listener); }
  unregisterDataChangeListener(listener: DataChangeListener): void { this.listeners = this.listeners.filter((value: DataChangeListener) => value !== listener); }
  replace(items: WordPreviewBlock[]): void { this.items = items; for (const listener of this.listeners) listener.onDataReloaded(); }
}

@Component
export struct LegacyWordPreview {
  @Prop @Watch('reload') filePath: string = '';
  @Prop dark: boolean = false;
  @Prop @Watch('refocus') terms: string[] = [];
  @Prop @Watch('refocus') focus: string = '';
  @State loading: boolean = true;
  @State error: string = '';
  private source: WordPreviewSource = new WordPreviewSource();
  private scroller: Scroller = new Scroller();
  private revision: number = 0;

  aboutToAppear(): void { this.reload(); }
  aboutToDisappear(): void { this.revision++; this.source.replace([]); }

  private refocus(): void {
    this.source.replace(this.source.items);
    const revision = this.revision;
    setTimeout(() => {
      if (revision === this.revision && this.source.totalCount()) {
        try { this.scroller.scrollToIndex(WordPreviewContent.focusIndex(this.source.items, this.terms, this.focus), false, ScrollAlign.CENTER); } catch (_) { /* The List may still be attaching. */ }
      }
    }, 30);
  }

  private async reload(): Promise<void> {
    const revision = ++this.revision;
    this.loading = true; this.error = ''; this.source.replace([]);
    const context = this.getUIContext().getHostContext() as common.UIAbilityContext;
    const work = context.cacheDir + '/hcs_word_preview_' + Date.now() + '_' + revision;
    try {
      if (!this.filePath) return;
      fs.mkdirSync(work);
      const blocks = await DocumentProcessingService.wordPreview(this.filePath, work);
      if (revision !== this.revision) return;
      this.source.replace(blocks); this.loading = false; this.refocus();
    } catch (error) {
      if (revision === this.revision) this.error = describeImportFailure((error as Error).message).note;
    } finally {
      if (fs.accessSync(work)) { try { fs.rmdirSync(work); } catch (_) {} }
      if (revision === this.revision) this.loading = false;
    }
  }

  @Builder
  private bodyText(value: string) {
    Text() {
      ForEach(WordPreviewContent.segments(value || ' ', this.terms, this.focus), (part: WordPreviewSegment) => {
        Span(part.text).fontColor(part.hit ? '#182235' : this.dark ? '#E2E8F0' : '#182235')
          .textBackgroundStyle({ color: part.hit ? '#FFE58F' : Color.Transparent, radius: 2 })
      })
    }.fontSize(16).lineHeight(26).width('100%').copyOption(CopyOptions.InApp)
  }

  build() {
    Column({ space: 8 }) {
      if (this.loading) {
        LoadingProgress().width(28).height(28)
        Text('正在读取 DOC 全文…').fontSize(13).fontColor(this.dark ? '#CBD5E1' : '#475569')
      } else if (this.error) {
        Text(this.error).fontSize(13).fontColor(this.dark ? '#CBD5E1' : '#475569')
        Button('重试预览').fontSize(13).onClick(() => { this.reload(); })
      } else {
        List({ scroller: this.scroller, space: 4 }) {
          LazyForEach(this.source, (block: WordPreviewBlock) => {
            ListItem() {
              if (block.table) {
                Scroll() {
                  Row() {
                    ForEach(block.cells, (cell: string) => {
                      Column() { this.bodyText(cell) }.width(180).padding(10)
                        .border({ width: 0.5, color: this.dark ? '#64748B' : '#CBD5E1' })
                    })
                  }.alignItems(VerticalAlign.Top)
                }.scrollable(ScrollDirection.Horizontal).width('100%')
              } else {
                Column() { this.bodyText(block.text) }.width('100%').padding({ top: 4, bottom: 4 })
              }
            }.width('100%')
          }, (block: WordPreviewBlock) => block.id)
        }.width('100%').layoutWeight(1)
          .nestedScroll({ scrollForward: NestedScrollMode.SELF_FIRST, scrollBackward: NestedScrollMode.SELF_FIRST })
      }
    }.width('100%').height('100%').padding(16).backgroundColor(this.dark ? '#101827' : '#FFFFFF')
  }
}
