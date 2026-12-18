// 范围完整性与授权后的待核对判定。与 Sag2DecisionValidator 分工：
// validator 只校验结构、授权 ID、重复与显式版本冲突；本模块决定最终卡片是否可标 COMPLETE。
// 模型自报的 COMPLETE 不能越过这里的范围完整性检查。
// 纯逻辑、无运行期依赖，便于主机侧镜像执行。

export interface ScopeCandidate {
  sourceId: string;
  articleId: string;
  docId: string;
  versionId: string;
  scopeTag: string;
  chapterPath: string;
  parentId: string;
  parentComplete: boolean;
  tableHeaderMissing: boolean;
  referenceTargets: string[];
}

export interface ScopeVerdict {
  completeness: 'COMPLETE' | 'PARTIAL';
  notes: string[];
}

function addUnique(notes: string[], note: string): void {
  if (note.length === 0) return;
  if (!notes.includes(note)) notes.push(note);
}

function sharesProvenance(left: ScopeCandidate, right: ScopeCandidate): boolean {
  if (left.docId !== right.docId || left.versionId !== right.versionId) return false;
  if (left.parentId === right.parentId || left.referenceTargets.includes(right.articleId) ||
    right.referenceTargets.includes(left.articleId)) return true;
  if (left.chapterPath.length === 0 || right.chapterPath.length === 0) return false;
  const leftSections: string[] = left.chapterPath.split(' / ');
  const rightSections: string[] = right.chapterPath.split(' / ');
  return left.chapterPath === right.chapterPath ||
    (leftSections.length > 1 && rightSections.length > 1 && leftSections[0] === rightSections[0]);
}

// modelStatus 原样接收模型自报，但只有全部本地规则通过才允许输出 COMPLETE。
export function assessScopeCompleteness(modelStatus: string, selectedIds: string[],
  candidates: ScopeCandidate[]): ScopeVerdict {
  const notes: string[] = [];
  const selected: ScopeCandidate[] = [];
  for (const candidate of candidates) {
    if (selectedIds.includes(candidate.sourceId)) selected.push(candidate);
  }
  if (modelStatus === 'NO_SUPPORT' && selected.length > 0) {
    addUnique(notes, '模型未确认直接依据；已找到的原文仅作待核对候选');
  }
  if (selected.length === 0) {
    addUnique(notes, '没有可逐字回查的授权原文');
  }

  const scopes: string[] = [];
  const versionsByDoc: Map<string, string[]> = new Map<string, string[]>();
  for (const candidate of selected) {
    if (candidate.scopeTag.length > 0 && !scopes.includes(candidate.scopeTag)) scopes.push(candidate.scopeTag);
    let versions: string[] | undefined = versionsByDoc.get(candidate.docId);
    if (versions === undefined) { versions = []; versionsByDoc.set(candidate.docId, versions); }
    if (!versions.includes(candidate.versionId)) versions.push(candidate.versionId);
    if (!candidate.parentComplete) addUnique(notes, '父块不完整或缺适用条件，只能作为待核对原文');
    if (candidate.tableHeaderMissing) addUnique(notes, '表格缺少可回查表头，不能单独支撑结论');
  }
  if (scopes.length > 1) addUnique(notes, '选中依据分属不同办理范围，不能互相填补缺口');
  versionsByDoc.forEach((versions: string[]): void => {
    if (versions.length > 1) addUnique(notes, '同一文档存在不同版本，不能合并成一条证据链');
  });

  const selectedArticles: string[] = selected.map((candidate: ScopeCandidate): string => candidate.articleId);
  for (const candidate of selected) {
    for (const target of candidate.referenceTargets) {
      if (target.length === 0 || selectedArticles.includes(target)) continue;
      addUnique(notes, '显式引用未闭合，缺少可核对的下一环原文');
    }
  }
  if (selected.length > 1) {
    const connected: Set<string> = new Set<string>([selected[0].sourceId]);
    for (let pass: number = 0; pass < selected.length; pass++) {
      const previous: number = connected.size;
      for (const candidate of selected) {
        if (connected.has(candidate.sourceId)) continue;
        if (selected.some((other: ScopeCandidate): boolean =>
          connected.has(other.sourceId) && sharesProvenance(candidate, other))) connected.add(candidate.sourceId);
      }
      if (connected.size === previous) break;
    }
    if (connected.size !== selected.length) addUnique(notes, '选中的原文缺少共同的适用章节或原文引用，需核对关系');
  }

  const completeness: 'COMPLETE' | 'PARTIAL' = modelStatus === 'COMPLETE' && notes.length === 0 ? 'COMPLETE' : 'PARTIAL';
  return { completeness: completeness, notes: notes };
}
