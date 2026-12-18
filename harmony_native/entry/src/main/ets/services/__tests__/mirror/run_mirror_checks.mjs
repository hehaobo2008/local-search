// 在主机侧真实执行 ArkTS 纯逻辑（TokenFlow/RrfFusion/Sag2DecisionValidator/VectorsSidecar），
// 与 01-builder 冻结 tokenizer 生成的 Python 金标准夹具、以及真实 vectors.f32 逐项比对。
// 机制：把 .ets 源码做类型擦除可运行化（Node 原生运行 .ts），仅剥离类型模块 import。
import { readFileSync, writeFileSync, mkdirSync, copyFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import assert from 'node:assert/strict';

const here = dirname(fileURLToPath(import.meta.url));
const services = resolve(here, '../..');
const fixtures = resolve(here, '../fixtures');
const gen = resolve(here, '_gen');
mkdirSync(gen, { recursive: true });

function workspaceRoot(start) {
  let p = start;
  for (let i = 0; i < 15; i++) {
    try { readFileSync(resolve(p, 'contracts/corpus_schema.sql')); return p; } catch { p = dirname(p); }
  }
  throw new Error('workspace root not found');
}

function stage(name) {
  const src = readFileSync(resolve(services, name + '.ets'), 'utf8');
  const stripped = src.replace(/^\s*import\s*\{[^}]*\}\s*from\s*'(\.\/Sag2Types|\.\/LocalLlmBridge)';\s*$/gm, '');
  const out = resolve(gen, name + '.ts');
  writeFileSync(out, stripped);
  return import(pathToFileURL(out).href);
}

const results = [];
function check(label, fn) {
  try { fn(); results.push({ label, ok: true }); }
  catch (e) { results.push({ label, ok: false, error: String(e && e.message ? e.message : e) }); }
}

const tf = await stage('TokenFlow');
const rrf = await stage('RrfFusion');
const validator = await stage('Sag2DecisionValidator');
const vectors = await stage('VectorsSidecar');

const tokenCases = JSON.parse(readFileSync(resolve(fixtures, 'token_cases.json'), 'utf8'));
for (const c of tokenCases.tokenize) check('tokenize:' + c.text.slice(0, 12), () => assert.deepEqual(tf.tokenize(c.text), c.tokens));
for (const c of tokenCases.protected) check('protected:' + c.text.slice(0, 12), () => assert.deepEqual(tf.extractProtectedTokens(c.text), c.tokens));
for (const c of tokenCases.base) check('base:' + c.text.slice(0, 12), () => assert.deepEqual(tf.tokenizeBase(c.text), c.tokens));
for (const c of tokenCases.match) check('match:' + JSON.stringify(c.terms), () => assert.equal(tf.buildMatchExpression(c.terms), c.expression));
for (const [body, ascii] of Object.entries(tokenCases.cnNumbers)) {
  check('cnNum:' + body, () => assert.equal(tf.canonicalArticleToken('第' + body + '条'), '第' + ascii + '条'));
}

check('rrf-order', () => assert.deepEqual(rrf.rrfFuse(['A', 'B', 'C'], ['C', 'B', 'D'], 60, 12).map((e) => e.id), ['C', 'B', 'A', 'D']));
check('rrf-dense-only', () => assert.deepEqual(rrf.rrfFuse([], ['X', 'Y'], 60, 12).map((e) => e.id), ['X', 'Y']));

const validatorCases = JSON.parse(readFileSync(resolve(fixtures, 'validator_cases.json'), 'utf8'));
for (const c of validatorCases) {
  check('validator:' + c.expected_code, () => {
    const d = c.decision;
    const decision = { status: d.status, selected_ids: d.selected_ids, roles: new Map(Object.entries(d.roles || {})),
      bridge_query: d.bridge_query, missing_aspect: d.missing_aspect };
    const v = c.ctx;
    const ctx = { authorizedIds: v.authorized_ids, candidates: v.candidates, hop: v.hop,
      maxHops: v.max_hops, tokenCount: v.token_count, tokenBudget: v.token_budget, truncated: v.truncated };
    const out = validator.validateSag2Decision(decision, ctx);
    assert.equal(out.ok, c.expected_code === '');
    assert.equal(out.code, c.expected_code);
  });
}

const vectorsCheck = JSON.parse(readFileSync(resolve(fixtures, 'vectors_check.json'), 'utf8'));
const root = workspaceRoot(here);
const vectorsPath = resolve(root, '../01-builder/v2_pipeline/builder/artifacts/vectors.f32');
check('vectors-size-norm', () => {
  const bytes = readFileSync(vectorsPath);
  const sidecar = new vectors.VectorsSidecar(bytes, vectorsCheck.article_count);
  const maxDev = sidecar.verifyAll(vectorsCheck.tolerance);
  assert.ok(maxDev <= vectorsCheck.tolerance, 'deviation ' + maxDev);
  const v = sidecar.vectorAt(1);
  assert.equal(v.length, vectorsCheck.vector_dim);
});

const passed = results.filter((r) => r.ok).length;
const failed = results.filter((r) => !r.ok);
writeFileSync(resolve(fixtures, 'mirror_report.json'), JSON.stringify({ total: results.length, passed, failed }, null, 2));
console.log('MIRROR total=' + results.length + ' passed=' + passed + ' failed=' + failed.length);
for (const f of failed) console.log('FAIL', f.label, f.error);
if (failed.length > 0) process.exitCode = 1;