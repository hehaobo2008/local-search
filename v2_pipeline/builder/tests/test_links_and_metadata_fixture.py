import unittest

from v2_pipeline.builder.clause_link_builder import (build_neighbor_links, build_reference_links,
                                                     build_term_bridge_links)
from v2_pipeline.builder.clause_metadata_extractor import (HeuristicMetadataExtractor,
                                                           parse_model_json)
from v2_pipeline.builder.corpus_assets import ArticleRecord


def article(rowid, doc_id, chapter, number, label, text, defined_terms=None, version="v1", scope_tag=""):
    return ArticleRecord(
        rowid=rowid,
        article_id=f"{doc_id}_art{number:03d}",
        doc_id=doc_id,
        doc_title="测试规程",
        version_id=version,
        article_no=label,
        chapter=chapter,
        text=text,
        source_url="",
        sha256="",
        article_number=number,
        chapter_id=chapter,
        defined_terms=defined_terms or [],
        scope_tag=scope_tag,
    )


class LinkBuilderTest(unittest.TestCase):
    def setUp(self):
        self.articles = [
            article(1, "d1", "ch1", 1, "第一条", "第一条 依照第二条执行，试块应当留样。", ["试块"]),
            article(2, "d1", "ch1", 2, "第二条", "第二条 试块应当标识。"),
            article(3, "d1", "ch2", 3, "第三条", "第三条 试块应当养护。"),
        ]

    def test_neighbor_is_limited_to_same_chapter(self):
        links = build_neighbor_links(self.articles)
        pairs = {(item["from_id"], item["to_id"]) for item in links}
        self.assertIn(("d1_art001", "d1_art002"), pairs)
        self.assertIn(("d1_art002", "d1_art001"), pairs)
        self.assertNotIn(("d1_art002", "d1_art003"), pairs)
        self.assertNotIn(("d1_art001", "d1_art003"), pairs)

    def test_explicit_reference_is_recorded(self):
        links = build_reference_links(self.articles)
        self.assertIn(("d1_art001", "d1_art002", "reference"),
                      {(item["from_id"], item["to_id"], item["link_type"]) for item in links})

    def test_self_reference_is_not_recorded(self):
        links = build_reference_links([self.articles[1]])
        self.assertEqual(links, [])

    def test_term_bridge_uses_low_df_exact_term(self):
        articles = [
            article(1, "d1", "ch1", 1, "第一条", "第一条 本规程所称试块是指混凝土试块。", ["试块"]),
            article(2, "d1", "ch1", 2, "第二条", "第二条 试块应当标识。", scope_tag=" 试块 "),
            article(3, "d1", "ch1", 3, "第三条", "第三条 试块应当养护。", scope_tag="试块养护"),
        ]
        links = build_term_bridge_links(articles, min_df=2, max_df=5)
        bridges = [item for item in links if item["link_type"] == "term_bridge"]
        self.assertEqual(len(bridges), 1)
        self.assertEqual(bridges[0]["from_id"], "d1_art001")
        self.assertEqual(bridges[0]["to_id"], "d1_art002")
        self.assertEqual(bridges[0]["bridge_term"], "试块")
        self.assertEqual(bridges[0]["df_count"], 3)


class HeuristicMetadataTest(unittest.TestCase):
    def test_scope_defined_terms_and_actions(self):
        text = ("第五条  本规程适用于中华人民共和国境内的铁路旅客运输。"
                "本规程所称旅客是指持有效车票乘车的人员。"
                "铁路运输企业应当制定旅客运输相关办法，并公布实施。")
        result = HeuristicMetadataExtractor().extract(text)
        self.assertEqual(result.scope_tag, "中华人民共和国境内的铁路旅客运输")
        self.assertIn("旅客", result.defined_terms)
        self.assertIn("应当制定旅客运输相关办法", result.actions)

    def test_model_json_parser_rejects_non_array_fields(self):
        with self.assertRaises(ValueError):
            parse_model_json('{"scope_tag": "", "defined_terms": "x", "actions": []}')


if __name__ == "__main__":
    unittest.main()