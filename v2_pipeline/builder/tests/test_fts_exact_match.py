import sqlite3
import unittest

from v2_pipeline.builder.fts_query import build_match_expression
from v2_pipeline.builder.token_flow import tokenize_to_fts_column


def make_database(rows):
    connection = sqlite3.connect(":memory:")
    connection.execute(
        "CREATE VIRTUAL TABLE clauses_fts USING fts5(article_id UNINDEXED, tokens, "
        "tokenize = \"unicode61 tokenchars '.-'\")")
    for rowid, article_id, text in rows:
        connection.execute("INSERT INTO clauses_fts(rowid, article_id, tokens) VALUES (?,?,?)",
                           (rowid, article_id, tokenize_to_fts_column(text)))
    connection.commit()
    return connection


class FtsExactMatchTest(unittest.TestCase):
    def setUp(self):
        self.rows = [
            (1, "A", "第十六条 车辆应当定期检查。"),
            (2, "B", "第１６条 车辆应当定期检查。"),
            (3, "C", "第16条 车辆应当定期检查。"),
            (4, "D", "限值为3.5。"),
            (5, "E", "限值为3.05。"),
            (6, "F", "限值为3.5.2。"),
        ]
        self.connection = make_database(self.rows)

    def tearDown(self):
        self.connection.close()

    def matching_ids(self, term):
        expression = build_match_expression([term])
        rows = self.connection.execute(
            "SELECT article_id FROM clauses_fts WHERE tokens MATCH ? ORDER BY rowid", (expression,)).fetchall()
        return [row[0] for row in rows]

    def test_article_number_variants_hit_same_token(self):
        self.assertEqual(self.matching_ids("第16条"), ["A", "B", "C"])

    def test_decimal_levels_do_not_cross_match(self):
        self.assertEqual(self.matching_ids("3.5"), ["D"])
        self.assertEqual(self.matching_ids("3.05"), ["E"])
        self.assertEqual(self.matching_ids("3.5.2"), ["F"])

    def test_article_number_without_normalization_does_not_leak(self):
        self.assertEqual(self.matching_ids("第6条"), [])

    def test_parameter_binding_not_string_interpolation(self):
        expression = build_match_expression(["3.5"])
        rows = self.connection.execute(
            "SELECT article_id FROM clauses_fts WHERE tokens MATCH ?", (expression,)).fetchall()
        self.assertEqual([row[0] for row in rows], ["D"])


if __name__ == "__main__":
    unittest.main()