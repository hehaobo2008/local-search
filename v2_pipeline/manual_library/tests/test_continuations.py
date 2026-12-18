import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from v2_pipeline.manual_library import catalog
from v2_pipeline.manual_library.continuations import recall_continuations
from v2_pipeline.manual_library.tests.test_catalog import Encoder


def passage(n, text, page=1, line=None, **fields):
    return {**{"article_id": f"d:v:p{n}", "doc_key": "d", "version_id": "ver", "snapshot_id": "snap",
               "chapter": "部件", "kind": "passage", "article_no": "", "parent_article_id": None,
               "page": page, "pages": [page], "line_start": n if line is None else line,
               "line_end": n if line is None else line, "locator": f"p{page}/L{line or n}", "text": text}, **fields}


class Index:
    def __init__(self, rows):
        self.rows = rows
        self.by_id = {r["article_id"]: r for r in rows}

    def passage_outline(self, article_id):
        return [{k: r.get(k) for k in ("article_id", "kind", "chapter", "text", "parent_article_id")}
                for r in self.rows]

    def get(self, aid):
        return self.by_id.get(aid)


class ContinuationsTests(unittest.TestCase):
    def test_unretrieved_split_word_across_pages_preserves_each_original_location(self):
        anchor = passage(1, "目录说明。")
        a = passage(2, "封存时须盖上紫", page=2, line=16)
        b = passage(3, "匣的外罩。", page=3, line=2)
        result = recall_continuations(Index([anchor, a, b]), "紫匣", {}, [anchor])
        self.assertEqual(result, [[a, b]])
        self.assertEqual([r["locator"] for r in result[0]], ["p2/L16", "p3/L2"])
        self.assertEqual([r["text"] for r in result[0]], [a["text"], b["text"]])

    def test_distributed_query_terms_can_retrieve_both_missing_halves(self):
        anchor = passage(1, "图示说明。")
        a, b = passage(2, "收取木片后须将手中的"), passage(3, "回执投入上层。")
        self.assertEqual(recall_continuations(Index([anchor, a, b]), "木片的回执", {}, [anchor]), [[a, b]])
        self.assertFalse(recall_continuations(Index([anchor, a, b]), "木片", {}, [anchor]))

    def test_one_semantic_anchor_recovers_a_clause_with_no_shared_words(self):
        a, b = passage(1, "1. 请将待寄件的"), passage(2, "标签折回。")
        self.assertEqual(recall_continuations(Index([a, b]), "怎么操作？", {}, [b]), [[a, b]])

    def test_three_pieces_retained_as_one_unit_in_original_order(self):
        anchor = passage(1, "目录说明。")
        pieces = [passage(2, "将银夹的"), passage(3, "外罩扣紧后，把"), passage(4, "收据移入抽屉。")]
        self.assertEqual(recall_continuations(Index([anchor, *pieces]), "银夹和外罩的收据如何放", {}, [anchor]), [pieces])

    def test_new_step_or_separate_condition_cannot_be_folded_into_the_previous_step(self):
        a = passage(1, "1. 当前读数须写入")
        for text in ("2. 随后盖章。", "第二条 另行确认。", "若填报失败，退回。", "否则保留原件。",
                     "If amber, repeat.", "注意：后来者另行记录。"):
            with self.subTest(text=text):
                self.assertFalse(recall_continuations(Index([a, passage(2, text)]), "盖章", {}, [a]))
        self.assertFalse(recall_continuations(Index([dict(a, text="已登记。"), passage(2, "选择盖章。")]), "盖章", {}, [a]))

    def test_boundaries_geometry_and_different_snapshot_are_enforced_on_hydration(self):
        a, b = passage(1, "将尾签保持在"), passage(2, "格内。")
        for fields in ({"chapter": "别章"}, {"article_no": "第二条"}, {"kind": "optical"},
                       {"page": 3, "pages": [3]}, {"line_start": 6}, {"parent_article_id": "other"},
                       {"version_id": "old"}, {"doc_key": "other"}, {"snapshot_id": "other"}):
            with self.subTest(fields=fields):
                self.assertFalse(recall_continuations(Index([a, dict(b, **fields)]), "", {}, [a]))
        self.assertFalse(recall_continuations(Index([a, passage(3, "标题", kind="heading"), b]), "", {}, [a]))

    def test_real_index_does_not_switch_to_the_new_snapshot_during_recall(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(catalog, "DenseEncoder", Encoder), \
                patch.object(catalog, "extract_rules", return_value=[]):
            root = Path(tmp)
            weights = root / "weights"
            (weights / "onnx").mkdir(parents=True)
            (weights / "onnx/model.onnx").write_bytes(b"synthetic")
            (weights / "tokenizer.json").write_bytes(b"synthetic")
            source = root / "原件.txt"
            source.write_text("说明。\n请将带来的铜\n签交给前台。", encoding="utf8")
            old = catalog.ingest(root/"lib", source, "d", None, "model", weights)
            db = catalog.Catalog(root/"lib", weights)
            try:
                query = db.search("说明", doc_key="d")
                seed = next(r for r in query if r["text"] == "说明。")
                source.write_text("新版本。", encoding="utf8")
                catalog.ingest(root/"lib", source, "d", None, "model", weights)
                group, = recall_continuations(db, "铜签", {}, [seed])
                self.assertEqual([r["text"] for r in group], ["请将带来的铜", "签交给前台。"])
                self.assertTrue(all(r["snapshot_id"] == old["snapshot_id"] for r in group))
            finally:
                db.close()
