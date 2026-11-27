'use strict';

const crypto = require('crypto');
const fs = require('fs');
const os = require('os');
const path = require('path');

const CONFIG_SHA = 'c518c1966e4b37b0bf1545d1dc3834e7c5f4d6ea89a7c4311f891472d5e3c765';
const BUILD_SHA = 'b3145e55e8a9ca3d154a03c855cdaf5b7d13858eddcbb959baa08ce82a7093a1';
const RECORDS_SHA = '09500e70aa8fc1303ff30ec5d82a415447a161b7479125ae82590307eade7bf7';
const IDS_SHA = 'eee205d6a72be2fe65ef3873910d1564ca9f929823f2e7b39b74bf089236fcd1';
const VECTORS_SHA = 'fcb6c3f69be4f6324909592ce9def342fe339048bb6126feeb4fb22082518c08';
const FUSION_SHA = 'ad2690ea56b72178b71f56d08b6cdf35442ad12d7ccac8d1c3e1f7a7dad279c1';
const SEARCH_SHA = '762f75a942e316493f7423fd95ff4e6dddbb298f2a304f0d6e080699be021046';
const MODEL_SHA = '69a0b846f4f116b5e6aabf9546ea6754d02264f3211a13a1bd69b31b8040749a';
const TOKENIZER_SHA = '48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26';
const WARNING = '历史来源，未核实与快照等同';
const MAPPING_RULE = 'remove_unicode_isspace_only_v1';
const OFFSET_UNIT = 'unicode_code_point';
const CHAR_INTERVAL = 'zero_based_half_open';
const LINE_NUMBERING = 'one_based_inclusive';
const COLUMNS = 'one_based_inclusive';
const DIM = 512;
const COUNT = 1008;
const NORM_TOLERANCE = 1e-3;

const PROFILE = fs.realpathSync(process.env.LS_PROFILE_DIR || path.resolve(__dirname, '../work/local_search_20261109/fair_product_next/ls20_profile'));
const ROOT = fs.realpathSync(path.resolve(PROFILE, '../../../..'));

function fixed(relativePath, root) {
    const expected = path.resolve(root, relativePath);
    const actual = fs.realpathSync(expected);
    if (path.relative(expected, actual) !== '') {
        throw new Error('fixed path resolves through a symlink: ' + relativePath);
    }
    const inside = path.relative(root, actual);
    if (inside === '' || inside === '..' || inside.startsWith('..' + path.sep) || path.isAbsolute(inside)) {
        throw new Error('fixed path escapes realpath boundary: ' + relativePath);
    }
    return actual;
}

const CONFIG = fixed('index_v1/config.json', PROFILE);
const BUILD = fixed('index_v1/build_manifest.json', PROFILE);
const RECORDS = fixed('index_v1/records.jsonl', PROFILE);
const IDS = fixed('index_v1/ids.json', PROFILE);
const VECTORS = fixed('index_v1/vectors.f32', PROFILE);
const CLEAN = fixed('clean_mapping.jsonl', PROFILE);
const AUDIT = fixed('audit_report.json', PROFILE);
const FUSION = fixed('work/local_search_20261109/semantic_upgrade/host_fusion/core/FusionCore.js', ROOT);
const SEARCH = fixed('work/local_search_20261109/semantic_upgrade/host_fusion/core/SearchCore.js', ROOT);
const MODEL = fixed('work/models/bge-small-zh-v1.5/onnx/model.onnx', ROOT);
const TOKENIZER = fixed('work/models/bge-small-zh-v1.5/tokenizer.json', ROOT);

function fail(code, message) {
    const error = new Error(message);
    error.code = code;
    return error;
}

function check(condition, code, message) {
    if (!condition) {
        throw fail(code, message);
    }
}

function shaFile(file) {
    const digest = crypto.createHash('sha256');
    const descriptor = fs.openSync(file, 'r');
    const buffer = Buffer.allocUnsafe(1024 * 1024);
    try {
        let length;
        while ((length = fs.readSync(descriptor, buffer, 0, buffer.length, null)) > 0) {
            digest.update(buffer.subarray(0, length));
        }
    } finally {
        fs.closeSync(descriptor);
    }
    return digest.digest('hex');
}

function shaText(text) {
    return crypto.createHash('sha256').update(text, 'utf8').digest('hex');
}

function readJson(file) {
    return JSON.parse(fs.readFileSync(file, 'utf8'));
}

function readJsonl(file) {
    return fs.readFileSync(file, 'utf8').split(/\r?\n/).filter((line) => line.trim() !== '').map((line) => JSON.parse(line));
}

function loadVectors(file) {
    check(os.endianness() === 'LE', 'VECTOR_ENDIANNESS', 'float32 vectors must be little-endian');
    const buffer = fs.readFileSync(file);
    check(buffer.length === COUNT * DIM * 4, 'VECTOR_BYTES', 'vector byte length mismatch');
    const copy = buffer.buffer.slice(buffer.byteOffset, buffer.byteOffset + buffer.byteLength);
    return new Float32Array(copy);
}

function checkTopK(topK) {
    check(Number.isInteger(topK) && (topK === 4 || topK === 7), 'TOPK_INVALID', 'topK must be 4 or 7');
}

function checkQueryVector(vector) {
    check(Array.isArray(vector) && vector.length === DIM, 'QUERY_VECTOR_DIM', 'queryVector must have 512 elements');
    let sum = 0.0;
    for (let index = 0; index < vector.length; index += 1) {
        const value = vector[index];
        check(typeof value === 'number' && Number.isFinite(value), 'QUERY_VECTOR_NONFINITE', 'queryVector must be finite');
        sum += value * value;
    }
    const norm = Math.sqrt(sum);
    check(norm > 0.0 && Math.abs(norm - 1.0) <= NORM_TOLERANCE, 'QUERY_VECTOR_NORM', 'queryVector must be unit norm within 1e-3');
}

function checkPayload(payload, actual) {
    const keys = ['query', 'queryVector', 'topK', 'modelSha256', 'tokenizerSha256', 'configSha256'];
    const objectKeys = Object.keys(payload);
    check(objectKeys.length === keys.length, 'PAYLOAD_KEYS', 'stdin payload has unexpected keys');
    for (const key of keys) {
        check(Object.prototype.hasOwnProperty.call(payload, key), 'PAYLOAD_MISSING', 'stdin payload missing ' + key);
    }
    check(typeof payload.query === 'string', 'QUERY_INVALID', 'query must be a string');
    checkQueryVector(payload.queryVector);
    checkTopK(payload.topK);
    check(payload.configSha256 === CONFIG_SHA && actual.config === CONFIG_SHA, 'CONFIG_PIN', 'config SHA-256 mismatch');
    check(payload.modelSha256 === MODEL_SHA && actual.model === MODEL_SHA, 'MODEL_PIN', 'model SHA-256 mismatch');
    check(payload.tokenizerSha256 === TOKENIZER_SHA && actual.tokenizer === TOKENIZER_SHA, 'TOKENIZER_PIN', 'tokenizer SHA-256 mismatch');
}

function checkConfig(config) {
    const algorithm = config.algorithm || {};
    const embedding = config.embedding || {};
    const core = config.core_source_sha256 || {};
    check(config.config_version === 1 && config.article_count === COUNT, 'CONFIG_SHAPE', 'config version or article count mismatch');
    check(embedding.dim === DIM && embedding.dtype === 'float32' && embedding.max_length === 512, 'CONFIG_EMBEDDING', 'embedding metadata mismatch');
    check(embedding.batch_size === 4 && embedding.precision === 'fp32', 'CONFIG_EMBEDDING', 'embedding batch or precision mismatch');
    check(embedding.intra_op_num_threads === 2 && embedding.inter_op_num_threads === 1, 'CONFIG_THREADS', 'embedding thread metadata mismatch');
    check(algorithm.bm25_k1 === 1.2 && algorithm.bm25_b === 0.75, 'CONFIG_BM25', 'BM25 metadata mismatch');
    check(algorithm.rrf_k === 60 && algorithm.rrf_candidate_limit_per_route === 50, 'CONFIG_RRF', 'RRF metadata mismatch');
    check(algorithm.snippet_codepoints_per_item === 400 && algorithm.snippet_codepoints_total === 2800, 'CONFIG_SNIPPET', 'snippet metadata mismatch');
    check(Array.isArray(algorithm.top_k_allowed) && algorithm.top_k_allowed.length === 2 && algorithm.top_k_allowed[0] === 4 && algorithm.top_k_allowed[1] === 7, 'CONFIG_TOPK', 'topK metadata mismatch');
    check(algorithm.reranker === false && algorithm.gate === false && algorithm.answer_generation === false, 'CONFIG_NO_MODULES', 'reranker/gate/answer must be disabled');
    check(core['FusionCore.js'] === FUSION_SHA && core['SearchCore.js'] === SEARCH_SHA, 'CONFIG_CORE', 'core JS pins mismatch');
    check(config.model_sha256 === MODEL_SHA && config.tokenizer_sha256 === TOKENIZER_SHA, 'CONFIG_MODEL', 'model/tokenizer pins mismatch');
    check(config.source_urls && config.source_urls.relation === 'historical_unverified' && config.source_urls.warning === WARNING, 'CONFIG_URL', 'source URL warning metadata mismatch');
    check(config.document_encoding && config.document_encoding.query_instruction_applied === false && config.document_encoding.chapter_included === false, 'CONFIG_ENCODING', 'document encoding metadata mismatch');
    check(config.input_sha256 && typeof config.input_sha256.clean_mapping === 'string' && typeof config.input_sha256.audit_report === 'string', 'CONFIG_INPUTS', 'input hashes missing');
}

function getCore() {
    if (!getCore.module) {
        check(shaFile(FUSION) === FUSION_SHA, 'CORE_PIN', 'FusionCore.js SHA-256 mismatch');
        check(shaFile(SEARCH) === SEARCH_SHA, 'SEARCH_PIN', 'SearchCore.js SHA-256 mismatch');
        const loaded = require(FUSION);
        check(loaded && typeof loaded.fuse === 'function', 'CORE_INTERFACE', 'FusionCore.js does not export fuse');
        getCore.module = loaded;
    }
    return getCore.module;
}

function verifyData(data, audit, mappings) {
    check(audit.status === 'pass' && audit.clean_mapping_verified === true, 'AUDIT_STATUS', 'audit report is not clean-pass');
    check(audit.counts && audit.counts.documents === 20 && audit.counts.articles === COUNT && audit.counts.mappings === COUNT, 'AUDIT_COUNTS', 'audit counts mismatch');
    check(audit.url_relation === 'historical_unverified' && audit.url_warning === WARNING, 'AUDIT_URL', 'audit URL warning mismatch');
    check(Array.isArray(audit.documents) && audit.documents.length === 20, 'AUDIT_DOCUMENTS', 'audit document count mismatch');
    const auditDocs = new Map();
    for (const document of audit.documents) {
        auditDocs.set(document.doc_id, document);
    }
    check(auditDocs.size === 20, 'AUDIT_DOCUMENTS', 'audit document IDs not unique');
    check(data.records.length === COUNT && data.ids.length === COUNT && mappings.length === COUNT, 'INDEX_COUNTS', 'index record/id/mapping count mismatch');
    const mappingById = new Map();
    for (const mapping of mappings) {
        check(typeof mapping.article_id === 'string' && !mappingById.has(mapping.article_id), 'MAPPING_ID', 'duplicate mapping article_id');
        check(mapping.clean_mapping_verified === true, 'MAPPING_NOT_VERIFIED', 'clean mapping not verified for ' + mapping.article_id);
        check(mapping.mapping_rule === MAPPING_RULE && mapping.offset_unit === OFFSET_UNIT && mapping.char_interval === CHAR_INTERVAL && mapping.line_numbering === LINE_NUMBERING && mapping.columns === COLUMNS, 'MAPPING_RULE', 'mapping rule mismatch for ' + mapping.article_id);
        check(mapping.clean_mapping && Number.isInteger(mapping.clean_mapping.char_start) && Number.isInteger(mapping.clean_mapping.char_end) && Number.isInteger(mapping.clean_mapping.line_start) && Number.isInteger(mapping.clean_mapping.line_end), 'MAPPING_GEOMETRY', 'clean mapping geometry invalid for ' + mapping.article_id);
        mappingById.set(mapping.article_id, mapping);
    }
    check(mappingById.size === COUNT, 'MAPPING_IDS', 'mapping ID count mismatch');
    const seen = new Set();
    for (let index = 0; index < COUNT; index += 1) {
        const record = data.records[index];
        check(data.ids[index] === record.articleId, 'ID_ORDER', 'ids.json and records.jsonl order differ at row ' + index);
        check(!seen.has(record.articleId), 'RECORD_DUPLICATE', 'duplicate record articleId ' + record.articleId);
        seen.add(record.articleId);
        const mapping = mappingById.get(record.articleId);
        check(mapping !== undefined, 'MAPPING_MISSING', 'missing clean mapping for ' + record.articleId);
        const document = auditDocs.get(record.docId);
        check(document !== undefined, 'AUDIT_DOC_MISSING', 'missing audit document for ' + record.articleId);
        check(shaText(record.text) === record.sha256 && record.sha256 === mapping.text_sha256, 'TEXT_SHA', 'text SHA-256 mismatch for ' + record.articleId);
        check(mapping.doc_id === record.docId && mapping.doc_title === record.docTitle && mapping.article_label === record.articleNo, 'MAPPING_IDENTITY', 'clean mapping identity mismatch for ' + record.articleId);
        check(mapping.versionId === record.versionId && mapping.versionId === 'snapshot:' + document.clean_sha256, 'MAPPING_VERSION', 'clean mapping version mismatch for ' + record.articleId);
        check(mapping.clean_file === document.file && mapping.clean_file_sha256 === document.clean_sha256 && mapping.doc_title === document.title, 'MAPPING_FILE', 'clean file identity mismatch for ' + record.articleId);
        check(mapping.chapter === record.chapter && record.chapter === '' && mapping.page === 'unknown', 'MAPPING_CHAPTER_PAGE', 'chapter/page must remain empty/unknown for ' + record.articleId);
        check(record.anchor === '' && record.pdfPageStart === -1 && Array.isArray(record.pdfPagesAll) && record.pdfPagesAll.length === 0, 'RECORD_UNAVAILABLE_FIELDS', 'unavailable fields invalid for ' + record.articleId);
        check(mapping.source_url_relation === 'historical_unverified' && mapping.article_source_url === record.sourceUrl && mapping.manifest_source_url === record.manifestSourceUrl, 'MAPPING_SOURCE_URL', 'historical source URL correspondence mismatch for ' + record.articleId);
        data.provenanceByArticleId[record.articleId] = {
            articleId: record.articleId,
            docId: record.docId,
            cleanFile: mapping.clean_file,
            cleanFileSha256: mapping.clean_file_sha256,
            cleanMapping: mapping.clean_mapping,
            cleanMappingVerified: true,
            cleanTextSha256: mapping.text_sha256,
            versionId: mapping.versionId,
            docTitle: mapping.doc_title,
            articleNo: mapping.article_label,
            articleSourceUrl: mapping.article_source_url,
            manifestSourceUrl: mapping.manifest_source_url,
            sourceUrlRelation: 'historical_unverified',
            sourceUrlWarning: WARNING,
            chapter: mapping.chapter,
            page: mapping.page,
            legacySourceLinesStatus: mapping.legacy_source_lines_status
        };
    }
    check(seen.size === COUNT && mappingById.size === seen.size, 'ID_SET', 'record/mapping ID set mismatch');
    check(data.vectors.length === COUNT * DIM, 'VECTOR_COUNT', 'vector element count mismatch');
    for (let row = 0; row < COUNT; row += 1) {
        let sum = 0.0;
        for (let column = 0; column < DIM; column += 1) {
            const value = data.vectors[row * DIM + column];
            check(Number.isFinite(value), 'VECTOR_NONFINITE', 'non-finite vector value at row ' + row);
            sum += value * value;
        }
        const norm = Math.sqrt(sum);
        check(norm > 0.0 && Math.abs(norm - 1.0) <= NORM_TOLERANCE, 'VECTOR_NORM', 'unit norm mismatch at row ' + row);
    }
}

function loadFixed() {
    check(shaFile(CONFIG) === CONFIG_SHA, 'CONFIG_PIN', 'config SHA-256 mismatch');
    const config = readJson(CONFIG);
    checkConfig(config);
    check(shaFile(BUILD) === BUILD_SHA, 'BUILD_PIN', 'build_manifest.json SHA-256 mismatch');
    check(shaFile(RECORDS) === RECORDS_SHA, 'RECORDS_PIN', 'records.jsonl SHA-256 mismatch');
    check(shaFile(IDS) === IDS_SHA, 'IDS_PIN', 'ids.json SHA-256 mismatch');
    check(shaFile(VECTORS) === VECTORS_SHA, 'VECTORS_PIN', 'vectors.f32 SHA-256 mismatch');
    check(shaFile(CLEAN) === config.input_sha256.clean_mapping, 'CLEAN_MAPPING_PIN', 'clean_mapping.jsonl SHA-256 mismatch');
    check(shaFile(AUDIT) === config.input_sha256.audit_report, 'AUDIT_PIN', 'audit_report.json SHA-256 mismatch');
    const modelSha = shaFile(MODEL);
    const tokenizerSha = shaFile(TOKENIZER);
    check(modelSha === MODEL_SHA && tokenizerSha === TOKENIZER_SHA, 'MODEL_PIN', 'model/tokenizer SHA-256 mismatch');
    const records = readJsonl(RECORDS);
    const ids = readJson(IDS);
    const mappings = readJsonl(CLEAN);
    const audit = readJson(AUDIT);
    const vectors = loadVectors(VECTORS);
    const data = { records: records, ids: ids, vectors: vectors, provenanceByArticleId: {}, config: config, actual: { config: CONFIG_SHA, model: modelSha, tokenizer: tokenizerSha } };
    verifyData(data, audit, mappings);
    return data;
}

function fuseWithProvenance(data, payload) {
    const result = getCore().fuse(payload.query, data.records, data.ids, data.vectors, payload.queryVector, { topK: payload.topK });
    const selected = {};
    for (const hit of result.visible) {
        const provenance = data.provenanceByArticleId[hit.articleId];
        check(provenance !== undefined, 'PROVENANCE_MISSING', 'missing provenance for visible articleId ' + hit.articleId);
        selected[hit.articleId] = provenance;
    }
    return Object.assign({}, result, { provenanceByArticleId: selected, sourceUrlRelation: 'historical_unverified', sourceUrlWarning: WARNING });
}

function runFixture(data, payload) {
    check(typeof payload.query === 'string', 'QUERY_INVALID', 'query must be a string');
    checkQueryVector(payload.queryVector);
    checkTopK(payload.topK);
    return fuseWithProvenance(data, payload);
}

function die(error) {
    process.stderr.write('runner_error' + (error && error.code ? ':' + error.code : '') + ': ' + (error && error.message ? error.message : String(error)) + '\n');
    process.exit(1);
}

function main() {
    if (process.argv.length !== 2) {
        die(new Error('no CLI arguments or paths are accepted'));
        return;
    }
    let raw = '';
    process.stdin.setEncoding('utf8');
    process.stdin.on('data', (chunk) => {
        raw += chunk;
        if (Buffer.byteLength(raw, 'utf8') > 1000000) {
            die(new Error('stdin payload too large'));
        }
    });
    process.stdin.on('end', () => {
        try {
            const payload = JSON.parse(raw);
            const data = loadFixed();
            checkPayload(payload, data.actual);
            process.stdout.write(JSON.stringify(fuseWithProvenance(data, payload)) + '\n');
        } catch (error) {
            die(error);
        }
    });
    process.stdin.on('error', die);
}

// Original one-shot main is not invoked by this perf-only resident transport.

module.exports = { runFixture: runFixture };
// Only transport/lifetime below differs. Every request calls original validators and fusion.
const residentData = loadFixed();
process.stdout.write(JSON.stringify({ready:true})+'\n');
let inputBuffer=''; let calls=0;
process.stdin.setEncoding('utf8');
process.stdin.on('data',(part)=>{
 inputBuffer+=part;
 if(Buffer.byteLength(inputBuffer,'utf8')>1000000) return die(new Error('resident input bound'));
 let n;
 while((n=inputBuffer.indexOf('\n'))>=0){
  const line=inputBuffer.slice(0,n);inputBuffer=inputBuffer.slice(n+1);
  try{
   if(++calls>200) throw new Error('resident query limit');
   const payload=JSON.parse(line);checkPayload(payload,residentData.actual);
   const raw=JSON.stringify(fuseWithProvenance(residentData,payload));
   if(Buffer.byteLength(raw,'utf8')>2097152) throw new Error('resident result bound');
   process.stdout.write(raw+'\n');
  }catch(e){die(e);return;}
 }
});
process.stdin.on('end',()=>process.exit(inputBuffer.length?2:0));
process.stdin.on('error',die);
