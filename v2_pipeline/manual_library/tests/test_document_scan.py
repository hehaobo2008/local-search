import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from v2_pipeline.manual_library import document_scan as scan
from v2_pipeline.manual_library.catalog import Catalog as LocalCatalog


def row(n, text, chapter="芯符", kind="passage", parent=None):
    return {"article_id": f"ink:v:p{n}", "doc_key": "ink", "version_id": "v", "snapshot_id": "snapshot",
            "locator": f"第{n}行", "text": text, "chapter": chapter, "kind": kind,
            "parent_article_id": f"ink:v:p{parent}" if parent else None}


class Catalog:
    def __init__(self, rows):
        self.rows = rows
        self.reads = []

    def passage_outline(self, article_id, *, compact=False):
        assert compact
        return [{k: item[k] for k in ("article_id", "chapter", "kind", "parent_article_id")} |
                {"text_length": len(item["text"])} for item in self.rows]

    def get(self, aid):
        self.reads.append(aid)
        return next(r for r in self.rows if r["article_id"] == aid)


class Reader:
    """Deterministic model stand-in, restricted to the block the product actually supplies."""
    def __init__(self, select):
        self.select = select
        self.packets = []

    def generate(self, prompt, **kw):
        self.assertions(prompt, kw)
        payload = json.loads(prompt.split("\n")[-1])
        self.packets.append(payload["rows"])
        return SimpleNamespace(parsed=self.select(payload["rows"]), invalid_reason="", error="", meta={})

    def assertions(self, prompt, kw):
        assert len(prompt) <= scan.MAX_PROMPT
        assert kw["temperature"] == 0


def unit(items, branch=0):
    return {"branch": branch, "items": [{"n": n, "role": role} for n, role in items]}


def ids(rows):
    return [r["article_id"] for r in rows]


class DocumentScanTest(unittest.TestCase):
    def test_fragmented_operation_merges_two_windows_with_its_heading_and_bounded_context(self):
        rows = [row(1, "# 芯符折叠", kind="heading")]
        rows += [row(i, f"{i-1}. 读入纹片 {i}", parent=1) for i in range(2, 19)]
        rows += [row(19, "另册目录。")]
        roles = {8:"prerequisite",9:"step",10:"step",11:"step",12:"outcome",13:"closing"}
        def nominate(block):
            basis = [(r["n"], roles[r["n"]]) for r in block if r["n"] in roles]
            return {"units": [unit(basis)] if basis else []}
        reader = Reader(nominate)
        ret = scan.scan_document(Catalog(rows), reader, "怎样折叠？", {}, [rows[9]])
        self.assertEqual((ret["scope"], ret["scanned_ranges"], ret["selection_truncated"]), ("whole", [[1,19]], False))
        self.assertGreater(len(reader.packets), 1)
        self.assertTrue(any(r["n"] == 10 for r in reader.packets[0]))
        self.assertTrue(any(r["n"] == 10 for r in reader.packets[1]))
        self.assertEqual(len(ret["units"]), 1)
        roles_out = ret["units"][0]["roles"]
        self.assertEqual({a for a,v in roles_out.items() if v != "context"}, {rows[i-1]["article_id"] for i in roles})
        self.assertEqual(roles_out[rows[0]["article_id"]], "context")
        self.assertNotIn(rows[-1]["article_id"], ids(ret["rows"]))
        self.assertEqual(ids(ret["rows"]), [r["article_id"] for r in rows if r["article_id"] in roles_out])

    def test_fragmented_short_text_fits_the_same_reading_budget(self):
        rows = [row(i, "短续行") for i in range(1, 75)]
        reader = Reader(lambda block: {"units": [unit([(block[0]["n"], "step"), (block[0]["n"], "prerequisite")])]})
        result = scan.scan_document(Catalog(rows), reader, "怎样处理？", {}, [rows[0]])
        self.assertEqual((result["scope"], result["scanned_rows"], result["failed_packets"]), ("whole", 74, 0))

    def test_distinct_conditions_preserved_even_with_shared_step(self):
        rows = [row(i, txt) for i,txt in enumerate(
            ["银壳时", "黑壳时", "解开线绳", "放岚匣", "放絮匣", "涂色目录"],1)]
        response = {"units":[unit([(1,"condition"),(3,"step"),(4,"outcome")],1),
                             unit([(2,"condition"),(3,"step"),(5,"outcome")],2)]}
        rows.extend(row(i, f"目录附记 {i}") for i in range(7,12))
        def select(block):
            return response if {1,2,3,4,5}.issubset(r["n"] for r in block) else {"units":[]}
        result = scan.scan_document(Catalog(rows), Reader(select), "取哪只匣？", {}, [rows[2]])
        self.assertEqual(len(result["units"]), 2)
        self.assertEqual({u["branch_id"] for u in result["units"]}, set(ids(rows[:2])))
        self.assertNotIn(rows[5]["article_id"], ids(result["rows"]))
        capped = scan.scan_document(Catalog(rows), Reader(select), "取哪只匣？", {}, [rows[2]], limit=3)
        self.assertEqual(capped["scope"], "whole")
        self.assertTrue(capped["selection_truncated"])
        self.assertEqual(len(capped["rows"]), 3)
        self.assertEqual(set(capped["omitted_nominated_ids"]), set(ids(rows[:5])) - set(ids(capped["rows"])))
        self.assertTrue(any(u["missing_nominated_ids"] for u in capped["units"]))

    def test_long_document_reads_only_selected_chapters_and_reports_exact_positions(self):
        rows = [row(n, f"色阶编号 {n}", chapter=f"图段 {(n-1)//12}") for n in range(1,601)]
        book = Catalog(rows)
        model = Reader(lambda p: {"units":[]})
        got = scan.scan_document(book, model, "原片如何登记？", {}, [rows[29],rows[515]])
        self.assertEqual(got["scope"], "partial")
        self.assertEqual(got["reason"], "reading_budget")
        self.assertEqual((got["rows"],got["selection_truncated"]), ([],False))
        self.assertLessEqual(len(book.reads), 24)
        self.assertLessEqual(len(model.packets), scan.MAX_PACKETS)
        self.assertTrue(all(r["chapter"] in {"图段 2","图段 42"} for p in model.packets for r in p))
        actual = {r["n"] for packet in model.packets for r in packet}
        self.assertEqual(got["scanned_rows"], len(actual))
        self.assertEqual(got["scanned_ranges"], scan._ranges(actual))

    def test_bad_output_isolated_and_empty_input_and_wrong_snapshot_fall_back(self):
        rows = [row(n, f"第{n}种绢形。") for n in range(1,20)]
        calls = []
        def alternate(block):
            calls.append(1)
            if len(calls) == 1:
                return {"units":[unit([(999,"outcome")])]}
            return {"units":[]}
        got = scan.scan_document(Catalog(rows), Reader(alternate), "要何种？", {}, [rows[0]])
        self.assertEqual((got["scope"],got["failed_packets"],got["rows"]), ("partial",1,[]))
        for raw in [{"units":[unit([(True,"step")])]}, {"units":[unit([(1,"step")],1)]}, {"units":"fake"}]:
            with self.subTest(raw=raw):
                fail=scan.scan_document(Catalog(rows[:1]),Reader(lambda p: raw),"选谁？",{},[rows[0]])
                self.assertEqual((fail["scope"],fail["rows"]),("failed",[]))
        fail=scan.scan_document(Catalog(rows),Reader(alternate),"？",{},[])
        self.assertEqual(fail["reason"],"no_seed")
        fail=scan.scan_document(Catalog(rows), Reader(alternate), "？", {}, [dict(rows[0],snapshot_id="other")])
        self.assertEqual(fail["reason"],"source_error")

    def test_optical_is_excluded_and_legacy_long_body_cannot_report_full_read(self):
        rows = [row(1, "q"*1200), row(2,"假字",kind="optical"), row(3,"甲纹"),
                row(4, "p"*440), row(5, "e"*440)]
        book = Catalog(rows)
        reader = Reader(lambda p: {"units":[]})
        got = scan.scan_document(book, reader, "去向？", {}, [rows[2]])
        self.assertEqual(got["scope"],"partial")
        self.assertEqual(got["excluded_kinds"],{"optical":1})
        self.assertEqual(got["scanned_ranges"],[[3,5]])
        self.assertNotIn(rows[1]["article_id"], book.reads)
        self.assertTrue(all(len(p) <= scan.MAX_ROWS and sum(len(r["text"]) for r in p) <= scan.MAX_TEXT for p in reader.packets))

    def test_short_book_is_read_in_blocks_and_real_sql_outline_omits_bodies(self):
        rows = [row(n, f"细纹标记 {n}。") for n in range(1,5)]
        reader = Reader(lambda p: {"units":[]})
        got = scan.scan_document(Catalog(rows), reader, "标记？", {}, [rows[0]])
        self.assertEqual(got["scope"], "whole")
        self.assertEqual(len(reader.packets), 2)
        self.assertTrue(all(len(p)<len(rows) for p in reader.packets))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"corpus.db"
            with sqlite3.connect(path) as db:
                db.executescript("CREATE TABLE clauses(rowid INTEGER PRIMARY KEY,article_id TEXT,chapter TEXT,text TEXT);"
                                 "CREATE TABLE passages(rowid INTEGER PRIMARY KEY,rules_json TEXT);")
                db.execute("INSERT INTO clauses VALUES(1,'a','蓝章','银线织成环。')")
                db.execute("INSERT INTO passages VALUES(1,'[]')")
            db.close()
            cat = object.__new__(LocalCatalog)
            with patch.object(cat, "_lookup", return_value=(path, {})):
                compact = cat.passage_outline("a", compact=True)[0]
                full = cat.passage_outline("a")[0]
            self.assertEqual(compact["text_length"], len(full["text"]))
            self.assertFalse({"text","rules","rules_json"}.intersection(compact))


if __name__ == "__main__":
    unittest.main()
