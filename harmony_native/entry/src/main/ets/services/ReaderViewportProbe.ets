/** Numeric-only instrumentation, enabled exclusively by the device test runner. */
export interface ReaderViewportSample {
  gesture: number;
  time: number;
  zoom: number;
  glyphWidth: number;
  anchorErrorX: number;
  anchorErrorY: number;
}
class ReaderViewportProbeState {
  enabled: boolean = false;
  gesture: number = 0;
  samples: ReaderViewportSample[] = [];
}
export class ReaderViewportProbe {
  private static state(): ReaderViewportProbeState {
    let state = AppStorage.get<ReaderViewportProbeState>('hcsReaderViewportProbe');
    if (!state) { state = new ReaderViewportProbeState(); AppStorage.setOrCreate('hcsReaderViewportProbe', state); }
    return state;
  }
  public static get enabled(): boolean { return ReaderViewportProbe.state().enabled; }
  public static set enabled(value: boolean) { ReaderViewportProbe.state().enabled = value; }
  public static get gesture(): number { return ReaderViewportProbe.state().gesture; }
  public static set gesture(value: number) { ReaderViewportProbe.state().gesture = value; }
  public static get samples(): ReaderViewportSample[] { return ReaderViewportProbe.state().samples; }
  public static set samples(value: ReaderViewportSample[]) { ReaderViewportProbe.state().samples = value; }
  public static begin(): void { if (ReaderViewportProbe.enabled) ReaderViewportProbe.gesture++; }
  public static record(sample: ReaderViewportSample): void {
    if (ReaderViewportProbe.enabled && ReaderViewportProbe.samples.length < 2400) ReaderViewportProbe.samples.push(sample);
  }
}
