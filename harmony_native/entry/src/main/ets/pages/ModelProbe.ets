@Entry
@Component
struct ModelProbe {
  @StorageLink('modelProbeMessage') message: string = '';

  build() {
    Column({ space: 12 }) {
      Text('LS 本机模型测量').fontSize(24).fontWeight(FontWeight.Medium)
      Text(this.message).fontSize(16).textAlign(TextAlign.Center)
    }.padding(24).width('100%').height('100%').justifyContent(FlexAlign.Center)
  }
}
