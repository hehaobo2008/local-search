import { fileIo as fs, hash } from '@kit.CoreFileKit';
import { process } from '@kit.ArkTS';
import { PADDING_SOURCE_SHA, PADDING_GRAPH_BYTES, PADDING_PREFIX_OFFSET, PADDING_SHAPE_OFFSETS, PADDING_SHA_64, PADDING_SHA_128 } from './ReviewPaddingPatches';

// Disk copies change only pinned padding/reshape metadata. No extra graph is
// bundled, no weight is rewritten and no valid input token can be removed.
export class ReviewPaddingGraph {
  private static verified: Set<string> = new Set<string>();
  public static async prepare(original: string, length: number): Promise<string> {
    if (length === 256) return original;
    if (length !== 64 && length !== 128) throw new Error('invalid_padding_bucket');
    const path = original + '.padding-v1-' + length;
    if (ReviewPaddingGraph.verified.has(path) && fs.accessSync(path)) return path;
    const expected = length === 64 ? PADDING_SHA_64 : PADDING_SHA_128;
    if (fs.accessSync(path) && fs.statSync(path).size === PADDING_GRAPH_BYTES && (await hash.hash(path, 'sha256')).toLowerCase() === expected) {
      ReviewPaddingGraph.verified.add(path); return path;
    }
    if (fs.statSync(original).size !== PADDING_GRAPH_BYTES || (await hash.hash(original, 'sha256')).toLowerCase() !== PADDING_SOURCE_SHA) throw new Error('padding_source_identity_mismatch');
    const temporary = path + '.tmp-' + process.tid;
    try {
      await fs.copyFile(original, temporary);
      const file = fs.openSync(temporary, fs.OpenMode.WRITE_ONLY);
      try {
        const value = new ArrayBuffer(4);const view = new DataView(value);view.setUint32(0, length, true);
        for (const offset of PADDING_SHAPE_OFFSETS) if (fs.writeSync(file.fd, value, { offset: offset }) !== 4) throw new Error('padding_write_incomplete');
        view.setUint32(0, length * 768 * 4, true);
        if (fs.writeSync(file.fd, value, { offset: PADDING_PREFIX_OFFSET }) !== 4) throw new Error('padding_write_incomplete');
        fs.fsyncSync(file.fd);
      } finally { fs.closeSync(file); }
      if ((await hash.hash(temporary, 'sha256')).toLowerCase() !== expected) throw new Error('padding_graph_identity_mismatch');
      // Both lanes may prepare a bucket simultaneously. Each owns a separate
      // temporary and a complete, hash-verified graph is installed atomically.
      try { fs.renameSync(temporary, path); } catch (error) {
        if (!fs.accessSync(path) || (await hash.hash(path, 'sha256')).toLowerCase() !== expected) throw new Error('padding_install_failed');
      }
      ReviewPaddingGraph.verified.add(path);return path;
    } finally { if (fs.accessSync(temporary)) fs.unlinkSync(temporary); }
  }
}
