"""Audit a published manual library locally. No prompt, model server or query set is used."""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
import time
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import numpy as np

from ...builder.fts_query import quote_fts_phrase
from ...builder.hash_utils import sha256_file, sha256_text
from ...builder.token_flow import extract_protected_tokens, tokenize_to_fts_column
from ..index_context import search_text
from ...eval.retrieval import DenseEncoder, _bge_dir
from ..catalog import NO_RULE_MODEL
from ..sources import PAGE_LAYOUT_KINDS, optical_profile, read_source


DIM = 512
KINDS = ('neighbor', 'reference', 'term_bridge')


def readonly(path, *, immutable=False):
    uri = path.resolve().as_uri() + '?mode=ro' + ('&immutable=1' if immutable else '')
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA query_only=ON')
    return conn


def _stamp(path):
    try:
        stat = path.stat()
        return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
    except FileNotFoundError:
        return None


def copy_registry(root, scratch):
    """Opening a WAL-mode database locally may create a shared-memory file. Use a private copy."""
    source = root / 'catalog.sqlite3'
    wal = root / 'catalog.sqlite3-wal'
    copied = scratch / source.name
    if not source.is_file():
        raise FileNotFoundError(source)
    for _ in range(8):
        before = _stamp(source), _stamp(wal)
        try:
            shutil.copyfile(source, copied)
            if before[1]:
                shutil.copyfile(wal, scratch / wal.name)
            else:
                (scratch / wal.name).unlink(missing_ok=True)
        except FileNotFoundError:
            continue
        if before == (_stamp(source), _stamp(wal)):
            return copied
        time.sleep(.05)
    raise RuntimeError('注册表持续变化，无法取得一致的只读副本')


class Checks:
    def __init__(self):
        self.counts = Counter()
        self.examples = []

    def check(self, ok, code, detail=''):
        if not ok:
            self.counts[code] += 1
            if len(self.examples) < 25:
                self.examples.append({'code': code, 'detail': str(detail)})

    def report(self):
        return {'ok': not self.counts, 'failure_counts': dict(self.counts), 'failure_examples': self.examples}


def search_terms(conn, table, term, doc_key=None):
    filters = ' AND doc_key=?' if doc_key is not None else ''
    args = [quote_fts_phrase(term)] + ([doc_key] if doc_key is not None else [])
    return {row[0] for row in conn.execute(
        f'SELECT article_id FROM {table} WHERE {table} MATCH ?{filters}', args)}


def fts_smoke(conn, table):
    """Use the actual stored tokenizer definition in a private in-memory table."""
    ddl = conn.execute('SELECT sql FROM sqlite_schema WHERE name=?', (table,)).fetchone()[0]
    with closing(sqlite3.connect(':memory:')) as mem:
        mem.execute(ddl)
        for label, text in [('a', '第十六条 ３.５'), ('b', '第十七条 3 5 3.5.2')]:
            mem.execute(f'INSERT INTO {table}(article_id,tokens) VALUES(?,?)', (label, tokenize_to_fts_column(text)))
        return {term: search_terms(mem, table, term) == ids for term, ids in
                [('第16条', {'a'}), ('第17条', {'b'}), ('3.5', {'a'}), ('3.5.2', {'b'})]}


def grounded(rule, text):
    if not isinstance(rule, dict):
        return False
    quote_text = rule.get('quote')
    if not isinstance(quote_text, str) or not quote_text or quote_text not in text:
        return False
    for field in ('scope', 'condition', 'action', 'target'):
        value = rule.get(field)
        if not isinstance(value, str) or value not in quote_text:
            return False
    for field in ('defines', 'uses'):
        values = rule.get(field)
        if not isinstance(values, list) or not all(isinstance(v, str) and v and v in quote_text for v in values):
            return False
    return True


# Initial handbook reader, before Markdown commands and list explanations gained block structure.
_ORIGINAL_MARKDOWN_READERS = {
    "a38eb2d07fa4849a0ae395557ac4b5398a76e700dbb9acbf83dd40acb0d19d67",
    "f1fd5d6bd4cbbf8ffdf824ff715abbe236ba8d49d2ba3e0426967a7db7d10e14",
}


def audit_snapshot(root, registry, record, encoder, reencode):
    checks = Checks()
    meta = json.loads(record['metadata'])
    doc_key = record['doc_key']
    identity = record['snapshot_id']
    folder = (root / 'snapshots' / record['directory']).resolve()
    if folder.parent != (root / 'snapshots').resolve() or Path(meta['source_file']).name != meta['source_file']:
        raise ValueError('非法的快照或原件路径')
    source = folder / meta['source_file']
    db, sidecar = folder / 'ls_corpus.db', folder / 'vectors.f32'
    if any(path.resolve().parent != folder for path in (source, db, sidecar)):
        raise ValueError('快照文件指向快照目录外')
    hashes = {key: {'expected': expected, 'actual': sha256_file(path)} for key, path, expected in (
        ('original', source, meta['source_sha256']), ('database', db, record['db_sha256']),
        ('vectors', sidecar, meta['vectors_f32_sha256']))}
    for key, value in hashes.items():
        checks.check(value['expected'] == value['actual'], key + '_hash')
    checks.check(meta['snapshot_id'] == identity and meta['doc_key'] == doc_key, 'registry_identity')
    if meta.get('ocr_profile_sha256'):
        current = optical_profile()
        checks.check(meta.get('ocr_profile') == current and sha256_text(current) == meta['ocr_profile_sha256'],
                     'ocr_runtime_fingerprint')
    parsed_sha, pieces = read_source(source, pdf_reading_order=meta.get('pdf_reading_order', 'legacy'),
                                     legacy_markdown=meta.get('parser_sha256') in _ORIGINAL_MARKDOWN_READERS,
                                     split_markdown_tables=bool(meta.get('table_schema')),
                                     split_markdown_definitions=bool(meta.get('markdown_definition_layout')),
                                     split_pdf_tables=bool(meta.get('pdf_table_layout')),
                                     pdf_outline_layout=meta.get('pdf_outline_layout', 0),
                                     pdf_table_layout=meta.get('pdf_table_layout', 0))
    checks.check(parsed_sha == hashes['original']['actual'] == meta['version_id'], 'source_version')
    layout = [p for p in pieces if p['kind'] in PAGE_LAYOUT_KINDS]
    source_rows = [p for p in pieces if p['kind'] not in PAGE_LAYOUT_KINDS]
    protected = defaultdict(set)
    anchors, rules_count, text_matches = set(), 0, 0
    optical_ids, optical_pages, optical_matches = set(), set(), 0
    active = bool(record['is_active'])
    with closing(readonly(db, immutable=True)) as snap:
        checks.check(snap.execute('PRAGMA quick_check').fetchone()[0] == 'ok', 'database_integrity')
        corpus_meta = dict(snap.execute('SELECT key,value FROM corpus_meta'))
        checks.check(all(corpus_meta.get(k) == str(v) for k, v in meta.items()), 'corpus_meta')
        checks.check(meta.get('vector_dim') == DIM and meta.get('schema_version') == 'ls-v2-1', 'schema')
        checks.check(len(source_rows) == meta['article_count'] > 0, 'source_row_count')
        has_layout = bool(meta.get('layout_schema'))
        fields = ',p.kind,p.article_token,p.parent_article_id' if has_layout else ''
        if meta.get('table_schema'):
            fields += ',p.table_json'
        rows = snap.execute(f'''SELECT c.*,p.locator,p.line_start,p.line_end,p.rules_json,
                      f.article_id AS fts_id,f.tokens {fields} FROM clauses c
                      LEFT JOIN passages p ON c.rowid=p.rowid LEFT JOIN clauses_fts f ON c.rowid=f.rowid
                      ORDER BY c.rowid''').fetchall()
        for table in ('clauses', 'passages', 'clauses_fts'):
            checks.check(snap.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == len(source_rows),
                         table + '_count')
        ids = {r['article_id'] for r in rows}
        checks.check(len(rows) == len(ids) == len(source_rows), 'id_count')
        headers = dict(snap.execute('SELECT rowid,header FROM retrieval_context')) if meta.get('index_context') else {}
        checks.check(all(1 <= rowid <= len(rows) and header.strip() for rowid, header in headers.items()),
                     'retrieval_context_rows')
        indexed_texts = []
        for index, (row, p) in enumerate(zip(rows, source_rows), 1):
            aid = row['article_id']
            checks.check(row['rowid'] == index and aid == f'{quote(doc_key, safe="")}:{identity}:p{index}'
                         and aid == row['fts_id'], 'row_order', index)
            checks.check(row['doc_id'] == doc_key and row['version_id'] == parsed_sha, 'row_version', index)
            exact = (row['text'] == p['text'] and row['sha256'] == sha256_text(p['text']))
            if p['kind'] == 'optical':
                optical_ids.add(aid)
                optical_pages.add(p['page'])
                optical_matches += int(exact)
                checks.check(exact, 'optical_replay_text', index)
                checks.check(p['page'] > 0 and '需核对原页' in row['locator'] and bool(meta.get('ocr_profile_sha256')),
                             'optical_provenance', index)
            else:
                text_matches += int(exact)
                checks.check(exact, 'verbatim_text', index)
            same_location = (row['chapter'], row['article_no'], row['locator'], row['pdf_page_start'],
                             row['line_start'], row['line_end'], json.loads(row['pdf_pages_all_json']))
            checks.check(same_location == (p['chapter'], p['article_no'], p['locator'], p['page'],
                         p['line_start'], p['line_end'], p['pages']), 'source_location', index)
            if has_layout:
                checks.check(row['kind'] == p['kind'] and row['article_token'] == p['article_token'],
                             'source_structure', index)
                if row['parent_article_id']:
                    checks.check(row['parent_article_id'] in anchors, 'parent_article', index)
                anchors.add(aid)
            if meta.get('table_schema'):
                table = json.loads(row['table_json']) if row['table_json'] is not None else None
                # JSON stores the parser's coordinate tuples as arrays.
                original_table = json.loads(json.dumps(p.get('table')))
                checks.check(table == original_table, 'source_table', index)
            indexed = search_text(p['text'], headers.get(index))
            indexed_texts.append(indexed)
            checks.check(row['tokens'] == tokenize_to_fts_column(indexed), 'fts_tokens', index)
            for token in extract_protected_tokens(indexed):
                protected[token].add(aid)
            rules = json.loads(row['rules_json'])
            checks.check(isinstance(rules, list), 'rule_list', index)
            if aid in optical_ids:
                checks.check(rules == [], 'optical_rules', index)
            if isinstance(rules, list):
                rules_count += len(rules)
                for j, rule in enumerate(rules, 1):
                    checks.check(grounded(rule, p['text']), 'rule_not_verbatim', f'{index}/{j}')
        checks.check(rules_count == meta['rule_count'], 'rule_count')
        if has_layout:
            persisted = [tuple(r) for r in snap.execute(
                'SELECT page,line_start,line_end,kind,text FROM page_layout ORDER BY rowid')]
            checks.check(persisted == [(p['page'],p['line_start'],p['line_end'],p['kind'],p['text'])
                                       for p in layout], 'source_page_layout')
            checks.check(len(persisted) == meta['layout_count'], 'layout_count')
        smoke = fts_smoke(snap, 'clauses_fts')
        checks.check(all(smoke.values()), 'fts_tokenizer_probe')
        for term, expected_ids in protected.items():
            checks.check(search_terms(snap, 'clauses_fts', term) == expected_ids, 'protected_fts_match', term)
            if active:
                checks.check(search_terms(registry, 'active_fts', term, doc_key) == expected_ids,
                             'protected_active_match', term)
        if active:
            global_rows = list(registry.execute('SELECT article_id,tokens FROM active_fts WHERE doc_key=?', (doc_key,)))
            checks.check(len(global_rows) == len(rows) and dict(global_rows) == {r['article_id']: r['tokens'] for r in rows},
                         'active_fts_rows')
        counts = Counter({kind: 0 for kind in KINDS})
        for edge in snap.execute('SELECT from_id,to_id,link_type,bridge_term,df_count FROM clause_links'):
            left, right, kind, term, df = edge
            counts[kind] += 1
            checks.check(left != right and left in ids and right in ids and kind in KINDS,
                         'edge_endpoints', kind)
            checks.check(left not in optical_ids and right not in optical_ids, 'optical_edge', kind)
            checks.check((bool(term) and df >= 2) if kind == 'term_bridge' else (not term and df == 0),
                         'edge_attributes', kind)
        checks.check(sum(counts.values()) == meta['link_count'], 'link_count')
        if meta.get('model_digest') == NO_RULE_MODEL:
            checks.check(rules_count == 0 and counts['term_bridge'] == 0, 'source_only_index')

    count = len(source_rows)
    size = sidecar.stat().st_size
    shape_ok = size == count * DIM * 4 and count > 0
    checks.check(shape_ok, 'vector_shape')
    vectors = {'dtype': 'little-endian float32', 'dimension': DIM, 'rows': count, 'bytes': size,
               'reencoded': False, 'alignment_method': 'rowid and stored sidecar SHA-256'}
    if shape_ok:
        matrix = np.memmap(sidecar, mode='r', dtype='<f4', shape=(count, DIM))
        norms = np.linalg.norm(matrix.astype(np.float64), axis=1)
        finite = np.isfinite(norms)
        vectors['nonfinite_rows'] = int(np.count_nonzero(~finite))
        vectors['norm_min'] = float(np.min(norms[finite])) if finite.any() else None
        vectors['norm_max'] = float(np.max(norms[finite])) if finite.any() else None
        vectors['out_of_tolerance_rows'] = int(np.count_nonzero(~finite | (np.abs(norms - 1.) > .001)))
        checks.check(vectors['out_of_tolerance_rows'] == 0, 'unit_norm')
        if reencode:
            try:
                model = encoder()
                vectors.update(onnx_sha256=model.model_sha256, tokenizer_sha256=model.tokenizer_sha256)
                checks.check((model.model_sha256,model.tokenizer_sha256) ==
                             (meta['pc_onnx_sha256'],meta['pc_tokenizer_sha256']), 'bge_fingerprint')
                mismatches, max_error = 0, 0.
                for start in range(0, count, 24):
                    passages = indexed_texts[start:start+24]
                    batch = model.encode(passages, is_query=False)
                    differences = np.max(np.abs(batch - matrix[start:start + len(passages)]), axis=1)
                    mismatches += int(np.count_nonzero(~np.isfinite(differences) | (differences > .0001)))
                    max_error = max(max_error, float(np.max(differences[np.isfinite(differences)], initial=0)))
                vectors.update(reencoded=True, alignment_method='each indexed passage re-encoded with local BGE',
                               mismatched_rows=mismatches, max_absolute_error=max_error, tolerance=.0001)
                checks.check(mismatches == 0, 'vector_content_order')
            except Exception as exc:
                checks.check(False, 'bge_reencode_error', str(exc))
    return {'doc_key': doc_key, 'snapshot_id': identity, 'version_id': meta['version_id'], 'active': active,
            'extraction_model_digest': meta['model_digest'], 'built_at_utc': meta['built_at_utc'],
            'source_file': str(source), 'hashes': hashes, 'article_count': count, 'verbatim_rows': text_matches,
            'optical_hint_rows': len(optical_ids), 'optical_reproduced_rows': optical_matches,
            'optical_pages': sorted(optical_pages), 'ocr_profile_sha256': meta.get('ocr_profile_sha256'),
            'page_layout_count': len(layout), 'rule_count': rules_count, 'edges': dict(counts),
            'protected_terms_checked': len(protected), 'fts_smoke': smoke, 'vectors': vectors, **checks.report()}


def audit(library, bge_dir=None, *, reencode=True, all_versions=False):
    root = Path(library).resolve()
    report = {'library': str(root), 'generated_at_utc': datetime.now(timezone.utc).isoformat(),
              'scope': 'all_versions' if all_versions else 'active', 'reencode_requested': reencode,
              'documents': []}
    checks = Checks()
    model = None

    def encoder():
        nonlocal model
        if model is None:
            model = DenseEncoder(_bge_dir(bge_dir))
        return model

    try:
        with tempfile.TemporaryDirectory() as tmp:
            path = copy_registry(root, Path(tmp))
            with closing(readonly(path)) as registry:
                registry.execute('BEGIN')
                checks.check(registry.execute('PRAGMA quick_check').fetchone()[0] == 'ok', 'registry_integrity')
                checks.check(not registry.execute('PRAGMA foreign_key_check').fetchall(), 'registry_foreign_keys')
                orphaned = registry.execute('SELECT count(*) FROM active_fts f WHERE NOT EXISTS '
                                            '(SELECT 1 FROM active a WHERE a.doc_key=f.doc_key)').fetchone()[0]
                checks.check(orphaned == 0, 'orphaned_fts')
                smoke = fts_smoke(registry, 'active_fts')
                report['active_fts_smoke'] = smoke
                checks.check(all(smoke.values()), 'active_fts_smoke')
                sql = ('SELECT s.*, a.snapshot_id IS NOT NULL AS is_active FROM snapshots s '
                       'LEFT JOIN active a ON s.snapshot_id=a.snapshot_id AND s.doc_key=a.doc_key ')
                if not all_versions:
                    sql += 'WHERE a.snapshot_id IS NOT NULL '
                records = registry.execute(sql + 'ORDER BY s.doc_key,s.snapshot_id').fetchall()
                active_count = registry.execute('SELECT count(*) FROM active').fetchone()[0]
                report['active_document_count'] = active_count
                checks.check(active_count == sum(r['is_active'] for r in records), 'active_document_count')
                checks.check(bool(records), 'no_documents')
                for record in records:
                    try:
                        result = audit_snapshot(root, registry, record, encoder, reencode)
                    except Exception as exc:
                        result = {'doc_key': record['doc_key'], 'snapshot_id': record['snapshot_id'],
                                  'ok': False, 'error': f'{type(exc).__name__}: {exc}'}
                    report['documents'].append(result)
                    checks.check(result['ok'], 'failed_snapshot', record['snapshot_id'])
    except Exception as exc:
        checks.check(False, 'registry_error', f'{type(exc).__name__}: {exc}')
    return {**report, **checks.report()}


def main():
    from .. import default_library
    parser = argparse.ArgumentParser(description='Read-only audit of published PC manual indexes')
    parser.add_argument('--library', type=Path, default=default_library())
    parser.add_argument('--bge-dir')
    parser.add_argument('--all-versions', action='store_true')
    parser.add_argument('--structure-only', action='store_true',
                        help='Skip re-encoding row text to check its actual BGE vector.')
    parser.add_argument('--output', type=Path, help='Write JSON outside the audited library. Default: stdout.')
    args = parser.parse_args()
    if args.output and args.output.resolve().is_relative_to(args.library.resolve()):
        parser.error('报告输出必须位于被验证的资料库以外')
    result = audit(args.library, args.bge_dir, reencode=not args.structure_only, all_versions=args.all_versions)
    payload = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
    if args.output:
        args.output.write_text(payload + '\n', encoding='utf-8')
    else:
        sys.stdout.buffer.write((payload + '\n').encode('utf-8'))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
