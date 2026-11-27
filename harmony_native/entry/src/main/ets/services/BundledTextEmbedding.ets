import { mindSporeLite } from '@kit.MindSporeLiteKit';
import { common } from '@kit.AbilityKit';
import { util } from '@kit.ArkTS';
import { resourceManager } from '@kit.LocalizationKit';

// BAAI/bge-small-zh-v1.5: case-sensitive BERT WordPiece, CLS pooling.
// Token IDs and learned weights are bundled; no network or keyword vector substitute.
export class BundledTextEmbedding {
  public static readonly VERSION: string = 'bge-small-zh-v1.5|ms2.4.1|cls512|wp-v1';
  public static readonly DIMENSION: number = 512;
  private model: mindSporeLite.Model | null = null;
  private vocabulary: Map<string, number> = new Map<string, number>();
  public async load(context: common.UIAbilityContext): Promise<void> {
    await this.loadResources(context.resourceManager);
  }
  public async loadResources(resources: resourceManager.ResourceManager): Promise<void> {
    const vocab = await resources.getRawFileContent('embedding/vocab.txt');
    const words = util.TextDecoder.create('utf-8').decodeToString(vocab).split(/\r?\n/);
    words.forEach((word: string, index: number) => { this.vocabulary.set(word, index); });
    const data = await resources.getRawFileContent('embedding/bge-small-zh.ms');
    this.model = await mindSporeLite.loadModelFromBuffer(data.buffer as ArrayBuffer, {
      target: ['cpu'], cpu: { threadNum: 2, threadAffinityMode: mindSporeLite.ThreadAffinityMode.NO_AFFINITIES, precisionMode: 'enforce_fp32' }
    });
  }
  public tokenize(text: string): number[] {
    const basic: string[] = [];
    let word = '';
    // BERT clean_text / Chinese splitting / Unicode punctuation. Model is cased.
    for (const fragment of text.normalize('NFC').split(/(\[PAD\]|\[UNK\]|\[CLS\]|\[SEP\]|\[MASK\])/)) {
      if (/^\[(PAD|UNK|CLS|SEP|MASK)\]$/.test(fragment)) {
        if (word) basic.push(word);
        word = ''; basic.push(fragment); continue;
      }
      for (const char of fragment) {
      const code = char.codePointAt(0) || 0;
      if (code === 0 || code === 0xfffd || /[\p{Cc}\p{Cf}]/u.test(char) && !/[\t\n\r]/.test(char)) continue;
      if (/\s/u.test(char)) { if (word) basic.push(word); word = ''; continue; }
      const chinese = code >= 0x4e00 && code <= 0x9fff || code >= 0x3400 && code <= 0x4dbf ||
        code >= 0x20000 && code <= 0x2fa1f || code >= 0xf900 && code <= 0xfaff;
      const punctuation = code >= 33 && code <= 47 || code >= 58 && code <= 64 || code >= 91 && code <= 96 || code >= 123 && code <= 126 || /\p{P}/u.test(char);
      if (chinese || punctuation) { if (word) basic.push(word); word = ''; basic.push(char); } else word += char;
      }
    }
    if (word) basic.push(word);
    const tokens: number[] = [];
    for (const token of basic) {
      if (token.length > 100) { tokens.push(100); continue; }
      const pieces: number[] = []; let start = 0; let unknown = false;
      while (start < token.length) {
        let end = token.length; let found = -1;
        while (end > start) {
          const candidate = (start ? '##' : '') + token.slice(start, end);
          const id = this.vocabulary.get(candidate);
          if (id !== undefined) { found = id; break; } end--;
        }
        if (found < 0) { unknown = true; break; }
        pieces.push(found); start = end;
      }
      if (unknown) tokens.push(100); else tokens.push(...pieces);
    }
    return tokens;
  }
  public async getEmbedding(text: string): Promise<number[]> {
    const model = this.model;
    if (!model) throw new Error('bundled_model_not_loaded');
    const ids = this.tokenize(text);
    const combined: number[] = new Array<number>(BundledTextEmbedding.DIMENSION).fill(0);
    // Fixed 128-token graph. Pool all windows, including the end of long passages.
    let weight = 0;
    for (let offset = 0; offset < Math.max(1, ids.length); offset += 126) {
      const part = ids.slice(offset, offset + 126);
      const sequence = [101, ...part, 102];
      const inputs = model.getInputs();
      for (const input of inputs) {
        const values = new Int32Array(128);
        if (input.name.includes('input_ids')) values.set(sequence);
        else if (input.name.includes('attention_mask')) values.fill(1, 0, sequence.length);
        else if (!input.name.includes('token_type_ids')) throw new Error('unexpected_embedding_input');
        // Converter preserves ONNX int64 inputs on some runtime versions.
        if (input.dataSize === 1024) {
          const wide = new BigInt64Array(128);
          for (let i = 0; i < 128; i++) wide[i] = BigInt(values[i]);
          input.setData(wide.buffer as ArrayBuffer);
        } else input.setData(values.buffer as ArrayBuffer);
      }
      const outputs = await model.predict(inputs);
      const output = outputs.find((tensor: mindSporeLite.MSTensor) => tensor.name.includes('last_hidden_state')) || outputs[0];
      if (!output || output.dtype !== mindSporeLite.DataType.NUMBER_TYPE_FLOAT32 || output.elementNum < 512) throw new Error('invalid_embedding_output');
      const hidden = new Float32Array(output.getData());
      let norm = 0; for (let i = 0; i < 512; i++) norm += hidden[i] * hidden[i];
      norm = Math.sqrt(norm); if (!Number.isFinite(norm) || norm < 1e-8) throw new Error('invalid_embedding_norm');
      const count = Math.max(1, part.length);
      for (let i = 0; i < 512; i++) combined[i] += hidden[i] / norm * count;
      weight += count;
    }
    let norm = 0; for (const value of combined) norm += value * value;
    norm = Math.sqrt(norm); if (!weight || !Number.isFinite(norm) || norm < 1e-8) throw new Error('invalid_pooled_embedding');
    return combined.map((value: number) => value / norm);
  }
}
