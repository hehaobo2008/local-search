export interface ReaderViewport {
  offsetX: number;
  offsetY: number;
  pdfWidth: number;
  pdfHeight: number;
  viewWidth: number;
  viewHeight: number;
}

/** Absolute pinch transform; never derives a new target from a previous callback. */
export class ReaderViewportTransform {
  public static zoom(base: ReaderViewport, startX: number, startY: number, currentX: number, currentY: number, scale: number): ReaderViewport {
    const width = base.pdfWidth * scale; const height = base.pdfHeight * scale;
    const anchorX = base.offsetX * Math.max(0, base.pdfWidth - base.viewWidth) + startX - Math.max(0, (base.viewWidth - base.pdfWidth) / 2);
    const anchorY = base.offsetY * Math.max(0, base.pdfHeight - base.viewHeight) + startY - Math.max(0, (base.viewHeight - base.pdfHeight) / 2);
    const extentX = Math.max(0, width - base.viewWidth); const extentY = Math.max(0, height - base.viewHeight);
    return { offsetX: extentX ? Math.max(0, Math.min(1, (anchorX * scale - currentX) / extentX)) : 0,
      offsetY: extentY ? Math.max(0, Math.min(1, (anchorY * scale - currentY) / extentY)) : 0,
      pdfWidth: width, pdfHeight: height, viewWidth: base.viewWidth, viewHeight: base.viewHeight };
  }
}
