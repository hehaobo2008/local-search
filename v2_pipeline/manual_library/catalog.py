"""PC manual library: immutable, content-addressed document versions and atomic active indexes."""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import threading
import time
import unicodedata
import uuid
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from itertools import batched
from pathlib import Path
from urllib.parse import quote, unquote

import numpy as np
import pymupdf

from v2_pipeline.builder.corpus_database_writer import DEFAULT_CONTRACT_SQL, write_vectors_f32
from v2_pipeline.builder.fts_query import quote_fts_phrase
from v2_pipeline.builder.hash_utils import sha256_file, sha256_text
from v2_pipeline.builder.token_flow import (
    ARTICLE_PATTERN, DECIMAL_PATTERN, canonical_article_token, normalize_unicode_digits, tokenize,
)
from v2_pipeline.eval.retrieval import DenseEncoder, _bge_dir

from .fact_checks import version_codes
from .index_context import search_text
from .rules import build_links, extract_rules
from .rule_numbers import compact_rule_label
from .sources import (
    ARTICLE_START, PAGE_LAYOUT_KINDS, PDF_ARTICLE_REFERENCE_LAYOUT, PDF_ARTICLE_START, PDF_OUTLINE_LAYOUT,
    PDF_READING_ORDER, PDF_TABLE_LAYOUT, optical_profile, pdf_uses_optical, read_source,
)


REVISION = 'manual-index-2'
NO_RULE_MODEL = 'none'
DIM = 512
MOBILE_MANIFEST = (DEFAULT_CONTRACT_SQL.parents[1] / 'harmony_native/entry/src/main/resources'
                   / 'rawfile/embedding/model-manifest.json')
REGISTRY_SQL = """
CREATE TABLE IF NOT EXISTS snapshots(
  snapshot_id TEXT PRIMARY KEY, doc_key TEXT NOT NULL, directory TEXT UNIQUE NOT NULL,
  metadata TEXT NOT NULL, db_sha256 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS active(doc_key TEXT PRIMARY KEY, snapshot_id TEXT NOT NULL
  REFERENCES snapshots(snapshot_id));
CREATE TABLE IF NOT EXISTS import_order(doc_key TEXT PRIMARY KEY,
  last_started INTEGER NOT NULL, last_published INTEGER NOT NULL DEFAULT 0);
CREATE VIRTUAL TABLE IF NOT EXISTS active_fts USING fts5(
  article_id UNINDEXED, doc_key UNINDEXED, tokens, tokenize = "unicode61 tokenchars '.-'"
);
"""
ARTICLE = re.compile(r'^\s*(第[一二三四五六七八九十百零\d]+条)')
_VERSIONED_TITLE = re.compile(r'(.+?) v?(\d+(?:\.\d+)+)(?: .+)?')
FIELDS = """SELECT c.article_id, c.doc_id AS doc_key, c.doc_title, c.version_id, c.article_no,
  c.chapter, c.text, c.sha256, c.pdf_page_start AS page,
  c.pdf_pages_all_json, p.locator, p.line_start, p.line_end, p.rules_json {layout}
  FROM clauses c JOIN passages p ON c.rowid=p.rowid"""


@contextmanager
def _registry(root, *, write=False):
    if write:
        (root / 'snapshots').mkdir(parents=True, exist_ok=True)
    path = root / 'catalog.sqlite3'
    with closing(sqlite3.connect(path if write else path.resolve().as_uri() + '?mode=ro',
                                 uri=not write, timeout=30)) as conn:
        conn.row_factory = sqlite3.Row
        if write:
            conn.execute('PRAGMA foreign_keys=ON')
            # SQLite's journal-mode upgrade can return BUSY without honoring busy_timeout.
            deadline = time.monotonic() + 30
            while True:
                try:
                    if conn.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
                        conn.execute('PRAGMA journal_mode=WAL').fetchone()
                    break
                except sqlite3.OperationalError as exc:
                    busy = (exc.sqlite_errorcode & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                    if not busy or time.monotonic() >= deadline:
                        raise
                    time.sleep(.05)
            conn.executescript(REGISTRY_SQL)
        with conn:
            conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield conn


def _readonly(path):
    conn = sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _bge_hashes(path):
    return sha256_file(path / 'onnx/model.onnx'), sha256_file(path / 'tokenizer.json')


def _id(doc_key, snapshot, row):
    return f'{quote(doc_key, safe="")}:{snapshot}:p{row}'


def _validate(folder, meta, db_hash):
    db, vectors = folder / 'ls_corpus.db', folder / 'vectors.f32'
    count = meta['article_count']
    if (count < 1 or sha256_file(db) != db_hash or vectors.stat().st_size != count * DIM * 4
            or sha256_file(vectors) != meta['vectors_f32_sha256']
            or sha256_file(folder / meta['source_file']) != meta['source_sha256']):
        raise ValueError('手册索引文件校验失败，请从原手册重新建库')
    with closing(_readonly(db)) as conn:
        recorded = dict(conn.execute('SELECT key,value FROM corpus_meta'))
        for key in ('schema_version', 'article_count', 'vector_dim', 'vectors_f32_sha256',
                    'bge_model_sha256', 'pc_onnx_sha256', 'pc_tokenizer_sha256', 'source_sha256',
                    'model_digest', 'version_id'):
            if recorded.get(key) != str(meta[key]):
                raise ValueError(f'手册索引元数据不一致: {key}')
        rows = conn.execute("""SELECT c.rowid,c.article_id,c.version_id,c.doc_id,c.text,c.sha256,
              f.article_id AS fts_id,p.rowid AS passage_row FROM clauses c
              LEFT JOIN clauses_fts f ON f.rowid=c.rowid LEFT JOIN passages p ON p.rowid=c.rowid
              ORDER BY c.rowid""")
        actual = 0
        for actual, row in enumerate(rows, 1):
            if (row['rowid'] != actual or row['fts_id'] != row['article_id']
                    or row['article_id'] != _id(meta['doc_key'], meta['snapshot_id'], actual)
                    or row['version_id'] != meta['version_id'] or row['doc_id'] != meta['doc_key']
                    or row['passage_row'] != actual or sha256_text(row['text']) != row['sha256']):
                raise ValueError('条文、原文位置与向量行号不一致')
        if actual != count or conn.execute('SELECT COUNT(*) FROM clauses_fts').fetchone()[0] != count:
            raise ValueError('全文索引条数不一致')
    matrix = np.memmap(vectors, dtype='<f4', mode='r', shape=(count, DIM))
    norms = np.linalg.norm(matrix, axis=1)
    if not np.isfinite(norms).all() or not np.allclose(norms, 1.0, atol=0.001, rtol=0.0):
        raise ValueError('索引向量并非归一化的 512 维向量')
    return matrix


def _document(root, record):
    meta = json.loads(record['metadata'])
    meta['original_file'] = str((root / 'snapshots' / record['directory'] / meta['source_file']).resolve())
    return meta


@lru_cache(maxsize=64)
def _published_title(filename):
    if Path(filename).suffix.casefold() != '.pdf':
        return ''
    try:
        with pymupdf.open(filename) as source:
            return (source.metadata or {}).get('title') or ''
    except (OSError, pymupdf.FileDataError):
        return ''


def _title_text(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def _mentions_title(question, title):
    title = _title_text(title)
    if len(title) < 4:
        return False
    if re.search(rf'(?<![a-z0-9]){re.escape(title)}(?![a-z0-9])', question):
        return True
    edition_title = _VERSIONED_TITLE.fullmatch(title)
    if not edition_title:
        return False
    name, edition = edition_title.groups()
    if len(name.split()) < 2:
        return False
    # Match a publisher's product name without its edition only if the question
    # omits the edition or names the same one.
    mention = re.compile(rf'(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])'
                         r'(?: v?(?P<edition>\d+(?:\.\d+)*[a-z0-9-]*))?')
    return any(match['edition'] in (None, edition) for match in mention.finditer(question))


def _activate(conn, root, record, ticket):
    published = conn.execute('SELECT last_published FROM import_order WHERE doc_key=?',
                             (record['doc_key'],)).fetchone()[0]
    if ticket < published:
        return False
    meta = json.loads(record['metadata'])
    other_model = conn.execute("""SELECT 1 FROM snapshots s JOIN active a USING(snapshot_id)
         WHERE a.doc_key!=? AND (json_extract(s.metadata,'$.pc_onnx_sha256')!=?
         OR json_extract(s.metadata,'$.pc_tokenizer_sha256')!=?) LIMIT 1""",
         (record['doc_key'], meta['pc_onnx_sha256'], meta['pc_tokenizer_sha256'])).fetchone()
    if other_model:
        raise ValueError('同一检索库中各在用文档必须共享 BGE 模型与词表')
    conn.execute('UPDATE import_order SET last_published=? WHERE doc_key=?', (ticket, record['doc_key']))
    current = conn.execute('SELECT snapshot_id FROM active WHERE doc_key=?', (record['doc_key'],)).fetchone()
    if current and current[0] == record['snapshot_id']:
        return True
    conn.execute('DELETE FROM active_fts WHERE doc_key=?', (record['doc_key'],))
    db = root / 'snapshots' / record['directory'] / 'ls_corpus.db'
    with closing(_readonly(db)) as snap:
        conn.executemany('INSERT INTO active_fts(article_id,doc_key,tokens) VALUES(?,?,?)',
                         ((aid, record['doc_key'], tokens) for aid, tokens in
                          snap.execute('SELECT article_id,tokens FROM clauses_fts ORDER BY rowid')))
    conn.execute('INSERT INTO active VALUES(?,?) ON CONFLICT(doc_key) DO UPDATE SET snapshot_id=excluded.snapshot_id',
                 (record['doc_key'], record['snapshot_id']))
    return True


def _reuse(conn, root, snapshot_id, ticket):
    record = conn.execute('SELECT * FROM snapshots WHERE snapshot_id=?', (snapshot_id,)).fetchone()
    if record is None:
        return None
    meta = _document(root, record)
    _validate(root / 'snapshots' / record['directory'], meta, record['db_sha256'])
    return {**meta, 'reused': True, 'active': _activate(conn, root, record, ticket)}


def _previous_passages(root, previous, model_digest, hashes, fingerprints):
    if previous is None:
        return {}
    meta = json.loads(previous['metadata'])
    if meta.get('index_context') or fingerprints.get('index_context'):
        return {}
    if ((meta['model_digest'], meta['pc_onnx_sha256'], meta['pc_tokenizer_sha256'],
         meta.get('rules_sha256'), meta.get('quotes_sha256'), meta['index_revision'])
            != (model_digest, *hashes, fingerprints['rules_sha256'], fingerprints['quotes_sha256'], REVISION)):
        return {}
    folder = root / 'snapshots' / previous['directory']
    vectors = _validate(folder, meta, previous['db_sha256'])
    with closing(_readonly(folder / 'ls_corpus.db')) as conn:
        keep_text_layer = " WHERE p.kind IS NOT 'optical'" if meta.get('layout_schema') else ''
        return {text: (json.loads(rules), vectors[row - 1]) for row, text, rules in conn.execute(
            'SELECT c.rowid,c.text,p.rules_json FROM clauses c JOIN passages p ON c.rowid=p.rowid' + keep_text_layer)}


def _make_snapshot(folder, source, doc_key, model_digest, bge, hashes, source_hash, identity, client,
                   fingerprints, previous, progress, index_context):
    source_file = 'original' + source.suffix.lower()
    shutil.copyfile(source, folder / source_file)
    parsed_hash, passages = read_source(folder / source_file, split_pdf_tables=bool(fingerprints.get('pdf_table_layout')),
                                        split_markdown_definitions=bool(fingerprints.get('markdown_definition_layout')),
                                        pdf_outline_layout=fingerprints.get('pdf_outline_layout', 0),
                                        pdf_table_layout=fingerprints.get('pdf_table_layout', 0))
    layout = [p for p in passages if p.get('kind') in PAGE_LAYOUT_KINDS]
    passages = [p for p in passages if p.get('kind') not in PAGE_LAYOUT_KINDS]
    if parsed_hash != source_hash or not passages:
        raise ValueError('手册内容不一致或没有可索引条文')
    has_optical = any(p.get('kind') == 'optical' for p in passages)
    if has_optical and fingerprints.get('ocr_profile_sha256') != sha256_text(optical_profile()):
        raise ValueError('光学识别运行环境与本次建库指纹不一致')
    title = source.stem
    distinguish_references = fingerprints.get('pdf_outline_layout', 0) >= PDF_ARTICLE_REFERENCE_LAYOUT
    rows = []
    for index, passage in enumerate(passages, 1):
        match = None if passage.get('kind') == 'optical' or distinguish_references else ARTICLE.match(passage['text'])
        rows.append({**passage, 'rowid': index, 'article_id': _id(doc_key, identity, index),
                     'article_no': passage.get('article_no') or (match.group(1) if match else ''),
                     'doc_key': doc_key, 'doc_title': title, 'version_id': source_hash, 'snapshot_id': identity})
    headers, context_stats = {}, {}
    if index_context is not None:
        headers, context_stats = index_context.headers(doc_key, folder / source_file, rows, layout=layout)
    text_keys = [search_text(row['text'], headers.get(row['rowid'])) for row in rows]
    direct_text = {key for row, key in zip(rows, text_keys) if row.get('kind') != 'optical'}
    counts = Counter(text_keys)
    new_texts = [text for text in counts if text not in previous]
    if any(not text.strip() for text in new_texts):
        raise ValueError('空白条文不可建立索引')
    reused_count = sum(key in previous for key in text_keys)
    done = reused_count
    if progress:
        progress(done, len(passages))
    if new_texts:
        encoder = DenseEncoder(bge)
        if (encoder.model_sha256, encoder.tokenizer_sha256) != hashes:
            raise ValueError('建库期间 BGE 模型或词表发生变化')
        for batch in batched(new_texts, 128):
            fresh_vectors = encoder.encode(list(batch))
            if len(fresh_vectors) != len(batch):
                raise ValueError('条文与向量条数不一致')
            for text, vector in zip(batch, fresh_vectors):
                rules = extract_rules(text, client) if model_digest != NO_RULE_MODEL and text in direct_text else []
                previous[text] = rules, vector
                done += counts[text]
                if progress:
                    progress(done, len(passages))
    for row, key in zip(rows, text_keys):
        row['rules'] = [] if row.get('kind') == 'optical' else previous[key][0]
    links = build_links([r for r in rows if r.get('kind') != 'optical'])
    vectors = np.stack([previous[key][1] for key in text_keys])
    vector_path = folder / 'vectors.f32'
    write_vectors_f32(vectors, vector_path)
    meta = {
        'snapshot_id': identity, 'index_revision': REVISION, 'schema_version': 'ls-v2-1',
        'doc_key': doc_key, 'doc_title': title, 'source_name': source.name, 'source_file': source_file,
        'source_path': str(source.resolve()), 'source_sha256': source_hash, 'version_id': source_hash,
        'model_digest': model_digest,
        'built_at_utc': datetime.now(timezone.utc).isoformat(), 'vector_dim': DIM,
        'vectors_f32_sha256': sha256_file(vector_path), 'pc_onnx_sha256': hashes[0],
        'pc_tokenizer_sha256': hashes[1],
        'bge_model_sha256': json.loads(MOBILE_MANIFEST.read_text(encoding='utf-8'))['modelSha256'],
        'article_count': len(rows), 'rule_count': sum(len(r['rules']) for r in rows), 'link_count': len(links),
        'reused_passages': reused_count, 'new_passages': len(rows) - reused_count,
        'layout_count': len(layout), 'layout_schema': 1, 'table_schema': 1, **fingerprints, **context_stats,
    }
    with closing(sqlite3.connect(folder / 'ls_corpus.db')) as conn, conn:
        conn.executescript(DEFAULT_CONTRACT_SQL.read_text(encoding='utf-8'))
        conn.execute('CREATE TABLE passages(rowid INTEGER PRIMARY KEY REFERENCES clauses(rowid),'
                     'locator TEXT NOT NULL,line_start INTEGER,line_end INTEGER,rules_json TEXT NOT NULL,'
                     'kind TEXT,article_token TEXT,parent_article_id TEXT,table_json TEXT)')
        conn.execute('CREATE TABLE page_layout(page INTEGER,line_start INTEGER,line_end INTEGER,kind TEXT,text TEXT)')
        conn.executemany('INSERT INTO page_layout VALUES(?,?,?,?,?)',
                         ((p['page'],p['line_start'],p['line_end'],p['kind'],p['text']) for p in layout))
        conn.executemany('INSERT INTO corpus_meta VALUES(?,?)', ((k,str(v)) for k,v in meta.items()))
        head = None
        article_start = PDF_ARTICLE_START if distinguish_references else ARTICLE
        for row, key in zip(rows, text_keys):
            terms = sorted({t for rule in row['rules'] for t in rule['defines']})
            actions = sorted({rule['action'] for rule in row['rules'] if rule['action']})
            scopes = list(dict.fromkeys(rule['scope'] for rule in row['rules'] if rule['scope']))
            conn.execute('INSERT INTO clauses VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (
                row['rowid'], row['article_id'], doc_key, title, source_hash, row['article_no'], row['chapter'],
                row['text'], row['page'], json.dumps(row['pages']), '',
                sha256_text(row['text']), '、'.join(scopes), json.dumps(terms, ensure_ascii=False),
                json.dumps(actions, ensure_ascii=False)))
            label = row['article_token']
            starts_compact_rule = bool(label and label == compact_rule_label(row['text'])[0])
            if label and (article_start.match(''.join(row['text'].split())) or starts_compact_rule):
                head = (row['chapter'], label, row['article_id'])
            elif not label or not head or head[:2] != (row['chapter'], label):
                head = None
            parent = head[2] if head and head[2] != row['article_id'] else None
            conn.execute('INSERT INTO passages VALUES(?,?,?,?,?,?,?,?,?)', (row['rowid'], row['locator'],
                         row['line_start'], row['line_end'], json.dumps(row['rules'], ensure_ascii=False),
                         row['kind'], label, parent,
                         json.dumps(row['table'], ensure_ascii=False) if 'table' in row else None))
            conn.execute('INSERT INTO clauses_fts(rowid,article_id,tokens) VALUES(?,?,?)', (
                row['rowid'], row['article_id'], ' '.join(tokenize(key))))
        conn.executemany('INSERT INTO clause_links(from_id,to_id,link_type,bridge_term,df_count) '
                         'VALUES(?,?,?,?,?)', links)
        if index_context is not None:
            conn.execute('CREATE TABLE retrieval_context(rowid INTEGER PRIMARY KEY REFERENCES clauses(rowid), '
                         'header TEXT NOT NULL)')
            conn.executemany('INSERT INTO retrieval_context VALUES(?,?)', headers.items())
    return meta


def ingest(library: Path, path: Path, doc_key: str, client, model_digest: str | None,
           bge_dir=None, progress=None, *, index_context=None) -> dict:
    root, source = Path(library), Path(path)
    if not doc_key.strip() or (model_digest is not None and not model_digest.strip()):
        raise ValueError('建库需要文档标识和抽取模型摘要')
    if index_context is not None and (client is not None or model_digest is not None):
        raise ValueError('上下文索引与原规则抽取是不同建库模式')
    if model_digest is None:
        if client is not None:
            raise ValueError('仅原文建库无需加载抽取模型')
        model_digest = NO_RULE_MODEL
    elif model_digest == NO_RULE_MODEL:
        raise ValueError('抽取模型摘要不能使用仅原文建库的标识')
    source_hash = sha256_file(source)
    bge = _bge_dir(bge_dir)
    hashes = _bge_hashes(bge)
    fingerprints = {'rules_sha256': sha256_file(Path(__file__).with_name('rules.py')),
                    'quotes_sha256': sha256_file(Path(__file__).with_name('quotes.py')),
                    'parser_sha256': sha256_file(Path(__file__).with_name('sources.py')),
                    'table_structure_sha256': sha256_file(Path(__file__).with_name('table_structure.py')),
                    'token_flow_sha256': sha256_file(DEFAULT_CONTRACT_SQL.parents[1] / 'v2_pipeline/builder/token_flow.py')}
    if index_context is not None:
        fingerprints.update(index_context.fingerprints())
    if source.suffix.lower() in ('.md', '.markdown'):
        fingerprints['markdown_definition_layout'] = 1
    if source.suffix.lower() == '.pdf':
        import pymupdf
        fingerprints['pdf_reading_order'] = PDF_READING_ORDER
        fingerprints['pdf_layout_sha256'] = sha256_file(Path(__file__).with_name('pdf_layout.py'))
        fingerprints['pdf_table_layout'] = PDF_TABLE_LAYOUT
        fingerprints['pdf_outline_layout'] = PDF_OUTLINE_LAYOUT
        fingerprints['pdf_tables_sha256'] = sha256_file(Path(__file__).with_name('pdf_tables.py'))
        fingerprints['rule_numbers_sha256'] = sha256_file(Path(__file__).with_name('rule_numbers.py'))
        fingerprints['pdf_parser_version'] = f'PyMuPDF {pymupdf.VersionBind} / MuPDF {pymupdf.VersionFitz}'
        if pdf_uses_optical(source):
            fingerprints['ocr_profile'] = optical_profile()
            fingerprints['ocr_profile_sha256'] = sha256_text(fingerprints['ocr_profile'])
    identity = sha256_text(json.dumps([REVISION, doc_key, source_hash, source.suffix.lower(), model_digest,
                                       *hashes, *fingerprints.values()],
                                      ensure_ascii=False))
    with _registry(root, write=True) as conn:
        conn.execute('INSERT INTO import_order(doc_key,last_started) VALUES(?,1) ON CONFLICT(doc_key) '
                     'DO UPDATE SET last_started=last_started+1', (doc_key,))
        ticket = conn.execute('SELECT last_started FROM import_order WHERE doc_key=?', (doc_key,)).fetchone()[0]
        reused = _reuse(conn, root, identity, ticket)
        prior = conn.execute('SELECT s.* FROM snapshots s JOIN active a USING(snapshot_id) WHERE a.doc_key=?',
                             (doc_key,)).fetchone()
    if reused:
        if progress:
            progress(reused['article_count'], reused['article_count'])
        return reused
    # Readers discover published versions solely through the SQLite registry. Build
    # at the final unique location so a redirected Windows profile needs no directory move.
    directory = uuid.uuid4().hex
    folder = (root / 'snapshots').resolve() / directory
    folder.mkdir()
    keep_files = False
    try:
        previous = _previous_passages(root, prior, model_digest, hashes, fingerprints)
        meta = _make_snapshot(folder, source, doc_key, model_digest, bge, hashes, source_hash, identity,
                              client, fingerprints, previous, progress, index_context)
        db_hash = sha256_file(folder / 'ls_corpus.db')
        _validate(folder, meta, db_hash)
        for file in folder.iterdir():
            with file.open('rb+') as handle:
                os.fsync(handle.fileno())
        with _registry(root, write=True) as conn:
            reused = _reuse(conn, root, identity, ticket)
            if reused:
                return reused
            conn.execute('INSERT INTO snapshots VALUES(?,?,?,?,?)',
                         (identity, doc_key, directory, json.dumps(meta, ensure_ascii=False), db_hash))
            record = conn.execute('SELECT * FROM snapshots WHERE snapshot_id=?', (identity,)).fetchone()
            active = _activate(conn, root, record, ticket)
            result = {**_document(root, record), 'reused': False, 'active': active}
            # Once commit is attempted, retain the immutable files even if the process
            # loses the commit acknowledgement. A failed transaction exposes no snapshot.
            keep_files = True
        return result
    finally:
        if not keep_files:
            shutil.rmtree(folder)


def _fields(meta):
    layout = ', p.kind, p.article_token, p.parent_article_id' if meta.get('layout_schema') else ''
    if meta.get('table_schema'):
        layout += ', p.table_json'
    return FIELDS.format(layout=layout)


def _payload(row, meta):
    result = dict(row)
    table = result.pop('table_json', None)
    if table is not None:
        result['table'] = json.loads(table)
    result['rules'] = json.loads(result.pop('rules_json'))
    result['pages'] = json.loads(result.pop('pdf_pages_all_json'))
    for key in ('source_path', 'source_sha256', 'original_file', 'snapshot_id'):
        result[key] = meta[key]
    return result


class Catalog:
    def __init__(self, library: Path, bge_dir=None):
        self.root = Path(library)
        self.bge = _bge_dir(bge_dir)
        self.encoder = None
        self.cache = {}
        self.lock = threading.RLock()
        self.readers = threading.local()
        with _registry(self.root, write=True):
            pass

    def close(self):
        with self.lock:
            self.cache.clear()
            self.encoder = None

    def documents(self) -> list[dict]:
        with self._read() as conn:
            return [_document(self.root, r) for r in self._active(conn, None)]

    def named_document(self, question: str) -> str | None:
        documents = self.documents()
        if len(documents) < 2:
            return None
        query = _title_text(question)
        matches = [doc['doc_key'] for doc in documents
                   if _mentions_title(query, doc['doc_title'])
                   or _mentions_title(query, _published_title(doc['original_file']))]
        return matches[0] if len(matches) == 1 else None

    @contextmanager
    def _read(self):
        active = getattr(self.readers, 'connection', None)
        if active is not None:
            yield active
        else:
            with _registry(self.root) as conn:
                yield conn

    @contextmanager
    def read_view(self):
        """Pin all searches and link lookups in one request to the same active document versions."""
        previous = getattr(self.readers, 'connection', None)
        with self._read() as conn:
            conn.execute('SELECT count(*) FROM active').fetchone()
            self.readers.connection = conn
            try:
                yield self
            finally:
                self.readers.connection = previous

    def _active(self, conn, key):
        sql = 'SELECT s.* FROM active a JOIN snapshots s USING(snapshot_id) '
        if key is None:
            return conn.execute(sql + 'ORDER BY a.doc_key').fetchall()
        return conn.execute(sql + 'WHERE a.doc_key=?', (key,)).fetchall()

    def _open(self, record):
        folder = self.root / 'snapshots' / record['directory']
        meta = _document(self.root, record)
        with self.lock:
            files = [folder/n for n in ('ls_corpus.db', 'vectors.f32', meta['source_file'])]
            stamps = [(s.st_size, s.st_mtime_ns) for s in (f.stat() for f in files)]
            cached = self.cache.get(record['doc_key'])
            if not cached or cached[0] != record['snapshot_id'] or cached[1] != stamps:
                matrix = _validate(folder, meta, record['db_sha256'])
                cached = (record['snapshot_id'], stamps, matrix)
                self.cache[record['doc_key']] = cached
        return files[0], cached[2], meta

    def _lookup(self, article_id):
        parts = article_id.split(':')
        if len(parts) != 3:
            return None
        with self._read() as conn:
            record = conn.execute('SELECT * FROM snapshots WHERE snapshot_id=? AND doc_key=?',
                                  (parts[1], unquote(parts[0]))).fetchone()
            if record:
                path, _, meta = self._open(record)
                return path, meta
        return None

    def get(self, article_id: str) -> dict | None:
        snapshot = self._lookup(article_id)
        if snapshot is None:
            return None
        path, meta = snapshot
        with closing(_readonly(path)) as db:
            row = db.execute(_fields(meta) + ' WHERE c.article_id=?', (article_id,)).fetchone()
            return _payload(row, meta) if row else None

    def ordered_sources(self, doc_key: str) -> list[dict]:
        """Read the active original passages with their layout in one snapshot query."""
        with self._read() as conn:
            records = self._active(conn, doc_key)
            if not records:
                return []
            path, _, meta = self._open(records[0])
            with closing(_readonly(path)) as db:
                return [_payload(row, meta) for row in db.execute(_fields(meta) + ' ORDER BY c.rowid')]

    def version_passages(self, codes, doc_key=None):
        """Resolve uniquely printed version labels through the existing protected FTS tokens."""
        sql = 'SELECT article_id FROM active_fts WHERE active_fts MATCH ? '
        if doc_key is not None:
            sql += 'AND doc_key = ? '
        with self._read() as conn:
            for code in codes:
                number = DECIMAL_PATTERN.search(code)[0]
                args = [quote_fts_phrase(number)]
                if doc_key is not None:
                    args.append(doc_key)
                candidates = conn.execute(sql + 'LIMIT 65', args).fetchall()
                if len(candidates) == 65:
                    continue
                match = None
                for candidate in candidates:
                    row = self.get(candidate['article_id'])
                    if row is None or row.get('kind', 'passage') not in ('passage', 'table_row'):
                        continue
                    if code not in version_codes(row['text']):
                        continue
                    if match is not None:
                        match = None
                        break
                    match = row
                if match is not None:
                    yield match

    def source_layout(self, article_id: str) -> list[dict]:
        """Read excluded layout lines from the passage's pinned snapshot."""
        snapshot = self._lookup(article_id)
        if snapshot is None or not snapshot[1].get("layout_schema"):
            return []
        with closing(_readonly(snapshot[0])) as db:
            return [dict(row) for row in db.execute("SELECT * FROM page_layout ORDER BY rowid")]

    def passage_outline(self, article_id: str, *, compact=False) -> list[dict]:
        """Read the ordered snapshot. Compact outlines omit passage bodies and rule JSON."""
        snapshot = self._lookup(article_id)
        if snapshot is None:
            return []
        path, meta = snapshot
        layout = ("p.kind, p.parent_article_id" if meta.get("layout_schema")
                  else "'passage' AS kind, '' AS parent_article_id")
        with closing(_readonly(path)) as db:
            if not db.execute("SELECT 1 FROM clauses WHERE article_id=?", (article_id,)).fetchone():
                return []
            content = "length(c.text) AS text_length" if compact else "c.text,p.rules_json"
            records = db.execute(f"""SELECT c.article_id,c.chapter,{content},{layout}
                                FROM clauses c JOIN passages p USING(rowid) ORDER BY c.rowid""")
            if compact:
                return [dict(row) for row in records]
            result = []
            for record in records:
                row = dict(record)
                row["rules"] = json.loads(row.pop("rules_json"))
                result.append(row)
            return result

    def related(self, article_id: str, limit: int = 4) -> list[dict]:
        snapshot = self._lookup(article_id)
        if snapshot is None or limit <= 0:
            return []
        path, meta = snapshot
        with closing(_readonly(path)) as db:
            fields = _fields(meta)
            output, seen = [], set()
            if meta.get('layout_schema'):
                parent = db.execute('SELECT p.parent_article_id FROM passages p JOIN clauses c USING(rowid) '
                                    'WHERE c.article_id=?', (article_id,)).fetchone()
                if parent and parent[0]:
                    hit = _payload(db.execute(fields + ' WHERE c.article_id=?', (parent[0],)).fetchone(), meta)
                    output.append({**hit, 'relation': 'article_parent'})
                    seen.add(parent[0])
                    if len(output) == limit:
                        return output
            links = db.execute("""SELECT from_id,to_id,link_type,bridge_term FROM clause_links
                      WHERE from_id=? OR to_id=? ORDER BY CASE link_type WHEN 'reference' THEN 0
                      WHEN 'term_bridge' THEN 1 ELSE 2 END, df_count, id""", (article_id, article_id))
            for src, dst, kind, term in links:
                target = dst if src == article_id else src
                if target not in seen and target != article_id:
                    hit = _payload(db.execute(fields + ' WHERE c.article_id=?', (target,)).fetchone(), meta)
                    output.append({**hit, 'link_type': kind, 'bridge_term': term})
                    seen.add(target)
                    if len(output) == limit:
                        break
            return output

    def _articles_by_number(self, records, token, limit):
        result = []
        for record in records:
            path, _, meta = self._open(record)
            where, params = (
                ("WHERE p.article_token=? AND p.parent_article_id IS NULL", (token,))
                if meta.get('layout_schema') else ("WHERE c.article_no<>''", ())
            )
            with closing(_readonly(path)) as db:
                rows = db.execute(_fields(meta) + ' ' + where + ' ORDER BY c.rowid', params)
                for row in rows:
                    printed = ARTICLE_START.match(normalize_unicode_digits(''.join(row['text'].split())))
                    if printed and ARTICLE_PATTERN.fullmatch(printed[1]) and canonical_article_token(printed[1]) == token:
                        result.append({**_payload(row, meta), 'rrf_score': None,
                                       'lexical_rank': len(result) + 1, 'dense_rank': None})
                        if len(result) == limit:
                            return result
        return result

    def search(self, text: str, limit: int = 12, doc_key: str | None = None) -> list[dict]:
        if not text.strip() or limit <= 0:
            return []
        with self._read() as conn:
            records = self._active(conn, doc_key)
            if not records:
                return []
            number = normalize_unicode_digits(text.strip())
            if number.endswith('条') and ARTICLE_PATTERN.fullmatch(number):
                articles = self._articles_by_number(records, canonical_article_token(number), limit)
                if articles:
                    return articles
            with self.lock:
                if self.encoder is None:
                    self.encoder = DenseEncoder(self.bge)
                encoder = self.encoder
            query = encoder.encode([text], is_query=True)[0]
            if query.shape != (DIM,) or not np.isfinite(query).all() or not np.isclose(np.linalg.norm(query), 1, atol=.001):
                raise ValueError('BGE 查询向量无效')
            pool_size = max(limit * 4, 48)
            locations, dense_candidates = {}, []
            for rec in records:
                path, matrix, meta = self._open(rec)
                if (meta['pc_onnx_sha256'], meta['pc_tokenizer_sha256']) != (encoder.model_sha256, encoder.tokenizer_sha256):
                    raise ValueError(f"手册 {meta['doc_key']} 的索引与查询 BGE 模型不一致")
                locations[quote(meta['doc_key'], safe='')] = (path, meta)
                scores = matrix @ query
                for index in np.argsort(-scores, kind='stable')[:pool_size]:
                    aid = _id(meta['doc_key'], meta['snapshot_id'], int(index) + 1)
                    dense_candidates.append((float(scores[index]), aid))
            dense_candidates.sort(key=lambda candidate: (-candidate[0], candidate[1]))
            dense_ranks = {aid: i for i, (_, aid) in enumerate(dense_candidates[:pool_size], 1)}
            lex_ranks = {}
            tokens = dict.fromkeys(tokenize(text))
            if tokens:
                sql = 'SELECT article_id FROM active_fts WHERE active_fts MATCH ? '
                args = [' OR '.join(map(quote_fts_phrase, tokens))]
                if doc_key is not None:
                    sql += 'AND doc_key=? '
                    args.append(doc_key)
                rows = conn.execute(sql + 'ORDER BY rank,article_id LIMIT ?', (*args, pool_size))
                lex_ranks = {r[0]: i for i, r in enumerate(rows, 1)}
            fused = {}
            for ranking in (lex_ranks, dense_ranks):
                for aid, rank in ranking.items():
                    fused[aid] = fused.get(aid, 0.) + 1. / (60 + rank)
            result = []
            for aid in sorted(fused, key=lambda a: (-fused[a], a))[:limit]:
                path, meta = locations[aid.partition(':')[0]]
                with closing(_readonly(path)) as db:
                    row = _payload(db.execute(_fields(meta) + ' WHERE c.article_id=?', (aid,)).fetchone(), meta)
                result.append({**row, 'rrf_score': fused[aid], 'lexical_rank': lex_ranks.get(aid),
                               'dense_rank': dense_ranks.get(aid)})
            return result
