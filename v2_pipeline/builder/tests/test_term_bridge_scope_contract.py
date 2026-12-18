import json
import unittest

from v2_pipeline.builder.clause_link_builder import build_term_bridge_links
from v2_pipeline.builder.corpus_assets import ArticleRecord
from v2_pipeline.builder.corpus_verifier import audit_term_bridge_links


def article(rowid, doc_id, chapter, number, text, defined_terms=None, version="v1", scope_tag=""):
    return ArticleRecord(
        rowid=rowid,
        article_id=f"{doc_id}_art{number:03d}",
        doc_id=doc_id,
        doc_title="测试规程",
        version_id=version,
        article_no=f"第{number}条",
        chapter=chapter,
        text=text,
        source_url="",
        sha256="",
        article_number=number,
        chapter_id=chapter,
        defined_terms=defined_terms or [],
        scope_tag=scope_tag,
    )


def clause_row(doc_id, version_id, scope_tag, defined_terms):
    return {
        "doc_id": doc_id,
        "version_id": version_id,
        "scope_tag": scope_tag,
        "defined_terms_json": json.dumps(defined_terms, ensure_ascii=False),
    }


class TermBridgeBuildScopeTest(unittest.TestCase):
    def test_legal_edge_requires_source_term_and_target_scope(self):
        articles = [
            article(1, "d1", "ch1", 1, "第一条 本规程所称试块是指混凝土试块。", ["试块"]),
            article(2, "d1", "ch1", 2, "第二条 试块应当标识。", scope_tag=" 试块 "),
            article(3, "d1", "ch1", 3, "第三条 试块应当养护。", scope_tag="试块养护"),
        ]
        links = build_term_bridge_links(articles, min_df=2, max_df=5)
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]["from_id"], "d1_art001")
        self.assertEqual(links[0]["to_id"], "d1_art002")
        self.assertEqual(links[0]["bridge_term"], "试块")
        self.assertEqual(links[0]["df_count"], 3)

    def test_body_only_occurrence_is_not_a_target_scope(self):
        articles = [
            article(1, "d1", "ch1", 1, "第一条 本规程所称试块是指混凝土试块。", ["试块"]),
            article(2, "d1", "ch1", 2, "第二条 试块应当标识。", scope_tag="同版适用范围"),
            article(3, "d1", "ch1", 3, "第三条 试块应当养护。", scope_tag="混凝土试块"),
        ]
        self.assertEqual(build_term_bridge_links(articles, min_df=2, max_df=5), [])

    def test_same_document_different_version_is_blocked(self):
        articles = [
            article(1, "d1", "ch1", 1, "第一条 本规程所称试块是指混凝土试块。", ["试块"], version="v1"),
            article(2, "d1", "ch1", 2, "第二条 试块应当标识。", version="v2", scope_tag="试块"),
            article(3, "d2", "ch1", 1, "第一条 试块应当养护。", version="v1", scope_tag="试块"),
        ]
        links = build_term_bridge_links(articles, min_df=2, max_df=5)
        self.assertEqual([(item["from_id"], item["to_id"]) for item in links], [("d1_art001", "d2_art001")])

    def test_df_bounds_are_still_applied(self):
        articles = [
            article(1, "d1", "ch1", 1, "第一条 本规程所称试块是指混凝土试块。", ["试块"]),
            article(2, "d2", "ch1", 1, "第一条 试块应当标识。", scope_tag="试块"),
        ]
        self.assertEqual(build_term_bridge_links(articles, min_df=3, max_df=5), [])
        self.assertEqual(len(build_term_bridge_links(articles, min_df=2, max_df=2)), 1)


class TermBridgeAuditScopeTest(unittest.TestCase):
    def setUp(self):
        self.text_by_id = {
            "d1_art001": "第一条 本规程所称试块是指混凝土试块。",
            "d1_art002": "第二条 试块应当标识。",
            "d1_art003": "第三条 试块应当养护。",
            "d1_art004": "第四条 试块应当留样。",
        }
        self.article_by_id = {
            "d1_art001": clause_row("d1", "v1", "", ["试块"]),
            "d1_art002": clause_row("d1", "v1", " 试块 ", []),
            "d1_art003": clause_row("d2", "v1", "同版适用范围", []),
            "d1_art004": clause_row("d1", "v2", "试块", []),
        }

    def audit(self, link):
        return audit_term_bridge_links([link], self.article_by_id, self.text_by_id, 2, 5)

    def test_legal_edge_passes_all_checks(self):
        audit = self.audit({"from_id": "d1_art001", "to_id": "d1_art002",
                            "bridge_term": "试块", "df_count": 4})
        self.assertEqual(audit["source_term"], [])
        self.assertEqual(audit["target_scope"], [])
        self.assertEqual(audit["same_doc_version"], [])
        self.assertEqual(audit["df_exact"], [])

    def test_legacy_edge_without_target_scope_is_rejected(self):
        audit = self.audit({"from_id": "d1_art001", "to_id": "d1_art003",
                            "bridge_term": "试块", "df_count": 2})
        self.assertEqual(audit["target_scope"],
                         [("d1_art001", "d1_art003", "试块", "同版适用范围")])

    def test_source_defined_term_mismatch_is_rejected(self):
        self.article_by_id["d1_art001"] = clause_row("d1", "v1", "", ["车票"])
        audit = self.audit({"from_id": "d1_art001", "to_id": "d1_art002",
                            "bridge_term": "试块", "df_count": 2})
        self.assertEqual(audit["source_term"], [("d1_art001", "d1_art002", "试块")])

    def test_same_document_different_version_is_rejected(self):
        audit = self.audit({"from_id": "d1_art001", "to_id": "d1_art004",
                            "bridge_term": "试块", "df_count": 2})
        self.assertEqual(audit["same_doc_version"], [("d1_art001", "d1_art004", "v1", "v2")])

    def test_df_mismatch_is_rejected(self):
        audit = self.audit({"from_id": "d1_art001", "to_id": "d1_art002",
                            "bridge_term": "试块", "df_count": 2})
        self.assertEqual(audit["df_exact"], [("d1_art001", "d1_art002", 2, 4)])


if __name__ == "__main__":
    unittest.main()