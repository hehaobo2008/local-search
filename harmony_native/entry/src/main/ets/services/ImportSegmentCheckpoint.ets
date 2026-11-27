import { fileIo as fs } from '@kit.CoreFileKit';
import { taskpool, util } from '@kit.ArkTS';

export interface ImportSegmentVector { index: number; text: string; vector: number[]; }
interface SavedImportSegments {
  version: number; fingerprint: string; page: number; model: string; segments: ImportSegmentVector[];
}

@Concurrent
function writeImportSegmentBatch(path: string, value: string): void {
  const temp = path + '.tmp';
  const file = fs.openSync(temp, fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY | fs.OpenMode.TRUNC);
  try {
    const bytes = new util.TextEncoder().encodeInto(value);
    if (fs.writeSync(file.fd, bytes.buffer as ArrayBuffer) !== bytes.byteLength) throw new Error('incomplete_import_checkpoint');
    fs.fsyncSync(file.fd);
  } finally { fs.closeSync(file); }
  fs.renameSync(temp, path);
}

// Only small immutable batches are written. A long Word document no longer has
// to finish its entire internal page before its completed encodes become durable.
export class ImportSegmentCheckpoint {
  public static async save(directory: string, fingerprint: string, page: number, model: string,
    segments: ImportSegmentVector[]): Promise<void> {
    if (!segments.length) return;
    if (segments.length > 16) throw new Error('import_checkpoint_limit');
    if (!fs.accessSync(directory)) fs.mkdirSync(directory);
    const value: SavedImportSegments = { version: 1, fingerprint: fingerprint, page: page, model: model, segments: segments };
    const path = directory + '/p' + page + '_s' + segments[0].index + '.json';
    await taskpool.execute(new taskpool.Task(writeImportSegmentBatch, path, JSON.stringify(value)));
  }

  public static async load(directory: string, fingerprint: string, page: number, model: string,
    parts: string[]): Promise<Map<number, number[]>> {
    const found = new Map<number, number[]>();
    if (!fs.accessSync(directory)) return found;
    const names = fs.listFileSync(directory).filter((name: string) => /^p\d+_s\d+\.json$/.test(name));
    let examined = 0;
    for (const name of names.slice(0, 4096)) {
      const path = directory + '/' + name;
      try {
        if (fs.statSync(path).size > 2 * 1024 * 1024) continue;
        // Batches are small; yield after each parse to keep the reader responsive.
        const value = JSON.parse(fs.readTextSync(path)) as SavedImportSegments;
        if (value.version !== 1 || value.fingerprint !== fingerprint || value.page !== page || value.model !== model ||
          !Array.isArray(value.segments) || value.segments.length > 16) continue;
        for (const item of value.segments) {
          if (++examined > 20000) return found;
          if (Number.isInteger(item.index) && item.index >= 0 && item.index < parts.length &&
            item.text === parts[item.index] && Array.isArray(item.vector) && item.vector.length === 512 &&
            item.vector.every((n: number) => Number.isFinite(n))) found.set(item.index, item.vector);
        }
      } catch (_) { /* A torn/stale batch is recomputed, never treated as complete. */ }
      await new Promise<void>((resolve: () => void) => { setTimeout(resolve, 0); });
    }
    return found;
  }

  public static removePage(directory: string, page: number): void {
    if (!fs.accessSync(directory)) return;
    for (const name of fs.listFileSync(directory)) {
      if (new RegExp('^p' + page + '_s\\d+\\.json(?:\\.tmp)?$').test(name)) {
        try { fs.unlinkSync(directory + '/' + name); } catch (_) { /* Retaining a cache does not invalidate a committed page. */ }
      }
    }
  }
}
