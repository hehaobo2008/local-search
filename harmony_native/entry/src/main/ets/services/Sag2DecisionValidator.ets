// SAG2 一跳/联合决策的运行时校验（contracts/sag2_decision.gbnf 第 3-10 行硬约束）。
// 仅做结构与授权校验，不产生语义“支持”判定。越权 ID、重复、缺 bridge/missing、版本冲突一律拒绝。
import { Sag2Decision } from './Sag2Types';

export interface ValidatorCandidate {
  sourceId: string;
  docId: string;
  versionId: string;
  scopeTag: string;
}

export interface ValidatorContext {
  authorizedIds: string[];
  candidates: ValidatorCandidate[];
  hop: number;
  maxHops: number;
  tokenCount: number;
  tokenBudget: number;
  truncated: boolean;
}

export interface Sag2Validation {
  ok: boolean;
  code: string;
}

const STATUSES: string[] = ['COMPLETE', 'NEED_HOP', 'PARTIAL', 'NO_SUPPORT'];
const SOURCE_ID_PATTERN: RegExp = /^S[1-9][0-9]?$/;

function reject(code: string): Sag2Validation {
  return { ok: false, code: code };
}

export function validateSag2Decision(decision: Sag2Decision, ctx: ValidatorContext): Sag2Validation {
  if (ctx.truncated) return reject('truncated_output');
  if (!STATUSES.includes(decision.status)) return reject('bad_status');
  if (ctx.tokenCount > ctx.tokenBudget) return reject('token_budget');
  if (ctx.hop > ctx.maxHops) return reject('hop_budget');

  const authorized: Set<string> = new Set<string>();
  for (const id of ctx.authorizedIds) authorized.add(id);

  const seen: Set<string> = new Set<string>();
  for (const id of decision.selected_ids) {
    if (!SOURCE_ID_PATTERN.test(id)) return reject('id_format');
    if (!authorized.has(id)) return reject('id_not_authorized');
    if (seen.has(id)) return reject('duplicate_id');
    seen.add(id);
  }

  let roleKeyNotSelected: boolean = false;
  decision.roles.forEach((_value: string, key: string): void => {
    if (!seen.has(key)) roleKeyNotSelected = true;
  });
  if (roleKeyNotSelected) return reject('role_key_not_selected');

  if (decision.status === 'NO_SUPPORT' && decision.selected_ids.length > 0) return reject('no_support_has_candidates');
  if (decision.status === 'NEED_HOP' && decision.bridge_query.trim().length === 0) return reject('need_hop_missing_bridge');
  if (decision.status === 'PARTIAL') {
    if (decision.missing_aspect.trim().length === 0) return reject('partial_missing_aspect');
    if (decision.selected_ids.length === 0) return reject('partial_without_selection');
  }
  if (decision.status === 'COMPLETE' && decision.selected_ids.length === 0) return reject('complete_without_selection');

  // 联合判定拒绝版本冲突：同一 doc_id 被选中多个不同 version_id 时不替用户择新。
  const versionsByDoc: Map<string, Set<string>> = new Map<string, Set<string>>();
  for (const id of decision.selected_ids) {
    for (const candidate of ctx.candidates) {
      if (candidate.sourceId !== id) continue;
      let versions: Set<string> | undefined = versionsByDoc.get(candidate.docId);
      if (versions === undefined) { versions = new Set<string>(); versionsByDoc.set(candidate.docId, versions); }
      versions.add(candidate.versionId);
    }
  }
  let conflict: boolean = false;
  versionsByDoc.forEach((versions: Set<string>): void => { if (versions.size > 1) conflict = true; });
  if (conflict) return reject('version_conflict');

  return { ok: true, code: '' };
}