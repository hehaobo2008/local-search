import { mindSporeLite } from '@kit.MindSporeLiteKit';
import { common } from '@kit.AbilityKit';
import { util } from '@kit.ArkTS';
import { fileIo as fs } from '@kit.CoreFileKit';
import { resourceManager } from '@kit.LocalizationKit';

export interface ReviewModelOptions {
  path: string;
  sequenceSize: number;
  runtime?: mindSporeLite.Context;
}

// PaddleNLP rocketqa-base-cross-encoder (ERNIE 3.0 base, DuReader), int8 weight quant.
// Original ranking model and tokenizer; padding variants preserve every valid token.
export class BundledTextReviewer {
  public static readonly VERSION: string = 'rocketqa-base-cn|ernie3-40k|ms2.4.1|wp-v1|ctx-title-v2';
  public static readonly SEQUENCE: number = 256;
  public static readonly BADGE_THRESHOLD: number = 0.4;
  private static readonly MAX_PAIR_TOKENS: number = 253;
  private static readonly UNK_ID: number = 39979;
  private static readonly CLS_ID: number = 1;
  private static readonly SEP_ID: number = 2;
  private model: mindSporeLite.Model | null = null;
  private inputs: mindSporeLite.MSTensor[] | null = null;
  private valueBuffers: Int32Array[] = [];
  private wideBuffers: BigInt64Array[] = [];
  private vocabulary: Map<string, number> = new Map<string, number>();
  private loading: Promise<void> | null = null;
  private failed: boolean = false;
  private failedAt: number = 0;
  private sequenceSize: number = BundledTextReviewer.SEQUENCE;
  public lastEncodeMs: number = 0;
  public lastInferMs: number = 0;

  public async load(context: common.UIAbilityContext): Promise<void> {
    return this.loadResources(context.resourceManager, context.filesDir);
  }

  public async loadResources(resources: resourceManager.ResourceManager, filesDir: string, cpuThreads: number = 4, preferBigCores: boolean = false, options?: ReviewModelOptions): Promise<void> {
    if (this.model) return;
    if (this.failed && Date.now() - this.failedAt < 60000) throw new Error('review_model_unavailable');
    if (this.failed) this.failed = false;
    if (this.loading) return this.loading;
    this.loading = this.doLoad(resources, filesDir, cpuThreads, preferBigCores, options);
    try {
      await this.loading;
    } catch (error) {
      this.failed = true;
      this.failedAt = Date.now();
      throw error as Error;
    } finally {
      this.loading = null;
    }
  }

  private async doLoad(resources: resourceManager.ResourceManager, filesDir: string, cpuThreads: number, preferBigCores: boolean, options?: ReviewModelOptions): Promise<void> {
    await this.loadVocabulary(resources);
    const path = options ? options.path : await this.prepareGraphFile(resources, filesDir);
    this.sequenceSize = options ? options.sequenceSize : BundledTextReviewer.SEQUENCE;
    if (![64, 128, 256].includes(this.sequenceSize)) throw new Error('unsupported_review_sequence');
    try {
      // File loading keeps the 121 MB graph out of the JS heap.
      this.model = await mindSporeLite.loadModelFromFile(path, options?.runtime || {
        target: ['cpu'], cpu: { threadNum: cpuThreads, threadAffinityMode: preferBigCores ? mindSporeLite.ThreadAffinityMode.BIG_CORES_FIRST : mindSporeLite.ThreadAffinityMode.NO_AFFINITIES, precisionMode: 'enforce_fp32' }
      });
    } catch (error) {
      try { if (!options && fs.accessSync(path)) fs.unlinkSync(path); } catch (ignored) { }
      throw error as Error;
    }
  }

  public async loadVocabulary(resources: resourceManager.ResourceManager): Promise<void> {
    if (this.vocabulary.size > 0) return;
    const vocab = await resources.getRawFileContent('review/ernie3-base-zh-vocab.txt');
    const words = util.TextDecoder.create('utf-8').decodeToString(vocab).split(/\r?\n/);
    const map: Map<string, number> = new Map<string, number>();
    words.forEach((word: string, index: number) => { map.set(word, index); });
    this.vocabulary = map;
  }

  public async prepareGraphFile(resources: resourceManager.ResourceManager, filesDir: string): Promise<string> {
    const directory = filesDir + '/review-model';
    if (!fs.accessSync(directory)) fs.mkdirSync(directory);
    const path = directory + '/rocketqa-base-zh-v1.ms';
    let expected = 0;
    try {
      const descriptor = await resources.getRawFileDescriptor('review/rocketqa-base-zh.ms');
      expected = descriptor.length;
      await resources.closeRawFileDescriptor('review/rocketqa-base-zh.ms');
    } catch (error) {
      expected = 0;
    }
    // On later launches the extracted copy is reused without reading the 121 MB rawfile again.
    if (expected > 0 && fs.accessSync(path) && fs.statSync(path).size === expected) return path;
    const data = await resources.getRawFileContent('review/rocketqa-base-zh.ms');
    const size = expected > 0 ? expected : data.byteLength;
    if (!fs.accessSync(path) || fs.statSync(path).size !== size) {
      const temporary = path + '.tmp';
      const file = fs.openSync(temporary, fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY | fs.OpenMode.TRUNC);
      try {
        fs.writeSync(file.fd, data.buffer as ArrayBuffer);
        fs.fsyncSync(file.fd);
      } finally {
        fs.closeSync(file);
      }
      if (fs.accessSync(path)) fs.unlinkSync(path);
      fs.renameSync(temporary, path);
    }
    return path;
  }

  public isLoaded(): boolean { return this.model !== null; }

  // Allow a deliberate retry without waiting for the 60s backoff window.
  public resetFailure(): void { this.failed = false; this.failedAt = 0; }

  private isControl(char: string): boolean {
    return char !== '\t' && char !== '\n' && char !== '\r' && /\p{C}/u.test(char);
  }

  private isWhitespace(char: string): boolean {
    return char === ' ' || char === '\t' || char === '\n' || char === '\r' || /\p{Zs}/u.test(char);
  }

  private isChinese(code: number): boolean {
    return (code >= 0x4e00 && code <= 0x9fff) || (code >= 0x3400 && code <= 0x4dbf) ||
      (code >= 0x20000 && code <= 0x2a6df) || (code >= 0x2a700 && code <= 0x2b73f) ||
      (code >= 0x2b740 && code <= 0x2b81f) || (code >= 0x2b820 && code <= 0x2ceaf) ||
      (code >= 0xf900 && code <= 0xfaff) || (code >= 0x2f800 && code <= 0x2fa1f);
  }

  private isPunctuation(char: string): boolean {
    const code = char.codePointAt(0) || 0;
    if ((code >= 33 && code <= 47) || (code >= 58 && code <= 64) || (code >= 91 && code <= 96) ||
      (code >= 123 && code <= 126)) return true;
    return /\p{P}/u.test(char);
  }

  private isSymbol(char: string): boolean {
    const code = char.codePointAt(0) || 0;
    if (code === 0x00ad || code === 0x00b2 || code === 0x00ba || code === 0x3007 ||
      code === 0x00b5 || code === 0x00d8 || code === 0x014b || code === 0x01b1) return true;
    return /\p{S}/u.test(char);
  }

  private stripAccents(value: string): string {
    let output = '';
    for (const char of value.normalize('NFD')) {
      if (!/\p{Mn}/u.test(char)) output += char;
    }
    return output;
  }

  // Mirrors PaddleNLP BasicTokenizer (clean, CJK split, lowercase, strip accents, punctuation/symbol split).
  private basicTokens(text: string): string[] {
    let cleaned = '';
    for (const char of text) {
      const code = char.codePointAt(0) || 0;
      if (code === 0 || code === 0xfffd || this.isControl(char)) continue;
      cleaned += this.isWhitespace(char) ? ' ' : char;
    }
    let spaced = '';
    for (const char of cleaned) {
      if (this.isChinese(char.codePointAt(0) || 0)) spaced += ' ' + char + ' ';
      else spaced += char;
    }
    const words = spaced.split(/\s+/).filter((word: string) => word.length > 0);
    const output: string[] = [];
    for (const original of words) {
      const word = this.stripAccents(original.toLowerCase());
      let current = '';
      for (const char of word) {
        if (this.isPunctuation(char) || this.isSymbol(char)) {
          if (current) { output.push(current); current = ''; }
          output.push(char);
        } else current += char;
      }
      if (current) output.push(current);
    }
    return output;
  }

  public tokenize(text: string): number[] {
    const tokens: number[] = [];
    for (const token of this.basicTokens(text)) {
      if (token.length > 100) { tokens.push(BundledTextReviewer.UNK_ID); continue; }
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
      if (unknown) tokens.push(BundledTextReviewer.UNK_ID); else tokens.push(...pieces);
    }
    return tokens;
  }

  public encodePair(query: string, passage: string): number[] {
    const left = this.tokenize(query);
    const right = this.tokenize(passage);
    while (left.length + right.length > BundledTextReviewer.MAX_PAIR_TOKENS) {
      if (left.length > right.length) left.pop(); else right.pop();
    }
    return [BundledTextReviewer.CLS_ID, ...left, BundledTextReviewer.SEP_ID,
      ...right, BundledTextReviewer.SEP_ID];
  }

  public tokenTypeIds(sequence: number[]): number[] {
    const types: number[] = [];
    let seenSep = 0;
    for (const id of sequence) {
      types.push(seenSep > 0 ? 1 : 0);
      if (id === BundledTextReviewer.SEP_ID) seenSep++;
    }
    return types;
  }

  private async inferSequence(sequence: number[]): Promise<number> {
    const model = this.model;
    if (!model) throw new Error('review_model_not_loaded');
    if (sequence.length > this.sequenceSize) throw new Error('review_padding_would_truncate');
    const types = this.tokenTypeIds(sequence);
    if (!this.inputs) {
      this.inputs = model.getInputs();
      for (const input of this.inputs) {
        if (input.dataSize !== this.sequenceSize * 4 && input.dataSize !== this.sequenceSize * 8) {
          throw new Error('unexpected_review_input_size');
        }
        this.valueBuffers.push(new Int32Array(this.sequenceSize));
        this.wideBuffers.push(new BigInt64Array(input.dataSize === this.sequenceSize * 8 ? this.sequenceSize : 0));
      }
    }
    const inputs = this.inputs;
    for (let index = 0; index < inputs.length; index++) {
      const input = inputs[index];
      const values = this.valueBuffers[index];
      values.fill(0);
      if (input.name.includes('input_ids')) values.set(sequence);
      else if (input.name.includes('token_type_ids')) values.set(types);
      else if (input.name.includes('attention_mask')) values.fill(1, 0, sequence.length);
      else throw new Error('unexpected_review_input');
      if (input.dataSize === this.sequenceSize * 8) {
        const wide = this.wideBuffers[index];
        for (let i = 0; i < this.sequenceSize; i++) wide[i] = BigInt(values[i]);
        input.setData(wide.buffer as ArrayBuffer);
      } else if (input.dataSize === this.sequenceSize * 4) {
        input.setData(values.buffer as ArrayBuffer);
      } else throw new Error('unexpected_review_input_size');
    }
    const outputs = await model.predict(inputs);
    const output = outputs.find((tensor: mindSporeLite.MSTensor) => tensor.name.includes('probs')) || outputs[0];
    if (!output || output.dtype !== mindSporeLite.DataType.NUMBER_TYPE_FLOAT32 || output.elementNum < 2) {
      throw new Error('invalid_review_output');
    }
    const data = new Float32Array(output.getData());
    const value = data[1];
    if (!Number.isFinite(value) || value < 0 || value > 1) throw new Error('invalid_review_score');
    return value;
  }

  private async infer(query: string, passage: string): Promise<number> {
    const sequence = this.encodePair(query, passage);
    return this.inferSequence(sequence);
  }

  private cleanTitle(title: string): string {
    const fullTitle = title.replace(/\.[A-Za-z0-9]+$/, '').trim();
    return fullTitle.length > 40 ? fullTitle.slice(0, 40) : fullTitle;
  }

  private passageWithContext(passage: string, title: string, section: string): string {
    const cleanTitle = this.cleanTitle(title);
    const cleanSection = section.trim();
    const prefix = cleanTitle + (cleanSection ? '，' + cleanSection : '');
    return prefix ? prefix + '：' + passage : passage;
  }

  public rerankTokenLength(query: string, passage: string, title: string, section: string): number {
    return this.encodePair(query, this.passageWithContext(passage, title, section)).length;
  }

  /**
   * Auxiliary badge: title is part of the query, identifying which document the
   * user means. Never use this variant for cross-candidate ranking.
   */
  public async score(query: string, passage: string, title: string = '', section: string = ''): Promise<number> {
    if (!this.model) throw new Error('review_model_not_loaded');
    // RocketQA was trained on entity-bearing questions. Bare keyword queries such as
    // "比赛时间" against a schedule table score 0.03 even when the answer is present;
    // adding the document title/section restores the missing entity context.
    const cleanTitle = this.cleanTitle(title);
    const reviewQuery = cleanTitle ? cleanTitle + ' ' + query : query;
    return this.infer(reviewQuery, this.passageWithContext(passage, title, section));
  }

  /**
   * Ranking variant: query stays bare; title/section only contextualize the
   * passage. Mixing each candidate's title into the query inflates every
   * same-document candidate and lowered CE AUC from 0.9343 to 0.8070.
   */
  public async scoreRerank(query: string, passage: string, title: string = '', section: string = ''): Promise<number> {
    if (!this.model) throw new Error('review_model_not_loaded');
    const started = Date.now();
    const sequence = this.encodePair(query, this.passageWithContext(passage, title, section));
    this.lastEncodeMs = Date.now() - started;
    const inferStarted = Date.now();
    const value = await this.inferSequence(sequence);
    this.lastInferMs = Date.now() - inferStarted;
    return value;
  }
}
