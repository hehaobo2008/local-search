// HybridRetrievalEngine.ets - 鸿蒙本地五层模糊与端侧 AI 联合检索引擎
// 严格实现 PRD v0.1 第 02 节 (FUS-01~04) 与第 11 节 (SEA-01~10)
import {
  ContentChunk,
  DocumentEntity,
  HybridSearchResult,
  LanguageCode,
  ParsedQuery,
  RetrievalMode,
  SearchConfidence
} from '../models/DomainModels';
import { OnDeviceAIEngine } from './OnDeviceAIEngine';
import { SnippetBuilder, SnippetQueryContext, ValueKind } from './SnippetBuilder';

export interface LexiconEntry {
  canonical: string;
  variants: string[];
  pinyinKeys: string[];
}

export interface ChannelCandidate {
  chunk: ContentChunk;
  doc: DocumentEntity;
  bm25Score: number;
  fuzzyScore: number;
  semanticScore: number;
  conditionBonus: number;
  conditionConflictPenalty: number;
  matchedTerms: string[];
  matchTags: string[];
  isCrossLingual: boolean;
  isHeading: boolean;
  skip: boolean;
  mergeTargetId: string;
  headingText: string;
}

export interface ScoreMatchResult {
  score: number;
  matched: string[];
}

// Explicit opt-in, in-memory observation only. Ordinals refer to the caller's
// input array: do not copy queries, IDs, titles, text or paths into this trace.
// A missing rank is -1, never a fabricated last place. No scoring uses this data.
export interface RetrievalCandidateTrace {
  ordinal: number;
  rawBm25Rank: number;
  rawFuzzyRank: number;
  rawDenseRank: number;
  bm25Rank: number;
  fuzzyRank: number;
  denseRank: number;
  fusedRank: number;
  candidateRank: number;
  displayRank: number;
  denseOnly: boolean;
  reason: string;
}

export interface RetrievalTrace {
  maxItems: number;
  inputCount: number;
  eligibleCount: number;
  omittedCount: number;
  semanticReady: boolean;
  items: RetrievalCandidateTrace[];
}

export type DisplayMode = 'legacy' | 'ceRankPreserve';

export interface DisplayAuditItem {
  chunkId: string;
  docId: string;
  action: string;
  reason: string;
  finalRank: number;
  confidence: string;
  confidenceReasons: string[];
  weak: boolean;
  rrfScore: number;
}

export interface DisplayBuildResult {
  results: HybridSearchResult[];
  truncated: boolean;
  audit?: DisplayAuditItem[];
}

export interface DisplayContext {
  frequencies: Map<string, number>;
  corpusSize: number;
  isSemanticReady: boolean;
  valueKind: ValueKind;
  confidencePattern: RegExp | null;
  headingTextById: Map<string, string>;
  activeVersionLabels: Map<string, string[]>;
  activeIdentityCounts: Map<string, number>;
  activeIdentityVersionCounts: Map<string, number>;
}

export interface RetrievalSemanticContext { vector: number[]; modelVersion: string; }

export interface HybridSearchResponse {
  results: HybridSearchResult[];
  parsedQuery: ParsedQuery;
  truncated: boolean;
  // Broad candidate pool retained for cross-encoder reranking. UI consumes results only.
  candidatePool: HybridSearchResult[];
  // Internal display/confidence inputs reused when an experimental reranker
  // rebuilds the visible list from candidatePool. Never rendered directly.
  displayContext?: DisplayContext;
}

// Candidate recall, CE reranking and display are separate budgets. In particular,
// the per-document display cap must never truncate the candidate pool before
// reranking. These values are runtime-configurable for evaluation and rollback.
export interface SearchLimits {
  candidates: number;
  candidatesPerDoc: number;
  display: number;
  displayPerDoc: number;
  weakDisplay: number;
  lowDisplay: number;
}

// Per-chunk derived text used by BM25, fuzzy matching and semantic gates.
// Rebuilding these on every keystroke was the dominant search cost.
interface ChunkFeature {
  signature: string;
  combined: string;
  rawLower: string;
  sectionLower: string;
  clauseLower: string;
  titleLower: string;
  tokenCount: number;
  tokenSet: Set<string>;
  grams2: Set<string>;
  grams3: Set<string>;
  termFrequencies: Map<string, number>;
}
interface CorpusStatistics { ids: string; features: ChunkFeature[]; frequencies: Map<string, number>; totalLength: number; }

interface ConfidenceAssessment {
  confidence: SearchConfidence;
  reasons: string[];
}

export class HybridRetrievalEngine {
  public static createTrace(maxItems: number = 4096): RetrievalTrace {
    const capacity = Number.isFinite(maxItems) ? Math.max(0, Math.min(16384, Math.floor(maxItems))) : 4096;
    return { maxItems: capacity, inputCount: 0, eligibleCount: 0, omittedCount: 0, semanticReady: false, items: [] };
  }

  public static limits: SearchLimits = {
    candidates: 50,
    candidatesPerDoc: 20,
    display: 20,
    displayPerDoc: 3,
    weakDisplay: 4,
    lowDisplay: 3
  };
  private static featureCache: Map<string, ChunkFeature> = new Map<string, ChunkFeature>();
  private static statisticsCache: CorpusStatistics[] = [];
  public static resetCorpusCache(): void {
    HybridRetrievalEngine.featureCache.clear(); HybridRetrievalEngine.dynamicAbbreviations.clear();
    HybridRetrievalEngine.statisticsCache = [];
  }
  private static corpusStatistics(chunks: ContentChunk[], features: ChunkFeature[]): CorpusStatistics {
    const ids = JSON.stringify(chunks.map((chunk: ContentChunk) => chunk.id));
    const cached = HybridRetrievalEngine.statisticsCache.find((item: CorpusStatistics) => item.ids === ids &&
      item.features.length === features.length && item.features.every((feature: ChunkFeature, index: number) => feature === features[index]));
    if (cached) return cached;
    const frequencies = new Map<string, number>(); let total = 0;
    for (const feature of features) {
      total += feature.tokenCount;
      feature.tokenSet.forEach((term: string) => frequencies.set(term, (frequencies.get(term) || 0) + 1));
    }
    const item: CorpusStatistics = { ids: ids, features: features, frequencies: frequencies, totalLength: total };
    HybridRetrievalEngine.statisticsCache.push(item);
    if (HybridRetrievalEngine.statisticsCache.length > 2) HybridRetrievalEngine.statisticsCache.shift();
    return item;
  }

  // 本地受控同义术语、缩写与常见拼音错字词典 (FUS-02)
  private static readonly CONTROLLED_LEXICON: LexiconEntry[] = [
    {
      canonical: '签到',
      variants: ['报到', '到场', '入场登记', '提前到', '提前到场'],
      pinyinKeys: []
    },
    {
      canonical: '时长',
      variants: ['持续时间', '多长时间', '多久', '限时', '用时', '几分钟', '多少分钟'],
      pinyinKeys: []
    },
    {
      canonical: '断电',
      variants: ['供电中断', '失电', '停电', '掉电', '切断电源', '全厂失电', 'power recovery', 'power outage', 'power cut', 'blackout'],
      pinyinKeys: ['duandian', '段电', '短电', '断店', '掉店']
    },
    {
      canonical: '恢复',
      variants: ['启动与恢复', '复电', '重启', '送电', '试送电', '恢复受电', 'recovery', 'restart', 'restore', 'power cycle'],
      pinyinKeys: ['huifu', '灰复', '回夫', '恢服', '会复']
    },
    {
      canonical: '留存',
      variants: ['保存期限', '记录留存', '保存不少于', '归档', '封存', '留多久', '存多久', '档案室备份', 'retention', 'archived', 'archive'],
      pinyinKeys: ['liucun', '流存', '留村', '刘存', '留数']
    },
    {
      canonical: '旧版',
      variants: ['历史版本', '改版', '改过以后', '废止', '旧记录', '旧的', '修订', 'revision', 'decommissioning', 'superseded'],
      pinyinKeys: ['jiuban', '就版', '旧板']
    },
    {
      canonical: '审批',
      variants: ['批准', '双重批准', '双签', '核准', '签字确认', '总工', '安全委员会', 'approval', 'approved', 'authorization'],
      pinyinKeys: ['shenpi', '申批', '审皮', '深批']
    },
    {
      canonical: '复核',
      variants: ['双人复核', '核对', '复查', '操作票签字', 'double-check', 'verify', 'reviewed'],
      pinyinKeys: ['fuhe', '复何', '付核', '符核']
    },
    {
      canonical: '校准',
      variants: ['标定', '校准说明', '零点漂移', '校验', '计量标准', 'calibration', 'metrology', 'zero-point'],
      pinyinKeys: ['jiaozhun', '较准', '校政', '叫准', '标定']
    },
    {
      canonical: '临时方案',
      variants: ['临时变更', '应急处置', '紧急抢修', '临时改动', 'temporary change', 'contingency'],
      pinyinKeys: ['linshifangan', '林时方案', '临是方案']
    },
    {
      canonical: '合闸',
      variants: ['送电', '合闸送电', '五防闭锁', '负荷开关', 'close breaker', 'energize'],
      pinyinKeys: ['hezha', '合扎', '和闸']
    },
    // General personal-document phrasing. These are topic words, not answers:
    // they only let a natural question enter the same lexical channel as the
    // wording used by the document.
    { canonical: '徒步', variants: ['爬山', '登山', '步行', '远足'], pinyinKeys: [] },
    { canonical: '携带', variants: ['随身物品', '随身携带', '需要携带', '携带物品', '所带物品', '带什么', '带啥'], pinyinKeys: [] },
    { canonical: '遗失', variants: ['丢失', '丢了', '没了', '不见了', '遗失'], pinyinKeys: [] },
    { canonical: '开放', variants: ['开门', '营业', '开放时间', '营业时间'], pinyinKeys: [] },
    { canonical: '团队', variants: ['组队', '每组', '成员', '组员', '团队'], pinyinKeys: [] },
    { canonical: '距离', variants: ['多远', '路程', '公里', '千米'], pinyinKeys: [] },
    { canonical: '天气', variants: ['下雨', '雨天', '降雨', '强降雨', '暴雨'], pinyinKeys: [] },
    { canonical: '降雨', variants: ['下雨', '雨天', '强降雨', '暴雨'], pinyinKeys: [] },
    { canonical: '报销', variants: ['报账', '报销费用', '费用申请'], pinyinKeys: [] },
    { canonical: '发票', variants: ['票据', '电子发票'], pinyinKeys: [] },
    { canonical: '结算', variants: ['到账', '付款', '拿到钱', '完成付款', '打款'], pinyinKeys: [] },
    { canonical: '材料不齐', variants: ['资料不完整', '退回补充', '补齐', '缺少材料'], pinyinKeys: [] },
    { canonical: '借阅', variants: ['借期', '借书', '续借', '借多久', '续多久', '看多久', '借书期限', '借阅期限'], pinyinKeys: [] },
    { canonical: '地点', variants: ['在哪里', '哪儿', '哪里', '地址', '位置', '举行地点', '活动地点'], pinyinKeys: [] },
    { canonical: '评分', variants: ['评审', '打分', '得分', '评分标准', '评审标准'], pinyinKeys: [] }
  ];

  // 从已入库原文中动态抽取的「全称-简称」映射表 (FUS-02)
  private static dynamicAbbreviations: Map<string, string[]> = new Map<string, string[]>();

  private static isHeadingChunk(chunk: ContentChunk): boolean {
    const text = chunk.rawText.replace(/\s/g, '');
    return text.length > 0 && text.length <= 18 && !/[。！？.!?；;：:]$/.test(text);
  }

  private static featureFor(chunk: ContentChunk, doc: DocumentEntity): ChunkFeature {
    const signature = chunk.rawText + '\u0001' + chunk.sectionTitle + '\u0001' + doc.title + '\u0001' + chunk.tableSummary;
    const cached = HybridRetrievalEngine.featureCache.get(chunk.id);
    if (cached && cached.signature === signature) return cached;
    const combined = (chunk.rawText + ' ' + chunk.sectionTitle + ' ' + doc.title + ' ' + chunk.tableSummary).toLowerCase();
    const tokens = HybridRetrievalEngine.tokenize(combined);
    const feature: ChunkFeature = {
      signature: signature,
      combined: combined,
      rawLower: chunk.rawText.toLowerCase(),
      sectionLower: chunk.sectionTitle.toLowerCase(),
      clauseLower: chunk.clauseNumber.toLowerCase(),
      titleLower: doc.title.toLowerCase(),
      tokenCount: Math.max(HybridRetrievalEngine.tokenize(chunk.rawText).length, 1),
      tokenSet: new Set<string>(tokens),
      grams2: new Set<string>(HybridRetrievalEngine.extractNGrams(combined, 2)),
      grams3: new Set<string>(HybridRetrievalEngine.extractNGrams(combined, 3)),
      termFrequencies: new Map<string, number>()
    };
    if (HybridRetrievalEngine.featureCache.size >= 30000) HybridRetrievalEngine.featureCache.clear();
    HybridRetrievalEngine.featureCache.set(chunk.id, feature);
    return feature;
  }

  private static termFrequency(feature: ChunkFeature, token: string): number {
    const cached = feature.termFrequencies.get(token);
    if (cached !== undefined) return cached;
    let tf = 0, pos = feature.rawLower.indexOf(token);
    while (pos !== -1) { tf++; pos = feature.rawLower.indexOf(token, pos + Math.max(1, token.length)); }
    if (feature.titleLower.indexOf(token) >= 0) tf += 2;
    if (feature.sectionLower.indexOf(token) >= 0) tf += 3;
    if (feature.termFrequencies.size >= 16) feature.termFrequencies.delete(Array.from(feature.termFrequencies.keys())[0]);
    feature.termFrequencies.set(token, tf);
    return tf;
  }

  // Incremental typing warms exactly the same raw frequencies used by final
  // BM25. Only newly introduced terms scan text; prediction weights never
  // change the final ranking formula or limit its full-corpus candidate set.
  public static prepareIncrementalQuery(query: string, chunks: ContentChunk[], docs: DocumentEntity[]): number[] {
    const tokens = Array.from(new Set<string>(HybridRetrievalEngine.parseQuery(query).tokens)).filter((term: string) => !!term).slice(0, 16);
    const documents = new Map<string, DocumentEntity>();
    docs.forEach((doc: DocumentEntity) => documents.set(doc.id, doc));
    let reused = 0, scanned = 0;
    for (const chunk of chunks) {
      const doc = documents.get(chunk.docId);
      if (!doc || doc.accessibilityStatus !== 'accessible' || chunk.indexGenerationId !== doc.indexGenerationId) continue;
      const feature = HybridRetrievalEngine.featureFor(chunk, doc);
      for (const token of tokens) {
        if (feature.termFrequencies.has(token)) reused++; else scanned++;
        HybridRetrievalEngine.termFrequency(feature, token);
      }
    }
    return [reused, scanned];
  }

  /**
   * 扫描入库段落，自动提取原文明确的括号简称/别名关系 (如 "国际计量标准（ISO/IEC 17025）")
   */
  public static learnDocumentAbbreviations(chunks: ContentChunk[]): void {
    for (let i = 0; i < chunks.length; i++) {
      const text = chunks[i].rawText;
      const regex = /([\u4e00-\u9fa5A-Za-z0-9]{2,12})[（(]([A-Za-z0-9\-\/\s]{2,16})[)）]/g;
      let match = regex.exec(text);
      while (match !== null) {
        const fullTerm = match[1].trim().toLowerCase();
        const abbrTerm = match[2].trim().toLowerCase();
        if (fullTerm.length >= 2 && abbrTerm.length >= 2) {
          const existing = HybridRetrievalEngine.dynamicAbbreviations.get(fullTerm) || [];
          if (existing.indexOf(abbrTerm) < 0) {
            existing.push(abbrTerm);
            HybridRetrievalEngine.dynamicAbbreviations.set(fullTerm, existing);
          }
          const revExisting = HybridRetrievalEngine.dynamicAbbreviations.get(abbrTerm) || [];
          if (revExisting.indexOf(fullTerm) < 0) {
            revExisting.push(fullTerm);
            HybridRetrievalEngine.dynamicAbbreviations.set(abbrTerm, revExisting);
          }
        }
        match = regex.exec(text);
      }
    }
  }

  /**
   * 第一层：查询解析与显式约束/极性意图识别 (PRD FUS-01, SEA-02, SEA-06)
   */
  public static parseQuery(rawQuery: string): ParsedQuery {
    const q = rawQuery.trim();
    const lower = q.toLowerCase();

    // 1. 提取精确条号、章节号、年份、型号与数量单位 (保护准确线索不被模糊改写破坏)
    const exactClauses: string[] = [];
    const clauseMatches = q.match(/第\s*\d+\s*[条章节页]|(?:\d{4}年\d{1,2}月\d{1,2}日)|(?:\d+\.\d+)|(?:\d+\s*(?:分钟|小时|年|个月|天|kV|A|MB))|(?:KYN\d+[A-Za-z0-9\-]*)|(?:ISO\/IEC\s*\d+)/gi);
    if (clauseMatches) {
      for (let i = 0; i < clauseMatches.length; i++) {
        const cleanedClause = clauseMatches[i].replace(/\s+/g, '');
        if (exactClauses.indexOf(cleanedClause) < 0) {
          exactClauses.push(cleanedClause);
        }
      }
    }
    const pureNumbers = q.match(/\b\d+\b/g);
    if (pureNumbers) {
      for (let i = 0; i < pureNumbers.length; i++) {
        if (!exactClauses.some((clause: string) => clause.includes(pureNumbers[i]))) {
          exactClauses.push(pureNumbers[i]);
        }
      }
    }

    // 2. 识别显式版本过滤约束 (如 "只查2024版", "只看旧版", "v1.0")
    let explicitVersionFilter = '';
    // A bare "V1" is usually a product/model name (e.g. 砂砾 V1 阀门), not a
    // version constraint. Require an explicit "只查/限定/version" or a "版" suffix.
    const version = lower.match(/(?:只查|只看|限定|version\s*)\s*((?:19|20)\d{2}|v\d+(?:\.\d+)*)(?:版)?|((?:19|20)\d{2})\s*版|(v\d+(?:\.\d+)*)\s*版/);
    if (version) explicitVersionFilter = version[1] || version[2] || version[3];
    if (/只查旧版|只看旧版|仅历史版本/.test(lower)) explicitVersionFilter = 'historical';

    // 3. 区分「待回答的极性疑问」与「表面否定词」 (FUS-01 核心要求)
    // 例如用户问 "是否可以不复核" / "能不能单独作业" / "可以不签字吗"，其目标是查找关于"复核/单独作业/签字"的强制规定("必须复核"/"严禁单独")
    let modalityIntent = 'general';
    if ((lower.indexOf('是否') >= 0 || lower.indexOf('能不能') >= 0 || lower.indexOf('可以不') >= 0 || lower.indexOf('可不可以') >= 0 || lower.indexOf('不用') >= 0) &&
        (lower.indexOf('不') >= 0 || lower.indexOf('免') >= 0 || lower.indexOf('单独') >= 0)) {
      modalityIntent = 'ask_if_exempt';
    } else if (lower.indexOf('严禁') >= 0 || lower.indexOf('不得') >= 0 || lower.indexOf('禁止') >= 0 || lower.indexOf('must not') >= 0) {
      modalityIntent = 'prohibition';
    } else if (lower.indexOf('必须') >= 0 || lower.indexOf('应当') >= 0 || lower.indexOf('须') >= 0 || lower.indexOf('must') >= 0) {
      modalityIntent = 'obligation';
    }

    // 4. 分词与去除纯疑问助词 (保留核心实词)
    // Question fillers used to become Chinese bigrams such as "能不"/"能带",
    // diluting coverage for natural questions. The modality intent was already
    // captured above, so removing them here is safe.
    const tokenSource = lower
      .replace(/请问|帮我|帮忙|查一下|我想知道|想知道|可不可以|能不能|是否/g, ' ')
      // Question words carry intent, not topic. Keeping them created junk
      // Chinese bigrams ("么时", "候比") that diluted coverage and caused both
      // missed recall and false confidence.
      .replace(/什么时候|什么时间|什么时候|在哪里|哪儿|哪里|哪天|何时|几点|几号|多久|多长时间|多少人|多少个|怎么|怎样|如何|什么|多少/g, ' ')
      .replace(/[吗呢啊呀吧]/g, ' ');
    const tokens = HybridRetrievalEngine.filterQueryTokens(HybridRetrievalEngine.tokenize(tokenSource));

    // 5. 同义词、缩写与错别字受控扩展 (UXS-01: 建议词不覆盖原输入，仅作为候选扩展与提示)
    const expandedTerms: string[] = [];
    const suggestedCorrections: string[] = [];
    let hasTypos = false;

    for (let i = 0; i < HybridRetrievalEngine.CONTROLLED_LEXICON.length; i++) {
      const entry = HybridRetrievalEngine.CONTROLLED_LEXICON[i];
      let matched = false;

      if (lower.indexOf(entry.canonical) >= 0) {
        matched = true;
      }
      // 检查是否命中错别字/同音字
      for (let p = 0; p < entry.pinyinKeys.length; p++) {
        const pk = entry.pinyinKeys[p];
        if (lower.indexOf(pk) >= 0 && pk !== entry.canonical) {
          matched = true;
          hasTypos = true;
          if (suggestedCorrections.indexOf(entry.canonical) < 0) {
            suggestedCorrections.push(entry.canonical);
          }
        }
      }
      // 检查是否命中同义变体
      if (!matched) {
        for (let v = 0; v < entry.variants.length; v++) {
          if (lower.indexOf(entry.variants[v].toLowerCase()) >= 0) {
            matched = true;
            break;
          }
        }
      }

      if (matched) {
        if (expandedTerms.indexOf(entry.canonical) < 0) {
          expandedTerms.push(entry.canonical);
        }
        for (let v = 0; v < entry.variants.length; v++) {
          const variant = entry.variants[v].toLowerCase();
          if (expandedTerms.indexOf(variant) < 0) {
            expandedTerms.push(variant);
          }
        }
      }
    }

    // 动态文档内简称扩展
    HybridRetrievalEngine.dynamicAbbreviations.forEach((targets: string[], key: string) => {
      if (lower.indexOf(key) >= 0) {
        for (let idx = 0; idx < targets.length; idx++) {
          if (expandedTerms.indexOf(targets[idx]) < 0) {
            expandedTerms.push(targets[idx]);
          }
        }
      }
    });

    const aiEngine = OnDeviceAIEngine.getInstance();
    const detectedLang: LanguageCode = aiEngine.detectLanguage(q);

    const parsed: ParsedQuery = {
      rawQuery: q,
      normalizedQuery: lower,
      tokens: tokens,
      exactNumbersAndClauses: exactClauses,
      explicitVersionFilter: explicitVersionFilter,
      modalityQueryIntent: modalityIntent,
      expandedTerms: expandedTerms,
      detectedLanguage: detectedLang,
      hasTyposCorrected: hasTypos,
      suggestedCorrections: suggestedCorrections
    };
    return parsed;
  }

  // Chinese bigrams assembled across a function word are mostly noise
  // ("要提" from "要提前到"). They inflated BM25 for unrelated sentences.
  private static filterQueryTokens(tokens: string[]): string[] {
    const leading = '的了着吗呢吧啊呀是要在有和与就都也很我你他她它这那些么怎能不几啥可';
    const trailing = '的了着吗呢吧啊呀什怎';
    const result: string[] = [];
    for (const token of tokens) {
      if (/^[\u4e00-\u9fff]{2}$/.test(token)) {
        if (leading.indexOf(token.charAt(0)) >= 0 || trailing.indexOf(token.charAt(1)) >= 0) continue;
      }
      result.push(token);
    }
    return result;
  }

  public static tokenize(text: string): string[] {
    const parts = text.toLowerCase().match(/[a-z]+(?:[-'][a-z]+)*|\d+(?:\.\d+)*|[\u4e00-\u9fff]+/g) || [];
    const tokens: string[] = [];
    for (const part of parts) {
      if (/^[\u4e00-\u9fff]+$/.test(part)) {
        if (part.length === 1) tokens.push(part);
        else for (let i = 0; i + 1 < part.length; i++) tokens.push(part.slice(i, i + 2));
      } else if (!['the', 'is', 'a', 'an', 'of', 'to', 'in', 'and', 'for'].includes(part)) tokens.push(part);
    }
    return tokens;
  }

  /**
   * 计算有界 Levenshtein 编辑距离 (S11)
   */
  public static boundedLevenshtein(a: string, b: string, maxEdits: number = 2): number {
    const m = a.length;
    const n = b.length;
    if (Math.abs(m - n) > maxEdits) {
      return maxEdits + 1;
    }
    const dp: number[][] = [];
    for (let i = 0; i <= m; i++) {
      const row: number[] = [];
      for (let j = 0; j <= n; j++) {
        row.push(0);
      }
      row[0] = i;
      dp.push(row);
    }
    for (let j = 0; j <= n; j++) {
      dp[0][j] = j;
    }
    for (let i = 1; i <= m; i++) {
      let rowMin = maxEdits + 1;
      for (let j = 1; j <= n; j++) {
        const cost = a[i - 1] === b[j - 1] ? 0 : 1;
        const val = Math.min(
          dp[i - 1][j] + 1,
          dp[i][j - 1] + 1,
          dp[i - 1][j - 1] + cost
        );
        dp[i][j] = val;
        if (val < rowMin) {
          rowMin = val;
        }
      }
      if (rowMin > maxEdits) {
        return maxEdits + 1;
      }
    }
    return dp[m][n];
  }

  /**
   * 提取字符 N-Gram 集合
   */
  public static extractNGrams(text: string, n: number = 2): string[] {
    const clean = text.toLowerCase().replace(/[\s\p{P}]/gu, '');
    const grams: string[] = [];
    if (clean.length < n) {
      if (clean.length > 0) {
        grams.push(clean);
      }
      return grams;
    }
    for (let i = 0; i <= clean.length - n; i++) {
      grams.push(clean.substring(i, i + n));
    }
    return grams;
  }

  /**
   * 第二层：准确线索召回 (Okapi BM25 + 条号/章节结构加权, PRD 02, S7)
   */
  public static computeExactBM25(
    parsed: ParsedQuery,
    chunk: ContentChunk,
    doc: DocumentEntity,
    feature: ChunkFeature,
    avgChunkLen: number = 95.0,
    corpusSize: number = 1,
    documentFrequencies: Map<string, number> = new Map<string, number>(),
    lexicalTokenScore?: number
  ): ScoreMatchResult {
    const k1 = 1.5;
    const b = 0.75;
    const textLower = feature.rawLower;
    const sectionLower = feature.sectionLower;
    const clauseLower = feature.clauseLower;
    const titleLower = feature.titleLower;
    const docLen = feature.tokenCount;

    let totalScore = 0.0;
    const matchedTerms: string[] = [];

    // 1. 精确条号与编号匹配 (最高优先级锚定，如 "第18条", "3.2", "KYN28A-12")
    for (let i = 0; i < parsed.exactNumbersAndClauses.length; i++) {
      const exactNum = parsed.exactNumbersAndClauses[i].toLowerCase();
      const normalizedClause = clauseLower.replace(/\s+/g, '');
      const normalizedSection = sectionLower.replace(/\s+/g, '');
      const normalizedText = textLower.replace(/\s+/g, '');

      if (normalizedClause.indexOf(exactNum) >= 0 || normalizedSection.indexOf(exactNum) >= 0) {
        totalScore += 14.0;
        if (matchedTerms.indexOf(exactNum) < 0) matchedTerms.push(exactNum);
      } else if (normalizedText.indexOf(exactNum) >= 0) {
        totalScore += 7.5;
        if (matchedTerms.indexOf(exactNum) < 0) matchedTerms.push(exactNum);
      }
    }

    // Optional alternative lexical provider for controlled engine evaluation.
    // Structural anchors, semantic/fuzzy recall, filters and fusion stay shared.
    if (lexicalTokenScore !== undefined) {
      for (const token of parsed.tokens) {
        if (token && !matchedTerms.includes(token) && (textLower.includes(token) || titleLower.includes(token) || sectionLower.includes(token))) matchedTerms.push(token);
      }
      return { score: totalScore + lexicalTokenScore, matched: matchedTerms };
    }
    // 2. 分词 Token 的 BM25 计算
    for (let i = 0; i < parsed.tokens.length; i++) {
      const token = parsed.tokens[i];
      if (parsed.tokens.indexOf(token) !== i) continue;
      if (token.length < 1) continue;

      // 统计在正文中的词频 tf
      const tf = HybridRetrievalEngine.termFrequency(feature, token);

      if (tf > 0) {
        const df = documentFrequencies.get(token) || 0;
        const idf = Math.log(1 + (corpusSize - df + 0.5) / (df + 0.5));
        const normTf = (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * (docLen / avgChunkLen)));
        totalScore += idf * normTf;
        if (matchedTerms.indexOf(token) < 0) {
          matchedTerms.push(token);
        }
      }
    }

    return { score: totalScore, matched: matchedTerms };
  }

  /**
   * 第三层：模糊词法与同义扩展召回 (N-gram + 受控编辑距离 + 同义缩写聚合, PRD FUS-02, FUS-03)
   */
  public static computeFuzzyLexical(
    parsed: ParsedQuery,
    chunk: ContentChunk,
    doc: DocumentEntity,
    feature: ChunkFeature,
    queryGrams: Set<string>
  ): ScoreMatchResult {
    const targetCombined = feature.combined;
    const matched: string[] = [];
    let score = 0.0;

    // 1. 字符 N-Gram 重合与近似编辑距离 (仅对非纯数字片段执行模糊匹配，遵循 PRD 边界要求)
    const n = parsed.detectedLanguage === 'en' ? 3 : 2;
    const targetGrams = n === 3 ? feature.grams3 : feature.grams2;

    if (queryGrams.size > 0 && targetGrams.size > 0) {
      let gramHits = 0.0;
      queryGrams.forEach((qg: string) => {
        // 数字片段不做激进模糊替换
        if (targetGrams.has(qg)) {
          gramHits += 1.0;
          if (matched.indexOf(qg) < 0) matched.push(qg);
        }
      });
      const overlapRatio = gramHits / Math.max(queryGrams.size, 1);
      score += overlapRatio * 4.5;
    }

    // 2. 同一路查询改写先汇总 (FUS-03: 避免同义改写重复投票刷分)
    let expansionHitCount = 0;
    for (let i = 0; i < parsed.expandedTerms.length; i++) {
      const expTerm = parsed.expandedTerms[i];
      if (targetCombined.indexOf(expTerm) >= 0) {
        expansionHitCount++;
        if (matched.indexOf(expTerm) < 0) {
          matched.push(expTerm);
        }
      }
    }
    if (expansionHitCount > 0) {
      // 对数汇总封顶，防止同一概念多同义词重复叠加
      score += (1.8 + Math.log(1.0 + expansionHitCount) * 1.4);
    }

    // 3. 英文单词拼写容错 (针对英文查询词 length >= 5 允许编辑距离 <= 1)
    for (let i = 0; i < parsed.tokens.length; i++) {
      const qt = parsed.tokens[i];
      if (/^[a-z]{5,}$/.test(qt) && targetCombined.indexOf(qt) < 0) {
        const targetWords = targetCombined.split(/[^a-z]+/);
        for (let w = 0; w < targetWords.length; w++) {
          const tw = targetWords[w];
          if (tw.length >= 5 && HybridRetrievalEngine.boundedLevenshtein(qt, tw, 1) <= 1) {
            score += 2.2;
            if (matched.indexOf(tw) < 0) matched.push(tw);
            break;
          }
        }
      }
    }

    return { score: score, matched: matched };
  }

  /**
   * Evidence verification for the selected snippet. A result may only be
   * high-confidence when the snippet itself still carries the rare term,
   * exact date/number or answer-type value that made the passage relevant.
   */
  private static assessConfidence(
    result: HybridSearchResult,
    parsed: ParsedQuery,
    valuePattern: RegExp | null,
    valueKind: ValueKind,
    frequencies: Map<string, number>,
    corpusSize: number,
    semanticAvailable: boolean
  ): ConfidenceAssessment {
    const snippet = (result.snippet || '').toLowerCase();
    const chunk = result.chunk.rawText.toLowerCase();
    const rareLimit = Math.max(1, Math.floor(corpusSize * 0.05));
    const docTitle = result.doc.title.replace(/\.[^.]+$/, '').toLowerCase();
    const titleMatch = parsed.rawQuery.length >= 2 && docTitle.indexOf(parsed.rawQuery.toLowerCase()) >= 0;

    let rareInSnippet = false;
    let rareInChunk = false;
    for (const token of parsed.tokens) {
      if (token.length < 2) continue;
      const df = frequencies.get(token) || 0;
      if (df <= 0 || df > rareLimit) continue;
      if (snippet.indexOf(token) >= 0) rareInSnippet = true;
      if (chunk.indexOf(token) >= 0) rareInChunk = true;
    }
    for (const term of parsed.expandedTerms) {
      if (term.length < 2) continue;
      if (snippet.indexOf(term) >= 0) rareInSnippet = true;
      if (chunk.indexOf(term) >= 0) rareInChunk = true;
    }

    let exactInSnippet = false;
    let exactInChunk = false;
    const snippetCompact = snippet.replace(/\s/g, '');
    const chunkCompact = chunk.replace(/\s/g, '');
    for (const exact of parsed.exactNumbersAndClauses) {
      if (exact.length < 2) continue;
      const needle = exact.toLowerCase().replace(/\s/g, '');
      if (snippetCompact.indexOf(needle) >= 0) exactInSnippet = true;
      if (chunkCompact.indexOf(needle) >= 0) exactInChunk = true;
    }

    // A value is only evidence when it sits in the same sentence/clause as a
    // topic term from the question. "比赛" plus a registration deadline is not
    // an answer to "什么时候比赛".
    const topicSource = parsed.rawQuery.replace(/什么时候|什么时间|何时|几点|几号|多久|多长时间|哪里|哪儿|怎么|怎样|如何|什么|是否|可以|能不能|吗|呢|多少/g, ' ');
    const topicTokens = HybridRetrievalEngine.filterQueryTokens(HybridRetrievalEngine.tokenize(topicSource));
    const topicTerms = topicTokens.concat(parsed.expandedTerms);
    const requiresTopic = valueKind === 'clock' || valueKind === 'duration';
    const clauses = (result.snippet || '').split(/[。！？!?；;\n]/).map((s: string) => s.trim()).filter((s: string) => s.length > 0);
    let valueInSnippet = false;
    if (valuePattern) {
      for (const clause of clauses) {
        if (!valuePattern.test(clause)) continue;
        if (!requiresTopic || topicTerms.length === 0 || topicTerms.some((term: string) => term.length >= 2 && clause.indexOf(term) >= 0)) {
          valueInSnippet = true;
          break;
        }
      }
    }
    let chunkValueValid = false;
    if (valuePattern) {
      const chunkClauses = result.chunk.rawText.split(/[。！？!?；;\n]/).map((s: string) => s.trim()).filter((s: string) => s.length > 0);
      for (const clause of chunkClauses) {
        if (!valuePattern.test(clause)) continue;
        if (!requiresTopic || topicTerms.length === 0 || topicTerms.some((term: string) => term.length >= 2 && clause.indexOf(term) >= 0)) {
          chunkValueValid = true;
          break;
        }
      }
    }
    let snippetEvidence = rareInSnippet || exactInSnippet || valueInSnippet || titleMatch;
    if (!snippetEvidence && parsed.tokens.length === 1 && parsed.tokens[0].length >= 2 && snippet.indexOf(parsed.tokens[0]) >= 0) snippetEvidence = true;
    const chunkEvidence = rareInChunk || exactInChunk || chunkValueValid || titleMatch;
    const lostEvidence = !snippetEvidence && chunkEvidence;
    const missingValue = valuePattern !== null && !valueInSnippet;

    const lexicalStrong = result.bm25Score >= 2.0 || result.fuzzyScore >= 3.0;
    const lexicalAny = result.bm25Score >= 0.25 || result.fuzzyScore >= 1.35;
    const semanticStrong = result.semanticScore >= 6.0;
    const semanticOk = result.semanticScore >= 5.0;
    const strongEvidence = exactInSnippet || valueInSnippet || (rareInSnippet && lexicalAny) || (parsed.tokens.length === 1 && snippet.indexOf(parsed.tokens[0]) >= 0 && lexicalAny);
    const effectiveWeak = result.isWeakMatch && !strongEvidence;
    const reasons: string[] = [];
    if (titleMatch) reasons.push('资料名命中');
    if (exactInSnippet) reasons.push('精确日期/编号');
    if (valueInSnippet) reasons.push('答案类型匹配');
    if (rareInSnippet) reasons.push('稀有词命中');
    if (semanticStrong) reasons.push('语义强支持');
    else if (semanticOk) reasons.push('语义支持');
    if (lexicalStrong) reasons.push('词法支持');
    if (lostEvidence) reasons.push('片段未保留命中证据');
    if (effectiveWeak) reasons.push('弱匹配');
    if (!snippetEvidence && semanticOk) reasons.push('仅语义相近');

    let confidence: SearchConfidence = 'low';
    if (titleMatch) {
      confidence = 'high';
    } else if (missingValue) {
      if (chunkValueValid) {
        confidence = 'medium';
        reasons.push('片段未覆盖答案');
      } else {
        confidence = 'low';
        reasons.push('缺少答案类型证据');
      }
    } else if (lostEvidence) {
      confidence = 'low';
    } else if (!effectiveWeak && snippetEvidence && (
      (semanticAvailable && semanticOk && (lexicalStrong || rareInSnippet || exactInSnippet || valueInSnippet)) ||
      (!semanticAvailable && ((lexicalStrong && (rareInSnippet || exactInSnippet || valueInSnippet)) ||
        ((exactInSnippet || valueInSnippet) && lexicalAny)))
    )) {
      confidence = 'high';
    } else if (!effectiveWeak && (semanticOk || lexicalStrong || snippetEvidence)) {
      confidence = 'medium';
    }
    // A boilerplate introduction can repeat the query words without answering;
    // keep it visible but never call it high-confidence unless it was asked for.
    if (confidence === 'high' && /本说明用于|本文为虚构|仅用于演示|不对应真实|功能演示资料/.test(result.snippet || '') &&
        !/示例|说明|演示/.test(parsed.rawQuery)) {
      confidence = 'medium';
      reasons.push('说明性段落');
    }
    if (confidence === 'low' && reasons.length === 0) reasons.push('缺少可核对证据');
    return { confidence: confidence, reasons: reasons };
  }

  /**
   * Display stage shared by normal hybrid search and the experimental reranker.
   * It applies presentation caps, rebuilds the converged snippet and reassesses
   * evidence confidence on the final order. Input candidates are mutated in
   * place (snippet/confidence), exactly as the normal search path does.
   */
  private static baseDocName(title: string): string {
    let name = (title || '').replace(/\.[A-Za-z0-9]+$/, '').trim();
    name = name.replace(/[（(](?:19|20)\d{2}\s*版?[）)]/g, '').trim();
    name = name.replace(/[（(][^）)]*版[）)]$/, '').trim();
    return name.replace(/(参赛指南|活动通知|赛程手册|运维手册|使用说明|操作手册|用户手册|服务指南|指南|通知|手册|细则|办法|规范|说明)$/, '').trim();
  }

  public static buildDisplayResults(
    candidates: HybridSearchResult[],
    parsed: ParsedQuery,
    context: DisplayContext,
    mode: DisplayMode = 'legacy',
    withAudit: boolean = false
  ): DisplayBuildResult {
    let capped = false;
    const selected: HybridSearchResult[] = [];
    const seenChunks = new Set<string>();
    const displayPerDocument = new Map<string, number>();
    const topRrf = candidates.length ? candidates[0].rrfScore : 0;
    let weakCount = 0;
    for (let i = 0; i < candidates.length; i++) {
      const r = candidates[i];
      if (seenChunks.has(r.chunk.id)) { capped = true; continue; }
      if (mode === 'legacy') {
        if (r.isWeakMatch) {
          if (weakCount >= HybridRetrievalEngine.limits.weakDisplay) { capped = true; continue; }
        }
        if (topRrf > 0 && r.rrfScore < topRrf * 0.25) { capped = true; continue; }
      }
      const docSeen = displayPerDocument.get(r.doc.id) || 0;
      if (docSeen >= HybridRetrievalEngine.limits.displayPerDoc) { capped = true; continue; }
      displayPerDocument.set(r.doc.id, docSeen + 1);
      if (r.isWeakMatch) weakCount++;
      seenChunks.add(r.chunk.id);
      selected.push(r);
      if (selected.length >= HybridRetrievalEngine.limits.display) { capped = true; break; }
    }

    const snippetContext: SnippetQueryContext = {
      tokens: parsed.tokens,
      expandedTerms: parsed.expandedTerms,
      exactTerms: parsed.exactNumbersAndClauses,
      valueKind: context.valueKind,
      frequencies: context.frequencies,
      corpusSize: context.corpusSize
    };
    for (const r of selected) {
      const docTitle = r.doc.title.replace(/\.[^.]+$/, '');
      const keepTitle = parsed.rawQuery.length >= 2 && docTitle.toLowerCase().indexOf(parsed.rawQuery.toLowerCase()) >= 0;
      const snippet = SnippetBuilder.build(r.chunk.rawText, snippetContext, keepTitle ? '' : docTitle, r.chunk.sectionTitle);
      r.snippet = snippet.text;
      r.snippetStart = snippet.start;
      r.snippetEnd = snippet.end;
      r.snippetTerms = snippet.terms;
      if (!r.chunk.sectionTitle) {
        const heading = context.headingTextById.get(r.chunk.id);
        if (heading) r.chunk.sectionTitle = heading;
      }
    }

    for (const r of selected) {
      const assessed = HybridRetrievalEngine.assessConfidence(r, parsed, context.confidencePattern,
        context.valueKind, context.frequencies, context.corpusSize, context.isSemanticReady);
      r.confidence = assessed.confidence;
      r.confidenceReasons = assessed.reasons;
      const labels = context.activeVersionLabels.get(r.doc.logicalDocId) || [];
      const ambiguous = !parsed.explicitVersionFilter && labels.length > 1;
      r.versionAmbiguity = ambiguous;
      r.versionLabels = ambiguous ? labels.join(' / ') : '';
      const baseName = HybridRetrievalEngine.baseDocName(r.doc.title);
      const identityCount = context.activeIdentityCounts.get(baseName) || 1;
      const sameVersionCount = context.activeIdentityVersionCounts.get(baseName + '|' + r.doc.versionLabel) || 1;
      r.identityCount = identityCount;
      r.identityAmbiguity = sameVersionCount > 1;
    }

    if (mode === 'ceRankPreserve') {
      // CE has already ordered the candidate pool. Confidence is a label only:
      // do not move low-confidence items to the tail, do not apply the weak
      // budget or the relative-score floor. Per-doc/global caps remain.
      const result: DisplayBuildResult = { results: selected, truncated: capped || selected.length >= HybridRetrievalEngine.limits.display };
      if (withAudit) result.audit = HybridRetrievalEngine.auditDisplay(candidates, selected, result.results, mode);
      return result;
    }

    // LEGACY: keep the existing low-confidence tail and cap behavior.
    const visible: HybridSearchResult[] = [];
    const lowConfidence: HybridSearchResult[] = [];
    for (const r of selected) {
      if (r.confidence === 'low') {
        if (lowConfidence.length >= HybridRetrievalEngine.limits.lowDisplay) { capped = true; continue; }
        lowConfidence.push(r);
      } else {
        visible.push(r);
      }
    }
    for (const r of lowConfidence) visible.push(r);
    const result: DisplayBuildResult = { results: visible, truncated: capped || visible.length >= HybridRetrievalEngine.limits.display };
    if (withAudit) result.audit = HybridRetrievalEngine.auditDisplay(candidates, selected, result.results, mode);
    return result;
  }

  private static auditDisplay(candidates: HybridSearchResult[], selected: HybridSearchResult[],
    visible: HybridSearchResult[], mode: DisplayMode): DisplayAuditItem[] {
    const selectedIds = new Set<string>();
    for (const r of selected) selectedIds.add(r.chunk.id);
    const visibleRank = new Map<string, number>();
    for (let i = 0; i < visible.length; i++) visibleRank.set(visible[i].chunk.id, i + 1);
    const perDoc = new Map<string, number>();
    const seen = new Set<string>();
    const topRrf = candidates.length ? candidates[0].rrfScore : 0;
    let weakCount = 0;
    let selectedCount = 0;
    const audit: DisplayAuditItem[] = [];
    for (const r of candidates) {
      let reason = '';
      if (selectedIds.has(r.chunk.id)) {
        selectedCount++;
        perDoc.set(r.doc.id, (perDoc.get(r.doc.id) || 0) + 1);
        if (r.isWeakMatch) weakCount++;
        reason = visibleRank.has(r.chunk.id) ? 'kept' : 'low_confidence_tail_cap';
      } else if (seen.has(r.chunk.id)) {
        reason = 'duplicate';
      } else if (selectedCount >= HybridRetrievalEngine.limits.display) {
        reason = 'global_cap';
      } else if (mode === 'legacy' && r.isWeakMatch && weakCount >= HybridRetrievalEngine.limits.weakDisplay) {
        reason = 'weak_budget';
      } else if (mode === 'legacy' && topRrf > 0 && r.rrfScore < topRrf * 0.25) {
        reason = 'relevance_floor';
      } else if ((perDoc.get(r.doc.id) || 0) >= HybridRetrievalEngine.limits.displayPerDoc) {
        reason = 'per_document_cap';
      } else {
        reason = 'not_selected';
      }
      seen.add(r.chunk.id);
      audit.push({
        chunkId: r.chunk.id, docId: r.doc.id, action: reason === 'kept' ? 'kept' : 'dropped',
        reason: reason, finalRank: visibleRank.get(r.chunk.id) || -1,
        confidence: r.confidence, confidenceReasons: r.confidenceReasons, weak: r.isWeakMatch, rrfScore: r.rrfScore
      });
    }
    return audit;
  }

  /**
   * 第四层 & 第五层：联合召回、条件极性核对、去重与 RRF 排名融合 (PRD FUS-01~04, SEA-01~10)
   */
  public static executeHybridSearch(
    rawQuery: string,
    allChunks: ContentChunk[],
    allDocs: DocumentEntity[],
    scopeFolder: string = '全部资料',
    includeHistoricalVersions: boolean = false,
    mode: RetrievalMode = 'hybrid',
    semanticContext?: RetrievalSemanticContext,
    lexicalScores?: Map<string, number>,
    trace?: RetrievalTrace
  ): HybridSearchResponse {
    const parsed = HybridRetrievalEngine.parseQuery(rawQuery);
    const traced = new Map<string, RetrievalCandidateTrace>();
    if (trace) {
      const capacity = Number.isFinite(trace.maxItems) ? Math.max(0, Math.min(16384, Math.floor(trace.maxItems))) : 4096;
      trace.inputCount = allChunks.length; trace.eligibleCount = 0; trace.semanticReady = false; trace.items = [];
      trace.omittedCount = Math.max(0, allChunks.length - capacity);
      for (let ordinal = 0; ordinal < Math.min(allChunks.length, capacity); ordinal++) {
        const item: RetrievalCandidateTrace = { ordinal: ordinal, rawBm25Rank: -1, rawFuzzyRank: -1, rawDenseRank: -1,
          bm25Rank: -1, fuzzyRank: -1, denseRank: -1, fusedRank: -1, candidateRank: -1, displayRank: -1,
          denseOnly: false, reason: parsed.rawQuery.length ? 'missing_document' : 'empty_query' };
        trace.items.push(item); traced.set(allChunks[ordinal].id, item);
      }
    }
    if (parsed.rawQuery.length === 0) {
      return { results: [], parsedQuery: parsed, truncated: false, candidatePool: [] };
    }

    const aiEngine = OnDeviceAIEngine.getInstance();
    const queryVector = semanticContext ? semanticContext.vector : aiEngine.computeEmbeddingSync(parsed.rawQuery);
    const isSemanticReady = queryVector.length > 0 && (semanticContext !== undefined || aiEngine.isSemanticAvailable());
    if (trace) trace.semanticReady = isSemanticReady;

    const docMap = new Map<string, DocumentEntity>();
    for (let i = 0; i < allDocs.length; i++) {
      docMap.set(allDocs[i].id, allDocs[i]);
    }
    // A logical document may have more than one active version. Do not invent
    // an authority from dates or title similarity; annotate the ambiguity.
    const activeVersionLabels = new Map<string, string[]>();
    for (let i = 0; i < allDocs.length; i++) {
      const d = allDocs[i];
      if (!d.isLatestVersion || !['searchable', 'partially_searchable'].includes(d.indexStatus)) continue;
      const labels = activeVersionLabels.get(d.logicalDocId) || [];
      if (!labels.includes(d.versionLabel)) labels.push(d.versionLabel);
      activeVersionLabels.set(d.logicalDocId, labels);
    }
    const activeIdentityCounts = new Map<string, number>();
    const activeIdentityVersionCounts = new Map<string, number>();
    for (let i = 0; i < allDocs.length; i++) {
      const d = allDocs[i];
      if (!d.isLatestVersion || !['searchable', 'partially_searchable'].includes(d.indexStatus)) continue;
      const base = HybridRetrievalEngine.baseDocName(d.title);
      if (base.length >= 2) activeIdentityCounts.set(base, (activeIdentityCounts.get(base) || 0) + 1);
      const baseVersion = base + '|' + d.versionLabel;
      if (base.length >= 2) activeIdentityVersionCounts.set(baseVersion, (activeIdentityVersionCounts.get(baseVersion) || 0) + 1);
    }

    // 1. 显式范围与版本过滤 (SEA-01, SEA-10, FUS-01)
    const eligibleChunks: ContentChunk[] = [];
    for (let i = 0; i < allChunks.length; i++) {
      const ch = allChunks[i];
      const doc = docMap.get(ch.docId);
      if (!doc) continue;
      const item = traced.get(ch.id);

      // 尚未完成任何可搜内容的资料不参与正文结果
      if (!['searchable', 'partially_searchable', 'indexing', 'paused'].includes(doc.indexStatus)) {
        if (item) item.reason = 'index_status'; continue;
      }
      if (ch.indexGenerationId !== doc.indexGenerationId) { if (item) item.reason = 'index_generation'; continue; }

      // 历史版本过滤：除非用户开启“包含历史版本”或查询明确指定了旧版年份
      const filter = parsed.explicitVersionFilter;
      if (filter === 'historical' && doc.versionStatus !== 'historical') { if (item) item.reason = 'version_filter'; continue; }
      if (filter && filter !== 'historical' && !doc.versionLabel.toLowerCase().includes(filter)) { if (item) item.reason = 'version_filter'; continue; }
      if (!filter && !includeHistoricalVersions && !doc.isLatestVersion) { if (item) item.reason = 'historical_filter'; continue; }

      // 文件夹分类范围过滤
      if (scopeFolder !== '全部资料' && scopeFolder !== '中英跨语言') {
        if (doc.folderName !== scopeFolder && !doc.folderName.startsWith(scopeFolder + '/')) {
          if (item) item.reason = 'scope_filter';
          continue;
        }
      }

      // 跨语言专项标签过滤
      if (scopeFolder === '中英跨语言') {
        const isDocEn = ch.language === 'en' || ch.language === 'mixed';
        const isQueryEn = parsed.detectedLanguage === 'en';
        if (!isDocEn && !isQueryEn) {
          if (item) item.reason = 'language_filter';
          continue;
        }
      }

      eligibleChunks.push(ch);
      if (item) item.reason = 'eligible';
    }
    if (trace) trace.eligibleCount = eligibleChunks.length;

    // 2. 一次性建立分块特征、语料词频与语义分数。所有后续排名都复用它们。
    const features: ChunkFeature[] = [];
    const semanticScores: number[] = [];
    const modelVersion = semanticContext ? semanticContext.modelVersion : aiEngine.getCapabilityStatus().modelVersion;
    for (let i = 0; i < eligibleChunks.length; i++) {
      const ch = eligibleChunks[i];
      const doc = docMap.get(ch.docId)!;
      const feature = HybridRetrievalEngine.featureFor(ch, doc);
      features.push(feature);
      let sem = 0.0;
      if (isSemanticReady && ch.embedding && ch.embedding.length > 0 && ch.embeddingModelVersion === modelVersion) {
        if (semanticContext) {
          let dot = 0; let aa = 0; let bb = 0;
          if (queryVector.length === ch.embedding.length) {
            for (let n = 0; n < queryVector.length; n++) { dot += queryVector[n] * ch.embedding[n]; aa += queryVector[n] * queryVector[n]; bb += ch.embedding[n] * ch.embedding[n]; }
          }
          sem = aa && bb ? Math.max(0, Math.min(1, dot / Math.sqrt(aa * bb))) * 10 : 0;
        } else sem = aiEngine.cosineSimilarity(queryVector, ch.embedding) * 10.0;
      }
      semanticScores.push(sem);
    }
    const statistics = HybridRetrievalEngine.corpusStatistics(eligibleChunks, features);
    const frequencies = statistics.frequencies;
    const averageLength = Math.max(1, statistics.totalLength / Math.max(1, eligibleChunks.length));
    const semanticFloor = 5.0;

    const queryGramN = parsed.detectedLanguage === 'en' ? 3 : 2;
    const queryGrams = new Set<string>(HybridRetrievalEngine.extractNGrams(parsed.rawQuery, queryGramN));

    // Value questions need the answer's evidence, not just a shared word.
    const asksDuration = /多久|多长时间|时限|期限|到账|付款|几天|几个工作日|多少天/.test(parsed.rawQuery);
    const asksClock = !asksDuration && /几点|什么时候|何时|时间|开门|开放|开始|集合|签到|截止|提交|提前到|到场|报到/.test(parsed.rawQuery);
    const asksDistance = /多远|距离|路程/.test(parsed.rawQuery);
    const asksQuantity = /几本|多少人|几个人|多少本/.test(parsed.rawQuery);
    const asksPlace = /地点|在哪里|哪儿|哪里|地址|位置|举办地|会场/.test(parsed.rawQuery);
    const clockPattern = /\d{1,2}\s*[:：]\s*\d{2}|[零一二三四五六七八九十两\d]{1,3}\s*点(?:半|\d{1,2}\s*分)?/;
    const durationPattern = /[零一二三四五六七八九十百半两\d]+\s*(?:分钟|小时|个工作日|工作日|天|个月)/;
    const distancePattern = /[零一二三四五六七八九十百两\d]+\s*(?:公里|千米|米)/;
    const quantityPattern = /[零一二三四五六七八九十两\d]+\s*(?:本|名|人|位)/;
    const valuePattern = asksDuration ? durationPattern : asksClock ? clockPattern :
      (asksDistance ? distancePattern : (asksQuantity ? quantityPattern : null));
    const valueKind: ValueKind = asksDuration ? 'duration' : asksClock ? 'clock' :
      asksDistance ? 'distance' : asksQuantity ? 'quantity' : asksPlace ? 'place' : 'none';
    const placePattern = /(?:地点|地址|位于|会场|举办地)[^。；\n]{0,24}(?:楼|室|馆|厅|中心|公园|校区|广场|酒店|报告厅|图书馆)|(?:图书馆|报告厅|会议室|操场|公园|广场|校区)/;
    const temporalPattern = /\d{1,2}\s*[:：]\s*\d{2}|[零一二三四五六七八九十两\d]{1,3}\s*点(?:半|\d{1,2}\s*分)?|\d{4}年\d{1,2}月\d{1,2}日|\d{1,2}月\d{1,2}日/;
    const durationOrTemporal = /[零一二三四五六七八九十百半两\d]+\s*(?:分钟|小时|个工作日|工作日|天|个月)|\d{1,2}\s*[:：]\s*\d{2}|[零一二三四五六七八九十两\d]{1,3}\s*点|\d{4}年\d{1,2}月\d{1,2}日|\d{1,2}月\d{1,2}日/;
    const confidencePattern = asksClock ? temporalPattern : asksDuration ? durationOrTemporal : valuePattern || (asksPlace ? placePattern : null);

    // 3. 计算三路召回得分与关键条件核对
    const candidates: ChannelCandidate[] = [];
    const candidateById = new Map<string, ChannelCandidate>();
    for (let i = 0; i < eligibleChunks.length; i++) {
      const ch = eligibleChunks[i];
      const doc = docMap.get(ch.docId)!;
      const feature = features[i];

      const exactRes = HybridRetrievalEngine.computeExactBM25(parsed, ch, doc, feature, averageLength, eligibleChunks.length, frequencies,
        lexicalScores ? (lexicalScores.get(ch.id) || 0) : undefined);
      const fuzzyRes = HybridRetrievalEngine.computeFuzzyLexical(parsed, ch, doc, feature, queryGrams);
      const semScore = semanticScores[i];

      let conditionBonus = 0.0;
      let conditionConflictPenalty = 0.0;

      // 若用户询问 "是否可以不复核" / "能不能单独作业"，对包含"必须复核"/"严禁单独"的条款予以条件命中加分
      if (parsed.modalityQueryIntent === 'ask_if_exempt') {
        const obligationText = ch.modalityType === 'prohibition' || ch.modalityType === 'obligation' ||
          /应于|应在|请于|须于|必须|应当|严禁|不得|禁止/.test(ch.rawText);
        if (obligationText && (exactRes.score >= 1 || fuzzyRes.score >= 2.2)) {
          conditionBonus += 2.5;
        }
      }

      // 若查询包含明确数字/型号约束，检查段落是否满足或冲突
      if (parsed.exactNumbersAndClauses.length > 0) {
        let matchedAnyExact = false;
        for (let k = 0; k < parsed.exactNumbersAndClauses.length; k++) {
          const numConstraint = parsed.exactNumbersAndClauses[k].toLowerCase();
          if (ch.rawText.toLowerCase().indexOf(numConstraint) >= 0 ||
              ch.clauseNumber.toLowerCase().replace(/\s+/g, '').indexOf(numConstraint) >= 0 ||
              ch.sectionTitle.toLowerCase().replace(/\s+/g, '').indexOf(numConstraint) >= 0) {
            matchedAnyExact = true;
            conditionBonus += 3.0;
          }
        }
        // 如果查询明确指定了条号 (如"第18条") 但该段落是其他条号，降低排名防止泛主题淹没准确条号
        if (!matchedAnyExact && /第\s*\d+\s*条/.test(parsed.rawQuery)) {
          conditionConflictPenalty += 2.0;
        }
      }

      // 合并高亮词与命中通路标签
      const combinedTerms: string[] = [];
      for (let t = 0; t < exactRes.matched.length; t++) {
        if (combinedTerms.indexOf(exactRes.matched[t]) < 0) combinedTerms.push(exactRes.matched[t]);
      }
      for (let t = 0; t < fuzzyRes.matched.length; t++) {
        if (combinedTerms.indexOf(fuzzyRes.matched[t]) < 0) combinedTerms.push(fuzzyRes.matched[t]);
      }

      const isCrossLingual = (parsed.detectedLanguage === 'zh' && (ch.language === 'en' || ch.language === 'mixed')) ||
                             (parsed.detectedLanguage === 'en' && (ch.language === 'zh' || ch.language === 'mixed'));

      const tags: string[] = [];
      if (exactRes.score >= 6.0) tags.push('准确线索');
      if (fuzzyRes.score >= 2.2) tags.push('模糊词法');
      if (semScore >= 3.2) tags.push('端侧语义');
      if (isCrossLingual && semScore >= 2.8) tags.push('中英跨语言');

      const candidate: ChannelCandidate = {
        chunk: ch,
        doc: doc,
        bm25Score: exactRes.score,
        fuzzyScore: fuzzyRes.score,
        semanticScore: semScore,
        conditionBonus: conditionBonus,
        conditionConflictPenalty: conditionConflictPenalty,
        matchedTerms: combinedTerms,
        matchTags: tags,
        isCrossLingual: isCrossLingual,
        isHeading: HybridRetrievalEngine.isHeadingChunk(ch),
        skip: false,
        mergeTargetId: '',
        headingText: ''
      };
      candidates.push(candidate);
      candidateById.set(ch.id, candidate);
    }

    // Raw branch ranks are captured before heading folding changes scores.
    // Existing production branch ranks below describe the post-fold pool.
    if (trace) {
      const rawBm25 = candidates.slice().sort((a: ChannelCandidate, b: ChannelCandidate) => b.bm25Score - a.bm25Score);
      const rawFuzzy = candidates.slice().sort((a: ChannelCandidate, b: ChannelCandidate) => b.fuzzyScore - a.fuzzyScore);
      const rawDense = candidates.slice().sort((a: ChannelCandidate, b: ChannelCandidate) => b.semanticScore - a.semanticScore);
      for (let i = 0; i < candidates.length; i++) {
        const exact = traced.get(rawBm25[i].chunk.id), fuzzy = traced.get(rawFuzzy[i].chunk.id), dense = traced.get(rawDense[i].chunk.id);
        if (exact && rawBm25[i].bm25Score > 0) exact.rawBm25Rank = i + 1;
        if (fuzzy && rawFuzzy[i].fuzzyScore >= 1.1) fuzzy.rawFuzzyRank = i + 1;
        if (dense && rawDense[i].semanticScore >= semanticFloor) dense.rawDenseRank = i + 1;
      }
      for (const c of candidates) {
        const item = traced.get(c.chunk.id);
        if (item) item.denseOnly = c.semanticScore >= semanticFloor && c.bm25Score < 0.25 && c.fuzzyScore < 1.35;
      }
    }

    // A controlled expansion is stronger evidence than an accidental bigram.
    // Reward hits on a synonym of the matched concept, and extra reward when
    // that synonym is rare in this library.
    for (const c of candidates) {
      let lexiconHits = 0;
      let rareHits = 0;
      for (const term of parsed.expandedTerms) {
        if (term.length < 2 || c.chunk.rawText.toLowerCase().indexOf(term) < 0) continue;
        lexiconHits++;
        const df = frequencies.get(term) || 0;
        if (df > 0 && df <= Math.max(1, Math.floor(eligibleChunks.length * 0.05))) rareHits++;
      }
      if (lexiconHits > 0) c.conditionBonus += Math.min(2.4, lexiconHits * 0.9);
      if (rareHits > 0) c.conditionBonus += Math.min(2.4, rareHits * 1.6);
    }

    // Boilerplate introductions ("本说明用于演示…") mention topics without
    // answering them. Do not let them outrank the substantive section.
    if (!/虚构示例|示例资料|版权|声明/.test(parsed.rawQuery)) {
      for (const c of candidates) {
        if (/本说明用于|本文为虚构|仅用于演示|不对应真实|功能演示资料/.test(c.chunk.rawText)) c.conditionConflictPenalty += 2.0;
      }
    }

    // Value evidence: boost chunks containing the requested kind of value,
    // and demote generic chunks of a document that does contain one.
    if (valuePattern) {
      const docsWithValue = new Set<string>();
      for (const c of candidates) {
        if (valuePattern.test(c.chunk.rawText) && (c.bm25Score >= 0.5 || c.fuzzyScore >= 1.35 || c.semanticScore >= semanticFloor)) {
          docsWithValue.add(c.doc.id);
        }
      }
      for (const c of candidates) {
        if (!valuePattern.test(c.chunk.rawText)) {
          if (docsWithValue.has(c.doc.id)) c.conditionConflictPenalty += 5.0;
        } else if (c.bm25Score >= 0.5 || c.fuzzyScore >= 1.35 || c.semanticScore >= semanticFloor) {
          c.conditionBonus += 2.2;
        }
        // "几点" asks for a clock. A duration such as "十个工作日" is a
        // different answer type even when the literal query word appears.
        if (asksClock && durationPattern.test(c.chunk.rawText) && !clockPattern.test(c.chunk.rawText)) {
          c.conditionConflictPenalty += 2.0;
        }
      }
    }

    // Fold a short heading into the section body that follows it. This is the
    // DOCX shape where a title scored highly but carried no answer.
    const orderedByDoc = new Map<string, ContentChunk[]>();
    for (const ch of eligibleChunks) {
      const list = orderedByDoc.get(ch.docId) || [];
      list.push(ch);
      orderedByDoc.set(ch.docId, list);
    }
    const nextChunkId = new Map<string, string>();
    orderedByDoc.forEach((list: ContentChunk[]) => {
      list.sort((a: ContentChunk, b: ContentChunk) => {
        if (a.pageNumber !== b.pageNumber) return a.pageNumber - b.pageNumber;
        const ai = Number(a.id.slice(a.id.lastIndexOf('_') + 1));
        const bi = Number(b.id.slice(b.id.lastIndexOf('_') + 1));
        if (Number.isFinite(ai) && Number.isFinite(bi) && ai !== bi) return ai - bi;
        return 0;
      });
      for (let i = 0; i + 1 < list.length; i++) nextChunkId.set(list[i].id, list[i + 1].id);
    });
    for (const c of candidates) {
      if (!c.isHeading) continue;
      let targetId = nextChunkId.get(c.chunk.id) || '';
      let hops = 0;
      let merged = false;
      while (targetId && hops < 6) {
        const target = candidateById.get(targetId);
        if (!target) break;
        if (!target.isHeading) {
          target.bm25Score += c.bm25Score;
          target.fuzzyScore += c.fuzzyScore * 0.5;
          target.semanticScore = Math.max(target.semanticScore, c.semanticScore * 0.85);
          target.conditionBonus += c.conditionBonus * 0.5;
          for (const term of c.matchedTerms) {
            if (target.matchedTerms.indexOf(term) < 0) target.matchedTerms.push(term);
          }
          if (!target.headingText) target.headingText = c.chunk.rawText.trim();
          merged = true;
          break;
        }
        targetId = nextChunkId.get(targetId) || '';
        hops++;
      }
      if (merged) { c.skip = true; const item = traced.get(c.chunk.id); if (item) item.reason = 'heading_folded'; }
    }
    const rankable = candidates.filter((c: ChannelCandidate) => !c.skip);

    // 4. 计算各独立通路名次 (Rank)
    const exactOrder = rankable.slice().sort((a: ChannelCandidate, b: ChannelCandidate) => b.bm25Score - a.bm25Score);
    const fuzzyOrder = rankable.slice().sort((a: ChannelCandidate, b: ChannelCandidate) => b.fuzzyScore - a.fuzzyScore);
    // BGE cosine is calibrated against unrelated Chinese passages; low similarities
    // do not become semantic candidates merely because a model is ready.
    const semOrder = rankable.slice().sort((a: ChannelCandidate, b: ChannelCandidate) => b.semanticScore - a.semanticScore);

    const exactRankMap = new Map<string, number>();
    const fuzzyRankMap = new Map<string, number>();
    const semRankMap = new Map<string, number>();

    for (let i = 0; i < exactOrder.length; i++) {
      exactRankMap.set(exactOrder[i].chunk.id, exactOrder[i].bm25Score > 0 ? i + 1 : 999);
    }
    for (let i = 0; i < fuzzyOrder.length; i++) {
      fuzzyRankMap.set(fuzzyOrder[i].chunk.id, fuzzyOrder[i].fuzzyScore >= 1.1 ? i + 1 : 999);
    }
    for (let i = 0; i < semOrder.length; i++) {
      semRankMap.set(semOrder[i].chunk.id, semOrder[i].semanticScore >= semanticFloor ? i + 1 : 999);
    }

    // 5. RRF 排名融合与噪音门限过滤 (PRD FUS-03, FUS-04, S10)
    const rrfK = 60.0;
    const rawResults: HybridSearchResult[] = [];
    let capped = false;

    for (let i = 0; i < rankable.length; i++) {
      const c = rankable[i];
      const cid = c.chunk.id;
      const rExact = exactRankMap.get(cid) || 999;
      const rFuzzy = fuzzyRankMap.get(cid) || 999;
      const rSem = semRankMap.get(cid) || 999;
      const item = traced.get(cid);
      if (item) {
        item.bm25Rank = rExact < 900 ? rExact : -1;
        item.fuzzyRank = rFuzzy < 900 ? rFuzzy : -1;
        item.denseRank = rSem < 900 ? rSem : -1;
      }

      const target = (c.chunk.rawText + ' ' + c.doc.title).toLowerCase();
      const coverage = parsed.tokens.filter((token: string) => target.includes(token)).length / Math.max(1, parsed.tokens.length);
      const rareHit = parsed.tokens.some((token: string) => {
        const df = frequencies.get(token) || 0;
        return df > 0 && df <= Math.max(1, Math.floor(eligibleChunks.length * 0.05)) && target.includes(token);
      });
      const protectedExact = parsed.exactNumbersAndClauses.length > 0 && c.bm25Score >= 7.5;
      // A generic shared word (e.g. "参加") cannot stand in for the whole topic.
      // A rare lexical hit or a controlled expansion is topic evidence too, but
      // one accidental bigram inside a long question is not enough.
      const shortQueryRareHit = parsed.tokens.length <= 4 && rareHit;
      const coverageOk = coverage >= 0.5 || shortQueryRareHit || (rareHit && coverage >= 0.34) ||
        c.fuzzyScore >= 2.5 || c.semanticScore >= semanticFloor;
      if (parsed.tokens.length >= 3 && !coverageOk && !protectedExact) { if (item) item.reason = 'topic_coverage'; continue; }

      // 根据评测对照模式过滤通路 (FUS-04)
      if (mode === 'fuzzy_only') {
        if (c.bm25Score < 0.25 && c.fuzzyScore < 1.35) { if (item) item.reason = 'lexical_floor'; continue; }
      } else if (mode === 'semantic_only') {
        if (c.semanticScore < semanticFloor) { if (item) item.reason = 'semantic_floor'; continue; }
      } else {
        // 默认混合模式：严格过滤无意义噪音 (AC04-A: 无相关原文时返回空列表)
        if (c.bm25Score < 0.25 && c.fuzzyScore < 1.35 && c.semanticScore < semanticFloor) {
          if (item) item.reason = 'all_branch_floors';
          continue;
        }
      }

      let rrf = 0.0;
      let combinedScore = 0.0;

      if (mode === 'fuzzy_only') {
        rrf = (1.0 / (rrfK + rExact)) + (1.2 / (rrfK + rFuzzy));
        combinedScore = c.bm25Score * 0.5 + c.fuzzyScore * 1.8 + c.conditionBonus - c.conditionConflictPenalty;
      } else if (mode === 'semantic_only') {
        rrf = 1.5 / (rrfK + rSem);
        combinedScore = c.semanticScore * 1.5 + c.conditionBonus - c.conditionConflictPenalty;
      } else {
        // 混合 RRF 融合：兼顾准确条号、模糊纠错与端侧跨语言语义
        const wExact = c.bm25Score >= 2.5 ? 1.7 : c.bm25Score >= 1.0 ? 1.3 : 1.1;
        const wFuzzy = 1.0;
        const wSem = isSemanticReady ? 1.2 : 0.0;

        rrf = (rExact < 900 ? wExact / (rrfK + rExact) : 0.0) +
              (rFuzzy < 900 ? wFuzzy / (rrfK + rFuzzy) : 0.0) +
              (rSem < 900 ? wSem / (rrfK + rSem) : 0.0) +
              (c.conditionBonus * 0.006) -
              (c.conditionConflictPenalty * 0.006);

        combinedScore = c.bm25Score * 0.45 + c.fuzzyScore * 1.1 + c.semanticScore * 0.95 +
                        c.conditionBonus - c.conditionConflictPenalty;
      }

      // 判定是否为弱匹配 (PRD SEA-09, UXS-03)
      const isWeak = (c.bm25Score < 1.2 && c.fuzzyScore < 2.2 && c.semanticScore < 5.5) ||
                     (c.isCrossLingual && c.bm25Score < 1.0 && c.semanticScore < 6.0);

      let weakReason = '';
      if (isWeak) {
        if (c.isCrossLingual) {
          weakReason = '跨语言语义召回 · 原文为外文技术记录';
        } else {
          weakReason = '语义主题相近 · 字面重合较弱';
        }
      }

      rawResults.push({
        id: cid,
        chunk: c.chunk,
        doc: c.doc,
        finalScore: combinedScore,
        rrfScore: rrf,
        bm25Score: c.bm25Score,
        fuzzyScore: c.fuzzyScore,
        semanticScore: c.semanticScore,
        bm25Rank: rExact,
        fuzzyRank: rFuzzy,
        semanticRank: rSem,
        conditionCoverageScore: c.conditionBonus,
        isWeakMatch: isWeak,
        weakReason: weakReason,
        isCrossLingual: c.isCrossLingual,
        matchTags: c.matchTags,
        highlightTerms: c.matchedTerms,
        confidence: 'low',
        confidenceReasons: [],
        userFeedback: 'none'
      });
    }

    // 6. 排序：经过校准的高相关结果排前，弱匹配排后 (UXS-03)
    rawResults.sort((a: HybridSearchResult, b: HybridSearchResult) => {
      if (a.isWeakMatch !== b.isWeakMatch) {
        return a.isWeakMatch ? 1 : -1;
      }
      if (Math.abs(b.rrfScore - a.rrfScore) > 0.0008) {
        return b.rrfScore - a.rrfScore;
      }
      return b.finalScore - a.finalScore;
    });

    // 7. Candidate stage: keep a broad, deduplicated pool. Display caps and the
    // relevance floor are deliberately NOT applied here: a correct third page in
    // the same document must survive long enough for reranking.
    const candidateResults: HybridSearchResult[] = [];
    const candidateTextsByPage = new Map<string, string[]>();
    const candidatePerDocument = new Map<string, number>();
    if (trace) for (let i = 0; i < rawResults.length; i++) {
      const item = traced.get(rawResults[i].chunk.id);
      if (item) { item.fusedRank = i + 1; item.reason = 'candidate_global_cap'; }
    }
    for (let i = 0; i < rawResults.length; i++) {
      const r = rawResults[i];
      const item = traced.get(r.chunk.id);
      const docSeen = candidatePerDocument.get(r.doc.id) || 0;
      if (docSeen >= HybridRetrievalEngine.limits.candidatesPerDoc) { capped = true; if (item) item.reason = 'candidate_document_cap'; continue; }
      const key = r.doc.id + '|' + r.chunk.pageNumber;
      const texts = candidateTextsByPage.get(key) || [];
      const b = r.chunk.rawText.replace(/\s/g, '');
      let duplicate = false;
      for (const a of texts) {
        if (a === b || (Math.min(a.length, b.length) > 30 && (a.includes(b) || b.includes(a)))) { duplicate = true; break; }
      }
      if (duplicate) { if (item) item.reason = 'candidate_duplicate'; continue; }
      texts.push(b);
      candidateTextsByPage.set(key, texts);
      candidatePerDocument.set(r.doc.id, docSeen + 1);
      candidateResults.push(r);
      if (item) { item.candidateRank = candidateResults.length; item.reason = 'candidate'; }
      if (candidateResults.length >= HybridRetrievalEngine.limits.candidates) { capped = true; break; }
    }

    // 8. Display stage: shared with the experimental reranker so that a new
    // candidate order gets the same per-doc/global caps, snippets and evidence labels.
    const headingTextById = new Map<string, string>();
    candidateById.forEach((c: ChannelCandidate, id: string) => {
      if (c.headingText) headingTextById.set(id, c.headingText);
    });
    const displayContext: DisplayContext = {
      frequencies: frequencies,
      corpusSize: eligibleChunks.length,
      isSemanticReady: isSemanticReady,
      valueKind: valueKind,
      confidencePattern: confidencePattern,
      headingTextById: headingTextById,
      activeVersionLabels: activeVersionLabels,
      activeIdentityCounts: activeIdentityCounts,
      activeIdentityVersionCounts: activeIdentityVersionCounts
    };
    const displayed = HybridRetrievalEngine.buildDisplayResults(candidateResults, parsed, displayContext, 'legacy', trace !== undefined);
    if (trace && displayed.audit) for (const row of displayed.audit) {
      const item = traced.get(row.chunkId);
      if (item) { item.displayRank = row.finalRank; item.reason = row.action === 'kept' ? 'displayed' : 'display_' + row.reason; }
    }
    return {
      results: displayed.results,
      parsedQuery: parsed,
      truncated: capped || displayed.truncated,
      candidatePool: candidateResults,
      displayContext: displayContext
    };
  }
}
