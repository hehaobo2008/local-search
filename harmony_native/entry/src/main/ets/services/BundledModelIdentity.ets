// 设备实际加载的 BGE 模型字节身份。导入资料包前用它取得真实 SHA-256，与包内 corpus_meta 比对。
import { common } from '@kit.AbilityKit';
import { hash } from '@kit.CoreFileKit';

export const BUNDLED_MODEL_RAWFILE: string = 'embedding/bge-small-zh.ms';

export class BundledModelIdentity {
  private static cachedSha256: string = '';

  public static async sha256(context: common.UIAbilityContext): Promise<string> {
    if (BundledModelIdentity.cachedSha256.length > 0) return BundledModelIdentity.cachedSha256;
    const bytes: Uint8Array = await context.resourceManager.getRawFileContent(BUNDLED_MODEL_RAWFILE);
    const hasher = hash.createHash('sha256');
    const exact: ArrayBuffer = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer;
    hasher.update(exact);
    const value: string = hasher.digest().toLowerCase();
    if (!/^[0-9a-f]{64}$/.test(value)) throw new Error('bge_model_hash_invalid');
    BundledModelIdentity.cachedSha256 = value;
    return value;
  }

  public static resetCache(): void {
    BundledModelIdentity.cachedSha256 = '';
  }
}