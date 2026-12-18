import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pymupdf

from v2_pipeline.builder.hash_utils import sha256_file
from v2_pipeline.manual_library import catalog
from v2_pipeline.manual_library.fact_checks import version_codes
from v2_pipeline.manual_library.index_context import IndexContext
from v2_pipeline.manual_library.localized_index import LocalizedIndexContext
from v2_pipeline.manual_library.parent_reader import ParentReader


class Encoder:
    batches = []

    def __init__(self, model_dir):
        self.model_sha256, self.tokenizer_sha256 = catalog._bge_hashes(model_dir)

    def encode(self, texts, is_query=False):
        self.batches.append((list(texts), is_query))
        rows = np.zeros((len(texts), 512), dtype='<f4')
        for i, text in enumerate(texts):
            rows[i, hashlib.sha256(text.encode()).digest()[0]] = 1
        return rows


class CatalogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.bge = self.work / 'weights'
        (self.bge / 'onnx').mkdir(parents=True)
        (self.bge / 'onnx/model.onnx').write_bytes(b'weights-test')
        (self.bge / 'tokenizer.json').write_bytes(b'vocab-test')
        self.manual = self.work / 'sample.txt'
        self.root = self.work / 'library'
        self.cat = catalog.Catalog(self.root, self.bge)
        self.addCleanup(self.cat.close)
        enc = patch.object(catalog, 'DenseEncoder', Encoder)
        enc.start()
        self.addCleanup(enc.stop)
        rules = patch.object(catalog, 'extract_rules', return_value=[])
        self.rules = rules.start()
        self.addCleanup(rules.stop)
        Encoder.batches.clear()

    def put(self, text, key='sample', digest='rule-model'):
        self.manual.write_text(text, encoding='utf-8')
        return catalog.ingest(self.root, self.manual, key, None, digest, self.bge)

    def test_parent_search_pins_an_explicit_and_unambiguous_publisher_title(self):
        def publish(key, title, line):
            path = self.work / (key + '.pdf')
            with pymupdf.open() as doc:
                doc.new_page().insert_text((72, 90), line)
                doc.set_metadata({'title': title})
                doc.save(path)
            catalog.ingest(self.root, path, key, None, None, self.bge)

        publish('exported-001', 'Harbor Console 2.4 Guide', 'To export a receipt, select Receipt.')
        publish('exported-002', 'Depot Console 4.5 Guide', 'To export a receipt, select Archive.')
        with self.cat.read_view():
            self.assertEqual(self.cat.named_document('在Harbor Console里怎么导出？'), 'exported-001')
            self.assertIsNone(self.cat.named_document('Harbor Console 2.5 怎么导出？'))
            self.assertIsNone(self.cat.named_document('Harbor Console 和 Depot Console 有什么不同？'))
            self.assertIsNone(self.cat.named_document('Harbor Consoles 怎么导出？'))

        reader = ParentReader()
        question = '在Harbor Console里怎么导出回执？'
        result = reader.ask(self.cat, None, question)
        self.assertEqual({self.cat.get(row['article_id'])['doc_key'] for row in result['candidates']}, {'exported-001'})
        result = reader.ask(self.cat, None, question, doc_key='exported-002')
        self.assertEqual({self.cat.get(row['article_id'])['doc_key'] for row in result['candidates']}, {'exported-002'})

        publish('exported-003', 'Harbor Console 3.0 Guide', 'To export a receipt, select Report.')
        self.assertIsNone(self.cat.named_document(question))
        self.assertEqual(self.cat.named_document('Harbor Console 3.0 怎么导出？'), 'exported-003')

    def test_same_bytes_reuse_and_query_only_embedding_after_restart(self):
        source = '第一条 记录编号为 3.5。\n\n第二条 蓝页存放在内柜。'
        a = self.put(source)
        self.assertEqual(a['article_count'], 2)
        self.assertEqual(sha256_file(Path(a['original_file'])), a['version_id'])
        self.assertEqual(Path(a['source_path']), self.manual)
        self.assertEqual(self.put(source)['snapshot_id'], a['snapshot_id'])
        self.assertTrue(self.put(source)['reused'])
        self.assertEqual(self.rules.call_count, 2)
        self.assertEqual(sum(not is_query for _, is_query in Encoder.batches), 1)
        self.cat.close()
        self.cat = catalog.Catalog(self.root, self.bge)
        self.addCleanup(self.cat.close)
        hits = self.cat.search('3.5', doc_key='sample')
        self.assertEqual(hits[0]['lexical_rank'], 1)
        self.assertIn('3.5', hits[0]['text'])
        self.assertIsNotNone(hits[0]['dense_rank'])
        self.assertEqual(self.cat.get(hits[0]['article_id'])['text'], hits[0]['text'])
        self.assertTrue(self.cat.related(hits[0]['article_id']))
        self.assertTrue(Encoder.batches[-1][1])
        self.assertEqual(sum(not is_query for _, is_query in Encoder.batches), 1)

    def test_publish_on_profile_that_cannot_rename_directories(self):
        with patch.object(Path, 'rename', side_effect=OSError(17, 'redirected volume')):
            published = self.put('第一条 部件放入箱中。')
        self.assertTrue(published['active'])
        self.assertTrue(Path(published['original_file']).is_file())
        self.assertEqual(self.cat.documents()[0]['snapshot_id'], published['snapshot_id'])

    def test_bare_article_number_returns_heads_from_active_versions(self):
        self.put('第十六条 保留的旧版本。', 'manual-a')
        current = self.put('第十五条 另见第十六条。\n\n第十六条 现行原文。', 'manual-a')
        self.put('第十六条之二 独立补充条。\n\n第十六条 另一份手册的正文。', 'manual-b')
        self.put('第十五条 仅引用第十六条。', 'reference')

        hits = self.cat.search('第１６条')
        self.assertEqual([r['doc_key'] for r in hits], ['manual-a', 'manual-b'])
        self.assertEqual(hits[0]['version_id'], current['version_id'])
        self.assertEqual(hits[0]['text'], '第十六条 现行原文。')
        self.assertEqual(hits[1]['text'], '第十六条 另一份手册的正文。')
        self.assertEqual(self.cat.search('第十六条', limit=1, doc_key='manual-b')[0]['article_id'], hits[1]['article_id'])
        self.assertFalse(any(is_query for _, is_query in Encoder.batches))

    def test_version_passages_resolve_exact_active_labels_without_embedding(self):
        self.put('第一条 5.8x 可用旧筛选器。', 'manual-a')
        current = self.put('第一条 5.8.x 转入维护模式。\n\n第二条 15.8x 可使用筛选器。', 'manual-a')
        self.put('第一条 V2.7.1 增加导出功能。', 'manual-b')
        codes = version_codes('版本 ５.８ｘ 和 V2.7.1 的约束是什么，3.5mm 是间隙吗？')
        self.assertEqual(codes, ('5.8x', 'v2.7.1'))
        hits = list(self.cat.version_passages(codes))
        self.assertEqual([h['doc_key'] for h in hits], ['manual-a', 'manual-b'])
        self.assertEqual(hits[0]['snapshot_id'], current['snapshot_id'])
        self.assertIn('转入维护模式', hits[0]['text'])
        self.assertFalse(any(is_query for _, is_query in Encoder.batches))
        self.put('第一条 5.8x 可开启记录。', 'manual-c')
        self.assertEqual([h['doc_key'] for h in self.cat.version_passages(codes)], ['manual-b'])
        self.assertEqual(len(list(self.cat.version_passages(codes, doc_key='manual-a'))), 1)

    def test_source_only_build_remains_searchable_and_is_distinct_from_rule_extraction(self):
        source = '第一条 编号为 3.5。\n\n第二条 甲级申请由接收员核对。'
        self.manual.write_text(source, encoding='utf-8')
        outline = catalog.ingest(self.root, self.manual, 'sample', None, None, self.bge)
        self.assertEqual(outline['model_digest'], catalog.NO_RULE_MODEL)
        self.assertEqual(outline['rule_count'], 0)
        self.rules.assert_not_called()
        hit = self.cat.search('3.5', 1, 'sample')[0]
        self.assertEqual(hit['lexical_rank'], 1)
        self.assertIsNotNone(hit['dense_rank'])
        self.assertTrue(self.cat.related(hit['article_id']))
        self.assertTrue(catalog.ingest(self.root, self.manual, 'sample', None, None, self.bge)['reused'])
        enriched = self.put(source)
        self.assertEqual(enriched['version_id'], outline['version_id'])
        self.assertNotEqual(enriched['snapshot_id'], outline['snapshot_id'])
        self.assertEqual(self.cat.get(hit['article_id'])['text'], hit['text'])
        self.assertEqual(self.rules.call_count, 2)

    def test_context_headers_are_used_only_for_search_and_keep_originals_intact(self):
        manual = self.work / 'sample.md'
        manual.write_text('# 操作手册\n\n## 退回模式\n\n仅在离线状态时保存记录。'
                          '\n\n## 日常模式\n\n同步完成后关机。', encoding='utf8')

        def reply(prompt, **_options):
            request = json.loads(prompt.rsplit('\n', 1)[-1])
            labels = ['离线状态' if '离线状态' in ''.join(item['original']) else '捏造短语' for item in request]
            return SimpleNamespace(parsed={'labels': labels}, meta={}, error=None, invalid_reason=None)

        client = Mock()
        client.generate.side_effect = reply
        ctx = IndexContext(client, 'local-model-sha')
        plain = catalog.ingest(self.root, manual, 'sample', None, None, self.bge)
        enriched = catalog.ingest(self.root, manual, 'sample', None, None, self.bge, index_context=ctx)
        self.assertNotEqual(enriched['snapshot_id'], plain['snapshot_id'])
        self.assertEqual(enriched['version_id'], plain['version_id'])
        self.assertEqual(enriched['context_labeled_parents'], 1)
        self.assertEqual(enriched['rule_count'], 0)
        self.assertEqual(client.generate.call_count, enriched['context_model_calls'])
        self.rules.assert_not_called()
        snapshot = Path(enriched['original_file']).with_name('ls_corpus.db')
        with closing(sqlite3.connect(snapshot)) as db:
            headers = dict(db.execute('SELECT rowid,header FROM retrieval_context'))
            self.assertTrue(any('退回模式' in header and '离线状态' in header for header in headers.values()))
            self.assertFalse(any('捏造短语' in header for header in headers.values()))
            self.assertIn(('同步完成后关机。',), list(db.execute('SELECT text FROM clauses')))
        encoded = Encoder.batches[-1][0]
        self.assertTrue(any('退回模式' in phrase and '\n' in phrase for phrase in encoded))
        self.assertTrue(catalog.ingest(self.root, manual, 'sample', None, None, self.bge, index_context=ctx)['reused'])
        self.assertEqual(client.generate.call_count, enriched['context_model_calls'])

    def test_context_index_uses_paths_when_a_model_batch_is_malformed(self):
        manual = self.work / 'sample.md'
        manual.write_text('# 操作手册\n\n## 退回模式\n\n保存记录。', encoding='utf8')
        client = Mock()
        client.generate.return_value = SimpleNamespace(parsed=None, meta={}, error=None,
                                                       invalid_reason='response_not_json')
        data = catalog.ingest(self.root, manual, 'sample', None, None, self.bge,
                              index_context=IndexContext(client, 'local-model-sha'))
        self.assertTrue(data['active'])
        self.assertEqual(data['context_labeled_parents'], 0)
        self.assertGreater(data['context_fallback_parents'], 0)
        hits = self.cat.search('退回模式', doc_key='sample')
        self.assertTrue(any(hit['text'] == '保存记录。' and hit['lexical_rank'] for hit in hits))

    def test_localized_search_does_not_replace_the_original_passage(self):
        original = "Use the project library table for project-only footprints."
        self.manual.write_text(original, encoding="utf8")
        package = self.work / "translator"
        (package / "model").mkdir(parents=True)
        (package / "metadata.json").write_text('{"from_code":"en","to_code":"zh"}', encoding="utf8")
        for name in ("sentencepiece.model", "model/config.json", "model/model.bin", "model/shared_vocabulary.json"):
            (package / name).write_text(name, encoding="utf8")
        context = LocalizedIndexContext(package)
        translation = "专用封装由项目库表保存。"
        with patch.object(context, "_translate", return_value={original: translation}):
            snapshot = catalog.ingest(self.root, self.manual, "sample", None, None, self.bge, index_context=context)
        hit = self.cat.search("项目库表", doc_key="sample")[0]
        self.assertEqual(hit["lexical_rank"], 1)
        self.assertEqual(hit["text"], original)
        self.assertEqual(self.cat.get(hit["article_id"])["text"], original)
        self.assertEqual(snapshot["version_id"], sha256_file(self.manual))
        self.assertEqual(snapshot["translated_rows"], 1)
        self.rules.assert_not_called()

    def test_edits_publish_atomically_and_only_changed_passage_is_encoded(self):
        a = '第一条 灰签放左柜。'
        self.put(a + '\n\n第二条 紫签放右柜。')
        with self.cat.read_view():
            old = self.cat.search('紫签', 1)[0]
            current = self.put(a + '\n\n第二条 金签放右柜。')
            self.assertEqual(current['reused_passages'], 1)
            self.assertEqual(current['new_passages'], 1)
            self.assertEqual(self.rules.call_count, 3)
            self.assertEqual(Encoder.batches[-1], (['第二条 金签放右柜。'], False))
            self.assertEqual(self.cat.documents()[0]['version_id'], old['version_id'])
            self.assertEqual(self.cat.get(old['article_id'])['text'], old['text'])
        self.assertEqual(self.cat.documents()[0]['version_id'], current['version_id'])
        old_citation = self.cat.get(old['article_id'])
        self.assertEqual(old_citation['version_id'], old['version_id'])
        self.assertEqual(sha256_file(Path(old_citation['original_file'])), old['version_id'])
        with closing(sqlite3.connect(self.root / 'catalog.sqlite3')) as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM active_fts WHERE active_fts MATCH ?', ('"紫签"',)).fetchone()[0], 0)
        self.rules.side_effect = RuntimeError('local extraction unavailable')
        with self.assertRaises(RuntimeError):
            self.put(a + '\n\n第二条 黑签放右柜。')
        self.assertEqual(self.cat.documents()[0]['version_id'], current['version_id'])
        self.assertTrue(all(x['version_id'] == current['version_id'] for x in self.cat.search('金签')))

    def test_distinct_documents_model_pinning_and_corrupt_sidecar(self):
        a = self.put('第一条 标识为 rain-3.5。', 'a/b:c')
        self.put('第一条 有另一本手册。', 'second')
        hits = self.cat.search('3.5', 4)
        self.assertEqual({h['doc_key'] for h in hits}, {'a/b:c', 'second'})
        item = next(h for h in hits if h['doc_key'] == 'a/b:c')
        self.assertEqual(self.cat.get(item['article_id'])['doc_key'], 'a/b:c')
        self.cat.close()
        (self.bge / 'onnx/model.onnx').write_bytes(b'different')
        with self.assertRaisesRegex(ValueError, 'BGE'):
            self.cat.search('3.5')
        self.cat.close()
        (self.bge / 'onnx/model.onnx').write_bytes(b'weights-test')
        side = Path(a['original_file']).with_name('vectors.f32')
        data = bytearray(side.read_bytes())
        data[0] ^= 1
        side.write_bytes(data)
        with self.assertRaisesRegex(ValueError, '校验'):
            self.cat.search('3.5', doc_key='a/b:c')

    def test_slower_older_import_does_not_replace_a_newer_success(self):
        self.put('第一条 初版。')
        slow = self.work / 'slow.txt'
        slow.write_text('第一条 慢版本。', encoding='utf-8')
        started, release = threading.Event(), threading.Event()

        def controlled_extract(text, client):
            if '慢版本' in text:
                started.set()
                if not release.wait(10):
                    raise TimeoutError()
            return []

        self.rules.side_effect = controlled_extract
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(catalog.ingest, self.root, slow, 'sample', None, 'rule-model', self.bge)
            try:
                self.assertTrue(started.wait(8))
                latest = self.put('第一条 后发版本。')
            finally:
                release.set()
            late = pending.result()
        self.assertFalse(late['active'])
        self.assertTrue(latest['active'])
        self.assertEqual(self.cat.documents()[0]['snapshot_id'], latest['snapshot_id'])

    def test_mixed_models_cannot_partially_publish_a_document(self):
        original = self.put('第一条 保留。')
        (self.bge / 'onnx/model.onnx').write_bytes(b'changed weights')
        with self.assertRaisesRegex(ValueError, 'BGE'):
            self.put('第一条 另一个文档。', 'other')
        self.assertEqual([item['snapshot_id'] for item in self.cat.documents()], [original['snapshot_id']])
        self.assertEqual(len(list((self.root / 'snapshots').iterdir())), 1)

    def test_parallel_first_open(self):
        gate = threading.Barrier(6)
        def open_new(_):
            gate.wait(timeout=5)
            cat = catalog.Catalog(self.work / 'empty', self.bge)
            try:
                return cat.documents()
            finally:
                cat.close()
        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(list(pool.map(open_new, range(6))), [[]] * 6)

    def test_pdf_layout_parent_links_and_archived_copy(self):
        import pymupdf
        source = self.work / 'layout.pdf'
        with pymupdf.open() as doc:
            for number, strings in enumerate([
                ['第四条 条件甲成立后，', '由岗位乙登记。', '（一）纸页分组，'],
                ['交柜丙复核。', '（二）纸页保管。', '第五条 参见第四条。'],
            ], 1):
                page = doc.new_page()
                page.insert_text((40, 32), 'Sample circular')
                for i, text in enumerate(strings):
                    page.insert_text((50, 155 + 25 * i), text, fontname='china-s')
                page.insert_text((265, 805), f'- {number} -')
            doc.save(source)
        progress = []
        meta = catalog.ingest(self.root, source, 'sample', None, 'test', self.bge,
                              progress=lambda done, total: progress.append((done, total)))
        self.assertEqual(meta['layout_count'], 4)
        self.assertEqual(progress[-1], (meta['article_count'], meta['article_count']))
        rows = self.cat.search('条件', limit=20)
        self.assertEqual(len(rows), 4)
        anchor = next(r for r in rows if '岗位乙' in r['text'])
        child = next(r for r in rows if '纸页分组' in r['text'])
        ref = next(r for r in rows if '参见' in r['text'])
        self.assertIn('\n', anchor['text'])
        self.assertIn('交柜丙', child['text'])
        self.assertEqual(child['pages'], [1, 2])
        self.assertEqual(child['article_token'], '第4条')
        self.assertEqual(child['parent_article_id'], anchor['article_id'])
        self.assertEqual(self.cat.related(child['article_id'], 1)[0]['article_id'], anchor['article_id'])
        self.assertIn(anchor['article_id'], [r['article_id'] for r in self.cat.related(ref['article_id'])
                                            if r.get('link_type') == 'reference'])
        progress.clear()
        catalog.ingest(self.root, source, 'sample', None, 'test', self.bge,
                       progress=lambda done, total: progress.append((done, total)))
        self.assertEqual(progress, [(4, 4)])
        self.assertEqual(sha256_file(Path(child['original_file'])), meta['source_sha256'])
