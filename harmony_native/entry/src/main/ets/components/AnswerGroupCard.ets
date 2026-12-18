// AnswerGroupCard.ets - LS v2 答案组卡片（Phase 1 UI）
// 严格对齐冻结契约 contracts/answer_group.schema.json 的结构与字段类型。
// 说明：文件底部的 ANSWER_GROUP_MOCK_* 为本地演示用「测试夹具」，非真实检索产物，
// 真实 AnswerGroupResult 由后续整合产物注入后替换夹具；夹具不携带任何耗时测量。

import { AppIcon } from './VectorIcons';
import { AnswerGroup, AnswerGroupResult, AnswerItem, ParentMemberView } from '../services/Sag2Types';

export { AnswerGroup, AnswerGroupResult, AnswerItem } from '../services/Sag2Types';

interface SummarySegment {
  text: string;
  isRef: boolean;
  id: string;
}

@Component
export struct AnswerGroupCard {
  @Prop group: AnswerGroup = {
    group_id: '',
    scenario_label: '',
    completeness: 'COMPLETE',
    items: [],
    summary: { status: 'idle', text: '', cited_ids: [] }
  };
  @Prop dark: boolean = false;
  @Prop selectedSourceId: string = '';
  @State expandedParent: string = '';
  onClickItem: (sourceId: string) => void = (sourceId: string) => {};

  private cardBg(): string {
    return this.dark ? '#151F32' : '#FFFFFF';
  }

  private fieldBg(): string {
    return this.dark ? '#0F1729' : '#F2F5FA';
  }

  private textPrimary(): string {
    return this.dark ? '#F1F5F9' : '#111827';
  }

  private textSecondary(): string {
    return this.dark ? '#94A3B8' : '#6B7280';
  }

  private textMuted(): string {
    return this.dark ? '#64748B' : '#9CA3AF';
  }

  private borderSubtle(): string {
    return this.dark ? '#1E293B' : '#E5E7EB';
  }

  private completenessText(): string {
    return this.group.completeness === 'PARTIAL' ? '缺证 · PARTIAL' : '完整 · COMPLETE';
  }

  private completenessColor(): string {
    return this.group.completeness === 'PARTIAL' ? '#B45309' : '#047857';
  }

  private completenessBg(): string {
    return this.group.completeness === 'PARTIAL' ? '#FEF3C7' : '#D1FAE5';
  }

  private summaryStatusLabel(): string {
    const status = this.group.summary.status;
    if (status === 'done') return '已生成';
    if (status === 'streaming') return '生成中';
    if (status === 'skipped') return '已跳过';
    if (status === 'error') return '生成失败';
    return '未生成';
  }

  private summaryStatusColor(): string {
    const status = this.group.summary.status;
    if (status === 'done') return '#047857';
    if (status === 'streaming') return '#1D4ED8';
    if (status === 'skipped') return '#475569';
    if (status === 'error') return '#B45309';
    return '#475569';
  }

  private summaryFallbackText(): string {
    const status = this.group.summary.status;
    if (status === 'skipped') return '已跳过自动总结；以下依据仍可独立核对。';
    if (status === 'error') return '总结生成失败或超时；以下依据仍可独立核对。';
    if (status === 'idle') return '未生成组内总结；以下依据可独立核对。';
    return '以下依据可独立核对。';
  }

  private metaLine(item: AnswerItem): string {
    const parts: string[] = [item.doc_title, item.article_no];
    if (item.pdf_page_start !== undefined && item.pdf_page_start > 0) {
      parts.push('第' + item.pdf_page_start + '页');
    } else {
      parts.push('物理页待核对');
    }
    if (item.version_id.length > 0) parts.push(item.version_id);
    return parts.join(' · ');
  }

  private isHighlighted(sourceId: string): boolean {
    return this.selectedSourceId.length > 0 && this.selectedSourceId === sourceId;
  }

  private parseSummarySegments(text: string): SummarySegment[] {
    const segments: SummarySegment[] = [];
    const re = new RegExp('(\\[S[1-9][0-9]?\\])', 'g');
    let last = 0;
    let match: RegExpExecArray | null = re.exec(text);
    while (match !== null) {
      if (match.index > last) {
        segments.push({ text: text.substring(last, match.index), isRef: false, id: '' });
      }
      const token = match[0];
      segments.push({ text: token, isRef: true, id: token.substring(1, token.length - 1) });
      last = match.index + token.length;
      match = re.exec(text);
    }
    if (last < text.length) {
      segments.push({ text: text.substring(last), isRef: false, id: '' });
    }
    return segments;
  }

  private cite(sourceId: string): void {
    this.onClickItem(sourceId);
  }

  @Builder
  buildCompletenessBadge() {
    Text(this.completenessText())
      .fontSize(11)
      .fontWeight(FontWeight.Medium)
      .fontColor(this.completenessColor())
      .padding({ left: 9, right: 9, top: 3, bottom: 3 })
      .backgroundColor(this.completenessBg())
      .borderRadius(8)
  }

  @Builder
  buildMissingNote() {
    Row({ space: 8 }) {
      AppIcon({ name: 'info', iconSize: 16, iconColor: '#B45309', strokeW: 2.0 })
      Text('缺证提示：' + (this.group.missing_note !== undefined ? this.group.missing_note : '本情形缺少关键环节条款'))
        .fontSize(12)
        .lineHeight(18)
        .fontColor('#92400E')
        .layoutWeight(1)
    }
    .width('100%')
    .padding(10)
    .alignItems(VerticalAlign.Top)
    .backgroundColor(this.dark ? 'rgba(180, 83, 9, 0.18)' : '#FEF3C7')
    .borderRadius(10)
  }

  @Builder
  buildItemRow(item: AnswerItem) {
    Column({ space: 6 }) {
      Row({ space: 8 }) {
        Text('[' + item.source_id + ']')
          .fontSize(12)
          .fontWeight(FontWeight.Bold)
          .fontColor('#1D4ED8')
          .padding({ left: 8, right: 8, top: 2, bottom: 2 })
          .backgroundColor('#DBEAFE')
          .borderRadius(8)
        Text(item.role_tag.length > 0 ? item.role_tag : '依据')
          .fontSize(12)
          .fontWeight(FontWeight.Medium)
          .fontColor(this.textSecondary())
          .layoutWeight(1)
          .maxLines(1)
          .textOverflow({ overflow: TextOverflow.Ellipsis })
        if (item.hop === 2) {
          Text('二跳补查')
            .fontSize(10)
            .fontColor('#7C3AED')
            .padding({ left: 6, right: 6, top: 2, bottom: 2 })
            .backgroundColor(this.dark ? 'rgba(124, 58, 237, 0.2)' : '#EDE9FE')
            .borderRadius(6)
        }
      }
      .width('100%')

      Text(item.snippet)
        .fontSize(14)
        .lineHeight(21)
        .fontColor(this.textPrimary())
        .width('100%')

      Text(this.metaLine(item))
        .fontSize(11)
        .fontColor(this.textMuted())
        .width('100%')
        .maxLines(1)
        .textOverflow({ overflow: TextOverflow.Ellipsis })
      if ((item.parent_members?.length ?? 0) > 0) {
        Text(this.expandedParent === item.source_id ? '收起完整依据' : '展开完整依据')
          .fontSize(12)
          .fontColor(this.dark ? '#93C5FD' : '#1D4ED8')
          .padding({ top: 5, bottom: 5 })
          .onClick(() => { this.expandedParent = this.expandedParent === item.source_id ? '' : item.source_id; })
        if (this.expandedParent === item.source_id) {
          ForEach(item.parent_members ?? [], (member: ParentMemberView) => {
            Column({ space: 4 }) {
              if (member.table_header_text.length > 0) {
                Text(member.table_header_text).fontSize(12).fontColor(this.textMuted()).width('100%')
              }
              Text(member.text).fontSize(13).lineHeight(19).fontColor(this.textPrimary()).width('100%')
            }.width('100%')
          }, (member: ParentMemberView): string => member.article_id)
        }
      }
    }
    .width('100%')
    .padding(12)
    .alignItems(HorizontalAlign.Start)
    .backgroundColor(this.isHighlighted(item.source_id)
      ? (this.dark ? 'rgba(37, 99, 235, 0.22)' : '#EFF6FF')
      : this.fieldBg())
    .borderRadius(12)
    .border({
      width: this.isHighlighted(item.source_id) ? 1.5 : 1,
      color: this.isHighlighted(item.source_id) ? '#2563EB' : this.borderSubtle()
    })
    .onClick(() => { this.cite(item.source_id); })
  }

  @Builder
  buildSummarySegment(seg: SummarySegment) {
    if (seg.isRef) {
      Text('[' + seg.id + ']')
        .fontSize(13)
        .fontWeight(FontWeight.Medium)
        .fontColor('#1D4ED8')
        .decoration({ type: TextDecorationType.Underline, color: '#93C5FD' })
        .margin({ right: 2 })
        .onClick(() => { this.cite(seg.id); })
    } else {
      Text(seg.text)
        .fontSize(13)
        .lineHeight(20)
        .fontColor(this.textPrimary())
    }
  }

  @Builder
  buildSummary() {
    Column({ space: 8 }) {
      Row({ space: 6 }) {
        AppIcon({ name: 'sparkle', iconSize: 14, iconColor: '#2563EB', strokeW: 1.8 })
        Text('组内总结')
          .fontSize(12)
          .fontWeight(FontWeight.Bold)
          .fontColor(this.textSecondary())
        Blank()
        Text(this.summaryStatusLabel())
          .fontSize(10)
          .fontWeight(FontWeight.Medium)
          .fontColor(this.summaryStatusColor())
      }
      .width('100%')

      if (this.group.summary.status === 'done') {
        Flex({ wrap: FlexWrap.Wrap, alignItems: ItemAlign.Center }) {
          ForEach(this.parseSummarySegments(this.group.summary.text), (seg: SummarySegment) => {
            this.buildSummarySegment(seg);
          }, (seg: SummarySegment, index: number) => index.toString() + '_' + seg.text)
        }
        .width('100%')
      } else if (this.group.summary.status === 'streaming') {
        Row({ space: 8 }) {
          LoadingProgress().width(16).height(16).color('#2563EB')
          Text('正在生成组内总结…（下方依据已可独立阅读）')
            .fontSize(12)
            .fontColor(this.textSecondary())
            .layoutWeight(1)
        }
        .width('100%')
      } else {
        Text(this.summaryFallbackText())
          .fontSize(12)
          .lineHeight(18)
          .fontColor(this.textSecondary())
          .width('100%')
      }
    }
    .width('100%')
    .padding({ top: 10 })
    .alignItems(HorizontalAlign.Start)
    .border({ width: { top: 1 }, color: this.borderSubtle() })
  }

  build() {
    Column({ space: 12 }) {
      Row({ space: 8 }) {
        Column({ space: 3 }) {
          Text('适用情形')
            .fontSize(11)
            .fontColor(this.textMuted())
          Text(this.group.scenario_label.length > 0 ? this.group.scenario_label : '未标注适用情形')
            .fontSize(16)
            .fontWeight(FontWeight.Bold)
            .fontColor(this.textPrimary())
            .maxLines(2)
            .textOverflow({ overflow: TextOverflow.Ellipsis })
        }
        .layoutWeight(1)
        .alignItems(HorizontalAlign.Start)

        this.buildCompletenessBadge()
      }
      .width('100%')
      .alignItems(VerticalAlign.Top)

      if (this.group.completeness === 'PARTIAL') {
        this.buildMissingNote()
      }

      Column({ space: 10 }) {
        ForEach(this.group.items, (item: AnswerItem) => {
          this.buildItemRow(item);
        }, (item: AnswerItem) => item.source_id)
      }
      .width('100%')

      this.buildSummary()
    }
    .width('100%')
    .padding(16)
    .alignItems(HorizontalAlign.Start)
    .backgroundColor(this.cardBg())
    .borderRadius(18)
    .border({ width: 1, color: this.dark ? '#1E293B' : 'rgba(255, 255, 255, 0.95)' })
    .shadow({ radius: 10, color: 'rgba(15, 23, 42, 0.04)', offsetX: 0, offsetY: 3 })
  }
}

// ============================================================================
// 以下为本地演示用测试夹具（MOCK FIXTURE）。使用内置 12 条公开条款的真实元数据，
// snippet/full_text 为标注 truncated 的前缀摘录；不包含任何真实耗时测量。
// 仅在未接入真实整合产物时用于 UI 自检，不得作为真机检索结果。
// ============================================================================

interface MockClauseMeta {
  article_id: string;
  doc_id: string;
  doc_title: string;
  version_id: string;
  article_no: string;
  chapter: string;
  pdf_page_start: number;
  source_url: string;
}

const MOCK_RAIL_SOURCE_URL: string = 'https://xxgk.mot.gov.cn/2020/jigou/fgs/202202/t20220225_3643089.html';
const MOCK_CONSTRUCTION_SOURCE_URL: string =
  'https://www.samr.gov.cn/zw/zfxxgk/fdzdgknr/bgt/art/2023/art_e42ecef60e9146af83cf9846821fac6c.html';

const MOCK_CLAUSE_RAIL_16: MockClauseMeta = {
  article_id: 'rail_quality:art-16',
  doc_id: 'rail_quality',
  doc_title: '铁路建设工程质量监督管理规定',
  version_id: 'amended_2021_12_23',
  article_no: '第十六条',
  chapter: '第二章 建设单位质量责任和义务',
  pdf_page_start: 4,
  source_url: MOCK_RAIL_SOURCE_URL
};

const MOCK_CLAUSE_RAIL_17: MockClauseMeta = {
  article_id: 'rail_quality:art-17',
  doc_id: 'rail_quality',
  doc_title: '铁路建设工程质量监督管理规定',
  version_id: 'amended_2021_12_23',
  article_no: '第十七条',
  chapter: '第二章 建设单位质量责任和义务',
  pdf_page_start: 5,
  source_url: MOCK_RAIL_SOURCE_URL
};

const MOCK_CLAUSE_RAIL_39: MockClauseMeta = {
  article_id: 'rail_quality:art-39',
  doc_id: 'rail_quality',
  doc_title: '铁路建设工程质量监督管理规定',
  version_id: 'amended_2021_12_23',
  article_no: '第三十九条',
  chapter: '第五章 监理单位质量责任和义务',
  pdf_page_start: 11,
  source_url: MOCK_RAIL_SOURCE_URL
};

const MOCK_CLAUSE_RAIL_53: MockClauseMeta = {
  article_id: 'rail_quality:art-53',
  doc_id: 'rail_quality',
  doc_title: '铁路建设工程质量监督管理规定',
  version_id: 'amended_2021_12_23',
  article_no: '第五十三条',
  chapter: '第七章 工程质量监督',
  pdf_page_start: 15,
  source_url: MOCK_RAIL_SOURCE_URL
};

const MOCK_CLAUSE_CONSTRUCTION_16: MockClauseMeta = {
  article_id: 'construction_quality:art-16',
  doc_id: 'construction_quality',
  doc_title: '建设工程质量管理条例',
  version_id: 'revised_2019_04_23',
  article_no: '第十六条',
  chapter: '第二章 建设单位的质量责任和义务',
  pdf_page_start: 4,
  source_url: MOCK_CONSTRUCTION_SOURCE_URL
};

const MOCK_CLAUSE_CONSTRUCTION_17: MockClauseMeta = {
  article_id: 'construction_quality:art-17',
  doc_id: 'construction_quality',
  doc_title: '建设工程质量管理条例',
  version_id: 'revised_2019_04_23',
  article_no: '第十七条',
  chapter: '第二章 建设单位的质量责任和义务',
  pdf_page_start: 5,
  source_url: MOCK_CONSTRUCTION_SOURCE_URL
};

const MOCK_CLAUSE_CONSTRUCTION_37: MockClauseMeta = {
  article_id: 'construction_quality:art-37',
  doc_id: 'construction_quality',
  doc_title: '建设工程质量管理条例',
  version_id: 'revised_2019_04_23',
  article_no: '第三十七条',
  chapter: '第五章 工程监理单位的质量责任和义务',
  pdf_page_start: 8,
  source_url: MOCK_CONSTRUCTION_SOURCE_URL
};

function mockAnswerItem(sourceId: string, roleTag: string, meta: MockClauseMeta,
  snippet: string, hop: number): AnswerItem {
  return {
    source_id: sourceId,
    role_tag: roleTag,
    article_id: meta.article_id,
    doc_id: meta.doc_id,
    doc_title: meta.doc_title,
    version_id: meta.version_id,
    article_no: meta.article_no,
    snippet: snippet,
    full_text: snippet,
    hop: hop,
    chapter: meta.chapter,
    pdf_page_start: meta.pdf_page_start,
    source_url: meta.source_url,
    truncated: true
  };
}

export function createAnswerGroupMockResult(scenario: string): AnswerGroupResult {
  const query = '建设单位在铁路工程竣工验收前需要满足哪些条件、由谁组织？';
  if (scenario === 'single') {
    const group: AnswerGroup = {
      group_id: 'g_single',
      scenario_label: '单条闭环：竣工验收组织与备案',
      completeness: 'COMPLETE',
      items: [
        mockAnswerItem('S1', '组织主责', MOCK_CLAUSE_RAIL_16,
          '第十六条 建设单位接到竣工验收申请后，应按规定组织竣工验收，并在竣工验收5日前通知铁路监管部门；竣工验收合格之日起15日内，应将竣工验收报告送相关部门备案。', 1)
      ],
      summary: {
        status: 'done',
        text: '建设单位应按规定组织竣工验收，并在竣工验收合格之日起15日内将竣工验收报告备案。[S1]',
        cited_ids: ['S1']
      }
    };
    return { mode: 'single', query: query, groups: [group], timings_ms: {} };
  }

  if (scenario === 'no_support') {
    return {
      mode: 'no_support',
      query: query,
      groups: [],
      timings_ms: {},
      notice: '在本库 12 条公开条款中未找到可支撑该问题的依据，未返回任何证据组。'
    };
  }

  const groupDone: AnswerGroup = {
    group_id: 'g1',
    scenario_label: '情形一：竣工验收的组织与备案（多跳补证）',
    completeness: 'COMPLETE',
    items: [
      mockAnswerItem('S1', '组织主责', MOCK_CLAUSE_RAIL_16,
        '第十六条 建设单位接到竣工验收申请后，应按规定组织竣工验收，并在竣工验收5日前通知铁路监管部门；竣工验收合格之日起15日内，应将竣工验收报告送相关部门备案。', 1),
      mockAnswerItem('S2', '前置条件', MOCK_CLAUSE_RAIL_17,
        '第十七条 国家验收的铁路建设项目，具备下列条件后建设单位方可申请验收：（一）可行性研究报告批准的工程全部建成且质量合格；（二）初步验收合格且初期运营一年以上，状态良好，发现问题整改完毕。', 2)
    ],
    summary: {
      status: 'done',
      text: '建设单位应在竣工验收5日前通知铁路监管部门并于验收合格后15日内备案；申请国家验收还须满足工程全部建成、初步验收合格等前置条件。[S1][S2]',
      cited_ids: ['S1', 'S2']
    }
  };

  const groupPartial: AnswerGroup = {
    group_id: 'g2',
    scenario_label: '情形二：对照建设工程质量管理条例（缺证）',
    completeness: 'PARTIAL',
    missing_note: '定级→权限→岗位条款链在「岗位分工」一环缺失：仅检索到组织与档案条款，未找到明确岗位职责的条款，已跳过自动总结。',
    items: [
      mockAnswerItem('S1', '同义组织条款', MOCK_CLAUSE_CONSTRUCTION_16,
        '第十六条 建设单位收到建设工程竣工报告后，应当组织设计、施工、工程监理等有关单位进行竣工验收。建设工程竣工验收应当具备下列条件：(一)完成建设工程设计和合同约定的各项内容；(二)有完整的技术档案和施工管理资料。', 1)
    ],
    summary: {
      status: 'skipped',
      text: '',
      cited_ids: []
    }
  };

  const groupError: AnswerGroup = {
    group_id: 'g3',
    scenario_label: '情形三：档案移交义务（总结超时）',
    completeness: 'COMPLETE',
    items: [
      mockAnswerItem('S1', '档案移交', MOCK_CLAUSE_CONSTRUCTION_17,
        '第十七条 建设单位应当严格按照国家有关档案管理的规定，及时收集、整理建设项目各环节的文件资料，建立、健全建设项目档案，并在竣工验收后及时向有关部门移交。', 1),
      mockAnswerItem('S2', '监管归档', MOCK_CLAUSE_RAIL_53,
        '第五十三条 铁路监管部门应及时收集、整理、归档有关监督资料，形成监督工作档案，并确保其真实、完整。', 2)
    ],
    summary: {
      status: 'error',
      text: '',
      cited_ids: []
    }
  };

  const groupStreaming: AnswerGroup = {
    group_id: 'g4',
    scenario_label: '情形四：监理签认责任（总结生成中）',
    completeness: 'COMPLETE',
    items: [
      mockAnswerItem('S1', '监理签认', MOCK_CLAUSE_RAIL_39,
        '第三十九条 监理人员应按照监理规范要求，采用旁站、巡视和平行检验等方式对工程实施监理，并按规定对有关工程资料进行签认。', 1),
      mockAnswerItem('S2', '监理进场', MOCK_CLAUSE_CONSTRUCTION_37,
        '第三十七条 工程监理单位应当选派具备相应资格的总监理工程师和监理工程师进驻施工现场。未经监理工程师签字，建筑材料、建筑构配件和设备不得在工程上使用或者安装。', 2)
    ],
    summary: {
      status: 'streaming',
      text: '',
      cited_ids: []
    }
  };

  return {
    mode: 'group',
    query: query,
    groups: [groupDone, groupPartial, groupError, groupStreaming],
    timings_ms: {},
    notice: '演示夹具：多情形答案组（含 COMPLETE/PARTIAL 与 done/streaming/skipped/error 状态），非真实检索产物。'
  };
}
