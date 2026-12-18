// vectors.f32 sidecar 解析与启动校验（contracts/corpus_schema.sql 第 90-98 行）。
// 无文件头；第 rowid 条向量偏移 = (rowid-1)*2048 字节；每条 512 维 little-endian Float32，L2 归一化。
// 纯内存解码，可在主机侧用真实 vectors.f32 离线核对；文件哈希与模型哈希由 SqliteClauseStore 负责。

export const VECTOR_DIM: number = 512;
export const VECTOR_ROW_BYTES: number = VECTOR_DIM * 4;

export class VectorsSidecar {
  private view: DataView;
  private rowCount: number;

  public constructor(bytes: Uint8Array, articleCount: number) {
    const expected: number = articleCount * VECTOR_ROW_BYTES;
    if (bytes.byteLength !== expected) throw new Error('vectors_sidecar_size_mismatch');
    this.view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    this.rowCount = articleCount;
  }

  public get count(): number {
    return this.rowCount;
  }

  public vectorAt(rowid: number): Float32Array {
    if (rowid < 1 || rowid > this.rowCount) throw new Error('vectors_rowid_out_of_range');
    const base: number = (rowid - 1) * VECTOR_ROW_BYTES;
    const out: Float32Array = new Float32Array(VECTOR_DIM);
    for (let i: number = 0; i < VECTOR_DIM; i++) {
      out[i] = this.view.getFloat32(base + i * 4, true);
    }
    return out;
  }

  // 逐条校验有限性与单位范数；返回最大范数偏差（供启动日志/断言）。
  public verifyAll(tolerance: number = 0.001): number {
    let maxDeviation: number = 0;
    for (let rowid: number = 1; rowid <= this.rowCount; rowid++) {
      const base: number = (rowid - 1) * VECTOR_ROW_BYTES;
      let squares: number = 0;
      for (let i: number = 0; i < VECTOR_DIM; i++) {
        const value: number = this.view.getFloat32(base + i * 4, true);
        if (!Number.isFinite(value)) throw new Error('vectors_nonfinite');
        squares += value * value;
      }
      const deviation: number = Math.abs(Math.sqrt(squares) - 1);
      if (deviation > maxDeviation) maxDeviation = deviation;
    }
    if (maxDeviation > tolerance) throw new Error('vectors_not_unit_norm');
    return maxDeviation;
  }
}