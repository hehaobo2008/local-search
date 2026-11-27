// DocumentImportStatus.ets - 资料导入状态标题与安全失败诊断
// 只做纯映射，不接触文件或原始异常文本中的任何用户内容。

import { DocumentEntity, IndexingTask, TaskErrorType } from '../models/DomainModels';

export interface DocumentImportStatusView {
  visible: boolean;
  title: string;
  detail: string;
  actionLabel: string;
  actionEnabled: boolean;
  isActive: boolean;
}

export interface ImportFailureDiagnosis {
  code: string;
  note: string;
  errorType: TaskErrorType;
}

export const UNEXPECTED_IMPORT_ERROR: string = 'unexpected_import_error';
const ERROR_CODE_PATTERN: RegExp = /^[a-z][a-z0-9_]{0,63}$/;

const FAILURE_DEFINITIONS: ImportFailureDiagnosis[] = [
  { code: 'password_required', note: '文件已加密，请在本机解密后重新导入', errorType: 'password_required' },
  { code: 'ocr_failed', note: '文字识别失败，请重试或换一张清晰的图片', errorType: 'blurry_ocr' },
  { code: 'image_read_failed', note: '图片读取失败，可能格式不支持，请核对原件后重试', errorType: 'corrupted' },
  { code: 'unsupported_old_doc', note: '此文件早于 Office 97 格式，可用系统预览原件，正文暂不能整理', errorType: 'unsupported_format' },
  { code: 'unsupported_old_ppt', note: '此文件早于 Office 97 格式，可用系统预览原件，正文暂不能整理', errorType: 'unsupported_format' },
  { code: 'legacy_resource_limit', note: '文件超出旧格式解析预算（32MB 文件、400 万字文本），原件已保留', errorType: 'unsupported_format' },
  { code: 'storage_full', note: '存储空间或索引容量已满，请清理后重试，原件已保留', errorType: 'storage_full' },
  { code: 'no_text', note: '文档中未提取到文字，可打开原件核对，或换用文字版重新导入', errorType: 'unsupported_format' },
  { code: 'invalid_compound_file', note: 'Word 文件结构无法识别，可打开原件核对；如可另存为 .docx 后重新导入', errorType: 'unsupported_format' },
  { code: 'invalid_compound_signature', note: '文件内容尚未识别为传统 DOC、DOCX 或已知导出格式；原件已保留，可在 Word/WPS 中核对实际格式', errorType: 'unsupported_format' },
  { code: 'invalid_compound_size', note: '文档容器缺少完整的数据块，暂不能整理，可在 Word/WPS 中保存副本后重试', errorType: 'unsupported_format' },
  { code: 'invalid_compound_fat_count', note: '文档声明的数据索引数量超出可读取范围，暂不能整理，可在 Word/WPS 中保存副本后重试', errorType: 'unsupported_format' },
  { code: 'invalid_compound_difat', note: '文档索引列表暂无法完整读取，原件已保留，可在 Word/WPS 中保存副本后重试', errorType: 'unsupported_format' },
  { code: 'duplicate_compound_fat', note: '文档数据索引出现重复引用，暂不能安全整理，原件已保留', errorType: 'unsupported_format' },
  { code: 'incomplete_compound_fat', note: '文档的数据索引覆盖不完整，暂不能整理，原件已保留', errorType: 'unsupported_format' },
  { code: 'unsupported_compound_file', note: '此 Word 文件的复合文档格式暂不支持，可另存为 .docx 后重新导入', errorType: 'unsupported_format' },
  { code: 'missing_compound_stream', note: 'Word 文件中未找到正文数据，可打开原件核对；如可另存为 .docx 后重新导入', errorType: 'unsupported_format' },
  { code: 'invalid_doc', note: 'Word 正文结构未能解析，可打开原件核对；如可另存为 .docx 后重新导入', errorType: 'unsupported_format' },
  { code: 'invalid_doc_piece_table', note: 'Word 段落索引未能解析，可打开原件核对；如可另存为 .docx 后重新导入', errorType: 'unsupported_format' },
  { code: 'invalid_legacy_fields', note: 'Word 旧版字段数据未能解析，可打开原件核对；如可另存为 .docx 后重新导入', errorType: 'unsupported_format' },
  { code: 'compound_chain_cycle', note: 'Word 文件内部引用出现循环，暂不能整理正文，可打开原件核对；如可另存为 .docx 后重新导入', errorType: 'unsupported_format' },
  { code: 'invalid_compound_directory', note: '文件目录信息暂无法解析，原件已保留，可打开原文核对', errorType: 'unsupported_format' },
  { code: 'duplicate_compound_stream', note: '文件中存在重复的正文数据流，暂不能安全整理，可打开原文核对', errorType: 'corrupted' },
  { code: 'invalid_compound_chain', note: '文件数据链暂无法读取，原件已保留，可打开原文核对', errorType: 'corrupted' },
  { code: 'invalid_compound_sector', note: '文件数据位置超出实际范围，原件已保留，可打开原文核对', errorType: 'corrupted' },
  { code: 'truncated_compound_stream', note: '文件数据未能完整读取，请核对原文件并重试', errorType: 'corrupted' },
  { code: 'truncated_compound_payload', note: '文档声明的数据未能完整读到，原件已保留，可在 Word/WPS 中保存副本后重试', errorType: 'unsupported_format' },
  { code: 'truncated_compound_directory', note: '文档目录的数据块未能完整读到，原件已保留，可在 Word/WPS 中保存副本后重试', errorType: 'unsupported_format' },
  { code: 'truncated_compound_minifat', note: '文档的小数据索引未能完整读到，原件已保留，可在 Word/WPS 中保存副本后重试', errorType: 'unsupported_format' },
  { code: 'truncated_compound_ministream', note: '文档的小数据容器未能完整读到，原件已保留，可在 Word/WPS 中保存副本后重试', errorType: 'unsupported_format' },
  { code: 'doc_format_rtf', note: '此 .doc 文件实际为 RTF，当前暂不能提取其正文，可在本机另存为 DOC 或 DOCX 后导入', errorType: 'unsupported_format' },
  { code: 'doc_format_html', note: '此 .doc 文件实际为网页格式，当前暂不能提取其正文，可在本机另存为 DOC 或 DOCX 后导入', errorType: 'unsupported_format' },
  { code: 'doc_format_ooxml', note: '此文件实际为 DOCX，请在本机另存为 .docx 后导入，原件已保留', errorType: 'unsupported_format' },
  { code: 'doc_format_wordml', note: '此 .doc 文件实际为 Word XML，当前暂不能提取正文，可在本机另存为 DOCX 后导入', errorType: 'unsupported_format' },
  { code: 'doc_format_mhtml', note: '此 .doc 文件实际为网页归档，当前暂不能提取正文，可在本机另存为 DOCX 后导入', errorType: 'unsupported_format' },
  { code: 'invalid_docx', note: '压缩文档中未找到可解析的 Word 正文，可打开原件核对', errorType: 'unsupported_format' },
  { code: 'unsafe_docx', note: 'Word 压缩文档包含无法安全读取的路径，原件已保留', errorType: 'unsupported_format' },
  { code: 'docx_resource_limit', note: 'Word 压缩文档超出本地解析预算，原件已保留', errorType: 'unsupported_format' },
  { code: 'unexpected_import_error', note: '整理未能完成，可重试；原件与旧版本保持可用', errorType: 'corrupted' },
];

function knownCode(code: string): boolean {
  return FAILURE_DEFINITIONS.some((item: ImportFailureDiagnosis) => item.code === code);
}

// TaskPool wraps thrown Error messages as "Error: <message>" on HarmonyOS.
// Remove only anchored standard error labels, then retain a whitelisted code.
// Arbitrary exception text, paths, titles and body text never leave this map.
export function safeImportErrorCode(message: string): string {
  const text = (message || '').trim()
    .replace(/^(?:(?:Error|TypeError|RangeError|BusinessError):\s*){1,4}/, '');
  if (knownCode(text)) return text;
  const token = text.split(/[\s:：]+/)[0];
  if (ERROR_CODE_PATTERN.test(token) && knownCode(token)) return token;
  return UNEXPECTED_IMPORT_ERROR;
}

export function describeImportFailure(message: string): ImportFailureDiagnosis {
  const code = safeImportErrorCode(message);
  const diagnosis = FAILURE_DEFINITIONS.find((item: ImportFailureDiagnosis) => item.code === code)!;
  return {
    code: code,
    note: diagnosis.note + '；错误码：' + code,
    errorType: diagnosis.errorType
  };
}

function hiddenView(): DocumentImportStatusView {
  return { visible: false, title: '', detail: '', actionLabel: '', actionEnabled: false, isActive: false };
}

export function resolveDocumentImportStatus(doc: DocumentEntity | null,
  task: IndexingTask | null, busy: boolean): DocumentImportStatusView {
  if (!doc) return hiddenView();
  const note = (doc.statusNote || '').trim();
  if (doc.indexStatus === 'searchable' && (!task || task.stage === 'completed')) return hiddenView();
  const active = task !== null && task.stage !== 'completed' && task.stage !== 'failed' && task.stage !== 'paused';
  if (active) {
    return {
      visible: true, title: '正在整理',
      detail: (task.stageDescription || note || '正在读取原文，请稍候'),
      actionLabel: '', actionEnabled: false, isActive: true
    };
  }
  if (doc.indexStatus === 'paused' || (task !== null && task.stage === 'paused')) {
    return {
      visible: true, title: '整理已暂停',
      detail: (task ? task.stageDescription : '') || note || '可继续整理剩余页面',
      actionLabel: '继续整理', actionEnabled: !busy, isActive: false
    };
  }
  if (doc.indexStatus === 'waiting') {
    return {
      visible: true, title: '等待整理',
      detail: note || '已加入资料库，等待开始整理',
      actionLabel: '', actionEnabled: false, isActive: false
    };
  }
  if (doc.indexStatus === 'indexing') {
    return {
      visible: true, title: '正在整理',
      detail: note || '正在读取原文，请稍候',
      actionLabel: '', actionEnabled: false, isActive: false
    };
  }
  if (doc.indexStatus === 'partially_searchable') {
    if (doc.indexedPages > 0) {
      return {
        visible: true, title: '部分内容可搜索',
        detail: note || '部分页面尚未整理完成，可重试整理',
        actionLabel: '重试整理', actionEnabled: !busy, isActive: false
      };
    }
    return {
      visible: true, title: '正文暂未整理成功',
      detail: note || '尚未提取到可用正文，可重试整理；原件仍保留',
      actionLabel: '重试整理', actionEnabled: !busy, isActive: false
    };
  }
  if (doc.indexStatus === 'needs_action') {
    return {
      visible: true, title: '正文整理失败',
      detail: note || '未完成整理，可重试；原件仍保留',
      actionLabel: '重试整理', actionEnabled: !busy, isActive: false
    };
  }
  return {
    visible: true, title: '正文整理失败',
    detail: note || '未完成整理，可重试；原件仍保留',
    actionLabel: '重试整理', actionEnabled: !busy, isActive: false
  };
}
