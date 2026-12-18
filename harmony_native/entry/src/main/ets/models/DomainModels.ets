// DomainModels.ets - 鸿蒙本地模糊语义搜索「Local Search」核心领域模型
// 严格遵循 PRD v0.1 第 02、08、09、10、11、12、13、14、15、17、19 节定义

export type DocFormat = 'pdf_text' | 'pdf_scanned' | 'pdf_hybrid' | 'docx' | 'doc' | 'xlsx' | 'pptx' | 'ppt' | 'image';
export type SaveMode = 'independent' | 'linked';
export type AccessibilityStatus = 'accessible' | 'temporarily_unreachable' | 'revoked';
export type DocIndexStatus = 'waiting' | 'indexing' | 'partially_searchable' | 'searchable' | 'paused' | 'needs_action';
export type VersionStatus = 'active' | 'historical' | 'pending_decision';
export type LanguageCode = 'zh' | 'en' | 'mixed';
export type ChunkSourceType = 'text_layer' | 'ocr' | 'docx_struct' | 'doc_struct' | 'table_cell' | 'pptx_struct' | 'ppt_struct';
export type MarkType = 'file_favorite' | 'snippet_favorite' | 'highlight' | 'annotation' | 'personal_note';
export type AnchorStatus = 'valid' | 'needs_relocation' | 'source_removed_excerpt';
export type TaskStage = 'validating' | 'converting' | 'extracting_ocr' | 'chunking' | 'embedding' | 'committing' | 'completed' | 'paused' | 'failed';
export type TaskErrorType = 'none' | 'password_required' | 'corrupted' | 'unsupported_format' | 'blurry_ocr' | 'storage_full' | 'permission_denied';
export type RetrievalMode = 'hybrid' | 'fuzzy_only' | 'semantic_only';
export type SearchConfidence = 'high' | 'medium' | 'low';
export type AIReadinessState = 'ready' | 'needs_preparation' | 'temporarily_unavailable' | 'unsupported';
export type ThemeColorMode = 'system' | 'light' | 'dark';

/**
 * 逻辑资料与版本实体 (PRD 09, 14, 15)
 */
export interface DocumentEntity {
  persistedAccess?: boolean;
  id: string;                     // 版本唯一ID (versionId)
  logicalDocId: string;           // 逻辑资料链ID (同一资料不同版本共享)
  title: string;                  // 文件名称
  format: DocFormat;              // 文件格式类型
  folderId: string;               // 所属分类文件夹ID
  folderName: string;             // 所属分类名称
  saveMode: SaveMode;             // 独立保存 | 关联原文件
  sourceUri: string;              // 外部源URI
  sandboxPath: string;            // 应用沙箱内路径
  fileSizeBytes: number;          // 字节大小
  fileSizeFormatted: string;      // 格式化大小 (如 "856 MB")
  sha256Fingerprint: string;      // 内容指纹 (用于去重与重新关联校验 STO-02, LIB-04)
  importTime: number;             // 导入时间戳
  updateTimeFormatted: string;    // 展示用时间 (如 "刚刚加入", "昨日更新")
  versionLabel: string;           // 版本号 (如 "v2.0", "2024版")
  isLatestVersion: boolean;       // 是否为当前默认检索的新版
  versionStatus: VersionStatus;   // 版本状态
  accessibilityStatus: AccessibilityStatus; // 原件可访问状态 (STO-01: 与索引状态分开维护)
  indexStatus: DocIndexStatus;    // 索引整理状态 (IDX-02)
  statusNote: string;             // 状态补充说明 (如 "第14页文字模糊待核对", "原文件暂时无法访问")
  totalPages: number;             // 总页数/章节数
  indexedPages: number;           // 已完成索引页数
  failedPages: number[];          // 失败或模糊页码列表
  isEncrypted: boolean;           // 是否加密
  isFavorite: boolean;            // 整份资料是否收藏
  indexGenerationId: string;      // 所属索引代次ID
  lastIndexedTime: string;        // 最后整理时间 (供快照核对 RES-02)
}

/**
 * 原文段落与位置锚点实体 (PRD 08, 12, 13, 15)
 */
export interface ContentChunk {
  passageVersion?: string;
  id: string;                     // 段落唯一ID
  docId: string;                  // 关联文档版本ID
  logicalDocId: string;           // 逻辑资料ID
  docTitle: string;               // 文档标题
  folderId: string;               // 文件夹ID
  folderName: string;             // 文件夹名称
  versionLabel: string;           // 版本标识
  pageNumber: number;             // 物理页序
  printedPageLabel: string;       // 印刷页码或转换副本页码标识 (READ-03)
  sectionTitle: string;           // 章节标题 (如 "3.2 启动与恢复")
  clauseNumber: string;           // 精确条号/编号 (如 "第 18 条", "3.2", "4.1")
  rawText: string;                // 真实连续原文 (严禁篡改或拼凑生成)
  normalizedText: string;         // 规范化检索文本
  tableSummary: string;           // 若含表格，保存行列结构化描述 (IMP-04)
  language: LanguageCode;         // 语言标签 ('zh' | 'en' | 'mixed')
  sourceType: ChunkSourceType;    // 解析来源 ('text_layer' | 'ocr' | 'docx_struct' | 'table_cell')
  ocrConfidence: number;          // OCR 识别置信度 (0.0 ~ 1.0)
  bboxRatio: number[];            // 页面内区域归一化坐标 [x, y, w, h] 用于扫描件原图定位高亮
  prevContext: string;            // 前文邻近句 (用于跨页句与批注锚点恢复 NOTE-01)
  nextContext: string;            // 后文邻近句
  modalityType: string;           // 规范语义极性 ('prohibition'不得/严禁 | 'obligation'必须/应 | 'permission'可/允许 | 'neutral')
  keyEntities: string[];          // 关键年份、型号、数量与单位 (如 ["2024", "3分钟", "三年", "KYN28A-12"])
  embedding: number[];
  embeddingModelVersion?: string;            // 端侧语义向量
  indexGenerationId: string;      // 索引代次
}

/**
 * 索引代次实体 (PRD 10 IDX-05, 15)
 */
export interface IndexGeneration {
  generationId: string;
  modelName: string;
  modelVersion: string;
  chunkRuleVersion: string;
  vectorDimension: number;
  totalDocs: number;
  totalChunks: number;
  isCurrentActive: boolean;
  createdAt: string;
}

/**
 * 用户标记实体：覆盖文件收藏、片段收藏、高亮、文字批注、个人笔记 (PRD 13 NOTE-01~03)
 */
export interface UserMark {
  pageBoxes?: number[][];
  sourceText?: string;
  selectionStart?: number;
  id: string;
  type: MarkType;
  docId: string;
  logicalDocId: string;
  docTitle: string;
  versionLabel: string;
  chunkId: string;
  pageNumber: number;
  sectionTitle: string;
  selectedText: string;           // 摘录原文
  prefixContext: string;          // 前置锚点上下文
  suffixContext: string;          // 后置锚点上下文
  color: string;                  // 高亮/批注颜色
  noteTitle: string;              // 个人笔记标题
  userComment: string;            // 批注或个人笔记正文
  anchorStatus: AnchorStatus;     // 'valid' | 'needs_relocation' | 'source_removed_excerpt'
  createdAt: string;
  updatedAt: string;
}

/**
 * 可恢复整理任务实体 (PRD 10 IDX-01~06)
 */
export interface IndexingTask {
  id: string;
  docId: string;
  docTitle: string;
  folderName: string;
  saveMode: SaveMode;
  stage: TaskStage;
  stageDescription: string;
  completedPages: number;
  totalPages: number;
  progressPercent: number;
  checkpointStageIndex: number;   // 0:校验, 1:转换, 2:提取/OCR, 3:分段, 4:端侧编码, 5:提交
  errorType: TaskErrorType;
  errorMessage: string;
  isPaused: boolean;
  updatedAt: string;
  // Current-version imports may resume after system background suspension.
  // Explicit user pauses clear this flag; old snapshots default to manual retry.
  autoResume?: boolean;
  completedSegments?: number;
  totalSegments?: number;
}

/**
 * 查询解析与条件识别结构 (PRD 02 FUS-01, 11 SEA-02, SEA-06)
 */
export interface ParsedQuery {
  rawQuery: string;
  normalizedQuery: string;
  tokens: string[];
  exactNumbersAndClauses: string[]; // 如 ["18", "3.2", "2024", "24小时"]
  explicitVersionFilter: string;    // 如 "2024" 或 "旧版"
  modalityQueryIntent: string;      // 'ask_if_exempt' (如"是否可以不复核") | 'prohibition' | 'obligation' | 'general'
  expandedTerms: string[];          // 经同义词/缩写/拼音扩展的候选词
  detectedLanguage: LanguageCode;
  hasTyposCorrected: boolean;
  suggestedCorrections: string[];   // 轻量候选词提示 (UXS-01: 不自动覆盖原输入)
}

/**
 * 联合检索结果项 (PRD 02, 11, 12)
 */
export interface HybridSearchResult {
  id: string;
  chunk: ContentChunk;
  doc: DocumentEntity;
  finalScore: number;
  rrfScore: number;
  bm25Score: number;
  fuzzyScore: number;
  semanticScore: number;
  bm25Rank: number;
  fuzzyRank: number;
  semanticRank: number;
  conditionCoverageScore: number;
  isWeakMatch: boolean;             // 是否为弱匹配 (SEA-09: "可能相关 · 匹配较弱")
  weakReason: string;               // 弱匹配说明
  isCrossLingual: boolean;          // 是否为跨语言召回命中
  matchTags: string[];              // 命中通路标签 (如 ["准确条号", "端侧语义", "跨语言对齐", "模糊纠错"])
  highlightTerms: string[];         // 可核对的高亮词表
  snippet?: string;                 // 收敛后的答案片段（原文连续子串）
  snippetStart?: number;            // 片段在 chunk.rawText 中的起点
  snippetEnd?: number;              // 片段在 chunk.rawText 中的终点
  snippetTerms?: string[];          // 片段内实际出现的查询/扩展词
  confidence: SearchConfidence;     // 证据复核后的置信度（高/中/低）
  confidenceReasons: string[];      // 可解释的置信理由
  textReviewScore?: number;         // RocketQA 交叉编码器对 query+片段的相关性分数（辅助）
  textReviewState?: string;         // 'passed' | 'weak'（低分只标注，不隐藏、不降级）
  experimentCeScore?: number;       // 实验重排的裸查询 CE 分数（不用于正式搜索）
  experimentRankBefore?: number;    // 重排前在候选池中的位置（0-based）
  experimentRankAfter?: number;     // 重排后在 Top28 中的位置（0-based）
  versionAmbiguity?: boolean;       // 同一 logicalDocId 存在多个有效版本，且查询未指定版本
  versionLabels?: string;           // 参与歧义的有效版本号，如 "2028 / 2029"
  identityAmbiguity?: boolean;      // 同名资料存在多个不同 logicalDocId
  identityCount?: number;           // 同名有效资料数量
  userFeedback: string;             // 'none' | 'helpful' | 'irrelevant' (UXS-06)
  localRankBefore?: number;
  localRankAfter?: number;
}

/**
 * 文件夹分类实体 (PRD 05 LIB-01, 09 LIB-03)
 */
export interface FolderCategory {
  id: string;
  name: string;
  parentId: string;
  colorHex: string;
  tintBgHex: string;
  docCount: number;
  sizeBytes: number;
  sizeFormatted: string;
  updateTimeFormatted: string;
}

/**
 * 搜索历史实体 (PRD 05 HOM-02, 12 RES-03, 17 PRI-04)
 */
export interface SearchHistoryRecord {
  id: string;
  query: string;
  scopeFolder: string;
  includeHistoryVersions: boolean;
  timeFormatted: string;
  timestamp: number;
}

export interface ReadingHistoryRecord {
  docId: string;
  chunkId: string;
  pageNumber: number;
  timestamp: number;
}

/**
 * 端侧 AI 准备与运行状态 (PRD 15, 16, 17)
 */
export interface DeviceAICapabilityStatus {
  readiness: AIReadinessState;
  engineTitle: string;
  modelVersion: string;
  isNativeEmbeddingReady: boolean;
  isNativeNlpReady: boolean;
  isNativeOcrReady: boolean;
  isOfflineVerified: boolean;
  lastDiagnosticNote: string;
}

/**
 * 检索质量评测单项用例与对照报告 (PRD 02 FUS-04, 03 UXS-05, 19)
 */
export interface BenchmarkCase {
  id: string;
  category: string;                 // 6大类评测任务
  query: string;
  expectedDocId: string;
  expectedChunkId: string;
  description: string;
}

export interface BenchmarkCaseResult {
  caseItem: BenchmarkCase;
  fuzzyTop1Hit: boolean;
  fuzzyTop5Hit: boolean;
  semanticTop1Hit: boolean;
  semanticTop5Hit: boolean;
  hybridTop1Hit: boolean;
  hybridTop5Hit: boolean;
  hybridRank: number;
  latencyMs: number;
}

export interface BenchmarkSummaryReport {
  semanticAvailable: boolean;
  deviceModel: string;
  systemVersion: string;
  sdkApiVersion: number;
  modelVersion: string;
  totalCases: number;
  fuzzyTop5Rate: number;
  semanticTop5Rate: number;
  hybridTop5Rate: number;
  hybridTop1Rate: number;
  zhToEnHitRate: number;
  enToZhHitRate: number;
  unanswerableSafeRate: number;     // 无答案不误报率
  avgLatencyMs: number;
  p95LatencyMs: number;
  caseResults: BenchmarkCaseResult[];
  executedAt: string;
}
