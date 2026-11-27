import { OfficeOriginalView } from './OfficeOriginalView';
import { AppIcon } from './VectorIcons';

@Component
export struct OfficeDocumentReader {
  @Prop path: string = '';
  @Prop title: string = '';
  @Prop format: string = 'xlsx';
  @Prop initialPage: number = 1;
  @Prop dark: boolean = false;
  @Prop favorite: boolean = false;
  @Prop highlightJson: string = '[]';
  onBack: () => void = () => {};
  onFavorite: () => void = () => {};
  onSelectPassage: (page: number) => void = () => {};
  @State page: number = 1;
  @State count: number = 1;
  @State requested: number = 1;
  @State zoom: number = 1;
  aboutToAppear(): void { this.page = this.initialPage; this.requested = this.initialPage; }
  build() {
    Column({ space: 12 }) {
      Row({ space: 12 }) {
        AppIcon({ name: 'back', iconSize: 22, iconColor: this.dark ? '#FFFFFF' : '#18243B' }).padding(8).onClick(this.onBack)
        Text(this.title).fontSize(16).fontWeight(FontWeight.Medium).fontColor(this.dark ? '#FFFFFF' : '#18243B')
          .layoutWeight(1).maxLines(1).textOverflow({ overflow: TextOverflow.Ellipsis })
        Button({ type: ButtonType.Circle }) {
          AppIcon({ name: 'bookmark', iconSize: 22, iconColor: this.favorite ? '#8B5CF6' : '#64748B', isFilled: this.favorite })
        }.width(36).height(36).backgroundColor(Color.Transparent).accessibilityText('收藏资料').onClick(this.onFavorite)
        Button({ type: ButtonType.Circle }) { AppIcon({ name: 'edit', iconSize: 20, iconColor: '#2563EB' }) }
          .width(36).height(36).backgroundColor(Color.Transparent).accessibilityText('选段批注')
          .onClick(() => this.onSelectPassage(this.format === 'xlsx' ? 1 : this.page))
      }.width('100%').padding({ left: 16, right: 24, top: 20 })
      OfficeOriginalView({ filePath: this.path, format: this.format, dark: this.dark, initialPage: this.initialPage,
        requestedPage: this.requested, zoom: this.zoom, highlightJson: this.highlightJson,
        onPageChange: (page: number, count: number) => { this.page = page; this.count = count; } })
        .width('100%').layoutWeight(1).id('officeOriginalPreview')
      Row({ space: 10 }) {
        Button('上一页').height(32).fontSize(12).enabled(this.page > 1).onClick(() => { this.requested = this.page - 1; })
        Text(this.page + ' / ' + this.count + ' 页').fontSize(13).fontColor(this.dark ? '#CBD5E1' : '#64748B').layoutWeight(1).textAlign(TextAlign.Center).id('officePageLabel')
        Button('下一页').height(32).fontSize(12).enabled(this.page < this.count).onClick(() => { this.requested = this.page + 1; })
        Button('−').height(32).width(32).padding(0).fontSize(20).fontColor('#FFFFFF').accessibilityText('缩小')
          .onClick(() => { this.zoom = Math.max(0.5, this.zoom - 0.25); })
        Button('+').height(32).width(32).padding(0).fontSize(20).fontColor('#FFFFFF').accessibilityText('放大')
          .onClick(() => { this.zoom = Math.min(5, this.zoom + 0.25); })
      }.width('100%').padding({ left: 24, right: 24, bottom: 16 })
    }.width('100%').height('100%')
  }
}
