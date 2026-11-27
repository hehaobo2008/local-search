// VectorIcons.ets - 纯矢量几何图标与立体文件夹图形组件库 (零 Emoji，100% 矢量绘制)

@Component
export struct AppIcon {
  @Prop @Watch('onPropChange') name: string = 'search';
  @Prop @Watch('onPropChange') iconSize: number = 20;
  @Prop @Watch('onPropChange') iconColor: string = '#1E293B';
  @Prop @Watch('onPropChange') strokeW: number = 1.8;
  @Prop @Watch('onPropChange') isFilled: boolean = false;

  private settings: RenderingContextSettings = new RenderingContextSettings(true);
  private ctx: CanvasRenderingContext2D = new CanvasRenderingContext2D(this.settings);

  onPropChange(): void {
    this.renderVector();
  }

  private renderVector(): void {
    const s = this.iconSize;
    if (s <= 0) return;
    const c = this.ctx;
    c.clearRect(0, 0, s, s);
    c.save();
    c.strokeStyle = this.iconColor;
    c.fillStyle = this.iconColor;
    c.lineWidth = this.strokeW;
    c.lineCap = 'round';
    c.lineJoin = 'round';

    const u = s / 24.0; // 基于 24x24 坐标系缩放

    if (this.name === 'search') {
      // 放大镜矢量图标
      c.beginPath();
      c.arc(10.8 * u, 10.8 * u, 6.8 * u, 0, Math.PI * 2);
      c.stroke();
      c.beginPath();
      c.moveTo(15.8 * u, 15.8 * u);
      c.lineTo(20.5 * u, 20.5 * u);
      c.stroke();
    } else if (this.name === 'lock') {
      // 安全锁矢量图标
      c.beginPath();
      c.moveTo(8 * u, 11 * u);
      c.lineTo(8 * u, 8 * u);
      c.arc(12 * u, 8 * u, 4 * u, Math.PI, 0, false);
      c.lineTo(16 * u, 11 * u);
      c.stroke();
      c.beginPath();
      c.rect(5.5 * u, 11 * u, 13 * u, 9.5 * u);
      c.stroke();
      c.beginPath();
      c.arc(12 * u, 15.5 * u, 1.2 * u, 0, Math.PI * 2);
      c.fill();
    } else if (this.name === 'clock') {
      // 历史时钟矢量图标
      c.beginPath();
      c.arc(12 * u, 12 * u, 8.5 * u, 0, Math.PI * 2);
      c.stroke();
      c.beginPath();
      c.moveTo(12 * u, 7.2 * u);
      c.lineTo(12 * u, 12.2 * u);
      c.lineTo(15.5 * u, 14.2 * u);
      c.stroke();
    } else if (this.name === 'chevron_right') {
      // 右向箭头
      c.beginPath();
      c.moveTo(9.5 * u, 6.5 * u);
      c.lineTo(15 * u, 12 * u);
      c.lineTo(9.5 * u, 17.5 * u);
      c.stroke();
    } else if (this.name === 'chevron_left' || this.name === 'back') {
      // 左向返回箭头
      c.beginPath();
      c.moveTo(15 * u, 5.5 * u);
      c.lineTo(8.5 * u, 12 * u);
      c.lineTo(15 * u, 18.5 * u);
      c.stroke();
    } else if (this.name === 'chevron_down') {
      // 下拉箭头
      c.beginPath();
      c.moveTo(7 * u, 9.5 * u);
      c.lineTo(12 * u, 14.5 * u);
      c.lineTo(17 * u, 9.5 * u);
      c.stroke();
    } else if (this.name === 'plus') {
      // 加号
      c.beginPath();
      c.moveTo(12 * u, 5.5 * u);
      c.lineTo(12 * u, 18.5 * u);
      c.moveTo(5.5 * u, 12 * u);
      c.lineTo(18.5 * u, 12 * u);
      c.stroke();
    } else if (this.name === 'close') {
      // 清除/关闭叉号
      c.beginPath();
      c.moveTo(7.5 * u, 7.5 * u);
      c.lineTo(16.5 * u, 16.5 * u);
      c.moveTo(16.5 * u, 7.5 * u);
      c.lineTo(7.5 * u, 16.5 * u);
      c.stroke();
    } else if (this.name === 'check') {
      // 对勾图标
      c.beginPath();
      c.moveTo(5.5 * u, 12.5 * u);
      c.lineTo(10 * u, 17 * u);
      c.lineTo(18.5 * u, 7.5 * u);
      c.stroke();
    } else if (this.name === 'home') {
      // 首页房屋图标
      c.beginPath();
      c.moveTo(3.5 * u, 10.8 * u);
      c.lineTo(12 * u, 3.8 * u);
      c.lineTo(20.5 * u, 10.8 * u);
      c.stroke();
      c.beginPath();
      c.moveTo(6 * u, 9.5 * u);
      c.lineTo(6 * u, 19.5 * u);
      c.lineTo(18 * u, 19.5 * u);
      c.lineTo(18 * u, 9.5 * u);
      c.stroke();
      c.beginPath();
      c.rect(9.8 * u, 13.5 * u, 4.4 * u, 6 * u);
      c.stroke();
    } else if (this.name === 'folder_tab') {
      // 底部导航文件夹图标
      c.beginPath();
      c.moveTo(3.5 * u, 7.5 * u);
      c.lineTo(3.5 * u, 18.5 * u);
      c.lineTo(20.5 * u, 18.5 * u);
      c.lineTo(20.5 * u, 8.5 * u);
      c.lineTo(12.2 * u, 8.5 * u);
      c.lineTo(10.0 * u, 6.0 * u);
      c.lineTo(3.5 * u, 6.0 * u);
      c.closePath();
      if (this.isFilled) {
        c.fill();
      } else {
        c.stroke();
      }
    } else if (this.name === 'settings') {
      // 设置六角齿轮图标
      c.beginPath();
      c.arc(12 * u, 12 * u, 3.2 * u, 0, Math.PI * 2);
      c.stroke();
      c.beginPath();
      c.arc(12 * u, 12 * u, 7.2 * u, 0, Math.PI * 2);
      c.stroke();
      for (let i = 0; i < 8; i++) {
        const angle = (i * Math.PI) / 4;
        c.beginPath();
        c.moveTo((12 + Math.cos(angle) * 7.2) * u, (12 + Math.sin(angle) * 7.2) * u);
        c.lineTo((12 + Math.cos(angle) * 9.3) * u, (12 + Math.sin(angle) * 9.3) * u);
        c.stroke();
      }
    } else if (this.name === 'grid') {
      // 四宫格视图切换图标
      c.beginPath();
      c.rect(4 * u, 4 * u, 6.5 * u, 6.5 * u);
      c.rect(13.5 * u, 4 * u, 6.5 * u, 6.5 * u);
      c.rect(4 * u, 13.5 * u, 6.5 * u, 6.5 * u);
      c.rect(13.5 * u, 13.5 * u, 6.5 * u, 6.5 * u);
      c.stroke();
    } else if (this.name === 'doc_text') {
      // 文档带折角与文字横线图标
      c.beginPath();
      c.moveTo(6 * u, 3.5 * u);
      c.lineTo(14.5 * u, 3.5 * u);
      c.lineTo(18.5 * u, 7.5 * u);
      c.lineTo(18.5 * u, 20.5 * u);
      c.lineTo(6 * u, 20.5 * u);
      c.closePath();
      c.stroke();
      c.beginPath();
      c.moveTo(14 * u, 3.5 * u);
      c.lineTo(14 * u, 8 * u);
      c.lineTo(18.5 * u, 8 * u);
      c.stroke();
      c.beginPath();
      c.moveTo(9 * u, 12 * u);
      c.lineTo(15.5 * u, 12 * u);
      c.moveTo(9 * u, 15.5 * u);
      c.lineTo(13.5 * u, 15.5 * u);
      c.stroke();
    } else if (this.name === 'bookmark') {
      // 书签收藏图标
      c.beginPath();
      c.moveTo(6.5 * u, 4.5 * u);
      c.lineTo(17.5 * u, 4.5 * u);
      c.lineTo(17.5 * u, 19.5 * u);
      c.lineTo(12 * u, 15.5 * u);
      c.lineTo(6.5 * u, 19.5 * u);
      c.closePath();
      if (this.isFilled) {
        c.fill();
      } else {
        c.stroke();
      }
    } else if (this.name === 'scan') {
      // 扫描取景框图标
      c.beginPath();
      c.moveTo(4 * u, 8.5 * u);
      c.lineTo(4 * u, 5 * u);
      c.lineTo(8.5 * u, 5 * u);
      c.moveTo(15.5 * u, 5 * u);
      c.lineTo(20 * u, 5 * u);
      c.lineTo(20 * u, 8.5 * u);
      c.moveTo(4 * u, 15.5 * u);
      c.lineTo(4 * u, 19 * u);
      c.lineTo(8.5 * u, 19 * u);
      c.moveTo(15.5 * u, 19 * u);
      c.lineTo(20 * u, 19 * u);
      c.lineTo(20 * u, 15.5 * u);
      c.moveTo(4 * u, 12 * u);
      c.lineTo(20 * u, 12 * u);
      c.stroke();
    } else if (this.name === 'edit' || this.name === 'note') {
      // 批注笔矢量图标
      c.beginPath();
      c.moveTo(15.5 * u, 4.5 * u);
      c.lineTo(19.5 * u, 8.5 * u);
      c.lineTo(8.5 * u, 19.5 * u);
      c.lineTo(4.5 * u, 19.5 * u);
      c.lineTo(4.5 * u, 15.5 * u);
      c.closePath();
      c.stroke();
    } else if (this.name === 'trash') {
      // 删除图标
      c.beginPath();
      c.moveTo(4.5 * u, 7 * u);
      c.lineTo(19.5 * u, 7 * u);
      c.moveTo(9.5 * u, 7 * u);
      c.lineTo(9.5 * u, 4.5 * u);
      c.lineTo(14.5 * u, 4.5 * u);
      c.lineTo(14.5 * u, 7 * u);
      c.moveTo(7 * u, 7 * u);
      c.lineTo(7.8 * u, 19.5 * u);
      c.lineTo(16.2 * u, 19.5 * u);
      c.lineTo(17 * u, 7 * u);
      c.stroke();
    } else if (this.name === 'info') {
      // 信息提示图标
      c.beginPath();
      c.arc(12 * u, 12 * u, 8.5 * u, 0, Math.PI * 2);
      c.stroke();
      c.beginPath();
      c.moveTo(12 * u, 11 * u);
      c.lineTo(12 * u, 16 * u);
      c.stroke();
      c.beginPath();
      c.arc(12 * u, 8 * u, 1 * u, 0, Math.PI * 2);
      c.fill();
    } else if (this.name === 'sparkle') {
      // AI 端侧星芒矢量图标
      c.beginPath();
      c.moveTo(12 * u, 3 * u);
      c.quadraticCurveTo(12.5 * u, 11.5 * u, 21 * u, 12 * u);
      c.quadraticCurveTo(12.5 * u, 12.5 * u, 12 * u, 21 * u);
      c.quadraticCurveTo(11.5 * u, 12.5 * u, 3 * u, 12 * u);
      c.quadraticCurveTo(11.5 * u, 11.5 * u, 12 * u, 3 * u);
      c.closePath();
      if (this.isFilled) {
        c.fill();
      } else {
        c.stroke();
      }
    }

    c.restore();
  }

  build() {
    Canvas(this.ctx)
      .width(this.iconSize)
      .height(this.iconSize)
      .onReady(() => {
        this.renderVector();
      })
  }
}

/**
 * 资料库双层半透明微立体文件夹图标组件 (像素级还原效果图 02 资料库)
 */
@Component
export struct FolderGraphic {
  @Prop primaryColor: string = '#7CB8F7';
  @Prop secondaryColor: string = '#B9DCFF';
  @Prop folderWidth: number = 46;
  @Prop folderHeight: number = 36;

  build() {
    Stack({ alignContent: Alignment.BottomStart }) {
      // 后层文件夹背板与左上角凸起标签
      Row() {
        Column()
          .width(this.folderWidth * 0.44)
          .height(this.folderHeight * 0.96)
          .backgroundColor(this.secondaryColor)
          .borderRadius({ topLeft: 7, topRight: 7, bottomLeft: 7, bottomRight: 2 })
      }
      .width(this.folderWidth)
      .height(this.folderHeight)
      .alignItems(VerticalAlign.Bottom)

      Column()
        .width(this.folderWidth)
        .height(this.folderHeight * 0.84)
        .backgroundColor(this.secondaryColor)
        .borderRadius(7)

      // 前层磨砂光泽主面板
      Column() {
        // 顶部细高光条
        Row()
          .width('100%')
          .height(1.5)
          .backgroundColor('rgba(255, 255, 255, 0.55)')
      }
      .width(this.folderWidth)
      .height(this.folderHeight * 0.72)
      .linearGradient({
        angle: 180,
        colors: [[this.primaryColor, 0.0], [this.primaryColor, 1.0]]
      })
      .borderRadius(7)
      .shadow({ radius: 6, color: 'rgba(15, 23, 42, 0.08)', offsetX: 0, offsetY: 2 })
    }
    .width(this.folderWidth)
    .height(this.folderHeight)
  }
}
