import { deviceInfo } from '@kit.BasicServicesKit';
import { window } from '@kit.ArkUI';
import { HdsTabs, HdsTabsController, hdsMaterial } from '@kit.UIDesignKit';
import { DocumentProcessingService } from '../services/DocumentProcessingService';
import { common } from '@kit.AbilityKit';
import { image } from '@kit.ImageKit';
import { fileIo as fs } from '@kit.CoreFileKit';
import { DocumentScanner, DocumentScannerConfig, DocType, SaveOption } from '@kit.VisionKit';

import { pdfService } from '@kit.PDFKit';
// Index.ets - 鸿蒙本地模糊语义搜索「Local Search」主应用页面
// PRD v0.1 主界面；真实完成情况与真机门槛见 PRD_STATUS.md。
import {
  AIReadinessState,
  ContentChunk,
  DeviceAICapabilityStatus,
  DocFormat,
  DocumentEntity,
  FolderCategory,
  HybridSearchResult,
  IndexingTask,
  MarkType,
  ParsedQuery,
  RetrievalMode,
  SaveMode,
  SearchHistoryRecord,
  ReadingHistoryRecord,
  UserMark
} from '../models/DomainModels';
import { AppIcon, FolderGraphic } from '../components/VectorIcons';
import { DocxOriginalView } from '../components/DocxOriginalView';
import { LegacyWordPreview } from '../components/LegacyWordPreview';
import { OfficeOriginalView } from '../components/OfficeOriginalView';
import { OfficeDocumentReader } from '../components/OfficeDocumentReader';
import { OriginalDocumentReader } from '../components/OriginalDocumentReader';
import { NativeTextRange } from '../components/NativePdfReader';
import { SearchLoadingBar } from '../components/SearchLoadingBar';
import { AnswerGroupCard, AnswerGroupResult, AnswerGroup, AnswerItem, createAnswerGroupMockResult } from '../components/AnswerGroupCard';
import { CorpusPackageImporter, CorpusPackageImportResult } from '../services/CorpusPackageImporter';
import { CorpusPackageRecord, PublishedOriginalRef } from '../services/CorpusPackageRegistry';
import { OfflineSearchService } from '../services/OfflineSearchService';
import { Sag2AnswerHooks, Sag2RetrievalFlow } from '../services/Sag2RetrievalFlow';
import { SqliteClauseStore } from '../services/SqliteClauseStore';
import { MarkOverlayService, SavedMarkBox } from '../services/MarkOverlayService';
import { OnDeviceAIEngine } from '../services/OnDeviceAIEngine';
import { HybridRetrievalEngine, HybridSearchResponse } from '../services/HybridRetrievalEngine';
import { LocalRepositoryService } from '../services/LocalRepositoryService';
import { LibraryDocumentSource } from '../services/LibraryDocumentSource';
import { ParallelTextReviewer } from '../services/ParallelTextReviewer';
import { LegalConsentStore } from '../services/LegalConsentStore';
import { NativeOfficePreview } from '../services/NativeOfficePreview';
import { IncrementalRetrieval } from '../services/IncrementalRetrieval';
import { DraftPrediction } from '../services/IncrementalDraftIndex';
import { SearchInputPolicy } from '../services/SearchInputPolicy';
import { SearchSession, SearchProgress } from '../services/SearchSession';
import { SearchUiProbe, SearchFrameProbe } from '../services/SearchUiProbe';
import { searchNow } from '../services/SearchClock';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { util } from '@kit.ArkTS';
import { ExperimentalRerankService, RerankOutcome } from '../services/ExperimentalRerankService';
import { SearchExperimentConfig } from '../services/SearchExperimentConfig';
import { LocalSearchMemory } from '../services/LocalSearchMemory';
import { SearchMemoryKey } from '../services/SearchMemoryCore';
import { SnippetSegment, chooseHighlightTerms, splitTextByTerms } from '../services/SnippetHighlighter';
import { DocumentImportStatusView, resolveDocumentImportStatus } from '../services/DocumentImportStatus';
import { PcBridgeCandidate, PcBridgeTopK } from '../models/PcBridgeModels';
import { LocalClauseController, LocalClauseHealth } from '../services/LocalClauseController';

interface AnswerOriginalTarget {
  path: string;
  page: number;
  pageCount: number;
  text: string;
  boxes: number[][];
}

@Entry
@Component
struct Index {
  private consentStore: LegalConsentStore = new LegalConsentStore();
  @State consentAccepted: boolean = false;
  @State noticeTitle: string = '开源与第三方声明';
  private noticeBack: string = 'about';
  private repo: LocalRepositoryService = LocalRepositoryService.getInstance();
  private librarySource: LibraryDocumentSource = new LibraryDocumentSource();
  private aiEngine: OnDeviceAIEngine = OnDeviceAIEngine.getInstance();
  private textReviewer: ParallelTextReviewer = new ParallelTextReviewer(LocalSearchMemory.getInstance(), 4, true, true);
  private reviewPreloadTimer: number = -1;
  private reviewPreloadBlocked: boolean = false;
  private backgroundRetrieval: IncrementalRetrieval = new IncrementalRetrieval();
  private draftTimer: number = -1;
  private inputRevision: number = 0;
  private inputAt: number = 0;
  private inputInterval: number = 350;
  private inputCore: string = '';
  private inputComposing: boolean = false;
  private computationKey: string = '';
  private displayedKey: string = '';
  private displayedQuery: string = '';
  private displayedScope: string = '全部资料';
  private displayedHistorical: boolean = false;
  @State inputDraftPending: boolean = false;
  @State draftMatchCount: number = 0;
  private searchMemory: LocalSearchMemory = LocalSearchMemory.getInstance();
  @State resultCacheEnabled: boolean = true;
  @State localLearningEnabled: boolean = true;
  @State learningRecordCount: number = 0;
  private activeSearch: SearchSession | null = null;
  private searchUiProbe: SearchUiProbe = new SearchUiProbe();
  private corpusImporter: CorpusPackageImporter | null = null;
  private offlineSearch: OfflineSearchService | null = null;
  private answerStore: SqliteClauseStore | null = null;
  private answerFlow: Sag2RetrievalFlow | null = null;
  private answerFlowGeneration: number = 0;
  private submittedAt: number = 0;
  private searchSnapshot: string = '';
  private reviewRequest: number = 0;
  // V3.1 safety downgrade: old evidence rules can mark an attribute-mismatched
  // passage as high confidence. Keep raw confidence in the result for diagnostics,
  // but do not present it as a verified fact until rejection is calibrated.
  private readonly confidenceSafetyMode: boolean = true;
  private searchListScroller: Scroller = new Scroller();
  private readonly pcMode: boolean = true;
  private pcController: LocalClauseController = new LocalClauseController();
  private pcPageAlive: boolean = true;
  private pcPageRevision: number = 0;
  private readonly pcConstantNotice: string = '手机本地检索 · 不连接电脑或云端';
  @State pcTopK: PcBridgeTopK = 4;
  @State pcCandidates: PcBridgeCandidate[] = [];
  @State pcHealth: LocalClauseHealth | null = null;
  @State pcStatus: string = 'idle';
  @State pcBusy: boolean = false;
  @State pcNotice: string = '';
  @State pcErrorCode: string = '';
  @State pcErrorText: string = '';
  @State pcHasSearched: boolean = false;
  @State pcActiveCandidate: PcBridgeCandidate | null = null;
  // LS v2 答案组（Phase 1）：真实整合产物接入前先用 MOCK 夹具驱动 UI 自检。
  @State answerResult: AnswerGroupResult | null = null;
  @State answerScenario: string = 'none';
  @State answerActiveItem: AnswerItem | null = null;
  @State answerHighlightSourceId: string = '';
  @State answerSingleCandidate: PcBridgeCandidate | null = null;
  @State answerFlowNotice: string = '';
  @State answerOriginMode: boolean = false;
  @State answerOriginTitle: string = '';
  @State answerOriginPageCount: number = 1;
  @State answerOriginFormat: string = '';
  @State readerMatchState: string = '';
  @State publishedPackages: CorpusPackageRecord[] = [];
  @State activePackageId: string = '';
  @State packageImportNotice: string = '';
  @State packageImportBusy: boolean = false;

  // 一级底部 Tab 导航状态 (0: 首页, 1: 资料库, 2: 设置)
  @State currentTab: number = 0;
  @StorageLink('safeTopInset') safeTopInset: number = 0;
  @StorageLink('safeBottomInset') safeBottomInset: number = 0;
  @State @Watch('refreshLibrarySource') selectedLibraryFolder: string = '';

  // 二级独立页面栈状态 ('none' | 'search' | 'reader' | 'marks_center' | 'tasks_center' | 'doc_detail' | 'benchmark')
  @State @Watch('onSearchPageChanged') activeSubPage: string = 'none';
  @State noticePages: string[] = ['正在读取声明…'];
  @State noticePage: number = 0;
  @StorageLink('hcsForeground') @Watch('onSearchForegroundChanged') hcsForeground: boolean = true;
  @StorageLink('hcsMemoryPressure') @Watch('onReviewMemoryPressure') hcsMemoryPressure: number = 0;
  @State previousSubPage: string = 'none';

  // 外观与交互状态 (SET-01)
  @State isDarkMode: boolean = false;
  @StorageLink('systemDarkMode') @Watch('onSystemThemeChanged') systemDarkMode: boolean = false;
  @State viewportHeight: number = 800;
  private tabsController: HdsTabsController = new HdsTabsController();

  // 响应式业务数据副本
  @State folders: FolderCategory[] = [];
  @State documents: DocumentEntity[] = [];
  @State searchHistory: SearchHistoryRecord[] = [];
  @State readingHistory: ReadingHistoryRecord[] = [];
  @State userMarks: UserMark[] = [];
  @State indexingTasks: IndexingTask[] = [];
  @State aiStatus: DeviceAICapabilityStatus = this.aiEngine.getCapabilityStatus();
  @State isAIStarting: boolean = true;
  @State showSearchSetup: boolean = false;
  @State searchSetupError: string = '';

  // 首页与资料库交互状态
  @State isManagingHistory: boolean = false;
  @State showTaskBannerExpanded: boolean = false;

  // 搜索页状态 (UXS-01 ~ UXS-06, SEA-01 ~ SEA-10)
  @State searchQuery: string = '';
  @State selectedScope: string = '全部资料';
  @State includeHistorical: boolean = false;
  @State retrievalMode: RetrievalMode = 'hybrid';
  @State searchResults: HybridSearchResult[] = [];
  @State parsedQueryInfo: ParsedQuery | null = null;
  @State hasSearchedOnce: boolean = false;
  @State isSearching: boolean = false;
  @State searchStageLabel: string = '';
  @State searchCompletedPairs: number = 0;
  @State searchTotalPairs: number = 0;
  @State searchNotice: string = '';
  @State isRefining: boolean = false;
  @State searchTruncated: boolean = false;
  @State showLowConfidence: boolean = false;
  @State storageUsedLabel: string = '0 B';
  @State readerSnippet: string = '';
  @State readerHighlightTerms: string[] = [];
  @State showReaderFullChunk: boolean = false;

  // 阅读页状态 (READ-01 ~ READ-03, NOTE-01 ~ NOTE-03)
  @State activeChunk: ContentChunk | null = null;
  @State activeDoc: DocumentEntity | null = null;
  @State docChunksInReader: ContentChunk[] = [];
  @State inDocSearchKeyword: string = '';
  @State showOriginalScanImage: boolean = false;
  private scannerConfig: DocumentScannerConfig = { supportType: [DocType.DOC], maxShotCount: 50, saveOptions: [SaveOption.PDF], isShareable: false };
  @State docxTextView: boolean = false;
  @State docxPath: string = '';
  @State docxError: string = '';
  @State nativeOfficeOpening: boolean = false;
  @State officePage: number = 1;
  @State officePageCount: number = 1;
  @State officeRequestedPage: number = 1;
  @State officeZoom: number = 1;
  @State readerFontScale: number = 16;

  // 弹窗与次级操作面板状态
  @State showPlusMenuSheet: boolean = false;
  @State showImportConfirmModal: boolean = false;
  @State showScannerModal: boolean = false;
  @State showNewFolderModal: boolean = false;
  @State showVersionConflictModal: boolean = false;
  @State showAddMarkModal: boolean = false;
  @State toastBannerText: string = '';

  // 导入表单与版本冲突暂存状态 (IMP-01, VER-01)
  @State pendingImportModeType: string = 'single_file'; // 'single_file' | 'folder_batch' | 'version_upgrade'
  @State importFileName: string = '';
  @State pendingUris: string[] = [];
  @State importBusy: boolean = false;
  @State originalPixels: image.PixelMap | null = null;
  private searchRequest: number = 0;
  private searchCancellation: number = 0;
  private fastSearchRequested: boolean = false;
  private searchDebounce: number = -1;
  @State originalLoading: boolean = false;
  @State originalError: string = '';
  private searchResultsTouched: boolean = false;
  @State ceRerankApplied: boolean = false;
  @State ceExperimentEnabled: boolean = SearchExperimentConfig.isCeRerankEnabled();
  private renderRequest: number = 0;
  @State originalRatio: number = 0.75;
  @State originalHighlights: number[][] = [];
  private readerHighlightText: string = '';
  private readerHighlightContext: string = '';
  private readerHighlightOffset: number = -1;
  private readerHighlightBoxes: number[][] = [];
  private readerHitPage: number = 0;
  @State fullReaderPath: string = '';
  @State readingDirection: string = 'vertical';
  @State readerPage: number = 1;
  @State editingMarkId: string = '';
  @State selectedExcerpt: string = '';
  @State favoriteActive: boolean = false;
  @State showPassagePicker: boolean = false;
  @State passageChoices: ContentChunk[] = [];
  @State savedMarkBoxes: SavedMarkBox[] = [];
  private selectedExcerptStart: number = 0;
  private selectedPageBoxes: number[][] = [];
  @State importTargetFolder: string = '默认';
  @State importSaveMode: SaveMode = 'independent';
  @State newFolderInputName: string = '';
  @State pendingVersionLogicalId: string = '';
  @State pendingVersionNewDocId: string = '';

  // 扫描仪多页状态 (IMP-02)

  // 批注与笔记表单状态 (NOTE-01)
  @State selectedMarkType: MarkType = 'annotation';
  @State selectedHighlightColor: string = '#F59E0B';
  @State markTitleInput: string = '';
  @State markCommentInput: string = '';

  // 检索质量三路对照评测报告 (FUS-04, Section 19)


  aboutToAppear(): void {
    this.pcPageAlive = true;
    this.pcPageRevision++;
    this.ensurePcController();
    this.isDarkMode = this.systemDarkMode;
    this.consentAccepted = this.consentStore.initialize((this.getUIContext().getHostContext() as common.UIAbilityContext).filesDir);
    AppStorage.setOrCreate('hcsConsentGranted', this.consentAccepted);
    this.showSearchSetup = false;
    this.isAIStarting = false;
    this.searchSetupError = '';
    this.syncPcState();
    if (this.consentAccepted) this.initializeConsentedApp();
  }

  private initializeConsentedApp(): void {
    this.isDarkMode = this.systemDarkMode;
    this.updateSystemBarAppearance();
    this.showSearchSetup = false;
    this.isAIStarting = false;
    this.searchSetupError = '';
    this.syncPcState();
    this.bootstrapAnswerServices();
  }

  aboutToDisappear(): void {
    clearTimeout(this.draftTimer);
    clearTimeout(this.reviewPreloadTimer);
    clearTimeout(this.searchDebounce);
    this.answerFlowGeneration++;
    if (this.answerFlow !== null) {
      this.answerFlow.cancel('page_leave');
      this.answerFlow = null;
    }
    this.pcPageAlive = false;
    this.pcPageRevision++;
    this.pcController.dispose();
  }

  private startSmartSearch(): void {
    this.isAIStarting = false;
    this.searchSetupError = '';
  }

  private ensurePcController(): void {
    if (this.pcController.isDisposed()) {
      this.pcController = new LocalClauseController();
      this.pcTopK = 4;
      this.pcCandidates = [];
      this.pcHealth = null;
      this.pcStatus = 'idle';
      this.pcBusy = false;
      this.pcNotice = '';
      this.pcErrorCode = '';
      this.pcErrorText = '';
      this.pcHasSearched = false;
      this.pcActiveCandidate = null;
    }
  }

  private syncPcState(): void {
    if (!this.pcPageAlive) return;
    const state = this.pcController.snapshot();
    this.pcStatus = state.status;
    this.pcBusy = state.busy;
    this.pcCandidates = state.candidates;
    this.pcHealth = state.health;
    this.pcErrorCode = state.error !== null ? state.error.code : '';
    this.pcErrorText = state.error !== null ? state.error.message : '';
    this.pcNotice = state.notice;
    this.pcHasSearched = state.lastQuery.length > 0;
  }

  private pcHealthBadgeText(): string {
    if (this.pcStatus === 'checking_health') return '检查中';
    if (this.pcStatus === 'error') return '检查失败';
    if (this.pcStatus === 'cancelled') return '状态未刷新';
    if (this.pcStatus === 'health_ready') return '当前可用';
    if (this.pcStatus === 'health_not_ready') return '当前未就绪';
    if (this.pcHealth !== null) {
      return this.pcHealth.search_ready ? '上次检查：可用' : '上次检查：未就绪';
    }
    return '未检查';
  }

  private pcHealthBadgeColor(): string {
    if (this.pcStatus === 'health_ready') return '#059669';
    if (this.pcStatus === 'error') return '#B45309';
    return this.textSecondary();
  }

  private cancelPcDisplay(reason: string): void {
    this.pcPageRevision++;
    this.pcController.cancel(reason);
    this.syncPcState();
  }

  private openPcSearchPage(): void {
    this.activeSubPage = 'search';
    this.pcActiveCandidate = null;
    this.syncPcState();
  }

  private setPcTopK(value: PcBridgeTopK): void {
    if (this.pcTopK === value) return;
    this.pcPageRevision++;
    this.pcController.clear();
    this.pcTopK = value;
    this.pcActiveCandidate = null;
    this.syncPcState();
    this.pcNotice = '已切换 Top' + value + '，请重新搜索';
  }

  private async triggerPcSearch(): Promise<void> {
    if (!this.pcPageAlive) return;
    if (this.answerFlow !== null) {
      await this.triggerSag2Search();
      return;
    }
    if (this.answerResult !== null) this.clearAnswerDemo();
    const revision = this.pcPageRevision;
    this.activeSubPage = 'search';
    if (this.searchQuery.trim().length === 0) {
      this.pcPageRevision++;
      this.pcController.clear();
      this.searchQuery = '';
      this.syncPcState();
      this.pcNotice = '请输入查询内容';
      return;
    }
    const pending = this.pcController.search(this.getUIContext().getHostContext() as common.UIAbilityContext, this.searchQuery, this.pcTopK);
    this.syncPcState();
    await pending;
    if (!this.pcPageAlive || revision !== this.pcPageRevision) return;
    this.syncPcState();
  }

  private async checkPcHealth(): Promise<void> {
    if (!this.pcPageAlive) return;
    const revision = this.pcPageRevision;
    const pending = this.pcController.health(this.getUIContext().getHostContext() as common.UIAbilityContext);
    this.syncPcState();
    await pending;
    if (!this.pcPageAlive || revision !== this.pcPageRevision) return;
    this.syncPcState();
  }

  private cancelPcSearch(): void {
    if (this.answerFlow !== null) {
      this.answerFlowGeneration++;
      this.answerFlow.cancel('user_cancel');
      this.isSearching = false;
      this.pcBusy = false;
      this.pcStatus = 'cancelled';
      this.pcNotice = '已取消本次显示';
      return;
    }
    this.pcPageRevision++;
    this.pcController.cancel('user_cancel');
    this.syncPcState();
  }

  private clearPcSearch(): void {
    if (this.answerFlow !== null) {
      this.answerFlowGeneration++;
      this.answerFlow.cancel('user_clear');
    }
    this.answerScenario = 'none';
    this.answerResult = null;
    this.answerActiveItem = null;
    this.answerHighlightSourceId = '';
    this.answerFlowNotice = '';
    this.isSearching = false;
    this.pcPageRevision++;
    this.pcController.clear();
    this.searchQuery = '';
    this.pcTopK = 4;
    this.pcActiveCandidate = null;
    this.syncPcState();
  }

  private async retryPcSearch(): Promise<void> {
    if (!this.pcPageAlive) return;
    if (this.answerFlow !== null) {
      await this.triggerPcSearch();
      return;
    }
    const snapshot = this.pcController.snapshot();
    const query = this.searchQuery.trim().length > 0 ? this.searchQuery : snapshot.lastQuery;
    if (query.trim().length === 0) {
      this.pcNotice = '没有可重试查询';
      return;
    }
    this.searchQuery = query;
    const revision = this.pcPageRevision;
    const pending = this.pcController.search(this.getUIContext().getHostContext() as common.UIAbilityContext, query, this.pcTopK);
    this.syncPcState();
    await pending;
    if (!this.pcPageAlive || revision !== this.pcPageRevision) return;
    this.syncPcState();
  }

  private onPcTabChanged(index: number): void {
    const changed = index !== this.currentTab;
    this.currentTab = index;
    if (!changed) return;
    this.pcPageRevision++;
    if (!this.pcPageAlive || this.pcController.isDisposed()) return;
    if (this.pcBusy) this.pcController.cancel('tab_changed');
    this.syncPcState();
  }

  private openPcSource(candidate: PcBridgeCandidate): void {
    this.previousSubPage = 'search';
    this.pcActiveCandidate = candidate;
    this.activeSubPage = 'pc_reader';
  }

  private async bootstrapAnswerServices(): Promise<void> {
    try {
      const context = this.getUIContext().getHostContext() as common.UIAbilityContext;
      const importer: CorpusPackageImporter = this.corpusImporter ?? new CorpusPackageImporter(context);
      this.corpusImporter = importer;
      if (this.offlineSearch === null) this.offlineSearch = new OfflineSearchService(context);
      this.publishedPackages = importer.listPublished();
      const active: CorpusPackageRecord | null = importer.activePackage();
      this.activePackageId = active !== null ? active.package_id : '';
      if (active !== null) await this.openOfflinePackage(active.package_id);
    } catch (_) {
      this.packageImportNotice = '资料包未能打开，请重试。';
    }
  }

  private async openOfflinePackage(packageId: string): Promise<void> {
    const importer: CorpusPackageImporter | null = this.corpusImporter;
    const search: OfflineSearchService | null = this.offlineSearch;
    if (importer === null || search === null) throw new Error('资料包服务尚未就绪');
    const store: SqliteClauseStore | null = await importer.openPublishedStore(packageId);
    if (store === null) throw new Error('资料包完整性校验失败');
    try {
      const flow: Sag2RetrievalFlow = await search.open(store);
      if (!importer.activatePackage(packageId)) throw new Error('无法启用资料包');
      const previousFlow: Sag2RetrievalFlow | null = this.answerFlow;
      const previousStore: SqliteClauseStore | null = this.answerStore;
      this.answerFlowGeneration++;
      this.answerFlow = flow;
      this.answerStore = store;
      this.activePackageId = packageId;
      this.answerResult = null;
      this.answerActiveItem = null;
      this.answerScenario = 'none';
      if (previousFlow !== null) {
        previousFlow.cancel('package_changed');
        await previousFlow.unloadModel();
      }
      if (previousStore !== null) await previousStore.close();
    } catch (error) {
      if (this.answerStore !== store) await store.close();
      throw error as Error;
    }
  }

  private async triggerSag2Search(): Promise<void> {
    const flow = this.answerFlow;
    if (flow === null) return;
    const query = this.searchQuery.trim();
    if (query.length === 0) {
      this.pcPageRevision++;
      this.pcController.clear();
      this.syncPcState();
      this.pcNotice = '请输入查询内容';
      return;
    }
    this.activeSubPage = 'search';
    this.answerScenario = 'live';
    this.answerResult = null;
    this.answerActiveItem = null;
    this.answerHighlightSourceId = '';
    this.answerSingleCandidate = null;
    this.pcBusy = true;
    this.pcStatus = 'searching';
    this.pcHasSearched = true;
    this.pcNotice = '正在查找原文';
    this.answerFlowNotice = '正在检索首批候选…';
    flow.cancel('superseded');
    const revision = ++this.answerFlowGeneration;
    try {
      const hooks: Sag2AnswerHooks = {
        onFirst: (first: AnswerGroupResult) => {
          if (revision !== this.answerFlowGeneration) return;
          this.applySag2Answer(first, false);
          hilog.info(0x0000, 'LS_OFFLINE', 'first_candidates_ms=%{public}d rows=%{public}d',
            first.timings_ms.first_candidates ?? -1, first.timings_ms.candidate_count ?? 0);
        },
        onUpdate: (last: AnswerGroupResult) => {
          if (revision !== this.answerFlowGeneration) return;
          this.applySag2Answer(last, true);
        }
      };
      const final = await flow.answer(query, hooks);
      if (revision !== this.answerFlowGeneration) return;
      this.applySag2Answer(final, true);
      const state: string = final.groups.length > 0 ? final.groups[0].completeness : 'NO_SUPPORT';
      hilog.info(0x0000, 'LS_OFFLINE',
        'final_cards_ms=%{public}d peak_rss_kib=%{public}d rounds=%{public}d mode=%{public}s result=%{public}s',
        final.timings_ms.total_to_cards ?? -1, final.timings_ms.peak_rss_kib ?? -1,
        final.timings_ms.decision_calls ?? 0, final.mode, state);
    } catch (_) {
      if (revision !== this.answerFlowGeneration) return;
      this.answerFlowNotice = 'Sag2 检索未完成；可重试或继续使用本机检索。';
      this.pcStatus = 'error';
      this.pcNotice = this.answerFlowNotice;
    } finally {
      if (revision === this.answerFlowGeneration) {
        this.pcBusy = false;
        this.isSearching = false;
        this.pcNotice = this.answerFlowNotice;
      }
    }
  }

  private applySag2Answer(result: AnswerGroupResult, final: boolean): void {
    this.answerResult = result;
    const notice = result.notice !== undefined && result.notice.length > 0 ? result.notice : '';
    this.answerFlowNotice = notice.length > 0 ? notice : final ? '' : '正在核对适用情形';
    this.pcNotice = this.answerFlowNotice;
    this.pcHasSearched = true;
    this.pcStatus = result.mode === 'no_support' ? 'empty' : 'ready';
    this.isSearching = !final;
  }

  private async openAnswerOrigin(item: AnswerItem): Promise<void> {
    if (this.answerScenario !== 'live') {
      this.openAnswerSource(item);
      return;
    }
    this.answerActiveItem = item;
    this.answerHighlightSourceId = item.source_id;
    const target = await this.resolveAnswerOriginal(item);
    if (target === null) {
      this.showToast('未找到该版本原件；已显示授权摘录与物理页信息');
      this.previousSubPage = 'search';
      this.activeSubPage = 'answer_reader';
      return;
    }
    this.answerOriginMode = true;
    this.fullReaderPath = target.path;
    this.readerPage = target.page;
    this.readerHitPage = target.page;
    this.readerHighlightText = target.text;
    this.readerHighlightContext = item.full_text;
    this.readerHighlightOffset = -1;
    this.readerHighlightTerms = [];
    this.readerHighlightBoxes = target.boxes;
    this.readerSnippet = item.snippet;
    this.answerOriginTitle = item.doc_title;
    this.answerOriginPageCount = target.pageCount;
    this.answerOriginFormat = 'pdf_text';
    this.readerMatchState = target.text.length > 0 ? 'pending' : 'miss';
    this.previousSubPage = 'search';
    this.activeSubPage = 'reading_original';
  }

  private async resolveAnswerOriginal(item: AnswerItem): Promise<AnswerOriginalTarget | null> {
    const ref: PublishedOriginalRef | null = this.corpusImporter?.originalFor(item.doc_id, item.version_id) ?? null;
    if (ref === null || !fs.accessSync(ref.absolutePath)) return null;
    const text: string = item.snippet;
    if (!text.trim() || !item.full_text.includes(text)) return null;
    const pages: number[] = [];
    const start: number = item.pdf_page_start ?? -1;
    for (const page of [start].concat(item.pdf_pages_all ?? [])) {
      if (page > 0 && page <= ref.pdfPageCount && !pages.includes(page)) pages.push(page);
    }
    if (pages.length === 0) return null;
    for (const page of pages) {
      const boxes: number[][] = await DocumentProcessingService.locate(ref.absolutePath, page - 1, text, true, item.full_text);
      if (boxes.length > 0) return { path: ref.absolutePath, page: page, pageCount: ref.pdfPageCount, text: text, boxes: boxes };
    }
    return { path: ref.absolutePath, page: pages[0], pageCount: ref.pdfPageCount, text: text, boxes: [] };
  }

  private handleAnswerMatchResolved(page: number, found: boolean): void {
    if (!this.answerOriginMode) return;
    this.readerMatchState = found ? 'found' : 'miss';
    if (found) this.readerPage = page;
    hilog.info(0x0000, 'LS_OFFLINE', 'citation_page=%{public}d highlighted=%{public}d version=%{public}s',
      page, found ? 1 : 0, this.answerActiveItem?.version_id ?? '');
  }

  // ---- LS v2 答案组（Phase 1，MOCK 夹具驱动 UI 自检） ----
  private answerDemoLabel(): string {
    if (this.answerScenario === 'group') return '答案组：多情形';
    if (this.answerScenario === 'single') return '答案组：单条';
    if (this.answerScenario === 'no_support') return '答案组：无答案';
    return '答案组演示';
  }

  private clearAnswerDemo(): void {
    if (this.answerFlow !== null) {
      this.answerFlowGeneration++;
      this.answerFlow.cancel('dismissed');
    }
    this.answerScenario = 'none';
    this.answerResult = null;
    this.answerActiveItem = null;
    this.answerHighlightSourceId = '';
    this.answerSingleCandidate = null;
    this.answerFlowNotice = '';
    this.isSearching = false;
    this.pcBusy = false;
  }

  private cycleAnswerDemo(): void {
    if (this.answerScenario === 'live') {
      this.clearAnswerDemo();
      return;
    }
    this.answerActiveItem = null;
    this.answerHighlightSourceId = '';
    if (this.answerScenario === 'none') {
      this.answerScenario = 'group';
      this.answerSingleCandidate = null;
      this.answerResult = createAnswerGroupMockResult('group');
    } else if (this.answerScenario === 'group') {
      this.answerScenario = 'single';
      const single = createAnswerGroupMockResult('single');
      this.answerResult = single;
      this.answerSingleCandidate = (single.groups.length > 0 && single.groups[0].items.length > 0)
        ? this.answerItemToCandidate(single.groups[0].items[0]) : null;
    } else if (this.answerScenario === 'single') {
      this.answerScenario = 'no_support';
      this.answerSingleCandidate = null;
      this.answerResult = createAnswerGroupMockResult('no_support');
    } else {
      this.clearAnswerDemo();
    }
  }

  private answerItemToCandidate(item: AnswerItem): PcBridgeCandidate {
    const snippetCodepoints = Array.from(item.snippet).length;
    const totalCodepoints = Array.from(item.full_text).length;
    return {
      article_id: item.article_id,
      doc_id: item.doc_id,
      doc_title: item.doc_title,
      version_id: item.version_id,
      article_no: item.article_no,
      chapter: item.chapter !== undefined ? item.chapter : '',
      anchor: item.article_id,
      pdf_page_start: item.pdf_page_start !== undefined ? item.pdf_page_start : 0,
      pdf_pages_all: [],
      source_url: item.source_url !== undefined ? item.source_url : '',
      sha256: '',
      snippet: item.snippet,
      snippet_codepoints: snippetCodepoints,
      total_codepoints: totalCodepoints,
      truncated: item.truncated !== undefined ? item.truncated : false,
      full_text: item.full_text,
      fused_score: 0,
      lexical_rank: null,
      dense_rank: null,
      lexical_contribution: 0,
      dense_contribution: 0,
      lexical_score: null,
      dense_score: null
    };
  }

  private onAnswerCite(group: AnswerGroup, sourceId: string): void {
    const found = group.items.find((item: AnswerItem) => item.source_id === sourceId);
    if (found !== undefined) this.openAnswerOrigin(found);
  }

  private openAnswerSource(item: AnswerItem): void {
    this.answerActiveItem = item;
    this.answerHighlightSourceId = item.source_id;
    this.answerOriginMode = false;
    this.previousSubPage = 'search';
    this.activeSubPage = 'answer_reader';
  }


  private onSystemThemeChanged(): void {
    if (this.repo.themeColorMode === 'system') { this.isDarkMode = this.systemDarkMode; this.updateSystemBarAppearance(); }
  }

  private setTheme(mode: 'system' | 'light' | 'dark'): void {
    this.repo.themeColorMode = mode;
    this.isDarkMode = mode === 'dark' || (mode === 'system' && this.systemDarkMode);
    this.repo.persist(); this.updateSystemBarAppearance();
  }

  private updateSystemBarAppearance(): void {
    window.getLastWindow(this.getUIContext().getHostContext() as common.UIAbilityContext).then((main: window.Window) => {
      return main.setWindowSystemBarProperties({ statusBarContentColor: this.isDarkMode ? '#F1F5F9' : '#1A2438', navigationBarContentColor: this.isDarkMode ? '#F1F5F9' : '#1A2438' });
    }).catch(() => {});
  }

  private syncStateFromRepo(): void {
    // UI observation belongs to view copies. Never make repository objects
    // reactive merely by passing them to a row or a @State array.
    this.folders = JSON.parse(JSON.stringify(this.repo.folders)) as FolderCategory[];
    this.documents = JSON.parse(JSON.stringify(this.repo.documents)) as DocumentEntity[];
    this.searchHistory = JSON.parse(JSON.stringify(this.repo.searchHistory)) as SearchHistoryRecord[];
    this.readingHistory = JSON.parse(JSON.stringify(this.repo.readingHistory.filter((record: ReadingHistoryRecord) => this.repo.documents.some((doc: DocumentEntity) => doc.id === record.docId)))) as ReadingHistoryRecord[];
    this.userMarks = JSON.parse(JSON.stringify(this.repo.userMarks)) as UserMark[];
    this.storageUsedLabel = this.repo.libraryUsedFormatted;
    this.indexingTasks = JSON.parse(JSON.stringify(this.repo.indexingTasks.filter((task: IndexingTask) => !this.repo.dismissedTaskBannerIds.includes(task.id)))) as IndexingTask[];
    this.refreshLibrarySource();
    this.aiStatus = this.aiEngine.getCapabilityStatus();
    this.readingDirection = this.repo.readingDirection;
    this.resultCacheEnabled = this.searchMemory.isCacheEnabled();
    this.localLearningEnabled = this.searchMemory.isLearningEnabled();
    this.learningRecordCount = this.searchMemory.getRecordCount();
    this.ceExperimentEnabled = this.searchMemory.isDepthEnabled();
    this.favoriteActive = this.repo.documents.find((doc: DocumentEntity) => doc.id === this.activeDoc?.id)?.isFavorite || false;
  }

  private refreshLibrarySource(): void {
    this.librarySource.replace(this.activeSubPage === 'folder_documents'
      ? this.documents.filter((doc: DocumentEntity) => doc.folderName === this.selectedLibraryFolder || doc.folderName.startsWith(this.selectedLibraryFolder + '/'))
      : this.documents, this.indexingTasks);
  }

  private showToast(msg: string): void {
    this.toastBannerText = msg;
    setTimeout(() => {
      if (this.toastBannerText === msg) {
        this.toastBannerText = '';
      }
    }, 2600);
  }

  // 主题色彩计算辅助函数 (浅色雾白冰蓝 vs 深色深灰蓝)
  private bgPrimary(): string {
    return this.isDarkMode ? '#0B1120' : '#F2F5FA';
  }

  private cardBg(): string {
    return this.isDarkMode ? '#151F32' : '#FFFFFF';
  }

  private textPrimary(): string {
    return this.isDarkMode ? '#F1F5F9' : '#111827';
  }

  private textSecondary(): string {
    return this.isDarkMode ? '#94A3B8' : '#6B7280';
  }

  private textMuted(): string {
    return this.isDarkMode ? '#64748B' : '#9CA3AF';
  }

  private borderSubtle(): string {
    return this.isDarkMode ? '#1E293B' : '#E5E7EB';
  }

  /**
   * 触发联合检索 (SEA-01 ~ SEA-10)
   */
  private repositorySearchSnapshot(): string {
    // Conservative in-process invalidation, prior to the persistent generation
    // work in T2. No document body or search term enters this token.
    return JSON.stringify([this.repo.searchGeneration, this.repo.currentGenerationId, this.repo.chunks.length,
      this.repo.documents.map((doc: DocumentEntity) => [doc.id, doc.sha256Fingerprint, doc.indexGenerationId,
        doc.indexStatus, doc.indexedPages, doc.versionStatus, doc.versionLabel, doc.isLatestVersion,
        doc.folderId, doc.title, doc.accessibilityStatus]),
      this.repo.folders.map((folder: FolderCategory) => [folder.id, folder.name, folder.parentId])]);
  }

  private cancelActiveSearch(reason: string = 'cancelled'): void {
    this.searchCancellation++;
    clearTimeout(this.searchDebounce);
    if (this.activeSearch) this.activeSearch.cancel(reason === 'superseded' ? 'superseded' : 'cancelled', reason);
    this.activeSearch = null;
    this.reviewRequest++;
    this.isSearching = false;
    this.isRefining = false;
  }

  private onSearchPageChanged(): void {
    if (this.activeSubPage !== 'search') {
      clearTimeout(this.draftTimer); this.inputRevision++; this.inputDraftPending = false;
      clearTimeout(this.searchDebounce);
      this.pcPageRevision++;
      if (this.pcBusy) this.pcController.cancel('left_page');
      if (this.activeSubPage !== 'pc_reader') this.pcActiveCandidate = null;
    } else {
      this.syncPcState();
    }
  }

  private onSearchForegroundChanged(): void {
    if (!this.hcsForeground) {
      clearTimeout(this.draftTimer);
      clearTimeout(this.reviewPreloadTimer);
      clearTimeout(this.searchDebounce);
      this.pcPageRevision++;
      if (this.pcBusy) this.pcController.cancel('backgrounded');
    } else {
      this.syncPcState();
    }
  }

  private onReviewMemoryPressure(): void {
    this.reviewPreloadBlocked = true;
    clearTimeout(this.reviewPreloadTimer);
    this.answerFlow?.onMemoryPressure();
  }

  private scheduleReviewPreload(): void {
    if (!this.consentAccepted || this.answerFlow !== null) return;
    clearTimeout(this.reviewPreloadTimer);
    if (AppStorage.get<boolean>('hcsBenchmarkActive') === true) return;
    if (!this.hcsForeground || this.reviewPreloadBlocked || this.isAIStarting || !this.searchMemory.isDepthEnabled()) return;
    this.reviewPreloadTimer = setTimeout(() => {
      if (!this.hcsForeground || !this.searchMemory.isDepthEnabled() || this.isSearching || this.inputDraftPending) return;
      const importing = this.repo.indexingTasks.some((task: IndexingTask) =>
        task.stage !== 'completed' && task.stage !== 'failed' && task.stage !== 'paused');
      if (importing) { this.scheduleReviewPreload(); return; }
      this.textReviewer.preload(this.getUIContext().getHostContext() as common.UIAbilityContext,
        () => this.hcsForeground && !this.isSearching && !this.inputDraftPending && this.searchMemory.isDepthEnabled()).catch(() => {
          // Preload failure is quiet; normal search keeps its existing fallback.
        });
    }, 2000);
  }

  private updateSearchProgress(progress: SearchProgress): void {
    hilog.info(0x0F01, 'HCS_SEARCH', 'request=%{public}d stage=%{public}s done=%{public}d total=%{public}d elapsed=%{public}d reason=%{public}s',
      progress.requestId, progress.stage, progress.completed, progress.total, progress.elapsedMs, progress.reason);
    if (progress.requestId !== this.searchRequest) return;
    this.searchCompletedPairs = progress.stage === 'reranking' ? progress.completed : 0;
    this.searchTotalPairs = progress.stage === 'reranking' ? progress.total : 0;
    if (progress.stage === 'submitted') {
      this.submittedAt = searchNow() - progress.elapsedMs;
      this.searchUiProbe.start(progress.requestId);
      this.getUIContext().postFrameCallback(new SearchFrameProbe(progress.requestId, 'loading', this.submittedAt,
        () => progress.requestId === this.searchRequest && this.isSearching));
    }
    if (progress.stage === 'submitted') this.searchStageLabel = '正在准备搜索…';
    else if (progress.stage === 'checking_cache') this.searchStageLabel = '正在检查本地结果…';
    else if (progress.stage === 'retrieving') this.searchStageLabel = '正在检索本地资料…';
    else if (progress.stage === 'semantic') this.searchStageLabel = '正在进行语义检索…';
    else if (progress.stage === 'queued') this.searchStageLabel = '正在等待上一项排序结束…';
    else if (progress.stage === 'loading_model') this.searchStageLabel = '正在加载排序模型…';
    else if (progress.stage === 'reranking') this.searchStageLabel = '正在排序 ' + progress.completed + '/' + progress.total;
    else if (progress.stage === 'committing') this.searchStageLabel = '正在整理结果…';
    else {
      this.searchUiProbe.finish(progress.stage);
      this.isSearching = false;
      if (progress.stage === 'completed' || progress.stage === 'degraded' || progress.stage === 'failed') {
        if (progress.stage === 'completed' || progress.stage === 'degraded') this.displayedKey = this.computationKey;
        this.getUIContext().postFrameCallback(new SearchFrameProbe(progress.requestId, 'final', this.submittedAt,
          () => progress.requestId === this.searchRequest && this.activeSubPage === 'search' && !this.isSearching));
      }
      if (progress.stage === 'degraded') this.searchNotice = progress.reason === 'user_fast_mode'
        ? '已使用快速模式，搜索准确性可能下降'
        : SearchExperimentConfig.isCeRerankEnabled() ? '深度排序暂不可用，已显示基础检索结果' : '已显示关键词检索结果，未完成语义检索';
      else if (progress.stage === 'failed') this.searchNotice = '搜索未完成，请重试';
      else if (progress.stage === 'cancelled') this.searchNotice = '搜索已取消，可修改后重新搜索';
    }
  }

  private async triggerSearch(queryText: string, scopeOverride?: string, saveHistory: boolean = true): Promise<void> {
    if (this.pcMode) {
      this.searchQuery = queryText;
      await this.triggerPcSearch();
      return;
    }
    const scope = scopeOverride !== undefined ? scopeOverride : this.selectedScope;
    const core = SearchInputPolicy.core(queryText);
    const identity = this.inputIdentity(core, scope);
    clearTimeout(this.draftTimer); clearTimeout(this.searchDebounce); this.inputRevision++;
    this.searchQuery = queryText; this.inputCore = core; this.inputDraftPending = false;
    if (core && ((this.computationKey === identity && this.activeSearch?.isActive()) || this.displayedKey === identity)) {
      if (saveHistory) this.repo.recordSearchQuery(core, scope, this.includeHistorical);
      if (!this.isSearching && !this.searchNotice) this.searchNotice = '已沿用当前搜索结果';
      return;
    }
    this.cancelActiveSearch('superseded');
    clearTimeout(this.searchDebounce);
    const request = ++this.searchRequest;
    const cancellation = this.searchCancellation;
    this.searchResultsTouched = false;
    this.fastSearchRequested = false;
    this.ceRerankApplied = false;
    this.computationKey = identity;
    this.selectedScope = scope;
    this.searchQuery = queryText;
    this.activeSubPage = 'search';
    this.displayedKey = '';
    this.searchResults = [];
    this.parsedQueryInfo = null;
    this.searchNotice = '';
    this.searchTruncated = false;
    const trimmed = core;
    this.hasSearchedOnce = trimmed.length > 0;
    if (!trimmed) return;
    this.isSearching = true;
    this.searchStageLabel = '正在检查本地资料…';
    this.searchCompletedPairs = 0; this.searchTotalPairs = 0;
    // Refresh external permissions/content before any cached result can be
    // returned. This does not reset history or mutate document identity.
    await this.repo.refreshLinkedAccess();
    if (request !== this.searchRequest || cancellation !== this.searchCancellation || this.activeSubPage !== 'search' || !this.hcsForeground) return;
    if (saveHistory) this.repo.recordSearchQuery(trimmed, scope, this.includeHistorical);
    this.searchHistory = this.repo.searchHistory.slice();
    this.searchSnapshot = this.repositorySearchSnapshot();
    this.computationKey = this.inputIdentity(core, scope);
    const snapshot = this.searchSnapshot;
    const historical = this.includeHistorical;
    const mode = this.retrievalMode;
    const generation = this.repo.searchGeneration;
    const epoch = this.searchMemory.getEpoch();
    const profile = this.searchMemory.profileVersion();
    const learningQuery = this.searchMemory.queryKey(trimmed, scope, historical);
    const semanticReady = this.aiEngine.isSemanticQuerySafe() || this.aiEngine.computeEmbeddingSync(trimmed).length > 0;
    const keyInput: SearchMemoryKey = { query: trimmed, language: HybridRetrievalEngine.parseQuery(trimmed).detectedLanguage,
      scope: scope, historical: historical, mode: mode === 'fuzzy_only' ? mode : mode + (semanticReady ? ':semantic-ready' : ':lexical-only'), generation: generation,
      model: this.aiEngine.getCapabilityStatus().modelVersion, ce: SearchExperimentConfig.isCeRerankEnabled(), profile: profile };
    const cacheKey = this.searchMemory.key(keyInput);
    let fromCache = false;
    this.isSearching = true;
    this.showLowConfidence = false;
    const session = new SearchSession(request,
      () => request === this.searchRequest && this.activeSubPage === 'search' && this.hcsForeground &&
        snapshot === this.repositorySearchSnapshot() && epoch === this.searchMemory.getEpoch(),
      (progress: SearchProgress) => this.updateSearchProgress(progress),
      (out: HybridSearchResponse, ceApplied: boolean) => {
        if (!fromCache) this.searchMemory.apply(out, learningQuery);
        else for (const result of out.results) result.userFeedback = this.searchMemory.feedbackKind(learningQuery, result);
        this.searchResults = out.results;
        this.displayedQuery = trimmed; this.displayedScope = scope; this.displayedHistorical = historical;
        this.parsedQueryInfo = out.parsedQuery;
        this.searchTruncated = out.truncated;
        this.ceRerankApplied = ceApplied;
        if (ceApplied) this.searchNotice = '已完成深度排序';
      },
      () => { ExperimentalRerankService.cancelRequest(request); this.backgroundRetrieval.cancel(request); }, 0);
    this.activeSearch = session;
    let out: HybridSearchResponse;
    try {
      session.stage('checking_cache');
      const hit = await this.searchMemory.get(cacheKey, generation, HybridRetrievalEngine.parseQuery(trimmed),
        this.repo.chunks, this.repo.documents, scope, historical);
      if (!session.isActive()) return;
      if (hit) {
        fromCache = true;
        if (session.complete(hit.response, hit.ceApplied)) this.searchNotice = hit.ceApplied ? '已复用本地深度排序结果' : '已复用本地结果';
        return;
      }
      // A cache hit has no artificial render wait. Only a cold computation
      // yields here so its loading state can appear before worker dispatch.
      await new Promise<void>((resolve: () => void) => setTimeout(resolve, 16));
      if (!session.isActive()) return;
      session.stage('retrieving');
      if (!session.isActive()) return;
      const hasVector = this.aiEngine.computeEmbeddingSync(trimmed).length > 0;
      out = await this.backgroundRetrieval.search(request, trimmed, this.repo.chunks, this.repo.documents,
        scope, historical, hasVector ? mode : 'fuzzy_only', this.aiEngine.computeEmbeddingSync(trimmed),
        this.aiEngine.getCapabilityStatus().modelVersion, () => session.isActive(), snapshot);
      if (!session.isActive()) return;
      session.prepareFallback(out);
      if (this.fastSearchRequested) { session.useFallback('user_fast_mode'); return; }
      if (!hasVector && mode !== 'fuzzy_only' && this.aiEngine.isSemanticQuerySafe()) {
        session.stage('semantic');
        if (!session.isActive()) return;
        await this.aiEngine.encodeQuery(trimmed);
        if (!session.isActive()) return;
        out = await this.backgroundRetrieval.search(request, trimmed, this.repo.chunks, this.repo.documents, scope, historical, mode,
          this.aiEngine.computeEmbeddingSync(trimmed), this.aiEngine.getCapabilityStatus().modelVersion, () => session.isActive(), snapshot);
        if (!session.isActive()) return;
        session.prepareFallback(out);
      }
      if (!session.isActive()) return;
      if (SearchExperimentConfig.isCeRerankEnabled()) {
        const outcome: RerankOutcome = await ExperimentalRerankService.rerank(trimmed, out, request,
          this.textReviewer, this.getUIContext().getHostContext() as common.UIAbilityContext,
          () => session.isActive() && SearchExperimentConfig.isCeRerankEnabled(), () => this.searchResultsTouched,
          (stage: string, completed: number, total: number) => session.stage(stage, completed, total), session.deadline);
        if (!session.isActive()) return;
        if (outcome.diagnostics.status === 'applied') {
          out.results = outcome.results;
          out.truncated = outcome.truncated;
          if (session.complete(out, true)) this.searchMemory.put(cacheKey, generation, epoch, out, true);
        } else if (outcome.diagnostics.status === 'empty') {
          if (session.complete(out)) this.searchMemory.put(cacheKey, generation, epoch, out, false);
        } else session.complete(out, false, outcome.diagnostics.message);
      } else if (session.complete(out)) this.searchMemory.put(cacheKey, generation, epoch, out, false);
    } catch (_) { session.fail('search_error'); }
    finally { if (this.reviewPreloadBlocked && request === this.searchRequest) this.textReviewer.closeWhenIdle(); }
  }

  private inputIdentity(core: string, scope: string): string {
    return JSON.stringify([core, scope, this.includeHistorical, this.retrievalMode, this.repo.searchGeneration,
      this.searchMemory.getEpoch(), SearchExperimentConfig.isCeRerankEnabled()]);
  }

  private scheduleSearch(value: string, composing: boolean = false): void {
    this.searchQuery = value;
    if (this.pcBusy) {
      this.pcController.cancel('input_changed');
      this.syncPcState();
      this.pcNotice = '输入已更新，请手动搜索';
    }
  }

  private useFastSearch(): void {
    this.fastSearchRequested = true;
    if (this.activeSearch && this.activeSearch.useFallback('user_fast_mode')) return;
    this.searchStageLabel = '正在完成快速检索…';
  }

  private commitCurrentSearch(): void {
    clearTimeout(this.searchDebounce);
    if (this.searchQuery.trim()) { this.repo.recordSearchQuery(this.searchQuery, this.selectedScope, this.includeHistorical); this.syncStateFromRepo(); }
  }

  private openHistorySearch(item: SearchHistoryRecord): void {
    this.includeHistorical = false;
    this.searchQuery = item.query;
    this.activeSubPage = 'search';
    this.triggerPcSearch();
  }

  private readingTime(timestamp: number): string {
    const date = new Date(timestamp);
    return (date.getMonth() + 1) + '月' + date.getDate() + '日 ' + String(date.getHours()).padStart(2, '0') + ':' + String(date.getMinutes()).padStart(2, '0');
  }

  private openRecentReading(record: ReadingHistoryRecord): void {
    const chunks = this.repo.chunks.filter((chunk: ContentChunk) => chunk.docId === record.docId);
    const target = chunks.find((chunk: ContentChunk) => chunk.id === record.chunkId) || chunks.find((chunk: ContentChunk) => chunk.pageNumber === record.pageNumber) || chunks[0];
    if (target) this.openReaderAtChunk(target, 'reading_history', record.pageNumber);
    else this.showToast('这份资料暂时没有可阅读的索引，请在资料库检查');
  }

  /**
   * 打开原文阅读页并定位到目标段落锚点 (READ-01, UXS-04)
   */
  private openReaderAtChunk(chunk: ContentChunk, fromPage: string = 'search', pageNumber?: number, highlightText: string = '', highlightTerms: string[] = []): void {
    if (fromPage === 'search') { this.cancelActiveSearch('opened_document'); this.commitCurrentSearch(); }
    this.previousSubPage = fromPage;
    this.activeChunk = chunk;
    this.readerHighlightText = highlightText || (fromPage === 'search' || fromPage === 'marks_center' ? chunk.rawText : '');
    this.readerSnippet = highlightText;
    this.readerHighlightTerms = highlightTerms;
    this.showReaderFullChunk = false;
    this.readerHighlightContext = ''; this.readerHighlightOffset = -1;
    this.readerHighlightBoxes = [];
    this.readerHitPage = chunk.pageNumber;
    const doc = this.repo.documents.find((d: DocumentEntity) => d.id === chunk.docId) || null;
    this.activeDoc = doc;
    this.favoriteActive = doc?.isFavorite || false;
    this.docChunksInReader = this.repo.chunks.filter((c: ContentChunk) => c.docId === chunk.docId);
    this.readerPage = pageNumber || chunk.pageNumber; this.selectedExcerpt = chunk.rawText;
    this.repo.recordReading(chunk.docId, chunk.id, this.readerPage); this.syncStateFromRepo();
    this.showOriginalScanImage = false;
    this.docxTextView = false; this.docxPath = ''; this.docxError = '';
    this.officePage = this.readerPage; this.officePageCount = doc?.format === 'pptx' ? doc.totalPages : 1;
    this.officeRequestedPage = this.readerPage; this.officeZoom = 1;
    if (this.originalPixels) this.originalPixels.release();
    this.originalPixels = null;
    this.inDocSearchKeyword = '';
    this.activeSubPage = 'reader';
    this.loadOriginalPage();
  }

  private async prepareDocxOriginal(doc: DocumentEntity): Promise<void> {
    const request = this.renderRequest;
    try {
      const path = await this.repo.prepareReaderPath(doc);
      if (request === this.renderRequest && this.activeSubPage === 'reader' && this.activeDoc?.id === doc.id) this.docxPath = path;
    } catch (_) {
      if (request === this.renderRequest && this.activeSubPage === 'reader' && this.activeDoc?.id === doc.id) {
        this.docxError = '原文件暂时无法读取，请重新关联或转为独立保存';
      }
    }
  }

  private highlightAnchors(): string[] {
    const candidates: string[] = [];
    for (const term of this.readerHighlightTerms) {
      const value = term.trim();
      if (value.length >= 2) candidates.push(value);
    }
    for (const clause of (this.readerHighlightText || '').split(/[。；;！!？?\n]/)) {
      const core = clause.trim().replace(/^[\s\d.,，、:：;；]+|[\s\d.,，、:：;；]+$/g, '');
      if (core.length >= 4) candidates.push(core.slice(0, 48));
    }
    const unique: string[] = [];
    for (const value of candidates) {
      if (!unique.some((item: string) => item === value)) unique.push(value);
    }
    unique.sort((a: string, b: string) => b.length - a.length);
    return unique.slice(0, 6);
  }

  private async loadOriginalPage(): Promise<void> {
    const request = ++this.renderRequest;
    this.originalError = ''; this.originalLoading = false;
    this.originalHighlights = [];
    this.savedMarkBoxes = [];
    this.docxPath = ''; this.docxError = '';
    const doc = this.activeDoc; const page = this.readerPage;
    const target = this.readerHitPage === page ? this.readerHighlightText : '';
    if (this.originalPixels) { await this.originalPixels.release(); this.originalPixels = null; }
    if (doc && ['doc', 'ppt', 'docx', 'xlsx', 'pptx'].includes(doc.format)) { this.prepareDocxOriginal(doc); return; }
    if (!doc || doc.format === 'doc') return;
    this.originalLoading = true;
    try {
      const path = await this.repo.prepareReaderPath(doc);
      const pixels = await DocumentProcessingService.render(path, page - 1, doc.format !== 'image');
      const info = await pixels.getImageInfo();
      if (info.size.width < 16 || info.size.height < 16) { await pixels.release(); throw new Error('invalid_page_image'); }
      if (request === this.renderRequest && this.activeSubPage === 'reader' && this.activeDoc?.id === doc.id && this.readerPage === page) {
        this.originalRatio = info.size.width / info.size.height; this.originalPixels = pixels;
        if (target) {
          try {
            let boxes = this.readerHighlightBoxes.length ? this.readerHighlightBoxes
              : await DocumentProcessingService.locate(path, page - 1, target, doc.format !== 'image', this.readerHighlightContext, this.readerHighlightOffset);
            // The whole snippet can fail to match one text layer (line breaks, table cells,
            // legacy CJK encodings). Fall back to query terms and sentence cores.
            if (!boxes.length && (doc.format === 'pdf_text' || doc.format === 'pdf_hybrid')) {
              for (const anchor of this.highlightAnchors()) {
                const found = await DocumentProcessingService.locate(path, page - 1, anchor, true);
                if (found.length) { boxes = found; break; }
              }
            }
            if (request === this.renderRequest && this.activeSubPage === 'reader' && this.activeDoc?.id === doc.id && this.readerPage === page) this.originalHighlights = boxes;
          } catch (_) { /* Keep the readable original when text geometry is unavailable. */ }
        }
        const saved = await MarkOverlayService.locate(path, page, doc.format !== 'image', this.repo.userMarks.filter((mark: UserMark) => mark.docId === doc.id));
        if (request === this.renderRequest && this.activeSubPage === 'reader') this.savedMarkBoxes = saved;
      } else await pixels.release();
    } catch (_) {
      if (request === this.renderRequest) this.originalError = '原件暂时无法显示，可重试；下方仍保留已保存的文字';
    } finally { if (request === this.renderRequest) this.originalLoading = false; }
  }

  private turnReaderPage(step: number): void {
    if (!this.activeDoc) return;
    this.readerPage = Math.max(1, Math.min(this.activeDoc.totalPages, this.readerPage + step));
    this.activeChunk = this.repo.chunks.find((chunk: ContentChunk) => chunk.docId === this.activeDoc!.id && chunk.pageNumber === this.readerPage) || null;
    this.selectedExcerpt = this.activeChunk ? this.activeChunk.rawText : '';
    this.repo.recordReading(this.activeDoc.id, this.activeChunk ? this.activeChunk.id : '', this.readerPage);
    this.syncStateFromRepo(); this.loadOriginalPage();
  }

  private searchCurrentDocument(): void {
    const keyword = this.inDocSearchKeyword.trim();
    const doc = this.activeDoc;
    if (!doc || !keyword) { this.showToast('请输入要查找的文字'); return; }
    const found = this.repo.chunks.find((chunk: ContentChunk) => chunk.docId === doc.id && chunk.rawText.toLowerCase().includes(keyword.toLowerCase()));
    if (!found) { this.showToast('当前文档中没有找到这段文字'); return; }
    const offset = found.rawText.toLowerCase().indexOf(keyword.toLowerCase());
    this.activeChunk = found;
    this.readerHighlightText = found.rawText.slice(offset, offset + keyword.length);
    this.readerSnippet = '';
    this.readerHighlightTerms = [keyword];
    this.readerHighlightContext = found.rawText; this.readerHighlightOffset = offset;
    this.readerHighlightBoxes = [];
    this.readerHitPage = found.pageNumber; this.readerPage = found.pageNumber;
    this.repo.recordReading(doc.id, found.id, found.pageNumber);
    this.loadOriginalPage();
  }

  private async openFullOriginal(): Promise<void> {
    const doc = this.activeDoc;
    if (!doc) return;
    this.answerOriginMode = false;
    this.readerMatchState = '';
    this.answerOriginTitle = '';
    this.answerOriginPageCount = 1;
    this.answerOriginFormat = '';
    if (doc.format === 'doc' || doc.format === 'ppt') { await this.openNativeOffice(doc);return; }
    try {
      const path = await this.repo.prepareReaderPath(doc);
      if (this.activeDoc?.id !== doc.id || this.activeSubPage !== 'reader') return;
      this.fullReaderPath = path; this.renderRequest++;
      if (this.originalPixels) { await this.originalPixels.release(); this.originalPixels = null; }
      this.activeSubPage = 'reading_original';
    } catch (_) { this.showToast('暂时无法打开原件，请重试'); }
  }

  private async openNativeOffice(doc: DocumentEntity): Promise<void> {
    if (this.nativeOfficeOpening) return;
    this.nativeOfficeOpening = true;
    this.answerOriginMode = false;
    this.readerMatchState = '';
    try {
      const path = await this.repo.prepareReaderPath(doc);
      if (!this.consentAccepted || this.activeDoc?.id !== doc.id) return;
      await NativeOfficePreview.open(this.getUIContext().getHostContext() as common.UIAbilityContext,path,doc.title,doc.format);
    } catch (error) { this.showToast((error as Error).message || '系统暂时无法打开原件，可阅读已保存的文字'); }
    finally { this.nativeOfficeOpening = false; }
  }

  private async choosePhotos(): Promise<void> {
    try {
      const uris = await this.repo.pickPhotos();
      if (!uris.length) return;
      this.pendingUris = uris;
      this.importFileName = uris.length + ' 项：' + uris.map((uri: string) => decodeURIComponent(uri.split('/').pop() || '')).join('、');
      this.showImportConfirmModal = true;
    } catch (error) { this.showToast((error as Error).message); }
  }

  private async chooseImport(folder: boolean = false): Promise<void> {
    try {
      const uris = folder ? await this.repo.pickFolder() : await this.repo.pickSystemFiles();
      if (!uris.length) return;
      this.pendingUris = uris;
      this.importFileName = uris.length + ' 项：' + uris.map((uri: string) => decodeURIComponent(uri.split('/').pop() || '')).join('、');
      this.showImportConfirmModal = true;
    } catch (error) { this.showToast((error as Error).message); }
  }

  private async confirmImport(): Promise<void> {
    if (this.importBusy || !this.pendingUris.length) return;
    this.importBusy = true; this.showImportConfirmModal = false;
    try {
      const documents: string[] = [];
      for (const uri of this.pendingUris) {
        const path: string = uri.split('?')[0].toLowerCase();
        if (path.endsWith('.lsbundle')) await this.importOfflinePackage(uri);
        else if (path.endsWith('.gguf') && this.offlineSearch !== null) {
          this.packageImportNotice = '正在校验本地模型';
          const label: string = await this.offlineSearch.importModel(uri);
          this.packageImportNotice = '已准备 ' + label;
          if (this.activePackageId.length > 0) await this.openOfflinePackage(this.activePackageId);
          this.showToast(this.packageImportNotice);
        } else documents.push(uri);
      }
      if (documents.length === 0) return;
      const message = await this.repo.importFiles(documents, this.importTargetFolder, this.importSaveMode,
        this.pendingImportModeType === 'version_upgrade' ? this.pendingVersionLogicalId : '');
      this.syncStateFromRepo();
      const pending = this.repo.documents.find((d: DocumentEntity) => d.versionStatus === 'pending_decision' && d.indexStatus === 'searchable');
      if (pending) { this.pendingVersionLogicalId = pending.logicalDocId; this.pendingVersionNewDocId = pending.id; this.showVersionConflictModal = true; }
      this.showToast(message);
    } catch (error) {
      this.packageImportNotice = (error as Error).message;
      this.showToast(this.packageImportNotice);
    }
    finally { this.importBusy = false; this.pendingUris = []; }
  }

  private async importOfflinePackage(uri: string): Promise<void> {
    if (this.corpusImporter === null) await this.bootstrapAnswerServices();
    const importer: CorpusPackageImporter | null = this.corpusImporter;
    if (importer === null) throw new Error('资料包服务未能启动');
    this.packageImportNotice = '正在校验资料包';
    const started: number = Date.now();
    const result: CorpusPackageImportResult = await importer.importPackage(uri, { activate: false });
    if (!result.ok) {
      hilog.warn(0x0000, 'LS_OFFLINE', 'import_rejected=%{public}s', result.code);
      throw new Error('资料包未通过校验（' + result.code + '）');
    }
    await this.openOfflinePackage(result.packageId);
    this.publishedPackages = importer.listPublished();
    this.packageImportNotice = '已导入 ' + result.documents.length + ' 份原件';
    hilog.info(0x0000, 'LS_OFFLINE', 'import_ms=%{public}d package_sha256=%{public}s',
      Date.now() - started, result.archiveSha256);
    this.showToast(this.packageImportNotice);
  }

  private async selectOfflinePackage(id: string): Promise<void> {
    if (this.importBusy || this.packageImportBusy || id === this.activePackageId) return;
    this.packageImportBusy = true;
    try {
      await this.openOfflinePackage(id);
      this.packageImportNotice = '';
    } catch (_) {
      this.packageImportNotice = '资料包完整性校验失败，当前资料包仍可使用';
    } finally {
      this.packageImportBusy = false;
    }
  }

  private async relinkActiveDocument(): Promise<void> {
    if (!this.activeDoc) return;
    const id = this.activeDoc.id;
    try {
      const uris = await this.repo.pickSystemFiles();
      if (!uris.length) return;
      await this.repo.relinkDocument(id, uris[0]); this.syncStateFromRepo();
      this.activeDoc = this.documents.find((doc: DocumentEntity) => doc.id === id) || null;
      if (this.activeSubPage === 'reader') await this.loadOriginalPage();
      this.showToast('已重新关联原文件');
    } catch (error) { this.showToast((error as Error).message); }
  }

  private editMark(mark: UserMark): void {
    this.selectedExcerpt = mark.selectedText;
    this.editingMarkId = mark.id; this.markTitleInput = mark.noteTitle; this.markCommentInput = mark.userComment;
    this.selectedMarkType = mark.type; this.showAddMarkModal = true;
  }

  private toggleActiveFavorite(): void {
    if (!this.activeDoc) return;
    const favorite = this.repo.toggleDocumentFavorite(this.activeDoc.id);
    this.syncStateFromRepo(); this.favoriteActive = favorite;
    this.showToast(favorite ? '已收藏资料' : '已取消收藏');
  }

  private beginPassageSelection(page: number, type: MarkType = 'annotation', color: string = '#F59E0B'): void {
    if (this.activeDoc && ['pdf_text', 'pdf_scanned', 'pdf_hybrid'].includes(this.activeDoc.format)) {
      this.openFullOriginal(); this.showToast('长按原文，拖动选择要标记的文字'); return;
    }
    this.passageChoices = this.repo.chunks.filter((chunk: ContentChunk) => chunk.docId === this.activeDoc?.id && chunk.pageNumber === page);
    if (!this.passageChoices.length) { this.showToast('这一页暂时没有可选文字'); return; }
    this.editingMarkId = ''; this.selectedMarkType = type; this.selectedHighlightColor = color;
    this.selectedExcerpt = ''; this.selectedExcerptStart = 0; this.markTitleInput = ''; this.markCommentInput = '';
    this.selectedPageBoxes = [];
    this.showPassagePicker = true;
  }

  private openSavedMark(mark: UserMark): void {
    const chunk = this.repo.chunks.find((item: ContentChunk) => item.id === mark.chunkId);
    if (!chunk || mark.anchorStatus !== 'valid') { this.showToast('原件位置待核对，摘录仍保留在笔记中'); return; }
    this.openReaderAtChunk(chunk, 'marks_center');
    this.readerHighlightText = mark.selectedText; this.readerSnippet = mark.selectedText; this.readerHighlightTerms = []; this.readerHitPage = mark.pageNumber;
    this.readerHighlightContext = mark.sourceText || chunk.rawText; this.readerHighlightOffset = mark.selectionStart === undefined ? -1 : mark.selectionStart;
    this.readerHighlightBoxes = mark.pageBoxes || [];
    if (this.activeDoc && !['docx', 'xlsx', 'pptx', 'doc', 'ppt'].includes(this.activeDoc.format)) this.openFullOriginal();
  }

  private handleNativeRange(range: NativeTextRange, type: MarkType): void {
    const choices = this.repo.chunks.filter((chunk: ContentChunk) => chunk.docId === this.activeDoc?.id && chunk.pageNumber === range.pageNumber);
    const text = range.text.replace(/\s+/g, '');
    const chunk = choices.find((item: ContentChunk) => item.rawText.replace(/\s+/g, '').includes(text)) || choices[0];
    if (!chunk || !range.text.trim() || !range.boxes.length) { this.showToast('这一页文字尚未整理完成'); return; }
    this.activeChunk = chunk; this.selectedExcerpt = range.text; this.selectedExcerptStart = -1; this.selectedPageBoxes = range.boxes;
    this.editingMarkId = ''; this.selectedMarkType = type; this.selectedHighlightColor = type === 'annotation' ? '#3B82F6' : type === 'personal_note' ? '#10B981' : '#8B5CF6';
    this.markTitleInput = ''; this.markCommentInput = '';
    if (type === 'snippet_favorite') this.saveMark(); else this.showAddMarkModal = true;
  }

  @Builder
  buildFavoriteButton() {
    Button({ type: ButtonType.Circle }) {
      AppIcon({ name: 'bookmark', iconSize: 22, iconColor: this.favoriteActive ? '#8B5CF6' : this.textSecondary(), isFilled: this.favoriteActive })
    }.width(40).height(40).backgroundColor(this.favoriteActive ? (this.isDarkMode ? '#33204E' : '#F3E8FF') : Color.Transparent)
      .accessibilityText(this.favoriteActive ? '取消收藏资料' : '收藏资料').onClick(() => { this.toggleActiveFavorite(); })
  }

  private saveMark(): void {
    try {
      if ((this.selectedMarkType === 'annotation' || this.selectedMarkType === 'personal_note') && !this.markCommentInput.trim()) throw new Error('请输入批注或笔记内容');
      if (this.editingMarkId) this.repo.updateMark(this.editingMarkId, this.markTitleInput, this.markCommentInput, this.selectedMarkType);
      else if (this.activeDoc && this.activeChunk) this.repo.addMark(this.selectedMarkType, this.activeDoc, this.activeChunk,
        this.selectedExcerpt || this.activeChunk.rawText, this.selectedHighlightColor, this.markTitleInput, this.markCommentInput,
        this.selectedExcerptStart >= 0 ? this.selectedExcerptStart : undefined, this.selectedPageBoxes.length ? this.selectedPageBoxes : undefined);
      else throw new Error('请先选择原文段落');
      this.syncStateFromRepo(); this.showAddMarkModal = false; this.editingMarkId = ''; this.showToast('标记已保存');
      if (this.activeSubPage === 'reader') this.loadOriginalPage();
    } catch (error) { this.showToast((error as Error).message); }
  }

  private versionImpact(): string {
    const old = this.repo.documents.filter((d: DocumentEntity) => d.logicalDocId === this.pendingVersionLogicalId && d.id !== this.pendingVersionNewDocId);
    const bytes = old.reduce((sum: number, d: DocumentEntity) => sum + (d.saveMode === 'independent' ? d.fileSizeBytes : 0), 0);
    const marks = this.repo.userMarks.filter((m: UserMark) => old.some((d: DocumentEntity) => d.id === m.docId)).length;
    return '待处理旧版：' + old.map((d: DocumentEntity) => d.title + ' ' + d.versionLabel).join('、') + '。仅保留新版将清理应用原件和索引，原件容量 ' + LocalRepositoryService.formatBytes(bytes) + '；' + marks + ' 条标记保留为摘录。关联外部原件保留。';
  }

  /**
   * 打开文档详情与版本管理页
   */
  private openDocumentDetail(doc: DocumentEntity): void {
    this.answerOriginMode = false;
    this.activeDoc = doc;
    this.favoriteActive = doc.isFavorite;
    const firstChunk = this.repo.chunks.find((c: ContentChunk) => c.docId === doc.id) || null;
    this.activeChunk = firstChunk;
    this.docChunksInReader = this.repo.chunks.filter((c: ContentChunk) => c.docId === doc.id);
    this.activeSubPage = 'doc_detail';
  }

  private openReaderAtDocument(doc: DocumentEntity): void {
    this.answerOriginMode = false;
    const first = this.repo.chunks.find((chunk: ContentChunk) => chunk.docId === doc.id);
    if (first) { this.openReaderAtChunk(first, 'doc_detail'); return; }
    this.previousSubPage = 'doc_detail'; this.activeDoc = doc; this.activeChunk = null;
    this.readerPage = 1; this.readerHitPage = 0; this.readerHighlightText = ''; this.readerHighlightTerms = [];
    this.readerSnippet = ''; this.docChunksInReader = []; this.selectedExcerpt = '';
    this.docxTextView = false; this.docxPath = ''; this.docxError = '';
    this.officePage = 1; this.officeRequestedPage = 1; this.officePageCount = Math.max(1, doc.totalPages); this.officeZoom = 1;
    this.activeSubPage = 'reader'; this.loadOriginalPage();
  }

  private readingOriginalTitle(): string {
    if (this.activeDoc !== null) return this.activeDoc.title;
    return this.answerOriginTitle.length > 0 ? this.answerOriginTitle : '原件';
  }

  private readingOriginalPageCount(): number {
    if (this.activeDoc !== null) return Math.max(1, this.activeDoc.totalPages);
    return Math.max(1, this.answerOriginPageCount);
  }

  private readingOriginalFormat(): DocFormat {
    if (this.activeDoc !== null) return this.activeDoc.format;
    if (this.answerOriginFormat === 'xlsx') return 'xlsx';
    if (this.answerOriginFormat === 'pptx') return 'pptx';
    if (this.answerOriginFormat === 'docx') return 'docx';
    if (this.answerOriginFormat === 'doc') return 'doc';
    if (this.answerOriginFormat === 'image') return 'image';
    return 'pdf_text';
  }

  private readingOriginalOffice(): boolean {
    const format = this.readingOriginalFormat();
    return format === 'xlsx' || format === 'pptx';
  }

  /**
   * 层级导航返回 (05 信息架构: 保留搜索筛选与滚动位置 UXS-04)
   */
  private navigateBack(): void {
    if (this.activeSubPage === 'answer_reader') {
      this.answerActiveItem = null;
      this.activeSubPage = 'search';
      return;
    }
    if (this.activeSubPage === 'pc_reader') {
      this.pcActiveCandidate = null;
      this.activeSubPage = 'search';
      return;
    }
    if (this.activeSubPage === 'reading_original') {
      if (this.answerOriginMode) {
        this.answerOriginMode = false;
        this.previousSubPage = 'search';
        this.activeSubPage = 'search';
        return;
      }
      this.activeChunk = this.repo.chunks.find((chunk: ContentChunk) => chunk.docId === this.activeDoc?.id && chunk.pageNumber === this.readerPage) || null;
      this.selectedExcerpt = this.activeChunk?.rawText || '';
      this.activeSubPage = 'reader'; this.loadOriginalPage(); return;
    }
    if (this.activeSubPage === 'search' && this.pcBusy) { this.cancelPcDisplay('left_page'); }
    if (this.activeSubPage === 'folder_documents') { this.activeSubPage = 'folders'; this.selectedLibraryFolder = ''; return; }
    if (this.activeSubPage === 'reader') {
      this.renderRequest++;
      if (this.originalPixels) { this.originalPixels.release(); this.originalPixels = null; }
      this.activeSubPage = ['search', 'marks_center', 'reading_history'].includes(this.previousSubPage) ? this.previousSubPage : 'none';
      return;
    }
    this.activeSubPage = 'none';
  }

  onBackPress(): boolean {
    if (!this.consentAccepted) {
      if (this.activeSubPage === 'licenses') { this.activeSubPage = 'none'; return true; }
      return false;
    }
    if (this.showPassagePicker) { this.showPassagePicker = false; return true; }
    if (this.showPlusMenuSheet) { this.showPlusMenuSheet = false; return true; }
    if (this.showNewFolderModal) { this.showNewFolderModal = false; return true; }
    if (this.showSearchSetup) { this.showSearchSetup = false; return true; }
    if (this.showScannerModal) { this.showScannerModal = false; return true; }
    if (this.showAddMarkModal) { this.showAddMarkModal = false; return true; }
    if (this.showImportConfirmModal) { this.showImportConfirmModal = false; return true; }
    if (this.activeSubPage !== 'none') { this.navigateBack(); return true; }
    return false;
  }

  build() {
    WithTheme({ colorMode: this.isDarkMode ? ThemeColorMode.DARK : ThemeColorMode.LIGHT }) {
    Stack({ alignContent: Alignment.Bottom }) {
      // 主视图容器
      Column() {
        if (!this.consentAccepted && this.activeSubPage === 'licenses') {
          this.buildThirdPartyNotices();
        } else if (!this.consentAccepted) {
          this.buildFirstUsePage();
        } else if (this.showSearchSetup) {
          this.buildSearchSetup();
        } else if (this.activeSubPage === 'search') {
          this.buildSearchPage();
        } else if (this.activeSubPage === 'reading_original' && this.readingOriginalOffice()) {
          OfficeDocumentReader({ path: this.fullReaderPath, title: this.readingOriginalTitle(), format: this.readingOriginalFormat(),
            initialPage: this.readerPage, dark: this.isDarkMode, favorite: this.favoriteActive,
            highlightJson: JSON.stringify(this.readerHighlightTerms), onBack: () => this.navigateBack(),
            onFavorite: () => this.toggleActiveFavorite(), onSelectPassage: (page: number) => this.beginPassageSelection(page) })
        } else if (this.activeSubPage === 'reading_original' && this.fullReaderPath.length > 0) {
          OriginalDocumentReader({ path: this.fullReaderPath, title: this.readingOriginalTitle(), pageCount: this.readingOriginalPageCount(),
            initialPage: this.readerPage, pageDirection: this.readingDirection, matchPage: this.readerHitPage, matchText: this.readerHighlightText,
            matchContext: this.readerHighlightContext, matchOffset: this.readerHighlightOffset,
            matchBoxes: this.readerHighlightBoxes, matchState: this.readerMatchState,
            pdf: this.readingOriginalFormat() !== 'image', dark: this.isDarkMode,
            favorite: !this.answerOriginMode && this.favoriteActive, savedMarks: !this.answerOriginMode && this.activeDoc !== null
              ? this.userMarks.filter((mark: UserMark) => mark.docId === this.activeDoc?.id) : [],
            onFavorite: () => { if (!this.answerOriginMode) this.toggleActiveFavorite(); },
            onRangeAction: (range: NativeTextRange, type: MarkType) => {
              if (!this.answerOriginMode) this.handleNativeRange(range, type);
            },
            onSelectPassage: (page: number) => { this.beginPassageSelection(page); },
            onMarkTap: (id: string) => { const mark = this.repo.userMarks.find((item: UserMark) => item.id === id); if (mark) this.editMark(mark); },
            onMatchResolved: (page: number, found: boolean) => { this.handleAnswerMatchResolved(page, found); },
            onBack: () => { this.navigateBack(); }, onPageChange: (page: number) => {
              this.readerPage = page;
              if (!this.answerOriginMode && this.activeDoc !== null) {
                const chunk = this.repo.chunks.find((item: ContentChunk) => item.docId === this.activeDoc?.id && item.pageNumber === page);
                this.repo.recordReading(this.activeDoc.id, chunk?.id || '', page);
              }
            } })
        } else if (this.activeSubPage === 'pc_reader') {
          this.buildPcSourcePage();
        } else if (this.activeSubPage === 'answer_reader') {
          this.buildAnswerSourcePage();
        } else if (this.activeSubPage === 'reader') {
          this.buildReaderPage();
        } else if (this.activeSubPage === 'about') {
          this.buildAboutPage();
        } else if (this.activeSubPage === 'licenses') {
          this.buildThirdPartyNotices();
        } else if (this.activeSubPage === 'doc_detail') {
          this.buildDocumentDetailPage();
        } else if (this.activeSubPage === 'folders') {
          this.buildFoldersPage();
        } else if (this.activeSubPage === 'folder_documents') {
          Column() {
            this.buildFolderHeader(this.selectedLibraryFolder);
            this.buildLibraryTab();
          }.width('100%').height('100%')
        } else if (this.activeSubPage === 'search_history' || this.activeSubPage === 'reading_history') {
          this.buildHistoryPage(this.activeSubPage === 'reading_history');
        } else if (this.activeSubPage === 'marks_center') {
          this.buildMarksAndNotesPage();

        } else {
          HdsTabs({ controller: this.tabsController, index: this.currentTab }) {
            TabContent() {
              Column() { this.buildPrimaryHeader(); this.buildHomeTab(); }.width('100%').height('100%')
            }.tabBar(new BottomTabBarStyle($r('app.media.tab_home'), '首页').labelStyle({ selectedColor: '#2563EB', unselectedColor: this.textSecondary() }).iconStyle({ selectedColor: '#2563EB', unselectedColor: this.textSecondary() }))
            TabContent() {
              Column() { this.buildPrimaryHeader(); this.buildLibraryTab(); }.width('100%').height('100%')
            }.tabBar(new BottomTabBarStyle($r('app.media.tab_folder'), '资料库').labelStyle({ selectedColor: '#2563EB', unselectedColor: this.textSecondary() }).iconStyle({ selectedColor: '#2563EB', unselectedColor: this.textSecondary() }))
            TabContent() {
              Column() { this.buildPrimaryHeader(); this.buildSettingsTab(); }.width('100%').height('100%')
            }.tabBar(new BottomTabBarStyle($r('app.media.tab_settings'), '设置').labelStyle({ selectedColor: '#2563EB', unselectedColor: this.textSecondary() }).iconStyle({ selectedColor: '#2563EB', unselectedColor: this.textSecondary() }))
          }
          .width('100%').height('100%')
          .barOverlap(true).vertical(false).barPosition(BarPosition.End).scrollable(false)
          .barFloatingStyle({
            barBottomMargin: 12,
            gradientMask: { maskColor: this.isDarkMode ? '#0B1120' : '#F7F9FC', maskHeight: 92 },
            systemMaterialEffect: { materialType: hdsMaterial.MaterialType.IMMERSIVE, materialLevel: hdsMaterial.MaterialLevel.ADAPTIVE }
          })
          .onChange((index: number) => { this.onPcTabChanged(index); })

        }
      }
      .width('100%')
      .height('100%')
      .padding({ top: this.safeTopInset, bottom: this.safeBottomInset })
      .onAreaChange((oldArea: Area, newArea: Area) => { this.viewportHeight = Number(newArea.height); })

      if (this.repo.storageError.length > 0) {
        Text(this.repo.storageError).fontSize(13).fontColor('#B45309').padding(12)
          .backgroundColor('#FEF3C7').width('92%').margin({ bottom: 100 })
      }

      // 悬浮液态玻璃底部导航栏 (仅在一级页面显示，独立搜索页与阅读页自动隐藏 - PRD 01)


      // 顶部轻量操作反馈提示条
      if (this.toastBannerText.length > 0) {
        Row({ space: 8 }) {
          AppIcon({ name: 'check', iconSize: 16, iconColor: '#10B981', strokeW: 2.2 })
          Text(this.toastBannerText)
            .fontSize(13)
            .fontWeight(FontWeight.Medium)
            .fontColor('#FFFFFF')
        }
        .padding({ left: 16, right: 16, top: 10, bottom: 10 })
        .backgroundColor('rgba(17, 24, 39, 0.88)')
        .borderRadius(20)
        .margin({ bottom: 104 })
        .shadow({ radius: 12, color: 'rgba(0, 0, 0, 0.18)', offsetX: 0, offsetY: 4 })
      }

      // 次级浮层与模态菜单
      if (this.showPlusMenuSheet) {
        this.buildPlusActionSheet();
      }
      if (this.showImportConfirmModal) {
        this.buildImportConfirmationModal();
      }
      if (this.showScannerModal) {
        this.buildDocumentScannerModal();
      }
      if (this.showNewFolderModal) {
        this.buildNewFolderModal();
      }
      if (this.showVersionConflictModal) {
        this.buildVersionStrategyModal();
      }
      if (this.showAddMarkModal) {
        this.buildAddMarkModal();
      }
      if (this.showPassagePicker) { this.buildPassagePicker(); }
    }
    .width('100%')
    .height('100%')
    .expandSafeArea([SafeAreaType.SYSTEM], [SafeAreaEdge.TOP, SafeAreaEdge.BOTTOM])
    .backgroundColor(this.isDarkMode ? '#0B1120' : '#F7F9FC')
    .linearGradient({ angle: 165, colors: this.isDarkMode
      ? [['#0B1120', 0], ['#111C35', 0.45], ['#0B1120', 1]]
      : [['#EBF2FF', 0], ['#F4F7FB', 0.38], ['#F7F9FC', 1]] })
    }
  }

  // ============================================================================
  // 01 首页 (Home Tab - 像素级还原设计图 01 首页)
  // ============================================================================
  @Builder
  buildSearchSetup() {
    Column({ space: 24 }) {
      Row() {
        AppIcon({ name: 'sparkle', iconSize: 28, iconColor: '#2563EB' })
        Blank()
        Text('Local Search').fontSize(14).fontColor(this.textSecondary())
      }.width('100%')
      Column({ space: 12 }) {
        Text(this.aiStatus.isNativeEmbeddingReady ? '智能搜索已准备好' : '正在准备智能搜索').fontSize(30).fontWeight(FontWeight.Bold).fontColor(this.textPrimary())
        Text(this.aiStatus.isNativeEmbeddingReady ? '现在可以描述意思，查找资料中的原文。' : '智能搜索模型已随应用安装，无需下载，也不消耗流量。准备完成后即可按意思查找原文。')
          .fontSize(16).fontColor(this.textSecondary()).lineHeight(26)
      }.width('100%').alignItems(HorizontalAlign.Start)
      if (!this.aiStatus.isNativeEmbeddingReady) {
        if (this.isAIStarting) {
          Row({ space: 12 }) {
            LoadingProgress().width(24).height(24).color('#2563EB')
            Text('正在加载本地搜索模型…').fontSize(14).fontColor(this.textSecondary())
          }.width('100%')
        } else {
          Text(this.searchSetupError || '模型已内置，无需网络。').fontSize(14).fontColor(this.textSecondary())
        }
      }
      Blank()
      if (this.aiStatus.isNativeEmbeddingReady) {
        Button('进入应用').width('100%').height(52).backgroundColor('#2563EB').fontColor('#FFFFFF')
          .onClick(() => { this.aiEngine.completeSetup(); this.showSearchSetup = false; })
      } else {
        Button(this.isAIStarting ? '正在准备' : '重试启动')
          .width('100%').height(52).backgroundColor('#2563EB').fontColor('#FFFFFF').enabled(!this.isAIStarting)
          .onClick(() => { this.startSmartSearch(); })
        Button('稍后准备，先用关键词搜索').width('100%').height(44).backgroundColor(Color.Transparent).fontColor(this.textSecondary())
          .onClick(() => { this.aiEngine.completeSetup(); this.showSearchSetup = false; })
      }
    }.width('100%').height('100%').padding({ left: 28, right: 28, top: 32, bottom: 24 }).alignItems(HorizontalAlign.Start)
  }

  @Builder
  buildPrimaryHeader() {
    Row({ space: 16 }) {
      Column({ space: 5 }) {
        Text(this.currentTab === 0 ? '首页' : this.currentTab === 1 ? '资料库' : '设置')
          .fontSize(28).fontWeight(FontWeight.Bold).fontColor(this.textPrimary())
        Text(this.currentTab === 0 ? '记得意思，也能找到原文' : this.currentTab === 1 ? '所有资料，井然有序' : '按你的习惯使用')
          .fontSize(13).fontColor(this.textSecondary())
      }.alignItems(HorizontalAlign.Start).layoutWeight(1)
      if (this.currentTab === 1) {
        Button({ type: ButtonType.Circle }) {
          AppIcon({ name: 'plus', iconSize: 20, iconColor: '#2563EB' })
        }.width(40).height(40).backgroundColor(this.cardBg()).accessibilityText('添加资料')
          .onClick(() => { this.showToast('本版本仅使用内置公开语料，不导入私人资料'); })
      } else if (this.currentTab === 0) {
        Row({ space: 5 }) {
          AppIcon({ name: 'lock', iconSize: 13, iconColor: '#4B6B94' })
          Text('本机').fontSize(12).fontColor(this.textSecondary())
        }
      }
    }.width('100%').alignItems(VerticalAlign.Center).padding({ left: 24, right: 24, top: 16, bottom: 20 })
  }

  @Builder
  buildHomeTab() {
    Scroll() {
      Column() {


        // 可展开的整理任务进度条 (HOM-03: 记录真实阶段)
        if (this.indexingTasks.length > 0) {
          Column({ space: 6 }) {
            Row({ space: 8 }) {
              AppIcon({ name: 'sparkle', iconSize: 14, iconColor: '#2563EB', strokeW: 1.8, isFilled: true })
              Text('资料整理状态：' + this.indexingTasks[0].docTitle)
                .fontSize(12)
                .fontWeight(FontWeight.Medium)
                .fontColor(this.textPrimary())
                .layoutWeight(1)
                .maxLines(1)
                .textOverflow({ overflow: TextOverflow.Ellipsis })
              Text(this.showTaskBannerExpanded ? '收起' : '详情')
                .fontSize(12)
                .fontColor('#2563EB')
              Button({ type: ButtonType.Circle }) {
                AppIcon({ name: 'close', iconSize: 14, iconColor: this.textSecondary() })
              }.width(28).height(28).backgroundColor(Color.Transparent).accessibilityText('关闭资料整理提示')
                .onClick(() => {
                  this.repo.dismissedTaskBannerIds = this.repo.indexingTasks.map((task: IndexingTask) => task.id);
                  this.repo.persist(); this.showTaskBannerExpanded = false; this.syncStateFromRepo();
                })
            }
            .width('100%')
            .onClick(() => {
              this.showTaskBannerExpanded = !this.showTaskBannerExpanded;
            })

            if (this.showTaskBannerExpanded) {
              Column({ space: 6 }) {
                Text(this.indexingTasks[0].stageDescription)
                  .fontSize(11)
                  .fontColor(this.textSecondary())
                if (this.indexingTasks[0].errorMessage.length > 0) {
                  Row({ space: 8 }) {
                    Text(this.indexingTasks[0].errorMessage)
                      .fontSize(11)
                      .fontColor('#D97706')
                      .layoutWeight(1)
                    Button('重试')
                      .fontSize(11)
                      .fontColor('#FFFFFF')
                      .backgroundColor('#2563EB')
                      .height(24)
                      .borderRadius(12)
                      .onClick(() => {
                        this.repo.retryFailedPages(this.indexingTasks[0].docId).then(() => this.syncStateFromRepo()).catch((error: Error) => this.showToast(error.message));
                        this.syncStateFromRepo();
                        this.showToast('已开始重试，进度将在资料状态中更新');
                      })
                  }
                  .width('100%')
                }
              }
              .width('100%')
              .padding({ top: 4 })
            }
          }
          .width('88%')
          .padding({ left: 14, right: 14, top: 9, bottom: 9 })
          .margin({ top: 4 })
          .backgroundColor(this.isDarkMode ? '#1E293B' : 'rgba(239, 246, 255, 0.85)')
          .borderRadius(14)
          .border({ width: 1, color: this.isDarkMode ? '#334155' : '#BFDBFE' })
        }

        Column({ space: 14 }) {
          Button({ type: ButtonType.Circle }) {
            Column({ space: 10 }) {
              AppIcon({ name: 'search', iconSize: 30, iconColor: this.isDarkMode ? '#BFDBFE' : '#245AC4', strokeW: 2 })
              Text('搜索资料').fontSize(17).fontWeight(FontWeight.Medium).fontColor(this.textPrimary())
            }
          }
          .width(Math.min(148, this.viewportHeight * 0.19)).height(Math.min(148, this.viewportHeight * 0.19))
          .backgroundColor(this.isDarkMode ? '#203450' : '#E2EDFC')
          .linearGradient({ angle: 145, colors: this.isDarkMode ? [['#2B4569', 0], ['#172740', 1]] : [['#FFFFFF', 0], ['#D6E5FC', 1]] })
          .border({ width: 1, color: this.isDarkMode ? '#49617F' : '#FFFFFF' })
          .shadow({ radius: 20, color: this.isDarkMode ? '#22000000' : '#223E6DB0', offsetY: 8 })
          .accessibilityText('搜索本机资料')
          .onClick(() => {
            this.openPcSearchPage();
            setTimeout(() => { this.getUIContext().getFocusController().requestFocus('mainSearchInput'); }, 30);
          })
          Text('记得意思，就从这里找').fontSize(13).fontColor(this.textSecondary())
        }
        .width('100%').height(this.viewportHeight * 0.28)
        .justifyContent(FlexAlign.Center).alignItems(HorizontalAlign.Center)

        Row({ space: 8 }) {
          AppIcon({ name: 'info', iconSize: 15, iconColor: '#2563EB', strokeW: 1.8 })
          Text(this.pcConstantNotice)
            .fontSize(11).fontColor(this.textSecondary()).layoutWeight(1)
        }
        .width('88%')
        .padding({ left: 12, right: 12, top: 8, bottom: 8 })
        .margin({ bottom: 10 })
        .backgroundColor(this.isDarkMode ? '#151F32' : '#EFF6FF')
        .borderRadius(12)

        // 搜索历史区块 (像素级还原设计图 01 首页下方列表)
        Column({ space: 10 }) {
          Row() {
            Text('搜索历史')
              .fontSize(17)
              .fontWeight(FontWeight.Bold)
              .fontColor(this.textPrimary())

            Blank()

            if (this.isManagingHistory) {
              Row({ space: 14 }) {
                Text('清空')
                  .fontSize(13)
                  .fontColor('#DC2626')
                  .onClick(() => {
                    this.repo.clearAllHistory();
                    this.syncStateFromRepo();
                    this.isManagingHistory = false;
                  })
                Text('完成')
                  .fontSize(13)
                  .fontWeight(FontWeight.Medium)
                  .fontColor('#2563EB')
                  .onClick(() => {
                    this.isManagingHistory = false;
                  })
              }
            } else {
              Text('管理')
                .fontSize(13)
                .fontColor(this.textSecondary())
                .onClick(() => {
                  this.isManagingHistory = true;
                })
            }
          }
          .width('100%')
          .padding({ bottom: 4 })

          if (this.repo.hideSensitiveHistoryOnHome) {
            Column({ space: 6 }) {
              Text('已开启首页隐私隐藏')
                .fontSize(14)
                .fontWeight(FontWeight.Medium)
                .fontColor(this.textSecondary())
              Text('点击上方圆形搜索按钮可直接检索')
                .fontSize(12)
                .fontColor(this.textMuted())
            }
            .width('100%')
            .padding(22)
            .backgroundColor(this.cardBg())
            .borderRadius(18)
            .alignItems(HorizontalAlign.Center)
          } else if (this.searchHistory.length === 0) {
            Column({ space: 6 }) {
              Text('暂无历史记录')
                .fontSize(14)
                .fontWeight(FontWeight.Medium)
                .fontColor(this.textSecondary())
              Text('搜索过的内容会显示在这里')
                .fontSize(12)
                .fontColor(this.textMuted())
            }
            .width('100%')
            .padding(24)
            .backgroundColor(this.cardBg())
            .borderRadius(18)
            .alignItems(HorizontalAlign.Center)
          } else {
            Column() {
              ForEach(this.searchHistory.slice(0, this.isManagingHistory ? 100 : 4), (item: SearchHistoryRecord, idx: number) => {
                Column() {
                  Row() {
                    AppIcon({
                      name: 'clock',
                      iconSize: 18,
                      iconColor: this.textMuted(),
                      strokeW: 1.7
                    })
                    .margin({ right: 12 })

                    Column({ space: 3 }) {
                      Text(item.query)
                        .fontSize(15)
                        .fontWeight(FontWeight.Medium)
                        .fontColor(this.textPrimary())
                        .maxLines(1)
                        .textOverflow({ overflow: TextOverflow.Ellipsis })
                      Text(item.timeFormatted)
                        .fontSize(12)
                        .fontColor(this.textMuted())
                    }
                    .alignItems(HorizontalAlign.Start)
                    .layoutWeight(1)

                    if (this.isManagingHistory) {
                      Row() {
                        AppIcon({ name: 'close', iconSize: 16, iconColor: '#EF4444', strokeW: 2.0 })
                      }
                      .padding(6)
                      .onClick(() => {
                        this.repo.deleteSingleHistory(item.id);
                        this.syncStateFromRepo();
                      })
                    } else {
                      AppIcon({
                        name: 'chevron_right',
                        iconSize: 16,
                        iconColor: this.textMuted(),
                        strokeW: 1.8
                      })
                    }
                  }
                  .width('100%')
                  .padding({ left: 16, right: 16, top: 13, bottom: 13 })
                  .onClick(() => {
                    if (!this.isManagingHistory) {
                      this.openHistorySearch(item);
                    }
                  })

                  if (idx < Math.min(this.searchHistory.length, this.isManagingHistory ? 100 : 4) - 1) {
                    Divider()
                      .color(this.borderSubtle())
                      .strokeWidth(0.6)
                      .margin({ left: 46, right: 16 })
                  }
                }
              })
            }
            .width('100%')
            .backgroundColor(this.isDarkMode ? 'rgba(21, 31, 50, 0.85)' : 'rgba(255, 255, 255, 0.78)')
            .borderRadius(20)
            .border({ width: 1, color: this.isDarkMode ? '#1E293B' : 'rgba(255, 255, 255, 0.9)' })
          }
        }
        .width('100%')
        .padding({ left: 24, right: 24 })

        if (this.searchHistory.length > 4 && !this.isManagingHistory) {
          Text('查看全部搜索历史').fontSize(13).fontColor('#2563EB').padding(10)
            .onClick(() => { this.activeSubPage = 'search_history'; })
        }

        // 次级快捷入口：收藏批注与最近阅读 (PRD 01 默认规则：保持较低视觉权重呈现)
        Row({ space: 12 }) {
          Row({ space: 8 }) {
            AppIcon({ name: 'bookmark', iconSize: 16, iconColor: '#2563EB', strokeW: 1.8 })
            Text('收藏与笔记')
              .fontSize(13)
              .fontWeight(FontWeight.Medium)
              .fontColor(this.textSecondary())
            Blank()
            AppIcon({ name: 'chevron_right', iconSize: 14, iconColor: this.textMuted(), strokeW: 1.8 })
          }
          .layoutWeight(1)
          .padding({ left: 14, right: 12, top: 11, bottom: 11 })
          .backgroundColor(this.isDarkMode ? 'rgba(21, 31, 50, 0.7)' : 'rgba(255, 255, 255, 0.65)')
          .borderRadius(14)
          .onClick(() => {
            this.activeSubPage = 'marks_center';
          })

          Row({ space: 8 }) {
            AppIcon({ name: 'doc_text', iconSize: 16, iconColor: '#2563EB', strokeW: 1.8 })
            Text('最近阅读')
              .fontSize(13)
              .fontWeight(FontWeight.Medium)
              .fontColor(this.textSecondary())
            Blank()
            AppIcon({ name: 'chevron_right', iconSize: 14, iconColor: this.textMuted(), strokeW: 1.8 })
          }
          .layoutWeight(1)
          .padding({ left: 14, right: 12, top: 11, bottom: 11 })
          .backgroundColor(this.isDarkMode ? 'rgba(21, 31, 50, 0.7)' : 'rgba(255, 255, 255, 0.65)')
          .borderRadius(14)
          .onClick(() => {
            this.activeSubPage = 'reading_history';
          })
        }
        .width('100%')
        .padding({ left: 24, right: 24, top: 14, bottom: 124 })
      }
      .width('100%')
    }
    .align(Alignment.TopStart)
    .scrollBar(BarState.Off)
    .width('100%')
    .layoutWeight(1)
  }

  // ============================================================================
  // 02 资料库 (Library Tab - 像素级还原设计图 02 资料库)
  // ============================================================================
  @Builder
  buildFolderHeader(title: string) {
    Row({ space: 12 }) {
      Button({ type: ButtonType.Circle }) { AppIcon({ name: 'back', iconSize: 22, iconColor: this.textPrimary() }) }
        .width(40).height(40).backgroundColor(Color.Transparent)
        .onClick(() => { this.activeSubPage = this.activeSubPage === 'folder_documents' ? 'folders' : 'none'; this.selectedLibraryFolder = ''; })
      Text(title).fontSize(22).fontWeight(FontWeight.Bold).fontColor(this.textPrimary()).layoutWeight(1)
      Button({ type: ButtonType.Circle }) { AppIcon({ name: 'plus', iconSize: 22, iconColor: '#2563EB' }) }
        .width(40).height(40).backgroundColor(this.cardBg()).onClick(() => { this.showNewFolderModal = true; })
    }.width('100%').padding({ left: 16, right: 24, top: 16, bottom: 20 })
  }

  @Builder
  buildFoldersPage() {
    Column() {
      this.buildFolderHeader('文件夹');
      if (this.folders.length === 0) {
        Text('创建文件夹，让资料更有条理').fontSize(14).fontColor(this.textSecondary()).padding(24)
      } else {
        Grid() {
          ForEach(this.folders, (folder: FolderCategory) => {
            GridItem() {
              Column({ space: 12 }) {
                FolderGraphic({ primaryColor: folder.colorHex, secondaryColor: folder.tintBgHex, folderWidth: 46, folderHeight: 36 })
                Text(folder.name).fontSize(16).fontWeight(FontWeight.Medium).fontColor(this.textPrimary()).maxLines(2)
                Text(folder.docCount + ' 份资料').fontSize(12).fontColor(this.textSecondary())
              }.width('100%').height(144).padding(18).alignItems(HorizontalAlign.Start).borderRadius(20).backgroundColor(this.cardBg())
                .onClick(() => { this.selectedLibraryFolder = folder.name; this.activeSubPage = 'folder_documents'; })
            }
          }, (folder: FolderCategory) => folder.id)
        }.columnsTemplate('1fr 1fr').columnsGap(12).rowsGap(12).padding({ left: 24, right: 24, bottom: 24 }).layoutWeight(1)
      }
    }.width('100%').height('100%').alignItems(HorizontalAlign.Start)
  }

  @Builder
  buildLibraryTab() {
    List({ space: 10 }) {
      ListItem() {
      Column({ space: 18 }) {


        if (this.activeSubPage !== 'folder_documents') {
        this.buildOfflinePackages()
        // 用户资料占用与实际资料数量
        Column({ space: 8 }) {
          Row() {
            Text('已用 ' + this.storageUsedLabel)
              .fontSize(18)
              .fontWeight(FontWeight.Bold)
              .fontColor(this.textPrimary())

            Blank()

            Row({ space: 4 }) {
              AppIcon({ name: 'check', iconSize: 13, iconColor: '#10B981', strokeW: 2.2 })
              Text(this.documents.length + ' 份资料')
                .fontSize(12)
                .fontWeight(FontWeight.Medium)
                .fontColor('#10B981')
            }
            .padding({ left: 10, right: 10, top: 4, bottom: 4 })
            .backgroundColor(this.isDarkMode ? 'rgba(16, 185, 129, 0.15)' : '#E8F8F0')
            .borderRadius(12)
          }
          .width('100%')

          Text('保存在本机的资料').width('100%').textAlign(TextAlign.Start)
            .fontSize(12)
            .fontColor(this.textSecondary())
        }
        .width('88%')
        .padding({ left: 18, right: 18, top: 16, bottom: 16 })
        .backgroundColor(this.isDarkMode ? '#151F32' : 'rgba(255, 255, 255, 0.88)')
        .borderRadius(20)
        .border({ width: 1, color: this.isDarkMode ? '#1E293B' : 'rgba(255, 255, 255, 0.95)' })
        .shadow({ radius: 12, color: 'rgba(15, 23, 42, 0.04)', offsetX: 0, offsetY: 4 })

        Row() {
          Text('文件夹').fontSize(17).fontWeight(FontWeight.Bold).fontColor(this.textPrimary())
          Blank()
          Button({ type: ButtonType.Circle }) {
            AppIcon({ name: 'grid', iconSize: 18, iconColor: this.textSecondary() })
          }.width(40).height(40).backgroundColor(Color.Transparent).accessibilityText('查看全部文件夹')
            .onClick(() => { this.activeSubPage = 'folders'; })
        }.width('100%').padding({ left: 24, right: 20 })
        if (this.folders.length > 0) {
          Row({ space: 12 }) {
            ForEach(this.folders.slice(0, 2), (folder: FolderCategory) => {
              Column({ space: 8 }) {
                FolderGraphic({ primaryColor: folder.colorHex, secondaryColor: folder.tintBgHex, folderWidth: 38, folderHeight: 30 })
                Text(folder.name).fontSize(15).fontColor(this.textPrimary()).maxLines(1).textOverflow({ overflow: TextOverflow.Ellipsis })
                Text(folder.docCount + ' 份资料').fontSize(12).fontColor(this.textMuted())
              }.layoutWeight(1).alignItems(HorizontalAlign.Start).padding(16).borderRadius(18).backgroundColor(this.cardBg())
                .onClick(() => { this.selectedLibraryFolder = folder.name; this.activeSubPage = 'folder_documents'; })
            })
            if (this.folders.length === 1) { Blank().layoutWeight(1) }
          }.width('100%').padding({ left: 24, right: 24 })
        } else {
          Text('还没有文件夹，可用右上角 + 创建').fontSize(13).fontColor(this.textMuted()).width('100%').padding({ left: 24, right: 24 })
        }
        }
        // 资料库只保留“全部资料”；导入中的条目在同一列表内显示进度。
        Row() {
          Text(this.activeSubPage === 'folder_documents' ? '文件夹中的资料' : '全部资料')
            .fontSize(17)
            .fontWeight(FontWeight.Bold)
            .fontColor(this.textPrimary())
          Blank()
          Text(this.documents.length + ' 份')
            .fontSize(13)
            .fontColor(this.textSecondary())
        }
        .width('100%')
        .padding({ left: 24, right: 24, top: 4 })

        if (this.documents.length === 0 || (this.activeSubPage === 'folder_documents' && !this.documents.some((doc: DocumentEntity) => doc.folderName === this.selectedLibraryFolder || doc.folderName.startsWith(this.selectedLibraryFolder + '/')))) {
          Text(this.activeSubPage === 'folder_documents' ? '这个文件夹还没有资料' : '个人资料库为空。已导入的离线资料包可在上方单独选择。')
            .fontSize(14).fontColor(this.textSecondary()).width('100%').padding({ left: 24, right: 24, top: 12 })
        }
      }.width('100%')
      }
          LazyForEach(this.librarySource,
            (doc: DocumentEntity) => {
              ListItem() {
              Row() {
                // 左侧浅蓝圆角方块文档矢量图标
                Row() {
                  AppIcon({ name: 'doc_text', iconSize: 20, iconColor: '#3B82F6', strokeW: 1.8 })
                }
                .width(40)
                .height(40)
                .justifyContent(FlexAlign.Center)
                .backgroundColor(this.isDarkMode ? '#1E293B' : '#EFF6FF')
                .borderRadius(12)
                .margin({ right: 12 })

                Column({ space: 3 }) {
                  Row({ space: 6 }) {
                    Text(doc.title)
                      .fontSize(15)
                      .layoutWeight(1)
                      .fontWeight(FontWeight.Bold)
                      .fontColor(this.textPrimary())
                      .maxLines(1)
                      .textOverflow({ overflow: TextOverflow.Ellipsis })

                    if (doc.format === 'xlsx' || doc.format === 'pptx' || doc.format === 'ppt') {
                      Text(doc.format === 'xlsx' ? '表格' : '演示文稿')
                        .flexShrink(0)
                        .fontSize(10)
                        .fontColor('#047857')
                        .padding({ left: 6, right: 6, top: 1, bottom: 1 })
                        .backgroundColor('#D1FAE5')
                        .borderRadius(6)
                    }
                    if (!doc.isLatestVersion) {
                      Text('历史旧版')
                        .flexShrink(0)
                        .fontSize(10)
                        .fontColor('#B45309')
                        .padding({ left: 6, right: 6, top: 1, bottom: 1 })
                        .backgroundColor('#FEF3C7')
                        .borderRadius(6)
                    } else if (doc.saveMode === 'linked') {
                      Text('关联原件')
                        .flexShrink(0)
                        .fontSize(10)
                        .fontColor('#2563EB')
                        .padding({ left: 6, right: 6, top: 1, bottom: 1 })
                        .backgroundColor('#EFF6FF')
                        .borderRadius(6)
                    }
                  }.width('100%')

                  Text(doc.accessibilityStatus !== 'accessible' ? '原文件暂不可用，请重新关联' : doc.indexStatus === 'indexing' ? '正在导入' : doc.indexStatus === 'partially_searchable' ? '部分内容已可搜索' : '已加入资料库')
                    .fontSize(12)
                    .fontColor(
                      doc.accessibilityStatus !== 'accessible' || doc.indexStatus === 'partially_searchable' ? '#D97706'
                        : doc.indexStatus === 'indexing' ? '#2563EB' : this.textMuted()
                    )
                    .maxLines(1)
                    .textOverflow({ overflow: TextOverflow.Ellipsis })

                  if (this.activeImportTask(doc.id)) {
                    Column({ space: 4 }) {
                      Progress({ value: this.importPercent(doc.id), total: 100, type: ProgressType.Linear })
                        .width('100%')
                        .height(4)
                        .color('#2563EB')
                        .backgroundColor(this.isDarkMode ? '#1E293B' : '#E5E7EB')
                      Row() {
                        Text(this.importLabel(doc.id))
                          .fontSize(11)
                          .fontColor(this.textSecondary())
                          .layoutWeight(1)
                          .maxLines(1)
                          .textOverflow({ overflow: TextOverflow.Ellipsis })
                        Text(this.importPercent(doc.id) + '%')
                          .fontSize(11)
                          .fontColor('#2563EB')
                      }.width('100%')
                    }
                    .width('100%')
                    .margin({ top: 6 })
                  }
                }
                .alignItems(HorizontalAlign.Start)
                .layoutWeight(1)

                AppIcon({ name: 'chevron_right', iconSize: 16, iconColor: this.textMuted(), strokeW: 1.8 })
              }
              .width('100%')
              .padding({ left: 16, right: 16, top: 14, bottom: 14 })
              .backgroundColor(this.isDarkMode ? '#151F32' : 'rgba(255, 255, 255, 0.88)')
              .borderRadius(18)
              .border({ width: 1, color: this.isDarkMode ? '#1E293B' : 'rgba(255, 255, 255, 0.95)' })
              .shadow({ radius: 8, color: 'rgba(15, 23, 42, 0.03)', offsetX: 0, offsetY: 2 })
              .onClick(() => {
                this.openDocumentDetail(doc);
              })
              }.padding({ left: 24, right: 24 })
            }, (doc: DocumentEntity) => this.librarySource.key(doc)
          )
    }
    .cachedCount(2)
    .padding({ bottom: 124 })
    .scrollBar(BarState.Off)
    .width('100%')
    .layoutWeight(1)
  }

  // ============================================================================
  // 03 独立搜索结果页 (Search Results Page - 像素级还原设计图 03 搜索结果)
  // ============================================================================
  @Builder
  buildPcSearchBody() {
    if (this.answerResult !== null) {
      this.buildAnswerResultBody();
    } else if (this.pcBusy) {
      Column({ space: 12 }) {
        LoadingProgress().width(28).height(28).color('#2563EB')
        Text(this.pcStatus === 'checking_health' ? '正在检查本机模型…' : '正在等待手机本地检索…')
          .fontSize(14).fontColor(this.textSecondary())
        Button('取消等待').fontSize(13).fontColor('#2563EB').backgroundColor(this.cardBg())
          .onClick(() => { this.cancelPcSearch(); })
      }
      .width('100%').padding({ top: 72 }).alignItems(HorizontalAlign.Center)
    } else if (this.pcErrorCode.length > 0) {
      Column({ space: 10 }) {
        AppIcon({ name: 'info', iconSize: 34, iconColor: '#D97706', strokeW: 1.8 })
        Text('本机检索未完成').fontSize(15).fontWeight(FontWeight.Medium).fontColor(this.textPrimary())
        Text(this.pcErrorText || '本机模型或语料暂不可用')
          .fontSize(13).fontColor(this.textSecondary()).textAlign(TextAlign.Center)
          .padding({ left: 32, right: 32 })
        Text('错误码：' + this.pcErrorCode).fontSize(11).fontColor(this.textMuted())
        Row({ space: 10 }) {
          Button('重试').fontSize(13).fontColor('#FFFFFF').backgroundColor('#2563EB')
            .height(34).borderRadius(17).onClick(() => { this.retryPcSearch(); })
          Button('清空').fontSize(13).fontColor('#2563EB').backgroundColor(this.cardBg())
            .height(34).borderRadius(17).onClick(() => { this.clearPcSearch(); })
          Button('检查服务').fontSize(13).fontColor('#2563EB').backgroundColor(this.cardBg())
            .height(34).borderRadius(17).onClick(() => { this.checkPcHealth(); })
        }
        Text('未使用本地搜索或 fixture 回退。').fontSize(12).fontColor(this.textSecondary())
      }
      .width('100%').padding({ top: 48 }).alignItems(HorizontalAlign.Center)
    } else if (!this.pcHasSearched) {
      Column({ space: 10 }) {
        Text(this.pcNotice || '输入内容后点击“搜索”').fontSize(16).fontColor(this.textPrimary())
        Text('输入内容后才运行本机语义检索。')
          .fontSize(13).fontColor(this.textSecondary()).textAlign(TextAlign.Center)
      }.width('100%').padding({ top: 64, left: 24, right: 24 })
    } else if (this.pcCandidates.length === 0) {
      Column({ space: 10 }) {
        AppIcon({ name: 'search', iconSize: 38, iconColor: this.textMuted(), strokeW: 1.8 })
        Text(this.pcNotice || '本机未找到候选').fontSize(15).fontWeight(FontWeight.Medium)
          .fontColor(this.textPrimary()).margin({ top: 6 })
        Text('可修改输入后在手机上重试。本库有 12 条公开条款。')
          .fontSize(13).fontColor(this.textSecondary()).textAlign(TextAlign.Center)
          .padding({ left: 32, right: 32 })
        Button('重试').fontSize(13).fontColor('#2563EB').backgroundColor('#EFF6FF')
          .height(34).borderRadius(17).onClick(() => { this.retryPcSearch(); })
      }
      .width('100%').padding({ top: 72 }).alignItems(HorizontalAlign.Center)
    } else {
      List({ space: 12, scroller: this.searchListScroller }) {
        if (this.pcNotice) {
          ListItem() {
            Text(this.pcNotice).fontSize(12).fontColor(this.textSecondary()).padding(8)
          }
        }
        ForEach(this.pcCandidates, (candidate: PcBridgeCandidate) => {
          ListItem() {
            this.buildPcResultCard(candidate);
          }
        }, (candidate: PcBridgeCandidate) => candidate.article_id)
        ListItem() {
          Text(this.pcNotice || '请核对原文和来源')
            .fontSize(12).fontColor(this.textMuted()).width('100%').textAlign(TextAlign.Center)
            .padding({ top: 4, bottom: 12 })
        }
      }
      .width('100%').layoutWeight(1)
      .padding({ left: 20, right: 20, bottom: 28 })
      .scrollBar(BarState.Off)
    }
  }

  @Builder
  buildPcResultCard(candidate: PcBridgeCandidate) {
    Column({ space: 10 }) {
      Row({ space: 6 }) {
        Text('本机检索候选')
          .fontSize(11).fontWeight(FontWeight.Medium).fontColor('#1D4ED8')
          .padding({ left: 9, right: 9, top: 3, bottom: 3 })
          .backgroundColor('#DBEAFE').borderRadius(8)
        if (candidate.truncated) {
          Text('片段截断').fontSize(11).fontColor(this.textSecondary())
            .padding({ left: 8, right: 8, top: 3, bottom: 3 })
            .backgroundColor(this.bgPrimary()).borderRadius(8)
        }
      }.width('100%')

      Row({ space: 8 }) {
        AppIcon({ name: 'doc_text', iconSize: 17, iconColor: '#4B6B94', strokeW: 1.8 })
        Text(candidate.doc_title)
          .fontSize(15).fontWeight(FontWeight.Bold).fontColor(this.textPrimary())
          .layoutWeight(1).maxLines(1).textOverflow({ overflow: TextOverflow.Ellipsis })
        Text(candidate.version_id).fontSize(11).fontColor(this.textMuted()).maxLines(1)
      }.width('100%')

      Text(candidate.snippet)
        .fontSize(15).lineHeight(23).fontColor(this.isDarkMode ? '#E2E8F0' : '#1F2937')
        .width('100%').padding({ left: 4, right: 4, top: 2, bottom: 2 })
        .backgroundColor(this.isDarkMode ? 'rgba(37, 99, 235, 0.12)' : 'rgba(219, 234, 254, 0.35)')
        .borderRadius(6)

      Text(candidate.truncated ? '片段为原文前缀，阅读页可看全文' : '已展示完整原文')
        .fontSize(11).fontColor(this.textMuted()).width('100%')

      Row() {
        Text('第 ' + candidate.pdf_page_start + ' 页 · ' + candidate.article_no
          + (candidate.chapter ? ' · ' + candidate.chapter : ''))
          .fontSize(12).fontColor(this.textMuted()).layoutWeight(1)
        AppIcon({ name: 'chevron_right', iconSize: 15, iconColor: this.textMuted(), strokeW: 1.8 })
      }.width('100%').padding({ top: 2 })

      Text('来源：' + candidate.source_url).fontSize(11).fontColor(this.textMuted())
        .width('100%').maxLines(2).textOverflow({ overflow: TextOverflow.Ellipsis })
    }
    .width('100%').padding(16).backgroundColor(this.cardBg()).borderRadius(18)
    .border({ width: 1, color: this.isDarkMode ? '#1E293B' : 'rgba(255, 255, 255, 0.95)' })
    .shadow({ radius: 10, color: 'rgba(15, 23, 42, 0.04)', offsetX: 0, offsetY: 3 })
    .onClick(() => { this.openPcSource(candidate); })
  }

  @Builder
  buildPcSourcePage() {
    Column() {
      Row({ space: 10 }) {
        Row({ space: 4 }) {
          AppIcon({ name: 'back', iconSize: 20, iconColor: '#2563EB', strokeW: 2.0 })
          Text('返回结果').fontSize(14).fontWeight(FontWeight.Medium).fontColor('#2563EB')
        }.onClick(() => { this.navigateBack(); })

        Text(this.pcActiveCandidate?.doc_title || '条款原文')
          .fontSize(15).fontWeight(FontWeight.Bold).fontColor(this.textPrimary())
          .layoutWeight(1).textAlign(TextAlign.Center).maxLines(1)
          .textOverflow({ overflow: TextOverflow.Ellipsis })
      }
      .width('100%').padding({ left: 24, right: 24, top: 20, bottom: 16 })

      Scroll() {
        Column({ space: 14 }) {
          Row({ space: 6 }) {
            Text('本机检索候选').fontSize(11).fontColor('#1D4ED8')
              .padding({ left: 9, right: 9, top: 3, bottom: 3 })
              .backgroundColor('#DBEAFE').borderRadius(8)
            Text('需核对原文').fontSize(11).fontColor('#B45309')
              .padding({ left: 8, right: 8, top: 3, bottom: 3 })
              .backgroundColor('#FEF3C7').borderRadius(8)
          }.width('100%')

          Text(this.pcActiveCandidate?.doc_title || '')
            .fontSize(18).fontWeight(FontWeight.Bold).fontColor(this.textPrimary())
            .width('100%')
          Text('第 ' + (this.pcActiveCandidate?.pdf_page_start || 0) + ' 页 · '
            + (this.pcActiveCandidate?.article_no || '') + ' · '
            + (this.pcActiveCandidate?.version_id || ''))
            .fontSize(12).fontColor(this.textMuted()).width('100%')
          Text(this.pcActiveCandidate?.full_text || '')
            .fontSize(15).lineHeight(25).fontColor(this.isDarkMode ? '#E2E8F0' : '#1F2937')
            .width('100%')
          Text('来源：' + (this.pcActiveCandidate?.source_url || ''))
            .fontSize(12).fontColor(this.textMuted()).width('100%')
          Text(this.pcConstantNotice)
            .fontSize(12).fontColor(this.textSecondary()).width('100%')
        }
        .width('100%').padding({ left: 24, right: 24, bottom: 40 })
        .alignItems(HorizontalAlign.Start)
      }
      .layoutWeight(1).scrollBar(BarState.Off).width('100%')
    }
    .width('100%').height('100%')
  }

  @Builder
  buildOfflinePackages() {
    Column({ space: 8 }) {
      Row() {
        Text('离线资料包').fontSize(17).fontWeight(FontWeight.Bold).fontColor(this.textPrimary())
        Blank()
        Button('导入').fontSize(12).height(32).enabled(!this.importBusy && !this.packageImportBusy)
          .onClick(() => { this.chooseImport(); })
      }.width('100%')
      ForEach(this.publishedPackages, (record: CorpusPackageRecord) => {
        Button((record.documents[0]?.title ?? '资料包') + ' · ' + (record.documents[0]?.version_id.slice(0, 8) ?? ''))
          .width('100%').height(36).fontSize(12)
          .fontColor(this.textPrimary())
          .backgroundColor(this.activePackageId === record.package_id ? (this.isDarkMode ? '#203A64' : '#DBEAFE') : this.cardBg())
          .enabled(!this.importBusy && !this.packageImportBusy)
          .onClick(() => { this.selectOfflinePackage(record.package_id); })
      }, (record: CorpusPackageRecord) => record.package_id)
      if (this.packageImportNotice.length > 0) {
        Text(this.packageImportNotice).fontSize(12).fontColor(this.textSecondary()).width('100%')
      }
    }.width('88%').alignItems(HorizontalAlign.Start).padding(14).backgroundColor(this.cardBg()).borderRadius(16)
  }

  @Builder
  buildAnswerResultBody() {
    if (this.answerResult !== null) {
      if (this.answerResult.mode === 'no_support') {
        Column({ space: 10 }) {
          AppIcon({ name: 'search', iconSize: 38, iconColor: this.textMuted(), strokeW: 1.8 })
          Text(this.answerFlowNotice.length > 0 ? this.answerFlowNotice
            : this.answerResult.notice !== undefined && this.answerResult.notice.length > 0
              ? this.answerResult.notice : '未找到可支撑该问题的原文')
            .fontSize(15).fontWeight(FontWeight.Medium).fontColor(this.textPrimary())
            .textAlign(TextAlign.Center).padding({ left: 32, right: 32 })
          Row({ space: 10 }) {
            Button('重试').fontSize(13).fontColor('#FFFFFF').backgroundColor('#2563EB')
              .height(34).borderRadius(17).onClick(() => { this.retryPcSearch(); })
            Button('退出').fontSize(13).fontColor('#2563EB').backgroundColor(this.cardBg())
              .height(34).borderRadius(17).onClick(() => { this.clearAnswerDemo(); })
          }
        }
        .width('100%').padding({ top: 64 }).alignItems(HorizontalAlign.Center)
      } else {
        List({ space: 12, scroller: this.searchListScroller }) {
          ListItem() {
            this.buildAnswerMetaBar()
          }
          if (this.answerFlowNotice.length > 0) {
            ListItem() {
              this.buildAnswerFlowNoticeBar()
            }
          }
          ForEach(this.answerResult.groups, (group: AnswerGroup) => {
            ListItem() {
              AnswerGroupCard({
                group: group,
                dark: this.isDarkMode,
                selectedSourceId: this.answerHighlightSourceId,
                onClickItem: (sourceId: string) => { this.onAnswerCite(group, sourceId); }
              })
            }
          }, (group: AnswerGroup) => group.group_id + ':' + group.completeness + ':' + (group.missing_note ?? '') + ':' + group.summary.status + ':' + group.summary.text.length + ':' + group.items.map((it: AnswerItem) => it.source_id + '=' + it.role_tag).join(','))
        }
        .width('100%').layoutWeight(1)
        .padding({ left: 20, right: 20, bottom: 28 })
        .scrollBar(BarState.Off)
      }
    }
  }

  @Builder
  buildAnswerMetaBar() {
    if (this.answerScenario === 'live') {
      Row({ space: 8 }) {
        Text('Sag2').fontSize(11).fontWeight(FontWeight.Bold).fontColor('#1D4ED8')
          .padding({ left: 9, right: 9, top: 3, bottom: 3 })
          .backgroundColor('#DBEAFE').borderRadius(8)
        Text(this.isSearching ? '首批候选 · 核对中' : '核对结果 · 待回看原件')
          .fontSize(12).fontColor(this.textSecondary()).layoutWeight(1)
        Text('退出').fontSize(12).fontColor('#2563EB').padding(6)
          .onClick(() => { this.clearAnswerDemo(); })
      }
      .width('100%').padding(10)
      .backgroundColor(this.isDarkMode ? 'rgba(37, 99, 235, 0.12)' : '#EFF6FF').borderRadius(12)
    } else {
      this.buildAnswerDemoBar()
    }
  }

  @Builder
  buildAnswerFlowNoticeBar() {
    Row({ space: 8 }) {
      AppIcon({ name: 'info', iconSize: 16, iconColor: '#B45309', strokeW: 2.0 })
      Text(this.answerFlowNotice).fontSize(12).lineHeight(18).fontColor('#92400E').layoutWeight(1)
    }
    .width('100%').padding(10)
    .backgroundColor(this.isDarkMode ? 'rgba(180, 83, 9, 0.18)' : '#FEF3C7').borderRadius(12)
  }

  @Builder
  buildAnswerDemoBar() {
    Row({ space: 8 }) {
      Text('演示夹具').fontSize(11).fontWeight(FontWeight.Bold).fontColor('#7C3AED')
        .padding({ left: 9, right: 9, top: 3, bottom: 3 })
        .backgroundColor(this.isDarkMode ? 'rgba(124,58,237,0.2)' : '#EDE9FE').borderRadius(8)
      Text(this.answerResult !== null && this.answerResult.notice !== undefined
        && this.answerResult.notice.length > 0
        ? this.answerResult.notice : '非真实检索产物，仅用于 UI 自检')
        .fontSize(12).fontColor(this.textSecondary()).layoutWeight(1)
      Text('退出').fontSize(12).fontColor('#2563EB').padding(6)
        .onClick(() => { this.clearAnswerDemo(); })
    }
    .width('100%').padding(10)
    .backgroundColor(this.isDarkMode ? 'rgba(124,58,237,0.10)' : '#F5F3FF').borderRadius(12)
  }

  @Builder
  buildAnswerSourcePage() {
    Column() {
      Row({ space: 10 }) {
        Row({ space: 4 }) {
          AppIcon({ name: 'back', iconSize: 20, iconColor: '#2563EB', strokeW: 2.0 })
          Text('返回答案组').fontSize(14).fontWeight(FontWeight.Medium).fontColor('#2563EB')
        }.onClick(() => { this.navigateBack(); })

        Text(this.answerActiveItem?.doc_title || '条款原文')
          .fontSize(15).fontWeight(FontWeight.Bold).fontColor(this.textPrimary())
          .layoutWeight(1).textAlign(TextAlign.Center).maxLines(1)
          .textOverflow({ overflow: TextOverflow.Ellipsis })
      }
      .width('100%').padding({ left: 24, right: 24, top: 20, bottom: 16 })

      Scroll() {
        Column({ space: 14 }) {
          Row({ space: 6 }) {
            Text('[' + (this.answerActiveItem?.source_id || 'S1') + ']')
              .fontSize(11).fontColor('#1D4ED8')
              .padding({ left: 9, right: 9, top: 3, bottom: 3 })
              .backgroundColor('#DBEAFE').borderRadius(8)
            if (this.answerActiveItem?.role_tag) {
              Text(this.answerActiveItem?.role_tag || '').fontSize(11).fontColor('#B45309')
                .padding({ left: 8, right: 8, top: 3, bottom: 3 })
                .backgroundColor('#FEF3C7').borderRadius(8)
            }
          }.width('100%')

          Text(this.answerActiveItem?.doc_title || '')
            .fontSize(18).fontWeight(FontWeight.Bold).fontColor(this.textPrimary()).width('100%')
          Text('第 ' + (this.answerActiveItem?.pdf_page_start ?? 0) + ' 页 · '
            + (this.answerActiveItem?.article_no || '') + ' · '
            + (this.answerActiveItem?.version_id || ''))
            .fontSize(12).fontColor(this.textMuted()).width('100%')
          Text(this.answerActiveItem?.full_text || '')
            .fontSize(15).lineHeight(25).fontColor(this.isDarkMode ? '#E2E8F0' : '#1F2937')
            .width('100%')
          if (this.answerActiveItem?.truncated) {
            Text('片段为原文前缀摘录（演示夹具，非完整原文）')
              .fontSize(12).fontColor(this.textMuted()).width('100%')
          }
          Text('来源：' + (this.answerActiveItem?.source_url || ''))
            .fontSize(12).fontColor(this.textMuted()).width('100%')
          Text(this.pcConstantNotice)
            .fontSize(12).fontColor(this.textSecondary()).width('100%')
        }
        .width('100%').padding({ left: 24, right: 24, bottom: 40 })
        .alignItems(HorizontalAlign.Start)
      }
      .layoutWeight(1).scrollBar(BarState.Off).width('100%')
    }
    .width('100%').height('100%')
  }

  @Builder
  buildSearchPage() {
    Column() {
      // 顶部返回按钮与胶囊搜索框
      Row({ space: 10 }) {
        Row() {
          AppIcon({ name: 'back', iconSize: 22, iconColor: this.textPrimary(), strokeW: 2.0 })
        }
        .width(36)
        .height(36)
        .justifyContent(FlexAlign.Center)
        .onClick(() => {
          this.navigateBack();
        })

        Row({ space: 8 }) {
          TextInput({ text: this.searchQuery, placeholder: '描述你记得的内容' })
            .id('mainSearchInput')
            .accessibilityText('描述你记得的内容，提交后搜索本机公开语料')
            .fontSize(15)
            .fontColor(this.textPrimary())
            .placeholderColor(this.textMuted())
            .backgroundColor('transparent')
            .layoutWeight(1)
            .defaultFocus(true)
            .onChange((val: string, preview?: PreviewText) => { this.scheduleSearch(val, !!preview?.value); })
            .onSubmit(() => {
              this.triggerPcSearch();
            })

          if (this.searchQuery.length > 0) {
            Row() {
              AppIcon({ name: 'close', iconSize: 12, iconColor: '#6B7280', strokeW: 2.0 })
            }
            .width(20)
            .height(20)
            .borderRadius(10)
            .backgroundColor(this.isDarkMode ? '#334155' : '#E5E7EB')
            .justifyContent(FlexAlign.Center)
            .onClick(() => {
              this.clearPcSearch();
            })
          }
        }
        .layoutWeight(1)
        .height(42)
        .padding({ left: 16, right: 12 })
        .backgroundColor(this.isDarkMode ? '#151F32' : 'rgba(255, 255, 255, 0.92)')
        .borderRadius(21)
        .border({ width: 1, color: this.isDarkMode ? '#334155' : '#E2E8F0' })
        .shadow({ radius: 8, color: 'rgba(15, 23, 42, 0.04)', offsetX: 0, offsetY: 2 })
      }
      .width('100%')
      .padding({ left: 16, right: 20, top: 16, bottom: 12 })

      // PC 固定语料与手动控制
      Scroll() {
        Row({ space: 8 }) {
          Text(this.answerFlow !== null ? '离线资料包 · 本地模型' : '内置公开语料 12 条')
            .fontSize(13).fontWeight(FontWeight.Bold).fontColor('#1D4ED8')
            .padding({ left: 15, right: 15, top: 7, bottom: 7 })
            .backgroundColor(this.isDarkMode ? '#1E3A8A' : '#DCEBFF')
            .borderRadius(16).border({ width: 1, color: '#93C5FD' })

          Text('Top 4')
            .fontSize(13)
            .fontWeight(this.pcTopK === 4 ? FontWeight.Bold : FontWeight.Regular)
            .fontColor(this.pcTopK === 4 ? '#1D4ED8' : this.textSecondary())
            .padding({ left: 14, right: 14, top: 7, bottom: 7 })
            .backgroundColor(this.pcTopK === 4 ? (this.isDarkMode ? '#1E3A8A' : '#DCEBFF') : (this.isDarkMode ? '#151F32' : '#FFFFFF'))
            .borderRadius(16).border({ width: 1, color: this.pcTopK === 4 ? '#93C5FD' : this.borderSubtle() })
            .onClick(() => { this.setPcTopK(4); })

          Text('Top 7')
            .fontSize(13)
            .fontWeight(this.pcTopK === 7 ? FontWeight.Bold : FontWeight.Regular)
            .fontColor(this.pcTopK === 7 ? '#1D4ED8' : this.textSecondary())
            .padding({ left: 14, right: 14, top: 7, bottom: 7 })
            .backgroundColor(this.pcTopK === 7 ? (this.isDarkMode ? '#1E3A8A' : '#DCEBFF') : (this.isDarkMode ? '#151F32' : '#FFFFFF'))
            .borderRadius(16).border({ width: 1, color: this.pcTopK === 7 ? '#93C5FD' : this.borderSubtle() })
            .onClick(() => { this.setPcTopK(7); })

          Text(this.answerDemoLabel())
            .fontSize(13)
            .fontWeight(this.answerScenario === 'none' ? FontWeight.Regular : FontWeight.Bold)
            .fontColor(this.answerScenario === 'none' ? this.textSecondary() : '#1D4ED8')
            .padding({ left: 14, right: 14, top: 7, bottom: 7 })
            .backgroundColor(this.answerScenario === 'none'
              ? (this.isDarkMode ? '#151F32' : '#FFFFFF')
              : (this.isDarkMode ? '#1E3A8A' : '#DCEBFF'))
            .borderRadius(16)
            .border({ width: 1, color: this.answerScenario === 'none' ? this.borderSubtle() : '#93C5FD' })
            .onClick(() => { this.cycleAnswerDemo(); })

          Text(this.pcStatus === 'checking_health' ? '检查中…' : '检查服务')
            .fontSize(13).fontColor(this.textSecondary())
            .padding({ left: 14, right: 14, top: 7, bottom: 7 })
            .backgroundColor(this.isDarkMode ? '#151F32' : '#FFFFFF')
            .borderRadius(16).border({ width: 1, color: this.borderSubtle() })
            .onClick(() => { this.checkPcHealth(); })

          if (this.pcHasSearched) {
            Text('重试')
              .fontSize(13).fontColor('#2563EB')
              .padding({ left: 14, right: 14, top: 7, bottom: 7 })
              .backgroundColor(this.isDarkMode ? '#151F32' : '#EFF6FF')
              .borderRadius(16).border({ width: 1, color: '#BFDBFE' })
              .onClick(() => { this.retryPcSearch(); })
          }

          Button('搜索')
            .fontSize(13).height(32).padding({ left: 16, right: 16 })
            .fontColor('#FFFFFF').backgroundColor('#2563EB').borderRadius(16)
            .enabled(!this.pcBusy)
            .onClick(() => { this.triggerPcSearch(); })

          Text('清空')
            .fontSize(13).fontColor(this.textSecondary())
            .padding({ left: 14, right: 14, top: 7, bottom: 7 })
            .backgroundColor(this.isDarkMode ? '#151F32' : '#FFFFFF')
            .borderRadius(16).border({ width: 1, color: this.borderSubtle() })
            .onClick(() => { this.clearPcSearch(); })
        }
        .padding({ left: 20, right: 20 })
      }
      .scrollable(ScrollDirection.Horizontal)
      .scrollBar(BarState.Off)
      .width('100%')
      .margin({ bottom: 8 })

      Row({ space: 8 }) {
        AppIcon({ name: 'info', iconSize: 16, iconColor: '#2563EB', strokeW: 2.0 })
        Text(this.pcConstantNotice)
          .fontSize(12).fontColor(this.textSecondary()).layoutWeight(1)
        Text(this.pcHealthBadgeText())
          .fontSize(12).fontWeight(FontWeight.Bold)
          .fontColor(this.pcHealthBadgeColor())
      }
      .width('90%')
      .padding({ left: 12, right: 12, top: 8, bottom: 8 })
      .margin({ bottom: 8 })
      .backgroundColor(this.isDarkMode ? '#151F32' : '#EFF6FF')
      .borderRadius(12)

      // 「相关原文」标题行 + 右侧手动检索提示
      Row() {
        Text('候选条款')
          .fontSize(18)
          .fontWeight(FontWeight.Bold)
          .fontColor(this.textPrimary())

        Blank()

        Text(this.answerFlow !== null ? '已加载本地离线包' : '12 条公开语料').fontSize(13).fontColor(this.textSecondary())
      }
      .width('100%')
      .padding({ left: 20, right: 20, top: 4, bottom: 10 })

      // PC 候选或原有状态分支；PC 模式优先且不读取旧 HybridSearchResult。
      if (this.pcMode) {
        this.buildPcSearchBody()
      } else if (this.documents.length === 0) {
        // 状态1：没有资料
        Column({ space: 12 }) {
          Text('先添加资料，再搜索其中的内容。')
            .fontSize(15)
            .fontWeight(FontWeight.Medium)
            .fontColor(this.textPrimary())
          Button('立即导入资料')
            .fontSize(13)
            .fontColor('#FFFFFF')
            .backgroundColor('#2563EB')
            .height(36)
            .borderRadius(18)
            .onClick(() => {
              this.activeSubPage = 'none';
              this.currentTab = 1;
              this.showPlusMenuSheet = true;
            })
        }
        .width('100%')
        .padding({ top: 80 })
        .alignItems(HorizontalAlign.Center)
      } else if (!this.hasSearchedOnce && this.searchQuery.trim().length === 0) {
        Column({ space: 10 }) {
          Text('描述你想找的内容').fontSize(16).fontColor(this.textPrimary())
          Text('也可以输入资料名称或原文中的词语').fontSize(13).fontColor(this.textSecondary())
        }.width('100%').padding({ top: 64, left: 24, right: 24 })
      } else if (this.isSearching) {
        Column({ space: 12 }) {
          Text(this.searchStageLabel).fontSize(14).fontColor(this.textSecondary())
          SearchLoadingBar({ completed: this.searchCompletedPairs, total: this.searchTotalPairs })
            .width('78%').margin({ top: 8, bottom: 8 })
          if (this.ceExperimentEnabled) {
            Button('使用快速模式（搜索准确性可能下降）').id('useFastSearch').fontSize(12)
              .fontColor('#2563EB').backgroundColor(this.cardBg()).height(34)
              .onClick(() => { this.useFastSearch(); })
          }
          Button('取消搜索').fontSize(13).fontColor('#2563EB').backgroundColor(this.cardBg())
            .onClick(() => { this.cancelActiveSearch(); })
        }.width('100%').padding({ top: 72 }).alignItems(HorizontalAlign.Center)
      } else if (this.searchResults.length === 0) {
        // 状态3：范围内没有候选 + 具体改写建议 (UXS-03)
        Column({ space: 10 }) {
          AppIcon({ name: 'search', iconSize: 38, iconColor: this.textMuted(), strokeW: 1.8 })
          Text(this.searchNotice || '在当前范围内暂未找到相关原文。')
            .fontSize(15)
            .fontWeight(FontWeight.Medium)
            .fontColor(this.textPrimary())
            .margin({ top: 6 })
          Text('试试补充资料名称、章节或其他关键词；也可以重新提交搜索。')
            .fontSize(13)
            .fontColor(this.textSecondary())
            .textAlign(TextAlign.Center)
            .padding({ left: 32, right: 32 })

          if (this.selectedScope !== '全部资料') {
            Button('切换为搜索「全部资料」')
              .fontSize(13)
              .fontColor('#2563EB')
              .backgroundColor('#EFF6FF')
              .height(34)
              .borderRadius(17)
              .margin({ top: 8 })
              .onClick(() => {
                this.triggerSearch(this.searchQuery, '全部资料');
              })
          }
        }
        .width('100%')
        .padding({ top: 72 })
        .alignItems(HorizontalAlign.Center)
      } else {
        // 命中原文结果卡片列表 (像素级还原图 03 搜索结果)
        List({ space: 12, scroller: this.searchListScroller }) {
          if (this.searchNotice) {
            ListItem() {
              Text(this.searchNotice).fontSize(12).fontColor(this.textSecondary()).padding(8)
            }
          }
          ForEach(this.visibleSearchResults(), (res: HybridSearchResult) => {
            ListItem() {
              this.buildSearchResultCard(res);
            }
          })
          if (this.lowConfidenceCount() > 0 && this.lowConfidenceCount() < this.searchResults.length) {
            ListItem() {
              Text((this.showLowConfidence ? '收起 ' : '显示 ') + this.lowConfidenceCount() + ' 条低相关')
                .fontSize(12)
                .fontColor('#2563EB')
                .width('100%')
                .textAlign(TextAlign.Center)
                .padding({ top: 4, bottom: 8 })
                .onClick(() => { this.showLowConfidence = !this.showLowConfidence; })
            }
          }
          if (this.allResultsLow()) {
            ListItem() {
              Text('仅找到低相关结果，请核对原文')
                .fontSize(12)
                .fontColor('#B91C1C')
                .width('100%')
                .textAlign(TextAlign.Center)
                .padding({ top: 4, bottom: 8 })
            }
          }
          if (this.searchTruncated) {
            ListItem() {
              Text('已按相关度收敛，仅显示 ' + this.visibleSearchResults().length + ' 条')
                .fontSize(12)
                .fontColor(this.textMuted())
                .width('100%')
                .textAlign(TextAlign.Center)
                .padding({ top: 4, bottom: 12 })
            }
          }
        }
        .width('100%')
        .layoutWeight(1)
        .padding({ left: 20, right: 20, bottom: 28 })
        .onTouch((event: TouchEvent) => { if (event.type === TouchType.Down) this.searchResultsTouched = true; })
        .scrollBar(BarState.Off)
      }
    }
    .width('100%')
    .height('100%')
  }

  @Builder
  buildScopePill(label: string) {
    Text(label)
      .fontSize(13)
      .fontWeight(this.selectedScope === label ? FontWeight.Bold : FontWeight.Regular)
      .fontColor(this.selectedScope === label ? (this.isDarkMode ? '#DBEAFE' : '#1D4ED8') : this.textSecondary())
      .padding({ left: 15, right: 15, top: 7, bottom: 7 })
      .backgroundColor(
        this.selectedScope === label
          ? (this.isDarkMode ? '#1E3A8A' : '#DCEBFF')
          : (this.isDarkMode ? '#151F32' : 'rgba(255, 255, 255, 0.85)')
      )
      .borderRadius(16)
      .border({
        width: 1,
        color: this.selectedScope === label ? '#93C5FD' : this.borderSubtle()
      })
      .onClick(() => {
        this.triggerSearch(this.searchQuery, label);
      })
  }

  private activeImportTask(docId: string): IndexingTask | null {
    const task = this.indexingTasks.find((item: IndexingTask) => item.docId === docId &&
      item.stage !== 'completed' && item.stage !== 'failed' && item.stage !== 'paused');
    return task || null;
  }

  private importPercent(docId: string): number {
    const task = this.activeImportTask(docId);
    return task ? Math.max(1, Math.min(100, task.progressPercent)) : 0;
  }

  private importLabel(docId: string): string {
    const task = this.activeImportTask(docId);
    return task ? task.stageDescription : '';
  }

  private documentImportView(): DocumentImportStatusView {
    const doc = this.documents.find((item: DocumentEntity) => item.id === this.activeDoc?.id) || this.activeDoc;
    if (!doc) return resolveDocumentImportStatus(null, null, false);
    // Dismissing the home banner must not hide a paused/failed detail task.
    const task = this.repo.indexingTasks.find((item: IndexingTask) => item.docId === doc.id) || null;
    return resolveDocumentImportStatus(doc, task, this.repo.isBusy());
  }

  private retryActiveDocumentImport(): void {
    const doc = this.activeDoc;
    if (!doc || this.repo.isBusy()) return;
    this.repo.retryFailedPages(doc.id)
      .then(() => this.syncStateFromRepo())
      .catch((error: Error) => this.showToast(error.message));
  }

  private lowConfidenceCount(): number {
    return this.searchResults.filter((r: HybridSearchResult) => r.confidence === 'low').length;
  }

  private allResultsLow(): boolean {
    return this.searchResults.length > 0 && this.searchResults.every((r: HybridSearchResult) => r.confidence === 'low');
  }

  private visibleSearchResults(): HybridSearchResult[] {
    const low = this.lowConfidenceCount();
    // Never hide the only results: if every hit is low, show them with a
    // warning rather than presenting an empty search.
    if (this.showLowConfidence || low === 0 || low === this.searchResults.length) return this.searchResults;
    return this.searchResults.filter((r: HybridSearchResult) => r.confidence !== 'low');
  }

  private confidenceLabel(res: HybridSearchResult): string {
    const first = res.confidenceReasons && res.confidenceReasons.length ? ' · ' + res.confidenceReasons[0] : '';
    if (res.confidence === 'high') {
      if (this.confidenceSafetyMode) return '相关原文';
      return '证据充分' + first;
    }
    if (res.confidence === 'medium') return '可能相关' + first;
    return '低相关' + first;
  }

  private resultFeedback(res: HybridSearchResult, kind: string): void {
    try {
      const query = this.searchMemory.queryKey(this.displayedQuery, this.displayedScope, this.displayedHistorical);
      if (this.searchMemory.feedback(query, res, kind)) {
        res.userFeedback = kind; this.searchResults = this.searchResults.slice();
        this.learningRecordCount = this.searchMemory.getRecordCount();
        this.showToast(kind === 'none' ? '已撤销反馈，下次搜索生效' : '已记在本机，下次搜索生效');
      }
    } catch (_) { this.showToast('反馈暂未保存，请重试'); }
  }

  private confidenceColor(res: HybridSearchResult): string {
    if (res.confidence === 'high') return this.confidenceSafetyMode ? (this.isDarkMode ? '#93C5FD' : '#1D4ED8') : '#047857';
    if (res.confidence === 'medium') return '#B45309';
    return '#B91C1C';
  }

  private confidenceBackground(res: HybridSearchResult): string {
    if (res.confidence === 'high') return this.confidenceSafetyMode
      ? (this.isDarkMode ? '#172554' : '#DBEAFE')
      : (this.isDarkMode ? '#064E3B' : '#D1FAE5');
    if (res.confidence === 'medium') return this.isDarkMode ? '#451A03' : '#FEF3C7';
    return this.isDarkMode ? '#450A0A' : '#FEE2E2';
  }

  private reviewLabel(res: HybridSearchResult): string {
    if (res.textReviewState === 'passed') return '复核通过 ' + Math.round((res.textReviewScore || 0) * 100) + '%';
    // A cross-encoder probability is not a calibrated correctness percentage; do not
    // print "3%" next to an answer that the evidence-based confidence already accepts.
    return '复核偏弱';
  }

  private reviewColor(res: HybridSearchResult): string {
    if (res.textReviewState === 'passed') return this.isDarkMode ? '#67E8F9' : '#0E7490';
    return this.isDarkMode ? '#94A3B8' : '#64748B';
  }

  private reviewBackground(res: HybridSearchResult): string {
    if (res.textReviewState === 'passed') return this.isDarkMode ? '#164E63' : '#CFFAFE';
    return this.isDarkMode ? '#1E293B' : '#F1F5F9';
  }

  private resultSnippet(res: HybridSearchResult): string {
    if (!res.snippet || !res.snippet.length) return res.chunk.rawText;
    const prefix = res.snippetStart !== undefined && res.snippetStart > 0 ? '…' : '';
    const suffix = res.snippetEnd !== undefined && res.snippetEnd < res.chunk.rawText.length ? '…' : '';
    return prefix + res.snippet + suffix;
  }

  /**
   * 把片段切成命中/非命中两段，用 Span 真正标出查询词；不再只靠底色暗示。
   */
  private snippetSegments(res: HybridSearchResult): SnippetSegment[] {
    const text = this.resultSnippet(res);
    const terms: string[] = [];
    if (res.snippetTerms) for (const term of res.snippetTerms) terms.push(term);
    if (res.highlightTerms) for (const term of res.highlightTerms) terms.push(term);
    const query = this.searchQuery.trim();
    if (query) terms.push(query);
    return splitTextByTerms(text, terms);
  }

  private readerSegments(): SnippetSegment[] {
    const terms: string[] = [];
    for (const term of this.readerHighlightTerms) terms.push(term);
    const query = this.searchQuery.trim();
    if (query) terms.push(query);
    return splitTextByTerms(this.readerSnippet || (this.activeChunk ? this.activeChunk.rawText : ''), terms);
  }

  @Builder
  buildSearchResultCard(res: HybridSearchResult) {
    Column({ space: 10 }) {
      // 顶部状态标签行：置信证据 / 历史版本 / 原件不可访问 (PRD 第12节)
      Row({ space: 6 }) {
          Text(this.confidenceLabel(res))
            .fontSize(11)
            .fontWeight(FontWeight.Medium)
            .fontColor(this.confidenceColor(res))
            .padding({ left: 9, right: 9, top: 3, bottom: 3 })
            .backgroundColor(this.confidenceBackground(res))
            .borderRadius(8)
            .maxLines(1)
            .textOverflow({ overflow: TextOverflow.Ellipsis })
            .layoutWeight(1)
          if (res.textReviewState) {
            Text(this.reviewLabel(res))
              .fontSize(11)
              .fontWeight(FontWeight.Medium)
              .fontColor(this.reviewColor(res))
              .padding({ left: 8, right: 8, top: 3, bottom: 3 })
              .backgroundColor(this.reviewBackground(res))
              .borderRadius(8)
              .maxLines(1)
          }
          if (res.identityAmbiguity) {
            Text('同名资料 ' + (res.identityCount || 2) + ' 份 · 请核对')
              .fontSize(11)
              .fontWeight(FontWeight.Medium)
              .fontColor('#6B21A8')
              .padding({ left: 8, right: 8, top: 3, bottom: 3 })
              .backgroundColor('#F3E8FF')
              .borderRadius(8)
              .maxLines(1)
          }
          if (res.versionAmbiguity) {
            Text('同资料多版本 ' + (res.versionLabels || '') + ' · 请核对')
              .fontSize(11)
              .fontWeight(FontWeight.Medium)
              .fontColor('#9A3412')
              .padding({ left: 8, right: 8, top: 3, bottom: 3 })
              .backgroundColor('#FFEDD5')
              .borderRadius(8)
              .maxLines(1)
              .textOverflow({ overflow: TextOverflow.Ellipsis })
          }
          if (!res.doc.isLatestVersion) {
            Text('历史旧版 ' + res.doc.versionLabel)
              .fontSize(11)
              .fontWeight(FontWeight.Medium)
              .fontColor('#6D28D9')
              .padding({ left: 8, right: 8, top: 3, bottom: 3 })
              .backgroundColor('#EDE9FE')
              .borderRadius(8)
          }
          if (res.doc.accessibilityStatus !== 'accessible') {
            Text('原文件暂时无法访问 · 索引快照')
              .fontSize(11)
              .fontWeight(FontWeight.Medium)
              .fontColor('#DC2626')
              .padding({ left: 8, right: 8, top: 3, bottom: 3 })
              .backgroundColor('#FEE2E2')
              .borderRadius(8)
          } else if (res.doc.indexStatus === 'partially_searchable') {
            Text('部分可搜索')
              .fontSize(11)
              .fontColor('#0284C7')
              .padding({ left: 8, right: 8, top: 3, bottom: 3 })
              .backgroundColor('#E0F2FE')
              .borderRadius(8)
          }
      }
      .width('100%')

      // 第一行：文档矢量图标 + 来源文件名 + 右侧书签收藏按钮
      Row({ space: 8 }) {
        AppIcon({
          name: 'doc_text',
          iconSize: 17,
          iconColor: '#4B6B94',
          strokeW: 1.8
        })

        Text(res.doc.title)
          .fontSize(15)
          .fontWeight(FontWeight.Bold)
          .fontColor(this.textPrimary())
          .layoutWeight(1)
          .maxLines(1)
          .textOverflow({ overflow: TextOverflow.Ellipsis })

        Row() {
          AppIcon({
            name: 'bookmark',
            iconSize: 17,
            iconColor: this.userMarks.some((m: UserMark) => m.chunkId === res.chunk.id && m.type === 'snippet_favorite')
              ? '#8B5CF6'
              : this.textMuted(),
            strokeW: 1.7,
            isFilled: this.userMarks.some((m: UserMark) => m.chunkId === res.chunk.id && m.type === 'snippet_favorite')
          })
        }
        .padding(4)
        .onClick(() => {
          const existing = this.repo.userMarks.find((mark: UserMark) => mark.chunkId === res.chunk.id && mark.type === 'snippet_favorite');
          if (existing) { this.repo.deleteMark(existing.id); this.syncStateFromRepo(); this.showToast('已取消片段收藏'); return; }
          this.repo.addMark(
            'snippet_favorite',
            res.doc,
            res.chunk,
            res.chunk.rawText,
            '#8B5CF6',
            res.doc.title + ' 摘录',
            ''
          );
          this.syncStateFromRepo();
          this.showToast('已收藏该原文片段');
        })
      }
      .width('100%')

      // 第二行：收敛后的答案片段，命中词用 Span 高亮 (原文连续子串，不再默认铺满整段)
      Text() {
        ForEach(this.snippetSegments(res), (segment: SnippetSegment) => {
          Span(segment.text)
            .fontColor(segment.hit
              ? (this.isDarkMode ? '#93C5FD' : '#1D4ED8')
              : (this.isDarkMode ? '#E2E8F0' : '#1F2937'))
            .fontWeight(segment.hit ? FontWeight.Bold : FontWeight.Normal)
        })
      }
        .fontSize(15)
        .lineHeight(23)
        .fontColor(this.isDarkMode ? '#E2E8F0' : '#1F2937')
        .width('100%')
        .padding({ left: 4, right: 4, top: 2, bottom: 2 })
        .backgroundColor(
          !res.isWeakMatch
            ? (this.isDarkMode ? 'rgba(37, 99, 235, 0.12)' : 'rgba(219, 234, 254, 0.35)')
            : 'transparent'
        )
        .borderRadius(6)

      if (res.snippet && res.snippet.length + 2 < res.chunk.rawText.length) {
        Text('已收敛到包含命中的句子')
          .fontSize(11)
          .fontColor(this.textMuted())
          .width('100%')
      }

      // 底部第三行：页码与章节出处 + 右向跳转箭头 (如「第 18 页 · 3.2 启动与恢复 >」)
      if (this.localLearningEnabled) {
        Row({ space: 8 }) {
          Button(res.userFeedback === 'helpful' ? '已标有用' : '有用').fontSize(12).height(30)
            .id('feedbackHelpful_' + res.id).fontColor('#2563EB').backgroundColor(this.bgPrimary())
            .onClick(() => { this.resultFeedback(res, res.userFeedback === 'helpful' ? 'none' : 'helpful'); })
          Button(res.userFeedback === 'irrelevant' ? '已标不相关' : '不相关').fontSize(12).height(30)
            .id('feedbackIrrelevant_' + res.id).fontColor(this.textSecondary()).backgroundColor(this.bgPrimary())
            .onClick(() => { this.resultFeedback(res, res.userFeedback === 'irrelevant' ? 'none' : 'irrelevant'); })
          if (res.userFeedback === 'helpful' || res.userFeedback === 'irrelevant') {
            Button('撤销').fontSize(12).height(30).fontColor(this.textSecondary()).backgroundColor(this.bgPrimary())
              .id('feedbackUndo_' + res.id).onClick(() => { this.resultFeedback(res, 'none'); })
          }
        }.width('100%')
      }
      Row() {
        Text(res.chunk.printedPageLabel + (res.chunk.sectionTitle ? ' · ' + res.chunk.sectionTitle : ''))
          .fontSize(12)
          .fontColor(this.textMuted())
          .layoutWeight(1)

        AppIcon({
          name: 'chevron_right',
          iconSize: 15,
          iconColor: this.textMuted(),
          strokeW: 1.8
        })
      }
      .width('100%')
      .padding({ top: 2 })
    }
    .width('100%')
    .padding(16)
    .backgroundColor(this.cardBg())
    .borderRadius(18)
    .border({
      width: 1,
      color: res.isWeakMatch
        ? (this.isDarkMode ? '#78350F' : '#FDE68A')
        : (this.isDarkMode ? '#1E293B' : 'rgba(255, 255, 255, 0.95)')
    })
    .shadow({ radius: 10, color: 'rgba(15, 23, 42, 0.04)', offsetX: 0, offsetY: 3 })
    .onClick(() => {
      try { this.searchMemory.feedback(this.searchMemory.queryKey(this.displayedQuery, this.displayedScope, this.displayedHistorical), res, 'opened'); }
      catch (_) { /* Reading is always available even if learning cannot save. */ }
      const terms = chooseHighlightTerms(res.snippetTerms, res.highlightTerms);
      this.openReaderAtChunk(res.chunk, 'search', res.chunk.pageNumber, res.snippet || '', terms);
    })
  }

  // ============================================================================
  // 04 原文阅读与个人标记页 (Reader & Marking Page - PRD 第 13 节 READ-01~03, NOTE-01~03)
  // ============================================================================
  @Builder
  buildHistoryPage(reading: boolean) {
    Column({ space: 16 }) {
      Row({ space: 12 }) {
        AppIcon({ name: 'back', iconSize: 22, iconColor: this.textPrimary() }).onClick(() => { this.navigateBack(); })
        Text(reading ? '最近阅读' : '搜索历史').fontSize(22).fontWeight(FontWeight.Bold).fontColor(this.textPrimary()).layoutWeight(1)
      }.padding({ left: 24, right: 24, top: 20 }).width('100%')
      Scroll() {
        Column({ space: 10 }) {
          if (reading && this.readingHistory.length === 0 || !reading && this.searchHistory.length === 0) {
            Text(reading ? '还没有阅读记录' : '暂无搜索历史').fontSize(15).fontColor(this.textSecondary()).padding(32)
          }
          if (reading) {
            ForEach(this.readingHistory, (record: ReadingHistoryRecord) => {
              Column({ space: 6 }) {
                Text(this.documents.find((doc: DocumentEntity) => doc.id === record.docId)?.title || '').fontSize(16).fontWeight(FontWeight.Medium).fontColor(this.textPrimary()).maxLines(2)
                Text('上次读到第 ' + record.pageNumber + ' 页 · ' + this.readingTime(record.timestamp)).fontSize(12).fontColor(this.textSecondary())
              }.width('100%').alignItems(HorizontalAlign.Start).padding(18).backgroundColor(this.cardBg()).borderRadius(16)
                .onClick(() => { this.openRecentReading(record); })
            }, (record: ReadingHistoryRecord) => record.docId)
          } else {
            ForEach(this.searchHistory, (item: SearchHistoryRecord) => {
              Row({ space: 10 }) {
                Column({ space: 4 }) {
                  Text(item.query).fontSize(16).fontColor(this.textPrimary()).maxLines(2)
                  Text(item.scopeFolder + ' · ' + item.timeFormatted).fontSize(12).fontColor(this.textSecondary())
                }.alignItems(HorizontalAlign.Start).layoutWeight(1).onClick(() => { this.openHistorySearch(item); })
                AppIcon({ name: 'close', iconSize: 18, iconColor: this.textMuted() }).padding(8).onClick(() => { this.repo.deleteSingleHistory(item.id); this.syncStateFromRepo(); })
              }.width('100%').padding(16).backgroundColor(this.cardBg()).borderRadius(16)
            }, (item: SearchHistoryRecord) => item.id)
          }
        }.width('100%').padding({ left: 24, right: 24, bottom: 24 })
      }.layoutWeight(1).width('100%').align(Alignment.TopStart)
    }.width('100%').height('100%')
  }

  @Builder
  buildReaderPage() {
    Column() {
      // 阅读器顶部工具栏
      Row({ space: 10 }) {
        Row({ space: 4 }) {
          AppIcon({ name: 'back', iconSize: 20, iconColor: '#2563EB', strokeW: 2.0 })
          Text(this.previousSubPage === 'search' ? '返回结果' : '返回')
            .fontSize(14)
            .fontWeight(FontWeight.Medium)
            .fontColor('#2563EB')
        }
        .onClick(() => {
          this.navigateBack();
        })

        Text(this.activeDoc ? this.activeDoc.title : '')
          .fontSize(15)
          .fontWeight(FontWeight.Bold)
          .fontColor(this.textPrimary())
          .layoutWeight(1)
          .textAlign(TextAlign.Center)
          .maxLines(1)
          .textOverflow({ overflow: TextOverflow.Ellipsis })

        this.buildFavoriteButton();

        // 添加高亮/批注/笔记按钮
        Row({ space: 4 }) {
          AppIcon({ name: 'edit', iconSize: 14, iconColor: '#FFFFFF', strokeW: 1.8 })
          Text('批注')
            .fontSize(12)
            .fontWeight(FontWeight.Medium)
            .fontColor('#FFFFFF')
        }
        .padding({ left: 12, right: 12, top: 6, bottom: 6 })
        .backgroundColor('#2563EB')
        .borderRadius(14)
        .onClick(() => {
          this.beginPassageSelection(this.readerPage);
        })
      }
      .width('100%')
      .padding({ left: 24, right: 24, top: 20, bottom: 16 })
      

      // 文内查找与原图切换栏 (READ-02)
      Row({ space: 8 }) {
        Row({ space: 6 }) {
          AppIcon({ name: 'search', iconSize: 14, iconColor: this.textMuted(), strokeW: 1.8 })
          TextInput({ text: this.inDocSearchKeyword, placeholder: '在当前文档内查找' })
            .fontSize(13)
            .fontColor(this.textPrimary())
            .placeholderColor(this.textMuted())
            .backgroundColor('transparent')
            .layoutWeight(1)
            .enterKeyType(EnterKeyType.Search)
            .onChange((val: string) => { this.inDocSearchKeyword = val; })
            .onSubmit(() => { this.searchCurrentDocument(); })
        }
        .layoutWeight(1)
        .height(34)
        .padding({ left: 10, right: 10 })
        .backgroundColor(this.cardBg()).border({ width: 1, color: this.borderSubtle() })
        .borderRadius(17)

        Button('搜索').fontSize(13).height(34).padding({ left: 14, right: 14 })
          .fontColor('#FFFFFF').backgroundColor('#2563EB').borderRadius(17)
          .onClick(() => { this.searchCurrentDocument(); })

        // DOCX 原版式与连续正文双视图；默认显示原版式。
        if (this.activeDoc && ['docx', 'xlsx', 'pptx'].includes(this.activeDoc.format)) {
          Text(this.docxTextView ? '看原版式' : '看文字')
            .fontSize(12)
            .fontWeight(FontWeight.Medium)
            .fontColor('#2563EB')
            .padding({ left: 10, right: 10, top: 6, bottom: 6 })
            .backgroundColor('#EFF6FF')
            .borderRadius(14)
            .onClick(() => {
              this.docxTextView = !this.docxTextView;
              if (!this.docxTextView && !this.docxPath && !this.docxError) this.loadOriginalPage();
            })
        }

        // 扫描件或图片支持切换「查看原图区域核对」 (RES-01, READ-02)
        if (this.activeChunk && (this.activeChunk.sourceType === 'ocr' || (this.activeDoc && (this.activeDoc.format === 'pdf_scanned' || this.activeDoc.format === 'image')))) {
          Text(this.showOriginalScanImage ? '看识别文字' : '核对原图')
            .fontSize(12)
            .fontWeight(FontWeight.Medium)
            .fontColor('#2563EB')
            .padding({ left: 10, right: 10, top: 6, bottom: 6 })
            .backgroundColor('#EFF6FF')
            .borderRadius(14)
            .onClick(() => {
              this.showOriginalScanImage = !this.showOriginalScanImage;
            })
        }

      }
      .width('100%')
      .padding({ left: 24, right: 24, top: 8, bottom: 12 })

      Scroll() {
        Column({ space: 16 }) {
          // 若关联原文件暂时无法访问，展示索引快照横幅与重新关联入口 (STO-01, RES-02)
          if (this.activeDoc && this.activeDoc.accessibilityStatus !== 'accessible') {
            Column({ space: 8 }) {
              Text(this.originalPixels ? '原文件暂不可用，正在阅读已保存的副本' : '原文件暂不可用，仍可查看已保存的文字')
                .fontSize(13)
                .fontWeight(FontWeight.Bold)
                .fontColor('#B45309')
              Row({ space: 10 }) {
                Button('重新关联原文件')
                  .fontSize(12)
                  .fontColor('#FFFFFF')
                  .backgroundColor('#2563EB')
                  .height(30)
                  .borderRadius(15)
                  .onClick(() => {
                    if (this.activeDoc) {
                      this.relinkActiveDocument();
                    }
                  })
                Button('转为独立保存')
                  .fontSize(12)
                  .fontColor('#2563EB')
                  .backgroundColor('#FFFFFF')
                  .height(30)
                  .borderRadius(15)
                  .onClick(() => {
                    if (this.activeDoc) {
                      this.repo.convertLinkedToIndependent(this.activeDoc.id).then(() => { this.syncStateFromRepo(); this.showToast('已保存在应用中'); }).catch((error: Error) => this.showToast(error.message));
                    }
                  })
              }
            }
            .width('100%')
            .padding(14)
            .backgroundColor('#FEF3C7')
            .borderRadius(14)
            .alignItems(HorizontalAlign.Start)
          }

          if (this.activeDoc && !this.originalPixels) {
            Text(this.activeDoc.folderName)
              .fontSize(12).fontColor(this.textSecondary()).width('100%')
          }
          if (this.originalLoading) {
            Row({ space: 10 }) { LoadingProgress().width(24).height(24); Text('正在加载原文…').fontColor(this.textSecondary()) }.padding(20)
          } else if (this.originalError) {
            Column({ space: 10 }) {
              Text(this.originalError).fontSize(13).fontColor(this.textSecondary())
              Button('重试显示原文').onClick(() => { this.loadOriginalPage(); })
            }.padding(16)
          }

          if (this.originalPixels) {
            Column({ space: 8 }) {
              Stack({ alignContent: Alignment.TopStart }) {
                Image(this.originalPixels).width('100%').height('100%').objectFit(ImageFit.Fill)
                ForEach(this.originalHighlights, (box: number[]) => {
                  Row().width((box[2] * 100) + '%').height((box[3] * 100) + '%')
                    .position({ x: (box[0] * 100) + '%', y: (box[1] * 100) + '%' })
                    .backgroundColor('rgba(255,205,32,0.36)').hitTestBehavior(HitTestMode.None)
                })
                ForEach(this.savedMarkBoxes, (box: SavedMarkBox) => {
                  Row().width((box.bounds[2] * 100) + '%').height((box.bounds[3] * 100) + '%')
                    .position({ x: (box.bounds[0] * 100) + '%', y: (box.bounds[1] * 100) + '%' })
                    .backgroundColor(box.color).onClick(() => {
                      const mark = this.repo.userMarks.find((item: UserMark) => item.id === box.markId);
                      if (mark) this.editMark(mark);
                    })
                })
              }.width('100%').aspectRatio(this.originalRatio).accessibilityText('打开原文阅读')
                .onClick(() => { this.openFullOriginal(); })
              Row({ space: 12 }) {
                Button('上一页').height(32).fontSize(13).enabled(this.readerPage > 1).onClick(() => this.turnReaderPage(-1))
                Text(this.readerPage + ' / ' + (this.activeDoc ? this.activeDoc.totalPages : 0) + ' 页').fontSize(13).fontColor(this.textSecondary()).layoutWeight(1).textAlign(TextAlign.Center)
                Button('下一页').height(32).fontSize(13).enabled(this.activeDoc !== null && this.readerPage < this.activeDoc.totalPages).onClick(() => this.turnReaderPage(1))
              }.width('100%').padding({ top: 8, bottom: 8 })
            }.width('100%')
          }

          if (this.activeDoc && (this.activeDoc.format === 'doc' || this.activeDoc.format === 'ppt')) {
            Column({ space: 10 }) {
              Text(this.activeDoc.format === 'doc' ? 'DOC 全文预览' : '系统原文预览').fontSize(15).fontColor(this.textPrimary())
              if (this.activeDoc.format === 'doc') {
                Text('可阅读连续正文、表格并高亮命中内容；原始分页、图片和完整排版请用系统原版式核对。')
                  .fontSize(12).fontColor(this.textSecondary()).lineHeight(20)
                if (this.docxPath) {
                  LegacyWordPreview({ filePath: this.docxPath, dark: this.isDarkMode,
                    terms: this.readerHighlightTerms, focus: this.readerSnippet || this.readerHighlightText || '' })
                    .width('100%').height(Math.max(420, this.viewportHeight * 0.65)).borderRadius(12).clip(true)
                } else if (!this.docxError) {
                  LoadingProgress().width(28).height(28)
                }
              } else {
                Text(this.activeChunk ? '当前文字来自第 ' + this.readerPage + ' 张幻灯片。原版式由系统显示，请在原件中核对位置。' : '该文档正文尚未完成整理；可打开原文档，由系统显示原版式。')
                  .fontSize(13).fontColor(this.textSecondary()).lineHeight(22)
              }
              Button(this.nativeOfficeOpening ? '正在打开…' : '查看系统原版式').id('openNativeOfficeOriginal').enabled(!this.nativeOfficeOpening).onClick(() => { if (this.activeDoc) this.openNativeOffice(this.activeDoc); })
              if (this.docxError) { Text(this.docxError).fontSize(13).fontColor(this.textSecondary()) }
            }.width('100%').padding(16).backgroundColor(this.cardBg()).borderRadius(16)
          }
          // DOCX/OOXML local original layout.
          if (this.activeDoc && ['docx', 'xlsx', 'pptx'].includes(this.activeDoc.format) && !this.docxTextView) {
            Column({ space: 8 }) {
              Row() {
                Text('原文档版式').fontSize(12).fontColor(this.textSecondary())
                Blank()
                if (this.docxPath) {
                  if (this.activeDoc && ['xlsx', 'pptx'].includes(this.activeDoc.format)) {
                    Text('全屏阅读').fontSize(12).fontColor('#2563EB').padding({ right: 12 }).onClick(() => { this.openFullOriginal(); })
                  }
                  Text('文字模式').fontSize(12).fontColor('#2563EB').onClick(() => { this.docxTextView = true; })
                }
              }.width('100%')
              if (this.docxError) {
                Column({ space: 10 }) {
                  Text(this.docxError).fontSize(13).fontColor(this.textSecondary())
                  Button('重试加载原版式').height(32).fontSize(13).onClick(() => { this.loadOriginalPage(); })
                }.width('100%').padding(16)
              } else if (this.docxPath) {
                if (this.activeDoc.format === 'docx') {
                  DocxOriginalView({
                  filePath: this.docxPath,
                  dark: this.isDarkMode,
                  highlightJson: JSON.stringify(this.readerHighlightTerms),
                  focusJson: JSON.stringify(this.readerSnippet || this.readerHighlightText || '')
                })
                  .width('100%')
                  .height(Math.max(380, this.viewportHeight * 0.60))
                  .borderRadius(12)
                  .clip(true)
                } else {
                  OfficeOriginalView({ filePath: this.docxPath, format: this.activeDoc.format, dark: this.isDarkMode,
                    initialPage: this.readerPage, requestedPage: this.officeRequestedPage, zoom: this.officeZoom,
                    highlightJson: JSON.stringify(this.readerHighlightTerms), focusJson: JSON.stringify(this.readerSnippet || this.readerHighlightText || ''),
                    onPageChange: (page: number, count: number) => { this.officePage = page; this.officePageCount = count; } })
                    .width('100%').height(Math.max(380, this.viewportHeight * 0.60)).borderRadius(12).clip(true)
                  Row({ space: 8 }) {
                    Button('上一页').height(30).fontSize(12).enabled(this.officePage > 1)
                      .onClick(() => { this.officeRequestedPage = this.officePage - 1; })
                    Text(this.officePage + ' / ' + this.officePageCount + ' 页').fontSize(12).fontColor(this.textSecondary()).layoutWeight(1).textAlign(TextAlign.Center)
                    Button('下一页').height(30).fontSize(12).enabled(this.officePage < this.officePageCount)
                      .onClick(() => { this.officeRequestedPage = this.officePage + 1; })
                    Button('−').height(30).width(32).padding(0).fontSize(18).fontColor('#FFFFFF').accessibilityText('缩小')
                      .onClick(() => { this.officeZoom = Math.max(0.5, this.officeZoom - 0.25); })
                    Button('+').height(30).width(32).padding(0).fontSize(18).fontColor('#FFFFFF').accessibilityText('放大')
                      .onClick(() => { this.officeZoom = Math.min(5, this.officeZoom + 0.25); })
                  }.width('100%')
                }
              } else {
                Row({ space: 10 }) {
                  LoadingProgress().width(24).height(24)
                  Text('正在加载原文档…').fontSize(13).fontColor(this.textSecondary())
                }.width('100%').height(140).justifyContent(FlexAlign.Center)
              }
            }.width('100%').padding(12).backgroundColor(this.cardBg()).borderRadius(16)
          }

          // 连续正文阅读区 (前文上下文 + 命中定位高亮段 + 后文上下文 + 同文档其他章节)
          if (this.activeChunk && !this.originalPixels && !(this.activeDoc?.format === 'doc' || (this.activeDoc && ['docx', 'xlsx', 'pptx'].includes(this.activeDoc.format) && !this.docxTextView))) {
            Column({ space: 14 }) {
              // 前文邻近段落
              if (this.activeChunk.prevContext.length > 0) {
                Text(this.activeChunk.prevContext)
                  .fontSize(this.readerFontScale - 1)
                  .lineHeight(24)
                  .fontColor(this.textSecondary())
                  .width('100%')
              }

              // 命中目标原文段落 (定位高亮框)
              Column({ space: 8 }) {
                Row({ space: 6 }) {
                  Text(this.readerSnippet && this.previousSubPage === 'search' ? '检索命中片段' : '已保存的文字')
                    .fontSize(11)
                    .fontWeight(FontWeight.Bold)
                    .fontColor('#1D4ED8')
                    .padding({ left: 8, right: 8, top: 2, bottom: 2 })
                    .backgroundColor('#DBEAFE')
                    .borderRadius(6)

                  if (this.activeChunk.clauseNumber.length > 0) {
                    Text('条款编号 ' + this.activeChunk.clauseNumber)
                      .fontSize(11)
                      .fontColor('#4B5563')
                  }
                }

                Text() {
                  ForEach(this.readerSegments(), (segment: SnippetSegment) => {
                    Span(segment.text)
                      .fontColor(segment.hit ? (this.isDarkMode ? '#93C5FD' : '#1D4ED8') : this.textPrimary())
                      .fontWeight(segment.hit ? FontWeight.Bold : FontWeight.Medium)
                  })
                }
                  .fontSize(this.readerFontScale)
                  .lineHeight(26)
                  .fontColor(this.textPrimary())
                  .copyOption(CopyOptions.InApp)
                  .onTextSelectionChange((start: number, end: number) => { if (this.activeChunk && end > start) this.selectedExcerpt = (this.readerSnippet || this.activeChunk.rawText).slice(start, end); })

                if (this.readerSnippet && this.activeChunk.rawText !== this.readerSnippet) {
                  if (this.showReaderFullChunk) {
                    Text(this.activeChunk.rawText)
                      .fontSize(this.readerFontScale - 2)
                      .lineHeight(23)
                      .fontColor(this.textSecondary())
                      .width('100%')
                      .padding({ top: 4 })
                    Text('收起整段')
                      .fontSize(12)
                      .fontColor('#2563EB')
                      .onClick(() => { this.showReaderFullChunk = false; })
                  } else {
                    Text('查看整段上下文')
                      .fontSize(12)
                      .fontColor('#2563EB')
                      .onClick(() => { this.showReaderFullChunk = true; })
                  }
                }

                if (this.activeChunk.tableSummary.length > 0) {
                  Text('结构化表格摘要：' + this.activeChunk.tableSummary)
                    .fontSize(12)
                    .fontColor('#1E40AF')
                    .padding(8)
                    .backgroundColor('rgba(219, 234, 254, 0.5)')
                    .borderRadius(8)
                    .width('100%')
                }
              }
              .width('100%')
              .alignItems(HorizontalAlign.Start)
              .padding(16)
              .backgroundColor(this.isDarkMode ? 'rgba(30, 58, 138, 0.35)' : '#FEFCE8')
              .borderRadius(16)
              .border({ width: 1.5, color: this.isDarkMode ? '#3B82F6' : '#FDE047' })

              // 后文邻近段落
              if (this.activeChunk.nextContext.length > 0) {
                Text(this.activeChunk.nextContext)
                  .fontSize(this.readerFontScale - 1)
                  .lineHeight(24)
                  .fontColor(this.textSecondary())
                  .width('100%')
              }
            }
            .width('100%')
            .padding(18)
            .backgroundColor(this.cardBg())
            .borderRadius(18)
          }

          // 本资料已关联的高亮、批注与个人笔记列表 (NOTE-01~03)
          Column({ space: 10 }) {
            Row() {
              Text('本资料标记与个人笔记')
                .fontSize(15)
                .fontWeight(FontWeight.Bold)
                .fontColor(this.textPrimary())
              Blank()
              Text('管理全部 >')
                .fontSize(12)
                .fontColor('#2563EB')
                .onClick(() => {
                  this.activeSubPage = 'marks_center';
                })
            }
            .width('100%')

            ForEach(
              this.userMarks.filter((m: UserMark) => this.activeDoc !== null && m.logicalDocId === this.activeDoc.logicalDocId),
              (mark: UserMark) => {
                Column({ space: 6 }) {
                  Row({ space: 6 }) {
                    Row()
                      .width(8)
                      .height(8)
                      .borderRadius(4)
                      .backgroundColor(MarkOverlayService.colorFor(mark))

                    Text(
                      mark.type === 'highlight' ? '高亮标记' :
                        mark.type === 'annotation' ? '文字批注' :
                        mark.type === 'snippet_favorite' ? '片段收藏' : '个人笔记'
                    )
                      .fontSize(12)
                      .fontWeight(FontWeight.Bold)
                      .fontColor(this.textPrimary())

                    if (mark.anchorStatus !== 'valid') {
                      Text(mark.anchorStatus === 'needs_relocation' ? '位置待确认' : '原资料已移除')
                        .fontSize(10).fontColor('#D97706')
                        .padding({ left: 6, right: 6, top: 1, bottom: 1 }).backgroundColor('#FEF3C7').borderRadius(6)
                    }

                    Blank()

                    Text(this.readingTime(new Date(mark.createdAt).getTime()))
                      .fontSize(11)
                      .fontColor(this.textMuted())
                  }
                  .width('100%')

                  Text('“' + mark.selectedText + '”')
                    .fontSize(13)
                    .fontColor(this.textSecondary())
                    .maxLines(2)
                    .textOverflow({ overflow: TextOverflow.Ellipsis })

                  if (mark.userComment.length > 0) {
                    Text(mark.userComment)
                      .fontSize(14)
                      .fontWeight(FontWeight.Medium)
                      .fontColor(this.textPrimary())
                      .padding(10)
                      .width('100%')
                      .backgroundColor(this.bgPrimary())
                      .borderRadius(10)
                  }
                }
                .width('100%')
                .padding(14)
                .backgroundColor(this.cardBg())
                .borderRadius(14)
                .border({ width: 1, color: this.borderSubtle() })
              }
            )
          }
          .width('100%')
          .padding({ bottom: 40 })
        }
        .padding(16)
      }
      .layoutWeight(1)
      .scrollBar(BarState.Off)
    }
    .width('100%')
    .height('100%')
  }

  @Builder
  buildQuickHighlightBtn(label: string, colorHex: string, bgHex: string) {
    Text(label)
      .fontSize(12)
      .fontWeight(FontWeight.Medium)
      .fontColor(colorHex)
      .padding({ left: 10, right: 10, top: 7, bottom: 7 })
      .backgroundColor(bgHex)
      .borderRadius(12)
      .layoutWeight(1)
      .textAlign(TextAlign.Center)
      .onClick(() => {
        this.beginPassageSelection(this.readerPage, label === '写批注/笔记' ? 'annotation' : 'highlight', colorHex);
      })
  }

  // ============================================================================
  // 文档详情与版本/关联管理页 (PRD 09, 14 VER-01~04, DEL-01)
  // ============================================================================
  private confirmRemoveActiveDocument(): void {
    const doc = this.activeDoc;
    if (!doc) return;
    this.getUIContext().showAlertDialog({
      title: '移除资料？',
      message: '将从资料库移除“' + doc.title + '”，并清理应用内的副本与搜索索引。手机中的原文件不会删除，已有笔记和批注将保留。',
      primaryButton: { value: '取消', action: () => {} },
      secondaryButton: { value: '移除', fontColor: '#DC2626', action: () => {
        try { this.repo.removeDocumentFromLibrary(doc.id, true); }
        catch (error) { this.showToast((error as Error).message); return; }
        this.syncStateFromRepo(); this.activeDoc = null; this.activeChunk = null;
        this.activeSubPage = 'none'; this.showToast('已移除资料');
      } }
    });
  }

  @Builder
  buildDocumentDetailPage() {
    Column() {
      Row({ space: 12 }) {
        AppIcon({ name: 'back', iconSize: 22, iconColor: this.textPrimary(), strokeW: 2 })
          .padding(8).onClick(() => { this.activeSubPage = 'none'; })
        Text('资料详情').fontSize(22).fontWeight(FontWeight.Bold).fontColor(this.textPrimary()).layoutWeight(1)
        this.buildFavoriteButton();
      }.width('100%').padding({ left: 16, right: 24, top: 20, bottom: 16 })

      if (this.activeDoc) {
        Scroll() {
          Column({ space: 16 }) {
            Column({ space: 12 }) {
              AppIcon({ name: 'doc_text', iconSize: 32, iconColor: '#3B82F6' })
              Text(this.activeDoc.title).fontSize(20).fontWeight(FontWeight.Bold).fontColor(this.textPrimary()).width('100%')
              Text(this.activeDoc.fileSizeFormatted + ' · ' + (['doc', 'docx'].includes(this.activeDoc.format) ? '连续正文' : this.activeDoc.format === 'xlsx' ? '连续表格' : ['ppt', 'pptx'].includes(this.activeDoc.format) ? (this.activeDoc.totalPages > 0 ? this.activeDoc.totalPages + ' 张幻灯片' : '尚未完成整理') : this.activeDoc.totalPages + ' 页')).fontSize(13).fontColor(this.textSecondary())
              Text(this.activeDoc.saveMode === 'independent' ? '保存在应用中' : '关联原文件').fontSize(13).fontColor(this.textSecondary())
            }.width('100%').alignItems(HorizontalAlign.Start).padding(20).backgroundColor(this.cardBg()).borderRadius(20)

            Column({ space: 12 }) {
              Text('文件夹').fontSize(15).fontWeight(FontWeight.Medium).fontColor(this.textPrimary())
              Flex({ wrap: FlexWrap.Wrap }) {
                ForEach(this.folders, (folder: FolderCategory) => {
                  Text(folder.name).fontSize(13).maxLines(1)
                    .fontColor(this.activeDoc?.folderName === folder.name ? '#FFFFFF' : this.textSecondary())
                    .padding({ left: 14, right: 14, top: 8, bottom: 8 }).margin({ right: 8, bottom: 8 })
                    .backgroundColor(this.activeDoc?.folderName === folder.name ? '#2563EB' : this.bgPrimary()).borderRadius(16)
                    .onClick(() => {
                      if (!this.activeDoc) return;
                      const id = this.activeDoc.id;
                      this.repo.moveDocumentToFolder(id, folder.name); this.syncStateFromRepo();
                      this.activeDoc = this.documents.find((doc: DocumentEntity) => doc.id === id) || null;
                      this.showToast('已移至' + folder.name);
                    })
                })
                if (this.folders.length === 0) { Text('未分类').fontSize(13).fontColor(this.textSecondary()) }
              }.width('100%')
            }.width('100%').alignItems(HorizontalAlign.Start).padding(20).backgroundColor(this.cardBg()).borderRadius(20)

            Row({ space: 12 }) {
              Column({ space: 5 }) {
                Text('版本').fontSize(15).fontWeight(FontWeight.Medium).fontColor(this.textPrimary())
                Text(this.activeDoc.versionLabel).fontSize(13).fontColor(this.textSecondary())
              }.alignItems(HorizontalAlign.Start).layoutWeight(1)
              Button('导入新修订版').fontSize(13).fontColor('#2563EB').backgroundColor('#EFF6FF').height(36)
                .onClick(() => {
                  if (!this.activeDoc) return;
                  if (this.activeDoc.versionStatus === 'pending_decision' && this.activeDoc.indexStatus === 'searchable') {
                    this.pendingVersionLogicalId = this.activeDoc.logicalDocId;
                    this.pendingVersionNewDocId = this.activeDoc.id; this.showVersionConflictModal = true;
                  } else {
                    this.pendingImportModeType = 'version_upgrade';
                    this.pendingVersionLogicalId = this.activeDoc.logicalDocId;
                    this.importTargetFolder = this.activeDoc.folderName; this.chooseImport();
                  }
                })
            }.width('100%').padding(20).backgroundColor(this.cardBg()).borderRadius(20)

            if (this.documentImportView().visible) {
              Row({ space: 12 }) {
                Column({ space: 4 }) {
                  Text(this.documentImportView().title).fontSize(14).fontWeight(FontWeight.Medium).fontColor(this.textPrimary())
                  Text(this.documentImportView().detail).fontSize(13).fontColor(this.textSecondary())
                }.alignItems(HorizontalAlign.Start).layoutWeight(1)
                if (this.documentImportView().actionLabel.length > 0) {
                  Button(this.documentImportView().actionLabel).fontSize(13).height(36)
                    .enabled(this.documentImportView().actionEnabled)
                    .opacity(this.documentImportView().actionEnabled ? 1 : 0.5)
                    .onClick(() => { this.retryActiveDocumentImport(); })
                }
              }.width('100%').padding(20).backgroundColor(this.cardBg()).borderRadius(20)
            }
            if (this.activeDoc.saveMode === 'linked' && this.activeDoc.accessibilityStatus !== 'accessible') {
              Row({ space: 12 }) {
                Text('原文件暂不可用').fontSize(13).fontColor(this.textSecondary()).layoutWeight(1)
                Button('重新关联').fontSize(13).height(36).onClick(() => { this.relinkActiveDocument(); })
              }.width('100%').padding(20).backgroundColor(this.cardBg()).borderRadius(20)
            }
          }.width('100%').padding({ left: 24, right: 24, top: 4, bottom: 24 })
        }.width('100%').layoutWeight(1).align(Alignment.TopStart).scrollBar(BarState.Off)

        Row({ space: 14 }) {
          Button('移除资料').fontSize(15).fontColor('#DC2626').backgroundColor(this.isDarkMode ? '#392329' : '#FEE2E2')
            .layoutWeight(1).height(44).borderRadius(22).onClick(() => { this.confirmRemoveActiveDocument(); })
          Button('阅读原文').fontSize(15).fontColor('#FFFFFF').backgroundColor('#2563EB')
            .layoutWeight(1).height(44).borderRadius(22).onClick(() => {
              if (this.activeDoc) this.openReaderAtDocument(this.activeDoc);
            })
        }.width('100%').padding({ left: 24, right: 24, top: 12, bottom: 20 })
      }
    }.width('100%').height('100%')
  }

  // ============================================================================
  // 收藏、高亮、批注与个人笔记中心 (PRD 第 13 节)
  // ============================================================================
  @Builder
  buildMarksAndNotesPage() {
    Column() {
      Row({ space: 12 }) {
        AppIcon({ name: 'back', iconSize: 22, iconColor: this.textPrimary(), strokeW: 2 })
          .padding(8).onClick(() => { this.activeSubPage = 'none'; })
        Text('收藏与笔记').fontSize(22).fontWeight(FontWeight.Bold).fontColor(this.textPrimary()).layoutWeight(1)
      }.width('100%').padding({ left: 16, right: 24, top: 20, bottom: 16 })

      Scroll() {
        Column({ space: 12 }) {
          if (this.userMarks.length === 0 && !this.documents.some((doc: DocumentEntity) => doc.isFavorite)) {
            Column({ space: 10 }) {
              Text('还没有收藏或笔记').fontSize(16).fontColor(this.textPrimary())
              Text('阅读资料时，可以收藏片段、添加批注和笔记').fontSize(13).fontColor(this.textSecondary()).textAlign(TextAlign.Center)
            }.width('100%').padding({ top: 48, bottom: 48 })
          }
          ForEach(this.documents.filter((doc: DocumentEntity) => doc.isFavorite), (doc: DocumentEntity) => {
            Row({ space: 12 }) {
              AppIcon({ name: 'bookmark', iconSize: 22, iconColor: '#8B5CF6', isFilled: true })
              Column({ space: 6 }) {
                Text(doc.title).fontSize(16).fontWeight(FontWeight.Medium).fontColor(this.textPrimary()).maxLines(2)
                Text('收藏的资料').fontSize(12).fontColor(this.textSecondary())
              }.layoutWeight(1).alignItems(HorizontalAlign.Start)
              AppIcon({ name: 'chevron_right', iconSize: 16, iconColor: this.textSecondary() })
            }.width('100%').padding(18).backgroundColor(this.cardBg()).borderRadius(18)
              .onClick(() => { this.openDocumentDetail(doc); })
          }, (doc: DocumentEntity) => doc.id)
          ForEach(this.userMarks, (mark: UserMark) => {
            Column({ space: 8 }) {
              Row({ space: 8 }) {
                Row()
                  .width(10)
                  .height(10)
                  .borderRadius(5)
                  .backgroundColor(MarkOverlayService.colorFor(mark))

                Text(
                  mark.type === 'highlight' ? '高亮' :
                    mark.type === 'annotation' ? '文字批注' :
                    mark.type === 'snippet_favorite' ? '片段收藏' : '个人笔记'
                )
                  .fontSize(12)
                  .fontWeight(FontWeight.Bold)
                  .fontColor(this.textPrimary())

                Text(mark.docTitle + ' · 第' + mark.pageNumber + '页')
                  .fontSize(12)
                  .fontColor(this.textSecondary())
                  .layoutWeight(1)

                Text(mark.anchorStatus === 'source_removed_excerpt' ? '旧原件已移除·摘录' : mark.anchorStatus === 'needs_relocation' ? '定位待核对' : '跳回原文 >')
                  .fontSize(11)
                  .fontColor(mark.anchorStatus === 'source_removed_excerpt' ? '#D97706' : '#2563EB')
              }
              .width('100%')

              if (mark.noteTitle.length > 0) {
                Text(mark.noteTitle)
                  .fontSize(14)
                  .fontWeight(FontWeight.Bold)
                  .fontColor(this.textPrimary())
              }

              Text('原文摘录：“' + mark.selectedText + '”')
                .fontSize(13)
                .fontColor(this.textSecondary())
                .padding(10)
                .width('100%')
                .backgroundColor(this.bgPrimary())
                .borderRadius(10)

              if (mark.userComment.length > 0) {
                Text('批注/笔记：' + mark.userComment)
                  .fontSize(14)
                  .fontColor(this.textPrimary())
              }
              Row({ space: 12 }) {
                Button('编辑').onClick(() => { this.editMark(mark); })
                Button('删除').onClick(() => { this.repo.deleteMark(mark.id); this.syncStateFromRepo(); })
              }
            }
            .width('100%')
            .alignItems(HorizontalAlign.Start)
            .padding(16)
            .backgroundColor(this.cardBg())
            .borderRadius(16)
            .onClick(() => {
              this.openSavedMark(mark);
            })
          })
        }
        .padding(16)
      }
      .layoutWeight(1).width('100%').align(Alignment.TopStart)
    }
    .width('100%')
    .height('100%')
  }

  // ============================================================================
  // 05 设置页 (Settings Tab - PRD 05 SET-01, 17 PRI-01~06, 18, 19)
  // ============================================================================
  @Builder
  buildFirstUsePage() {
    Column({ space: 20 }) {
      Blank()
      Image($r('app.media.app_icon')).width(76).height(76).borderRadius(20)
      Text('欢迎使用 Local Search').fontSize(24).fontWeight(FontWeight.Bold).fontColor(this.textPrimary())
      Text('请先了解资料如何处理').fontSize(16).fontColor(this.textSecondary())
      Text('查询与 BGE 推理均在手机上进行。本测试版仅使用内置的 12 条公开规范，不发送查询或资料。').fontSize(16).lineHeight(26).fontColor(this.textPrimary()).width('100%')
      Text('请点开引文核对条款原文和适用条件。资料不足或核对超时时，请勿把候选条文当作结论。').fontSize(14).lineHeight(22).fontColor(this.textSecondary()).width('100%')
      Row({ space: 16 }) {
        Button('隐私政策').id('consentPrivacy').onClick(() => { this.openLegalDocument('privacy'); })
        Button('用户协议').id('consentTerms').onClick(() => { this.openLegalDocument('terms'); })
      }.width('100%')
      Button('同意并继续').id('acceptLegalTerms').width('100%').height(48).onClick(() => {
        try {
          this.consentStore.accept();this.consentAccepted = true;
          AppStorage.setOrCreate('hcsConsentGranted', true);this.initializeConsentedApp();
        } catch (_) { this.showToast('确认未保存，请重试'); }
      })
      Button('暂不使用').id('declineLegalTerms').width('100%').height(44).fontColor(this.textSecondary()).backgroundColor(this.cardBg())
        .onClick(() => { (this.getUIContext().getHostContext() as common.UIAbilityContext).terminateSelf().catch(() => this.showToast('您可直接返回或关闭应用')); })
      Blank()
    }.width('100%').height('100%').padding(24)
  }

  @Builder
  buildThirdPartyNotices() {
    Column() {
      Row({ space: 12 }) {
        AppIcon({ name: 'back', iconSize: 22, iconColor: this.textPrimary() }).padding(8).onClick(() => { this.activeSubPage = this.noticeBack; })
        Text(this.noticeTitle).fontSize(22).fontWeight(FontWeight.Bold).fontColor(this.textPrimary()).layoutWeight(1)
      }.width('100%').padding({ left: 16, right: 24, top: 20, bottom: 16 })
      Row() {
        Button('上一页').enabled(this.noticePage > 0).onClick(() => { this.noticePage--; })
        Text((this.noticePage + 1) + ' / ' + this.noticePages.length).fontSize(14).fontColor(this.textSecondary()).layoutWeight(1).textAlign(TextAlign.Center)
        Button('下一页').enabled(this.noticePage + 1 < this.noticePages.length).onClick(() => { this.noticePage++; })
      }.width('100%').padding({ left: 24, right: 24, bottom: 12 })
      Scroll() {
        Text(this.noticePages[this.noticePage] || '').id('thirdPartyNoticeText').fontSize(13).fontColor(this.textPrimary())
          .copyOption(CopyOptions.LocalDevice).width('100%').padding(24)
      }.width('100%').layoutWeight(1).align(Alignment.TopStart)
    }.width('100%').height('100%')
  }

  private async openThirdPartyNotices(): Promise<void> {
    this.noticeTitle = '开源与第三方声明';this.noticeBack = this.consentAccepted ? 'about' : 'none';
    this.noticePages = ['正在读取声明…']; this.noticePage = 0; this.activeSubPage = 'licenses';
    try {
      const context = this.getUIContext().getHostContext() as common.UIAbilityContext;
      const bytes = await context.resourceManager.getRawFileContent('THIRD_PARTY_NOTICES.txt');
      const text = util.TextDecoder.create('utf-8').decodeWithStream(bytes);
      const pages: string[] = [];
      // Bound text layout work per page, including long dependency notices.
      for (let offset = 0; offset < text.length; offset += 8000) pages.push(text.slice(offset, offset + 8000));
      this.noticePages = pages.length ? pages : ['暂无声明内容'];
    } catch (_) { this.noticePages = ['声明暂时无法读取，请返回后重试']; }
  }

  private async openLegalDocument(kind: string): Promise<void> {
    const title = kind === 'privacy' ? '隐私政策' : kind === 'terms' ? '用户协议' : kind === 'data-processing' ? '个人信息处理清单' : '权限与第三方能力';
    this.noticeTitle = title;this.noticeBack = this.consentAccepted ? 'about' : 'none';
    this.noticePages = ['正在读取…'];this.noticePage = 0;this.activeSubPage = 'licenses';
    try {
      const context = this.getUIContext().getHostContext() as common.UIAbilityContext;
      const bytes = await context.resourceManager.getRawFileContent('legal/' + kind + '.txt');
      const text = util.TextDecoder.create('utf-8').decodeToString(bytes);
      const pages: string[] = [];
      for (let offset = 0; offset < text.length; offset += 6000) pages.push(text.slice(offset, offset + 6000));
      this.noticePages = pages.length ? pages : ['内容暂时无法读取'];
    } catch (_) { this.noticePages = ['内容暂时无法读取，请返回后重试']; }
  }

  private withdrawLegalConsent(): void {
    this.getUIContext().showAlertDialog({ title: '停止使用并撤回同意',
      message: '将停止应用使用并撤回本次协议确认。资料和笔记保留在本机；再次使用需重新确认。若需删除，请先在应用中管理资料，或在系统设置清除应用数据。',
      primaryButton: { value: '取消', action: () => {} },
      secondaryButton: { value: '撤回并关闭', action: () => {
        try {
          this.consentStore.revoke();this.consentAccepted = false;AppStorage.setOrCreate('hcsConsentGranted', false);
          clearTimeout(this.draftTimer);clearTimeout(this.reviewPreloadTimer);clearTimeout(this.searchDebounce);
          this.cancelActiveSearch('cancelled');this.backgroundRetrieval.closeWhenIdle();this.textReviewer.closeWhenIdle();
          for (const task of this.repo.indexingTasks) if (task.stage !== 'completed' && task.stage !== 'failed') this.repo.pauseTask(task.docId);
          this.repo.flushPersistence();this.activeSubPage = 'none';
          (this.getUIContext().getHostContext() as common.UIAbilityContext).terminateSelf().catch(() => {});
        } catch (_) { this.showToast('撤回未完成，请重试'); }
      } }
    });
  }

  @Builder
  buildAboutPage() {
    Column() {
      Row({ space: 12 }) {
        AppIcon({ name: 'back', iconSize: 22, iconColor: this.textPrimary() }).padding(8).onClick(() => { this.activeSubPage = 'none'; })
        Text('关于我们').fontSize(22).fontWeight(FontWeight.Bold).fontColor(this.textPrimary()).layoutWeight(1)
      }.width('100%').padding({ left: 16, right: 24, top: 20, bottom: 16 })
      Scroll() {
        Column({ space: 20 }) {
          Column({ space: 14 }) {
            Image($r('app.media.app_icon')).width(80).height(80).borderRadius(20)
            Text('Local Search').fontSize(22).fontWeight(FontWeight.Bold).fontColor(this.textPrimary())
            Text('鸿蒙端离线规范查证').fontSize(15).fontColor(this.textSecondary())
            Text('版本 0.3.0').fontSize(13).fontColor(this.textSecondary())
          }.width('100%').padding(24).backgroundColor(this.cardBg()).borderRadius(20)
          Row() {
            Text('隐私政策').fontSize(16).fontColor(this.textPrimary()).layoutWeight(1)
            AppIcon({ name: 'chevron_right', iconSize: 18, iconColor: this.textSecondary() })
          }.width('100%').padding(20).backgroundColor(this.cardBg()).borderRadius(20).onClick(() => {
            this.openLegalDocument('privacy');
          })
          Row() { Text('用户协议').fontSize(16).fontColor(this.textPrimary()).layoutWeight(1);AppIcon({ name: 'chevron_right', iconSize: 18, iconColor: this.textSecondary() }) }
            .id('openUserAgreement').width('100%').padding(20).backgroundColor(this.cardBg()).borderRadius(20).onClick(() => { this.openLegalDocument('terms'); })
          Row() { Text('个人信息处理清单').fontSize(16).fontColor(this.textPrimary()).layoutWeight(1);AppIcon({ name: 'chevron_right', iconSize: 18, iconColor: this.textSecondary() }) }
            .id('openDataProcessing').width('100%').padding(20).backgroundColor(this.cardBg()).borderRadius(20).onClick(() => { this.openLegalDocument('data-processing'); })
          Row() { Text('权限与第三方能力').fontSize(16).fontColor(this.textPrimary()).layoutWeight(1);AppIcon({ name: 'chevron_right', iconSize: 18, iconColor: this.textSecondary() }) }
            .id('openPermissionDisclosure').width('100%').padding(20).backgroundColor(this.cardBg()).borderRadius(20).onClick(() => { this.openLegalDocument('permissions'); })
          Row() {
            Text('开源与第三方声明').fontSize(16).fontColor(this.textPrimary()).layoutWeight(1)
            AppIcon({ name: 'chevron_right', iconSize: 18, iconColor: this.textSecondary() })
          }.id('openSourceNotices').width('100%').padding(20).backgroundColor(this.cardBg()).borderRadius(20)
            .onClick(() => { this.openThirdPartyNotices(); })
          Column({ space: 16 }) {
            Text('联系我们').fontSize(17).fontWeight(FontWeight.Medium).fontColor(this.textPrimary())
            Text('邮箱：请通过应用市场页面联系').fontSize(15).fontColor(this.textSecondary()).copyOption(CopyOptions.LocalDevice)
            Text('QQ：2758811341').fontSize(15).fontColor(this.textSecondary()).copyOption(CopyOptions.LocalDevice)
          }.width('100%').alignItems(HorizontalAlign.Start).padding(20).backgroundColor(this.cardBg()).borderRadius(20)
          Button('停止使用与撤回同意').id('withdrawLegalConsent').width('100%').fontColor(this.textSecondary()).backgroundColor(this.cardBg())
            .onClick(() => { this.withdrawLegalConsent(); })
        }.width('100%').padding({ left: 24, right: 24, bottom: 24 })
      }.width('100%').layoutWeight(1).align(Alignment.TopStart)
    }.width('100%').height('100%')
  }

  @Builder
  buildSettingsTab() {
    Scroll() {
      Column({ space: 20 }) {
        Column({ space: 18 }) {
          Text('外观').fontSize(15).fontWeight(FontWeight.Bold).fontColor(this.textPrimary())
          Row() {
            Text('显示模式').fontColor(this.textPrimary())
            Blank()
            Select([{ value: '跟随系统' }, { value: '浅色' }, { value: '深色' }])
              .selected(this.repo.themeColorMode === 'system' ? 0 : this.repo.themeColorMode === 'light' ? 1 : 2)
              .value(this.repo.themeColorMode === 'system' ? '跟随系统' : this.repo.themeColorMode === 'light' ? '浅色' : '深色')
              .fontColor(this.textPrimary()).optionFontColor(this.textPrimary()).selectedOptionFontColor('#2563EB').menuBackgroundColor(this.cardBg())
              .onSelect((index: number) => { this.setTheme(index === 0 ? 'system' : index === 1 ? 'light' : 'dark'); })
          }.width('100%')
          Row() {
            Text('阅读翻页').fontColor(this.textPrimary())
            Blank()
            Select([{ value: '上下滑动' }, { value: '左右翻页' }])
              .selected(this.readingDirection === 'vertical' ? 0 : 1)
              .value(this.readingDirection === 'vertical' ? '上下滑动' : '左右翻页')
              .fontColor(this.textPrimary()).optionFontColor(this.textPrimary()).selectedOptionFontColor('#2563EB').menuBackgroundColor(this.cardBg())
              .onSelect((index: number) => {
                this.repo.readingDirection = index === 0 ? 'vertical' : 'horizontal';
                this.repo.persist(); this.syncStateFromRepo();
              })
          }.width('100%')
        }.width('100%').alignItems(HorizontalAlign.Start).padding(20).backgroundColor(this.cardBg()).borderRadius(20)

        Column({ space: 14 }) {
          Text('手机本地 BGE').fontSize(15).fontWeight(FontWeight.Bold).fontColor(this.textPrimary())
          Text('12 条公开示例；Top4/Top7。手机端 BGE 向量和关键词联合检索。')
            .fontSize(12).fontColor(this.textSecondary())
          Row() {
            Text('服务状态').fontColor(this.textPrimary())
            Blank()
            Text(this.pcHealthBadgeText())
              .fontSize(12).fontColor(this.pcHealthBadgeColor())
          }.width('100%')
          Text(this.pcConstantNotice).fontSize(12).fontColor(this.textSecondary())
          Button('检查本机模型').fontColor('#2563EB').backgroundColor(this.bgPrimary()).width('100%')
            .enabled(!this.pcBusy).onClick(() => { this.checkPcHealth(); })
        }.width('100%').alignItems(HorizontalAlign.Start).padding(20).backgroundColor(this.cardBg()).borderRadius(20)

        if (!this.pcMode) {
        Column({ space: 18 }) {
          Text('搜索与历史').fontSize(15).fontWeight(FontWeight.Bold).fontColor(this.textPrimary())
          Row() {
            Text('智能搜索').fontColor(this.textPrimary())
            Blank()
            Text(this.isAIStarting ? '正在启动' : this.aiStatus.isNativeEmbeddingReady ? '已开启' : '启动失败 · 重试')
              .fontColor(this.aiStatus.isNativeEmbeddingReady ? this.textSecondary() : '#2563EB')
              .onClick(() => {
                if (this.isAIStarting || this.aiStatus.isNativeEmbeddingReady) return;
                this.showSearchSetup = true;
              })
          }.width('100%')

          if (!this.isAIStarting && !this.aiStatus.isNativeEmbeddingReady) {
            Text('本地模型尚未启动，关键词搜索仍可用').fontSize(13).fontColor(this.textSecondary())
          }
          Row() {
            Text('记录搜索历史').fontColor(this.textPrimary())
            Blank()
            Toggle({ type: ToggleType.Switch, isOn: this.repo.isHistoryRecordingEnabled }).onChange((enabled: boolean) => {
              this.repo.isHistoryRecordingEnabled = enabled; this.repo.persist(); this.syncStateFromRepo();
            })
          }.width('100%')
          Row() {
            Text('在首页显示历史').fontColor(this.textPrimary())
            Blank()
            Toggle({ type: ToggleType.Switch, isOn: !this.repo.hideSensitiveHistoryOnHome }).onChange((enabled: boolean) => {
              this.repo.hideSensitiveHistoryOnHome = !enabled; this.repo.persist(); this.syncStateFromRepo();
            })
          }.width('100%')
          Row() {
            Text('包含历史版本').fontColor(this.textPrimary())
            Blank()
            Toggle({ type: ToggleType.Switch, isOn: this.includeHistorical }).onChange((enabled: boolean) => {
              this.includeHistorical = enabled; this.repo.includeHistoricalVersionsByDefault = enabled; this.repo.persist();
            })
          }.width('100%')
          Button('清空搜索与学习记录').fontColor('#2563EB').backgroundColor(this.bgPrimary()).width('100%')
            .enabled(this.searchHistory.length > 0 || this.learningRecordCount > 0).onClick(() => {
              this.repo.clearAllHistory(); this.backgroundRetrieval.closeWhenIdle();
              this.syncStateFromRepo(); this.showToast('搜索历史和学习记录已清空');
            })
        }.width('100%').alignItems(HorizontalAlign.Start).padding(20).backgroundColor(this.cardBg()).borderRadius(20)

        Column({ space: 14 }) {
          Text('本地缓存与学习').fontSize(15).fontWeight(FontWeight.Bold).fontColor(this.textPrimary())
          Row() {
            Text('复用相同查询结果').fontColor(this.textPrimary())
            Blank()
            Toggle({ type: ToggleType.Switch, isOn: this.resultCacheEnabled }).id('resultCacheToggle').onChange((enabled: boolean) => {
              try { this.searchMemory.setCacheEnabled(enabled); this.syncStateFromRepo(); }
              catch (_) { this.showToast('设置未保存，请重试'); }
            })
          }.width('100%')
          Text('仅保存在本机；资料、版本或搜索条件变化后重新检索。').fontSize(12).fontColor(this.textSecondary())
          Button('清除搜索缓存').id('clearSearchCache').fontColor('#2563EB').backgroundColor(this.bgPrimary()).width('100%')
            .onClick(() => { try { this.searchMemory.clearCache(); this.backgroundRetrieval.closeWhenIdle(); this.showToast('已清除搜索缓存，资料和笔记保留'); } catch (_) { this.showToast('清除未完成，请重试'); } })
          Row() {
            Text('本地反馈学习').fontColor(this.textPrimary())
            Blank()
            Toggle({ type: ToggleType.Switch, isOn: this.localLearningEnabled }).id('localLearningToggle').onChange((enabled: boolean) => {
              try { this.searchMemory.setLearningEnabled(enabled); this.syncStateFromRepo(); }
              catch (_) { this.showToast('设置未保存，请重试'); }
            })
          }.width('100%')
          Text('根据有用、不相关和少量阅读反馈微调同一资料内的排序，下一次搜索生效。反馈不代表答案已核实，可随时撤销或关闭。')
            .fontSize(12).fontColor(this.textSecondary())
          Text('本机学习记录 ' + this.learningRecordCount + ' 条').fontSize(12).fontColor(this.textSecondary())
          Button('清除学习记录').id('clearLocalLearning').fontColor('#2563EB').backgroundColor(this.bgPrimary()).width('100%')
            .onClick(() => { try { this.searchMemory.clearLearning(); this.syncStateFromRepo(); this.showToast('已清除本地学习记录，搜索历史保留'); } catch (_) { this.showToast('清除未完成，请重试'); } })
        }.width('100%').alignItems(HorizontalAlign.Start).padding(20).backgroundColor(this.cardBg()).borderRadius(20)

        Column({ space: 14 }) {
          Text('搜索方式').fontSize(15).fontWeight(FontWeight.Bold).fontColor(this.textPrimary())
          Row() {
            Text('深度排序').fontColor(this.textPrimary())
            Blank()
            Toggle({ type: ToggleType.Switch, isOn: this.ceExperimentEnabled }).id('deepSortingToggle').onChange((enabled: boolean) => {
              this.ceExperimentEnabled = enabled;
              try { this.searchMemory.setDepthEnabled(enabled); }
              catch (_) { this.showToast('设置未保存，请重试'); }
              if (!enabled) { this.cancelActiveSearch('depth_sorting_disabled'); this.textReviewer.closeWhenIdle(); }
              this.showToast(enabled ? '深度排序已开启' : '深度排序已关闭，搜索准确性可能下降');
            })
          }.width('100%')
          Text(this.ceExperimentEnabled ? '默认开启，排序完成后一次展示结果。等待时可主动选择快速模式。' : '当前使用基础检索，搜索准确性可能下降。可随时重新开启深度排序。')
            .fontSize(12).fontColor(this.textSecondary())
        }.width('100%').alignItems(HorizontalAlign.Start).padding(20).backgroundColor(this.cardBg()).borderRadius(20)
        }

        Column({ space: 10 }) {
          Text('本地资料').fontSize(15).fontWeight(FontWeight.Bold).fontColor(this.textPrimary())
          Text('请在资料库中选择要核对的离线资料包。')
            .fontSize(12).fontColor(this.textSecondary())
        }.width('100%').alignItems(HorizontalAlign.Start).padding(20).backgroundColor(this.cardBg()).borderRadius(20)

        Row() {
          Text('关于我们').fontSize(15).fontColor(this.textPrimary()).layoutWeight(1)
          AppIcon({ name: 'chevron_right', iconSize: 18, iconColor: this.textSecondary() })
        }.width('100%').padding(20).backgroundColor(this.cardBg()).borderRadius(20).onClick(() => { this.activeSubPage = 'about'; })
      }.width('100%').padding({ left: 24, right: 24, bottom: 112 })
    }.align(Alignment.TopStart).width('100%').layoutWeight(1).scrollBar(BarState.Off)
  }

  @Builder
  buildStorageStatItem(label: string, val: string) {
    Column({ space: 4 }) {
      Text(val)
        .fontSize(14)
        .fontWeight(FontWeight.Bold)
        .fontColor(this.textPrimary())
      Text(label)
        .fontSize(11)
        .fontColor(this.textMuted())
    }
  }

  // ============================================================================
  // 浮层与模态对话框：加号菜单、导入确认、文档扫描仪、版本策略、添加批注
  // ============================================================================
  @Builder
  buildPlusActionSheet() {
    Stack({ alignContent: Alignment.Bottom }) {
      Column()
        .width('100%')
        .height('100%')
        .backgroundColor('rgba(15, 23, 42, 0.40)')
        .onClick(() => {
          this.showPlusMenuSheet = false;
        })

      Column({ space: 10 }) {
        Text('添加资料')
          .fontSize(16)
          .fontWeight(FontWeight.Bold)
          .fontColor(this.textPrimary())
          .margin({ bottom: 4 })

        this.buildActionSheetRow('doc_text', '选择文件', () => {
          this.showPlusMenuSheet = false;
          this.pendingImportModeType = 'single_file';
          this.chooseImport();
        })

        this.buildActionSheetRow('folder_tab', '导入文件夹', () => {
          this.showPlusMenuSheet = false;
          this.pendingImportModeType = 'folder_batch';
          this.chooseImport(true);
        })

        this.buildActionSheetRow('doc_text', '从相册选择图片', () => {
          this.showPlusMenuSheet = false;
          this.pendingImportModeType = 'single_file';
          this.choosePhotos();
        })

        this.buildActionSheetRow('scan', '拍照扫描', () => {
          this.showPlusMenuSheet = false;
          this.showScannerModal = true;
        })

        this.buildActionSheetRow('plus', '新建文件夹', () => {
          this.showPlusMenuSheet = false;
          this.newFolderInputName = '';
          this.showNewFolderModal = true;
        })

        Button('取消')
          .fontSize(14)
          .fontColor(this.textSecondary())
          .backgroundColor(this.bgPrimary())
          .width('100%')
          .height(42)
          .borderRadius(21)
          .margin({ top: 6 })
          .onClick(() => {
            this.showPlusMenuSheet = false;
          })
      }
      .width('100%')
      .padding({ left: 20, right: 20, top: 22, bottom: 32 })
      .backgroundColor(this.cardBg())
      .borderRadius({ topLeft: 28, topRight: 28 })
    }
    .width('100%')
    .height('100%')
  }

  @Builder
  buildActionSheetRow(iconName: string, title: string, action: () => void) {
    Row({ space: 12 }) {
      AppIcon({ name: iconName, iconSize: 20, iconColor: '#2563EB', strokeW: 1.8 })
      Text(title)
        .fontSize(15)
        .fontWeight(FontWeight.Medium)
        .fontColor(this.textPrimary())
        .layoutWeight(1)
      AppIcon({ name: 'chevron_right', iconSize: 16, iconColor: this.textMuted(), strokeW: 1.8 })
    }
    .width('100%')
    .padding(14)
    .backgroundColor(this.bgPrimary())
    .borderRadius(16)
    .onClick(action)
  }

  @Builder
  buildImportConfirmationModal() {
    Stack({ alignContent: Alignment.Center }) {
      Column()
        .width('100%')
        .height('100%')
        .backgroundColor('rgba(15, 23, 42, 0.45)')
        .onClick(() => {
          this.showImportConfirmModal = false;
        })

      Column({ space: 14 }) {
        Text(this.pendingImportModeType === 'folder_batch' ? '导入文件夹' : '导入资料')
          .fontSize(17)
          .fontWeight(FontWeight.Bold)
          .fontColor(this.textPrimary())

        Column({ space: 6 }) {
          Text('已选择的资料')
            .fontSize(12)
            .fontColor(this.textSecondary())
          Text(this.importFileName)
            .fontSize(14)
            .fontColor(this.textPrimary())
            .backgroundColor(this.bgPrimary())

        }
        .width('100%')
        .alignItems(HorizontalAlign.Start)

        Column({ space: 6 }) {
          Text('目标分类文件夹（未选择时放入“默认”）')
            .fontSize(12)
            .fontColor(this.textSecondary())
          Flex({ wrap: FlexWrap.Wrap }) {
            Text('默认')
              .fontSize(12)
              .fontColor(this.importTargetFolder === '默认' ? '#FFFFFF' : this.textSecondary())
              .padding({ left: 10, right: 10, top: 6, bottom: 6 })
              .backgroundColor(this.importTargetFolder === '默认' ? '#2563EB' : this.bgPrimary())
              .borderRadius(12)
              .onClick(() => { this.importTargetFolder = '默认'; })
            ForEach(this.folders.filter((f: FolderCategory) => f.name !== '默认'), (f: FolderCategory) => {
              Text(f.name)
                .fontSize(12)
                .fontColor(this.importTargetFolder === f.name ? '#FFFFFF' : this.textSecondary())
                .padding({ left: 10, right: 10, top: 6, bottom: 6 })
                .backgroundColor(this.importTargetFolder === f.name ? '#2563EB' : this.bgPrimary())
                .borderRadius(12)
                .onClick(() => {
                  this.importTargetFolder = f.name;
                })
            })
          }
        }
        .width('100%')
        .alignItems(HorizontalAlign.Start)

        Column({ space: 6 }) {
          Text('保存方式')
            .fontSize(12)
            .fontColor(this.textSecondary())

          Row({ space: 8 }) {
            Text('保存到应用')
              .fontSize(12)
              .fontWeight(this.importSaveMode === 'independent' ? FontWeight.Bold : FontWeight.Regular)
              .fontColor(this.importSaveMode === 'independent' ? '#1D4ED8' : this.textSecondary())
              .padding(10)
              .layoutWeight(1)
              .textAlign(TextAlign.Center)
              .backgroundColor(this.importSaveMode === 'independent' ? '#DBEAFE' : this.bgPrimary())
              .borderRadius(12)
              .onClick(() => {
                this.importSaveMode = 'independent';
              })

            Text('关联原文件')
              .fontSize(12)
              .fontWeight(this.importSaveMode === 'linked' ? FontWeight.Bold : FontWeight.Regular)
              .fontColor(this.importSaveMode === 'linked' ? '#1D4ED8' : this.textSecondary())
              .padding(10)
              .layoutWeight(1)
              .textAlign(TextAlign.Center)
              .backgroundColor(this.importSaveMode === 'linked' ? '#DBEAFE' : this.bgPrimary())
              .borderRadius(12)
              .onClick(() => {
                this.importSaveMode = 'linked';
              })
          }
          .width('100%')
        }
        .width('100%')
        .alignItems(HorizontalAlign.Start)

        Row({ space: 10 }) {
          Button('取消')
            .fontSize(14)
            .fontColor(this.textSecondary())
            .backgroundColor(this.bgPrimary())
            .layoutWeight(1)
            .height(40)
            .borderRadius(20)
            .onClick(() => {
              this.showImportConfirmModal = false;
            })

          Button('添加资料')
            .fontSize(14)
            .fontColor('#FFFFFF')
            .backgroundColor('#2563EB')
            .layoutWeight(1)
            .height(40)
            .borderRadius(20)
            .onClick(() => {
              this.confirmImport();
            })
        }
        .width('100%')
      }
      .width('88%')
      .padding(22)
      .backgroundColor(this.cardBg())
      .borderRadius(24)
    }
    .width('100%')
    .height('100%')
  }

  @Builder
  buildDocumentScannerModal() {
    Column() {
      Button('返回').onClick(() => { this.showScannerModal = false; })
      DocumentScanner({
        scannerConfig: this.scannerConfig,
        onResult: (code: number, saveType: SaveOption, uris: string[]) => {
          this.showScannerModal = false;
          if (code !== 200 || !uris.length) { if (code !== -1) this.showToast('扫描未完成，请检查相机授权及本机支持情况'); return; }
          this.pendingUris = uris; this.importFileName = '扫描结果 ' + uris.length + ' 项';
          this.pendingImportModeType = 'single_file'; this.showImportConfirmModal = true;
        }
      }).layoutWeight(1)
    }.width('100%').height('100%').backgroundColor(this.cardBg())
  }
  @Builder
  buildNewFolderModal() {
    Stack({ alignContent: Alignment.Center }) {
      Column()
        .width('100%')
        .height('100%')
        .backgroundColor('rgba(15, 23, 42, 0.45)')
        .onClick(() => {
          this.showNewFolderModal = false;
        })

      Column({ space: 14 }) {
        Text('新建文件夹')
          .fontSize(17)
          .fontWeight(FontWeight.Bold)
          .fontColor(this.textPrimary())

        TextInput({ text: this.newFolderInputName, placeholder: '输入文件夹名称' })
          .fontSize(14)
          .fontColor(this.textPrimary())
          .backgroundColor(this.bgPrimary())
          .onChange((val: string) => {
            this.newFolderInputName = val;
          })

        Row({ space: 10 }) {
          Button('取消')
            .fontSize(13)
            .fontColor(this.textSecondary())
            .backgroundColor(this.bgPrimary())
            .layoutWeight(1)
            .height(38)
            .borderRadius(19)
            .onClick(() => {
              this.showNewFolderModal = false;
            })

          Button('创建')
            .fontSize(13)
            .fontColor('#FFFFFF')
            .backgroundColor('#2563EB')
            .layoutWeight(1)
            .height(38)
            .borderRadius(19)
            .onClick(() => {
              const created = this.repo.createNewFolder(this.newFolderInputName);
              if (created) {
                this.syncStateFromRepo();
                this.showToast('已创建分类文件夹「' + created.name + '」');
              }
              this.showNewFolderModal = false;
            })
        }
        .width('100%')
      }
      .width('85%')
      .padding(22)
      .backgroundColor(this.cardBg())
      .borderRadius(24)
    }
    .width('100%')
    .height('100%')
  }

  @Builder
  buildVersionStrategyModal() {
    Stack({ alignContent: Alignment.Center }) {
      Column()
        .width('100%')
        .height('100%')
        .backgroundColor('rgba(15, 23, 42, 0.50)')

      Column({ space: 12 }) {
        Text('如何处理旧版本')
          .fontSize(16)
          .fontWeight(FontWeight.Bold)
          .fontColor(this.textPrimary())

        Text(this.versionImpact())
          .fontSize(13)
          .lineHeight(19)
          .fontColor(this.textSecondary())

        Button('保留历史版本 (默认只搜新版，可随时切换)')
          .fontSize(13)
          .fontColor('#FFFFFF')
          .backgroundColor('#2563EB')
          .width('100%')
          .height(40)
          .borderRadius(20)
          .onClick(() => {
            this.repo.applyVersionStrategy(this.pendingVersionLogicalId, this.pendingVersionNewDocId, 'keep_history');
            this.syncStateFromRepo();
            this.showVersionConflictModal = false;
            this.showToast('已设新版为默认版本，历史旧版及批注完整保留');
          })

        Button('仅保留新版 (清理旧原件与索引，保留笔记摘录)')
          .fontSize(13)
          .fontColor('#B45309')
          .backgroundColor('#FEF3C7')
          .width('100%')
          .height(40)
          .borderRadius(20)
          .onClick(() => {
            const res = this.repo.applyVersionStrategy(this.pendingVersionLogicalId, this.pendingVersionNewDocId, 'keep_new_only');
            this.syncStateFromRepo();
            this.showVersionConflictModal = false;
            this.showToast('已清理旧版释放 ' + res.freedSizeFormatted + '，保留旧笔记摘录 ' + res.preservedExcerptCount + ' 条');
          })

        Button('稍后决定 (暂不清理，在资料详情继续选择)')
          .fontSize(13)
          .fontColor(this.textSecondary())
          .backgroundColor(this.bgPrimary())
          .width('100%')
          .height(38)
          .borderRadius(19)
          .onClick(() => {
            this.repo.applyVersionStrategy(this.pendingVersionLogicalId, this.pendingVersionNewDocId, 'decide_later');
            this.syncStateFromRepo();
            this.showVersionConflictModal = false;
            this.showToast('已暂存新旧版本，稍后可在资料详情页处理');
          })
      }
      .width('88%')
      .padding(22)
      .backgroundColor(this.cardBg())
      .borderRadius(24)
    }
    .width('100%')
    .height('100%')
  }

  @Builder
  buildPassagePicker() {
    Stack({ alignContent: Alignment.Bottom }) {
      Column().width('100%').height('100%').backgroundColor('rgba(15,23,42,0.4)').onClick(() => { this.showPassagePicker = false; })
      Column({ space: 12 }) {
        Row() {
          Text('选取原文').fontSize(20).fontWeight(FontWeight.Bold).fontColor(this.textPrimary()).layoutWeight(1)
          Button('取消').fontSize(13).onClick(() => { this.showPassagePicker = false; })
        }.width('100%')
        Text('点选语段；长按文字可选择其中一句').fontSize(13).fontColor(this.textSecondary()).width('100%')
        Scroll() {
          Column({ space: 12 }) {
            ForEach(this.passageChoices, (chunk: ContentChunk) => {
              Text(chunk.rawText).fontSize(16).lineHeight(26).fontColor(this.textPrimary()).copyOption(CopyOptions.InApp)
                .width('100%').padding(14).backgroundColor(this.activeChunk?.id === chunk.id && this.selectedExcerpt ? (this.isDarkMode ? '#44351B' : '#FFF3CD') : this.bgPrimary()).borderRadius(14)
                .onClick(() => { this.activeChunk = chunk; this.selectedExcerpt = chunk.rawText; this.selectedExcerptStart = 0; })
                .onTextSelectionChange((start: number, end: number) => {
                  if (end > start) { this.activeChunk = chunk; this.selectedExcerpt = chunk.rawText.slice(start, end); this.selectedExcerptStart = start; }
                })
            }, (chunk: ContentChunk) => chunk.id)
          }.width('100%')
        }.width('100%').layoutWeight(1).align(Alignment.TopStart)
        Text(this.selectedExcerpt ? '已选择 ' + this.selectedExcerpt.length + ' 字' : '请选择要标记的原文').fontSize(12).fontColor(this.textSecondary())
        Button(this.selectedMarkType === 'highlight' ? '添加高亮' : '写批注或笔记').width('100%').height(42).enabled(this.selectedExcerpt.length > 0)
          .onClick(() => { this.showPassagePicker = false; if (this.selectedMarkType === 'highlight') this.saveMark(); else this.showAddMarkModal = true; })
      }.width('100%').height('78%').padding({ left: 24, right: 24, top: 22, bottom: 32 }).backgroundColor(this.cardBg()).borderRadius({ topLeft: 24, topRight: 24 })
    }.width('100%').height('100%')
  }

  @Builder
  buildAddMarkModal() {
    Stack({ alignContent: Alignment.Center }) {
      Column()
        .width('100%')
        .height('100%')
        .backgroundColor('rgba(15, 23, 42, 0.45)')
        .onClick(() => {
          this.showAddMarkModal = false;
        })

      Column({ space: 12 }) {
        Text('批注与笔记')
          .fontSize(16)
          .fontWeight(FontWeight.Bold)
          .fontColor(this.textPrimary())

        Text('对应原文').fontSize(12).fontColor(this.textSecondary()).width('100%')
        Scroll() { Text(this.selectedExcerpt).fontSize(14).lineHeight(22).fontColor(this.textPrimary()).width('100%').padding(12) }
          .width('100%').height(110).backgroundColor(this.bgPrimary()).borderRadius(12).align(Alignment.TopStart)

        Row({ space: 8 }) {
          Text('文字批注')
            .fontSize(12)
            .fontWeight(this.selectedMarkType === 'annotation' ? FontWeight.Bold : FontWeight.Regular)
            .fontColor(this.selectedMarkType === 'annotation' ? '#FFFFFF' : this.textSecondary())
            .padding({ left: 12, right: 12, top: 6, bottom: 6 })
            .backgroundColor(this.selectedMarkType === 'annotation' ? '#2563EB' : this.bgPrimary())
            .borderRadius(12)
            .onClick(() => {
              this.selectedMarkType = 'annotation';
            })

          Text('个人笔记')
            .fontSize(12)
            .fontWeight(this.selectedMarkType === 'personal_note' ? FontWeight.Bold : FontWeight.Regular)
            .fontColor(this.selectedMarkType === 'personal_note' ? '#FFFFFF' : this.textSecondary())
            .padding({ left: 12, right: 12, top: 6, bottom: 6 })
            .backgroundColor(this.selectedMarkType === 'personal_note' ? '#2563EB' : this.bgPrimary())
            .borderRadius(12)
            .onClick(() => {
              this.selectedMarkType = 'personal_note';
            })
        }

        TextInput({ text: this.markTitleInput, placeholder: '可选：批注/笔记标题' })
          .fontSize(14)
          .fontColor(this.textPrimary())
          .backgroundColor(this.bgPrimary())
          .onChange((val: string) => {
            this.markTitleInput = val;
          })

        TextInput({ text: this.markCommentInput, placeholder: this.selectedMarkType === 'personal_note' ? '记录阅读想法、总结或后续计划' : '写下对这段原文的解释、疑问或更正' })
          .fontSize(14)
          .fontColor(this.textPrimary())
          .backgroundColor(this.bgPrimary())
          .onChange((val: string) => {
            this.markCommentInput = val;
          })

        Row({ space: 10 }) {
          Button('取消')
            .fontSize(13)
            .fontColor(this.textSecondary())
            .backgroundColor(this.bgPrimary())
            .layoutWeight(1)
            .height(38)
            .borderRadius(19)
            .onClick(() => {
              this.showAddMarkModal = false;
            })

          Button('保存')
            .fontSize(13)
            .fontColor('#FFFFFF')
            .backgroundColor('#2563EB')
            .layoutWeight(1)
            .height(38)
            .borderRadius(19)
            .onClick(() => {
              this.saveMark();
            })
        }
        .width('100%')
      }
      .width('86%')
      .padding(22)
      .backgroundColor(this.cardBg())
      .borderRadius(24)
    }
    .width('100%')
    .height('100%')
  }
}
