import { common } from '@kit.AbilityKit';
import { util } from '@kit.ArkTS';
import { fileIo as fs, hash } from '@kit.CoreFileKit';
import { BackgroundTextEmbedding } from './BackgroundTextEmbedding';
import { LlamaLocalLlmBridge } from './LlamaLocalLlmBridge';
import { defaultSag2Options, Sag2RetrievalFlow } from './Sag2RetrievalFlow';
import { DEFAULT_MODEL_TIER, BACKUP_MODEL_TIER, listModelTiers, ModelTier, resolveModelTier } from './ModelRuntimeProfile';
import { QueryEmbedder } from './Sag2Types';
import { SqliteClauseStore } from './SqliteClauseStore';

class OfflineQueryEmbedding implements QueryEmbedder {
  private context: common.UIAbilityContext;
  private worker: BackgroundTextEmbedding = new BackgroundTextEmbedding();
  private ready: Promise<void> | null = null;

  public constructor(context: common.UIAbilityContext) {
    this.context = context;
  }

  public async getEmbedding(text: string): Promise<number[]> {
    if (this.ready === null) this.ready = this.worker.load(this.context);
    await this.ready;
    return this.worker.getEmbedding(text);
  }
}

export class OfflineSearchService {
  private context: common.UIAbilityContext;
  private embedder: OfflineQueryEmbedding;
  private modelDir: string;

  public constructor(context: common.UIAbilityContext) {
    this.context = context;
    this.embedder = new OfflineQueryEmbedding(context);
    this.modelDir = context.getApplicationContext().filesDir + '/ls-models';
  }

  public async open(store: SqliteClauseStore): Promise<Sag2RetrievalFlow> {
    const raw: Uint8Array = await this.context.resourceManager.getRawFileContent('offline/sag2_decision.gbnf');
    const grammar: string = util.TextDecoder.create('utf-8').decodeToString(raw);
    const primary: ModelTier = resolveModelTier(DEFAULT_MODEL_TIER);
    const alternative: ModelTier = resolveModelTier(BACKUP_MODEL_TIER);
    const preferAlternative: boolean = !fs.accessSync(this.modelDir + '/' + primary.fileName) &&
      fs.accessSync(this.modelDir + '/' + alternative.fileName);
    const tier: ModelTier = preferAlternative ? alternative : primary;
    const bridge: LlamaLocalLlmBridge = new LlamaLocalLlmBridge(this.modelDir, grammar, tier.id);
    return new Sag2RetrievalFlow(store, this.embedder, bridge, defaultSag2Options(tier.id), undefined, store);
  }

  public async importModel(uri: string): Promise<string> {
    const file = fs.openSync(uri, fs.OpenMode.READ_ONLY);
    let staging: string = '';
    try {
      const size: number = fs.statSync(file.fd).size;
      const tier: ModelTier | undefined = listModelTiers().find((model: ModelTier): boolean => model.bytes === size);
      if (tier === undefined) throw new Error('请选择本项目支持的 Qwen3 Q4_K_M 模型');
      if (!fs.accessSync(this.modelDir)) fs.mkdirSync(this.modelDir, true);
      const destination: string = this.modelDir + '/' + tier.fileName;
      staging = destination + '.staging-' + Date.now();
      await fs.copyFile(file.fd, staging);
      if ((await hash.hash(staging, 'sha256')).toLowerCase() !== tier.sha256) {
        throw new Error('模型 SHA-256 不匹配');
      }
      fs.renameSync(staging, destination);
      return tier.label;
    } finally {
      fs.closeSync(file);
      if (staging.length > 0 && fs.accessSync(staging)) fs.unlinkSync(staging);
    }
  }
}
