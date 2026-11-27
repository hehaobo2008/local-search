@Component
export struct SearchLoadingBar {
  @Prop completed: number = 0;
  @Prop total: number = 0;
  @State private sweep: boolean = false;
  @State private trackWidth: number = 240;

  build() {
    Column() {
      if (this.total > 0) {
        Progress({ value: this.completed, total: this.total, type: ProgressType.Linear })
          .width('100%').height(8)
          .color('#2563EB').backgroundColor('#DBEAFE')
          .style({ strokeWidth: 8, strokeRadius: 4, enableSmoothEffect: false })
          .accessibilityDescription('已完成 ' + this.completed + '，共 ' + this.total)
      } else {
        // A scanning segment means unknown work, never a fabricated percentage.
        Stack({ alignContent: Alignment.Start }) {
          Row().width('100%').height(8).borderRadius(4).backgroundColor('#DBEAFE')
          Row().width('28%').height(8).borderRadius(4).backgroundColor('#2563EB')
            .translate({ x: this.sweep ? this.trackWidth * 0.72 : 0 })
            .animation({ duration: 900, curve: Curve.EaseInOut, iterations: -1, playMode: PlayMode.Alternate })
        }.width('100%').height(8).clip(true)
          .accessibilityDescription('正在处理，工作量尚未确定')
          .onAreaChange((_oldArea: Area, area: Area) => { this.trackWidth = Number(area.width); })
          .onAppear(() => { this.sweep = true; })
      }
    }.id('searchLoadingProgress').width('100%').height(8)
  }
}
