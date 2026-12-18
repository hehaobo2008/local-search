import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from v2_pipeline.manual_library import catalog
from v2_pipeline.manual_library.answers import _combine_passages
from v2_pipeline.manual_library.coverage_pool import definition_unit, gather, headed_enumeration, numbered_reference_units


def passage(i, text, **fields):
    return dict(article_id=f"p{i}", doc_key="tokens", version_id="v1", snapshot_id="snapshot",
                chapter="甲域", text=text, rules=[], kind="passage", **fields)


class SymbolIndex:
    def __init__(self, rows):
        self.rows = rows
        self.searches = {}
        self.links = {}

    def passage_outline(self, aid):
        return self.rows

    def search(self, text, limit, doc_key):
        return self.searches.get(text, [])[:limit]

    def related(self, aid, limit):
        return self.links.get(aid, [])[:limit]

    def get(self, aid):
        return next(row for row in self.rows if row["article_id"] == aid)


class CoverageTests(unittest.TestCase):
    def test_numbered_rule_carries_its_named_prerequisite_into_the_same_window(self):
        matching = passage(1, "3q1a) 主箱由窗口接收。", article_no="3q1a")
        sibling = passage(2, "3q1b) 副箱按规则B4a核准后接收。", article_no="3q1b")
        other = passage(3, "3q2) 桁架按规则D8b处理。", article_no="3q2")
        target = dict(passage(20, "B4a) 值班主管办理核准。", article_no="B4a"), chapter="乙域")
        index = SymbolIndex([matching, sibling, other, target])
        index.links["p2"] = [dict(other, link_type="reference"),
                             dict(target, article_id="p30", snapshot_id="older", link_type="reference"),
                             dict(target, link_type="reference")]
        units = numbered_reference_units(index, [matching])
        self.assertEqual([[row["article_id"] for row in unit] for unit in units], [["p2", "p20"]])
        extras = [passage(i, "常规记录不能代替核准。") for i in range(30, 60)]
        packed = _combine_passages([matching], extras, extras[:10], units)
        self.assertTrue({"p2", "p20"}.issubset({r["article_id"] for r in packed}))

    def test_two_distinct_rule_hits_take_priority_over_multiple_annotations_of_one_rule(self):
        note_a = passage(1, "A4c+) 检查见规则B1b。", article_no="A4c+")
        note_b = passage(2, "A4c++) 交接参见规则B2b。", article_no="A4c++")
        first = passage(3, "2d1a) 主件归入原位。", article_no="2d1a")
        related = passage(4, "2d1b) 副件先按规则B3b复核。", article_no="2d1b")
        second = passage(5, "2d2) 审阅登记单。", article_no="2d2")
        targets = [passage(i + 5, f"B{i}b) 执行具体规则。", article_no=f"B{i}b") for i in range(1, 4)]
        index = SymbolIndex([note_a, note_b, first, related, second, *targets])
        index.links = {f"p{i}": [dict(target, link_type="reference")] for i, target in zip((1, 2, 4), targets)}
        units = numbered_reference_units(index, [note_a, note_b, first, second])
        self.assertEqual([[row["article_id"] for row in unit] for unit in units], [["p4", "p8"], ["p1", "p6"]])

    def test_sparse_terms_and_independent_condition_survive_many_close_hits(self):
        heads = [passage(0, "绮匣仅按纹路分支。"), passage(1, "（一）缃纹可开绮匣。", parent_article_id="p0")]
        heads[1]["rules"] = [{"target": "绮匣", "condition": "缃纹"}]
        noise = [passage(i, f"近旁的灰签 {i}。") for i in range(2, 42)]
        other = passage(42, "黛纹须另取绮匣。")
        precondition = passage(43, "已封蜡的码签须先启封。")
        ref = passage(44, "蜃位以附签为准。")
        index = SymbolIndex([*heads, *noise, other, precondition, ref])
        index.searches["绮匣"] = noise[:12]
        index.searches["已封蜡"] = [dict(precondition, lexical_rank=1), *noise]
        index.links["p1"] = [dict(noise[0], link_type="neighbor"), dict(ref, link_type="reference")]
        rows = gather(index, "已封蜡时绮匣怎么开？", {"facts": ["绮匣", "已封蜡"]}, [heads[1]], ["p1"])
        ids = [r["article_id"] for r in rows]
        self.assertTrue({"p0", "p42", "p43", "p44"}.issubset(ids))
        self.assertNotIn("p1", ids)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertLessEqual(len(ids), 10)

    def test_defined_scope_is_retrieved_from_original_text_without_model_slots(self):
        seed = passage(1, "蓝纹件出现折痕时，应当单独放置。")
        definition = {**passage(50, "（三）蓝纹件，是指表面印有登记色纹的组件。"), "chapter": "术语"}
        noise = [passage(i, f"普通组件的仓位为 {i}。") for i in range(2, 14)]
        index = SymbolIndex([seed, *noise, definition])
        question = "部件压皱了应该怎么处理？"
        index.searches[question] = noise
        self.assertEqual(definition_unit(index, [seed]), [seed, definition])
        self.assertNotIn(definition, gather(index, question, {}, [seed], ["p1"]))
        self.assertIn(definition, gather(index, question, {}, [seed], ["p1"], include_definitions=True))
        index.rows.append({**passage(51, "蓝纹件是指具有涂层的另一类组件。"), "chapter": "另节"})
        self.assertEqual(definition_unit(index, [seed]), [])

    def test_definition_of_the_restricted_case_stays_with_its_rule_before_actor_definitions(self):
        rule = passage(1, "在蓝纹件中，仓库当班接收人员应当单独登记。")
        actor = passage(30, "仓库当班接收人员是指当天负责验收的工作人员。")
        definition = passage(60, "蓝纹件是指表面印有色纹的组件。")
        catalog = SymbolIndex([rule, actor, definition])
        unit = definition_unit(catalog, [rule])
        self.assertEqual(unit, [rule, definition])
        noise = [passage(i, f"无关库存号 {i}。") for i in range(61, 80)]
        packed = _combine_passages([rule], noise, noise[:12], [unit])
        self.assertIn(definition, packed)

    def test_document_scope_declaration_is_admitted_even_without_the_activity_definition(self):
        scope = passage(2, "第二条　在本市范围内开展回访登记相关活动，适用本条例。")
        rule = passage(3, "持证人员应当按本条例进行回访登记。")
        definition = passage(5, "本条例所称回访登记，是指由两位工作人员入户填报。")
        index = SymbolIndex([scope, rule, definition])
        self.assertEqual(definition_unit(index, [rule], include_document_scope=True), [scope, definition])
        index.rows = [scope, rule]
        self.assertEqual(definition_unit(index, [rule], include_document_scope=True), [scope])
        self.assertEqual(definition_unit(index, [rule]), [])
        index.rows = [dict(scope, snapshot_id="older"), rule]
        self.assertEqual(definition_unit(index, [rule], include_document_scope=True), [])

    def test_sequence_stops_at_numbering_restart_and_is_not_arbitrary_adjacency(self):
        texts = ["部署芷筹：", "1. 取青扇", "2. 凑足羽点", "3. 静置纱盖",
                 "1. 改放木盒", "2. 重记位置", "另有一个无关段。"]
        index = SymbolIndex([passage(i, text) for i, text in enumerate(texts)])
        result = gather(index, "如何部署？", {}, [index.rows[2]], ["p2"])
        self.assertEqual({r["article_id"] for r in result}, {"p0", "p1", "p3"})
        index.links["p6"] = [dict(index.rows[5], link_type="neighbor")]
        self.assertEqual(gather(index, "另段？", {}, [index.rows[6]], []), [])

    def test_recall_keeps_all_unmarked_entries_scoped_to_their_own_intro(self):
        first = dict(passage(0, "青围隔可收的物品："), kind="heading")
        entries = [passage(i, t) for i, t in enumerate(("多格水盘", "带盖封盒", "运装车"), 1)]
        second = dict(passage(4, "白围隔可收的物品："), chapter="乙域", kind="heading")
        other = [dict(passage(i, t), chapter="乙域") for i, t in enumerate(("陈列架", "陶盏"), 5)]
        outline = SymbolIndex([first, *entries, second, *other])
        selected, closing = headed_enumeration(outline, [first, second])
        self.assertEqual(selected, [first, *entries])
        self.assertFalse(closing)
        noise = [passage(i, "约束正文。") for i in range(7, 30)]
        packed = _combine_passages([first, second], noise, noise[:17], enumeration=selected)
        self.assertLessEqual(len(packed), 18)
        self.assertTrue({r["article_id"] for r in selected} <= {r["article_id"] for r in packed})
        self.assertFalse({r["article_id"] for r in other} & {r["article_id"] for r in packed})

    def test_neither_partial_large_lists_nor_mixed_snapshot_rows_are_joined(self):
        head = dict(passage(0, "适用范围："), kind="heading")
        rows = [passage(i, f"附项{i}") for i in range(1, 9)]
        self.assertEqual(headed_enumeration(SymbolIndex([head, *rows]), [head]), ([], []))
        rows[1]["snapshot_id"] = "another build"
        self.assertEqual(headed_enumeration(SymbolIndex([head, *rows[:2]]), [head]), ([], []))

    def test_closing_paragraph_is_kept_for_scope_review_but_not_a_member(self):
        head = dict(passage(0, "适用范围："), kind="heading")
        entries = [passage(i, f"附项{i}") for i in range(1, 8)]
        tail = passage(8, "以上条目只适用于常规库房，如借用方使用独立库房，须另行书面确认具体适用情况。")
        index = SymbolIndex([head, *entries, tail])
        self.assertEqual(headed_enumeration(index, [head]), ([head, *entries], [tail]))
        index.rows.append(passage(9, "附项八"))
        self.assertEqual(headed_enumeration(index, [head]), ([], []))

    def test_two_common_slots_jointly_find_a_distant_exception(self):
        seed = passage(0, "竹片的落点取自青纹。")
        seed["rules"] = [{"scope": "竹片", "target": "落点"}]
        unrelated = [passage(i, f"竹片的宽度 {i}。") for i in range(1, 16)]
        unrelated.extend(passage(i, f"木筹的落点 {i}。") for i in range(16, 31))
        exception = passage(31, "竹片若带红痕，落点应另记。")
        index = SymbolIndex([seed, *unrelated, exception])
        rows = gather(index, "依哪个标？", {}, [seed], ["p0"])
        self.assertEqual([r["article_id"] for r in rows], ["p31"])

    def test_do_not_offer_other_snapshots_margins_or_high_frequency_slot(self):
        rows = [passage(i, f"收齐浅盘 {i}。") for i in range(25)]
        rows[0]["rules"] = [{"action": "收齐浅盘"}]
        index = SymbolIndex(rows)
        bad = [dict(rows[1], doc_key="other"), dict(rows[2], version_id="prior"),
               dict(rows[3], snapshot_id="rebuild"), dict(rows[4], kind="page_header")]
        index.searches["锚"] = bad
        index.links["p0"] = [dict(x, link_type="term_bridge") for x in bad]
        self.assertEqual(gather(index, "锚", {}, [rows[0]], ["p0"]), [])

    def test_real_sql_outline_is_ordered_and_pins_seed_snapshot_after_reimport(self):
        class Encoder:
            def __init__(self, model_dir):
                self.model_sha256, self.tokenizer_sha256 = catalog._bge_hashes(model_dir)

            def encode(self, texts, is_query=False):
                matrix = np.zeros((len(texts), 512), dtype="<f4")
                for i, text in enumerate(texts):
                    matrix[i, hashlib.sha256(text.encode()).digest()[0]] = 1
                return matrix

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.object(catalog, "DenseEncoder", Encoder), \
                patch.object(catalog, "extract_rules", return_value=[]):
            base = Path(tmp.name)
            weights = base / "weights"
            (weights / "onnx").mkdir(parents=True)
            (weights / "onnx/model.onnx").write_bytes(b"mechanism")
            (weights / "tokenizer.json").write_bytes(b"mechanism")
            source = base / "符号.txt"
            source.write_text("第七条 薄片依条纹分匣。\n（一）无纹归左。\n（二）斜纹归右。", encoding="utf8")
            root = base / "index"
            old = catalog.ingest(root, source, "symbol", None, "model", weights)
            cat = catalog.Catalog(root, weights)
            self.addCleanup(cat.close)
            tail = cat.search("斜纹归右", doc_key="symbol")
            seed = next(row for row in tail if "斜纹" in row["text"])
            outline = cat.passage_outline(seed["article_id"])
            self.assertEqual(len(outline), 3)
            self.assertEqual(outline[2]["parent_article_id"], outline[0]["article_id"])
            source.write_text("第七条 统一归中。", encoding="utf8")
            catalog.ingest(root, source, "symbol", None, "model", weights)
            rows = gather(cat, "依条纹分几种？", {}, [seed], [seed["article_id"]])
            self.assertEqual({r["article_id"] for r in rows}, {r["article_id"] for r in outline[:2]})
            self.assertTrue(all(r["snapshot_id"] == old["snapshot_id"] for r in rows))


if __name__ == "__main__":
    unittest.main()
