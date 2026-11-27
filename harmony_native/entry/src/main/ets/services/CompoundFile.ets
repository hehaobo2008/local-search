// Bounded, read-only MS-CFB reader. Only root directory streams are exposed;
// embedded OLE objects and executable content are never followed or executed.
interface CompoundEntry { name: string; type: number; left: number; right: number; child: number; start: number; size: number; }

export class CompoundFile {
  private bytes: Uint8Array;
  private view: DataView;
  private sectorSize: number = 512;
  private sectorCount: number = 0;
  private fat: number[] = [];
  private miniFat: number[] = [];
  private miniStream: Uint8Array = new Uint8Array(0);
  private entries: CompoundEntry[] = [];
  private streams: Map<string, CompoundEntry> = new Map();
  public static readonly LIMIT: number = 32 * 1024 * 1024;
  private static readonly END: number = 0xFFFFFFFE;
  private static readonly FREE: number = 0xFFFFFFFF;

  constructor(bytes: Uint8Array) {
    this.bytes = bytes; this.view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    if (bytes.length > CompoundFile.LIMIT) throw new Error('legacy_resource_limit');
    if (bytes.length < 512) throw new Error('invalid_compound_size');
    const magic: number[] = [0xD0,0xCF,0x11,0xE0,0xA1,0xB1,0x1A,0xE1];
    for (let i = 0; i < 8; i++) if (bytes[i] !== magic[i]) throw new Error('invalid_compound_signature');
    const major = this.u16(26), shift = this.u16(30);
    if (this.u16(28) !== 0xFFFE || this.u16(32) !== 6 || this.u32(56) !== 4096 ||
      !((major === 3 && shift === 9) || (major === 4 && shift === 12))) throw new Error('unsupported_compound_file');
    this.sectorSize = Math.pow(2, shift);this.sectorCount = Math.floor(bytes.length / this.sectorSize) - 1;
    // Allocation metadata must occupy whole sectors. A sized data stream may
    // use an EOF sector whose declared payload exists but unused padding does not.
    if (this.sectorCount < 1) throw new Error('invalid_compound_size');
    const fatCount = this.u32(44), difatCount = this.u32(72);
    if (fatCount < 1 || fatCount > this.sectorCount) throw new Error('invalid_compound_fat_count');
    if (difatCount > this.sectorCount) throw new Error('invalid_compound_difat');
    // MS-CFB: exactly fatCount ordered slots hold FAT sector numbers. Slots
    // beyond that are unused and may keep stale non-FREE values.
    const ids: number[] = [];
    for (let i = 0; i < 109; i++) ids.push(this.u32(76 + i * 4));
    let difat = this.u32(68);const seen = new Set<number>();
    for (let n = 0; n < difatCount; n++) {
      this.validSector(difat);if (seen.has(difat)) throw new Error('compound_chain_cycle');seen.add(difat);
      const at = (difat + 1) * this.sectorSize;
      for (let i = 0; i < this.sectorSize / 4 - 1; i++) ids.push(this.u32(at + i * 4));
      difat = this.u32(at + this.sectorSize - 4);
    }
    if (ids.length < fatCount || (difatCount > 0 && difat !== CompoundFile.END)) throw new Error('invalid_compound_difat');
    // Must consume the first fatCount slots in order, without skipping FREE
    // entries, so a missing FAT pointer cannot be replaced by a stale one.
    const fatIds = ids.slice(0, fatCount);
    const usedFat = new Set<number>();
    for (const id of fatIds) {
      this.validSector(id);if (usedFat.has(id) || seen.has(id)) throw new Error('duplicate_compound_fat');usedFat.add(id);
      const at = (id + 1) * this.sectorSize;
      for (let i = 0; i < this.sectorSize / 4; i++) this.fat.push(this.u32(at + i * 4));
    }
    if (this.fat.length < this.sectorCount) throw new Error('incomplete_compound_fat');
    const directory = this.chain(this.u32(48), -1, false, 512 * 1024, 'truncated_compound_directory');
    const dv = new DataView(directory.buffer);
    for (let at = 0; at + 128 <= directory.length; at += 128) {
      const type = directory[at + 66], length = dv.getUint16(at + 64, true);
      // Root names are informational and never used for stream lookup. Some
      // otherwise readable files have an old, non-terminated root label.
      if (type !== 0 && (length < 2 || length > 64 || length % 2 !== 0 ||
        (type !== 5 && dv.getUint16(at + length - 2, true) !== 0))) throw new Error('invalid_compound_directory');
      if (type !== 0 && type !== 1 && type !== 2 && type !== 5) throw new Error('invalid_compound_directory');
      let name = '';for (let j = 0; j + 2 < length; j += 2) name += String.fromCharCode(dv.getUint16(at + j, true));
      const high = dv.getUint32(at + 124, true), size = dv.getUint32(at + 120, true);
      // MS-CFB 2.6.3: v3 readers must ignore uninitialized upper size bits.
      // Storage entries have no meaningful stream size. V4 remains 64-bit.
      if ((type === 2 || type === 5) && ((major === 4 && high !== 0) || size > CompoundFile.LIMIT)) throw new Error('legacy_resource_limit');
      this.entries.push({name:name,type:type,left:dv.getUint32(at + 68,true),right:dv.getUint32(at + 72,true),child:dv.getUint32(at + 76,true),start:dv.getUint32(at + 116,true),size:size});
    }
    if (!this.entries.length || this.entries[0].type !== 5) throw new Error('invalid_compound_directory');
    this.readRoot();
    const miniCount = this.u32(64);
    if (miniCount > this.sectorCount) throw new Error('invalid_compound_fat_count');
    if (miniCount > 0) {
      const raw = this.chain(this.u32(60), miniCount * this.sectorSize, false, CompoundFile.LIMIT, 'truncated_compound_minifat');
      const mv = new DataView(raw.buffer);for (let i = 0; i < raw.length; i += 4) this.miniFat.push(mv.getUint32(i,true));
    }
  }

  private readRoot(): void {
    const pending: number[] = [this.entries[0].child], visited = new Set<number>();
    while (pending.length) {
      const id = pending.pop()!;if (id === CompoundFile.FREE) continue;
      if (id === 0 || id >= this.entries.length || visited.has(id)) throw new Error('invalid_compound_directory');visited.add(id);
      const entry = this.entries[id];if (entry.type !== 1 && entry.type !== 2) throw new Error('invalid_compound_directory');
      pending.push(entry.left);pending.push(entry.right);
      if (entry.type === 2) { const name = entry.name.toLowerCase();if (this.streams.has(name)) throw new Error('duplicate_compound_stream');this.streams.set(name,entry); }
    }
  }
  private validSector(id: number): void { if (!Number.isInteger(id) || id < 0 || id >= this.sectorCount) throw new Error('invalid_compound_sector'); }
  private u16(at: number): number { return this.view.getUint16(at,true); }
  private u32(at: number): number { return this.view.getUint32(at,true); }
  private chain(start: number, size: number, mini: boolean, limit: number,
    shortCode: string = 'truncated_compound_payload'): Uint8Array {
    if (size === 0) return new Uint8Array(0);
    if (size > limit) throw new Error('legacy_resource_limit');
    const unit = mini ? 64 : this.sectorSize, table = mini ? this.miniFat : this.fat;
    const sectors: number[] = [], visited = new Set<number>();let id = start;
    const maximum = size < 0 ? Math.floor(limit / unit) : Math.ceil(size / unit);
    while (id !== CompoundFile.END) {
      if (!Number.isInteger(id) || id < 0 || id >= table.length || visited.has(id) || sectors.length >= maximum) throw new Error('invalid_compound_chain');
      // Only the declared bytes in the final sector are required. Every earlier
      // sector and every unsized directory sector still requires its full unit.
      // The next FAT link is always followed/validated, even after the last byte.
      const count = size < 0 ? unit : Math.min(unit, size - sectors.length * unit);
      const from = mini ? id * unit : (id + 1) * unit;
      if (from + count > (mini ? this.miniStream.length : this.bytes.length)) throw new Error(shortCode);
      visited.add(id);sectors.push(id);id = table[id];
    }
    if (size >= 0 && sectors.length !== maximum) throw new Error('truncated_compound_stream');
    const result = new Uint8Array(size < 0 ? sectors.length * unit : size);let written = 0;
    for (const sector of sectors) {
      const from = mini ? sector * unit : (sector + 1) * unit, count = Math.min(unit,result.length - written);
      result.set((mini ? this.miniStream : this.bytes).subarray(from,from + count),written);written += count;
    }
    return result;
  }
  public has(name: string): boolean { return this.streams.has(name.toLowerCase()); }
  public stream(name: string): Uint8Array {
    const entry = this.streams.get(name.toLowerCase());if (!entry) throw new Error('missing_compound_stream');
    if (entry.size >= 4096) return this.chain(entry.start,entry.size,false,CompoundFile.LIMIT);
    if (!this.miniStream.length && this.entries[0].size > 0) this.miniStream = this.chain(this.entries[0].start,this.entries[0].size,false,CompoundFile.LIMIT,'truncated_compound_ministream');
    return this.chain(entry.start,entry.size,true,CompoundFile.LIMIT);
  }
}
