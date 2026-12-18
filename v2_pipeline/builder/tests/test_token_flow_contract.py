import unittest

from v2_pipeline.builder.fts_query import (build_match_expression, canonical_article_label,
                                           extract_article_references, strip_leading_article_label)
from v2_pipeline.builder.token_flow import (canonical_article_token, chinese_number_body_to_ascii,
                                            extract_protected_tokens, normalize_unicode_digits,
                                            tokenize, tokenize_base)


class TokenFlowContractTest(unittest.TestCase):
    def test_base_ascii_cjk_unigram_bigram(self):
        self.assertEqual(tokenize_base("铁路旅客3.5 ABC"),
                         ["铁", "路", "铁路", "旅", "路旅", "客", "旅客", "3", "5", "abc"])
        self.assertEqual(tokenize_base("铁路旅客3.5ABC"),
                         ["铁", "路", "铁路", "旅", "路旅", "客", "旅客", "3", "5abc"])
        self.assertEqual(tokenize_base("A1B2"), ["a1b2"])
        self.assertNotIn("铁路", tokenize_base("铁3路"))

    def test_article_number_normalization(self):
        cases = {
            "第十六条": "第16条",
            "第１６条": "第16条",
            "第16条": "第16条",
            "第一六条": "第16条",
            "第０１６条": "第16条",
            "第一百零八条": "第108条",
            "第二十三条": "第23条",
            "第十条": "第10条",
            "第000条": "第0条",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(extract_protected_tokens(source), [expected])

    def test_decimal_levels_keep_every_digit(self):
        self.assertEqual(extract_protected_tokens("3.5"), ["3.5"])
        self.assertEqual(extract_protected_tokens("3.05"), ["3.05"])
        self.assertEqual(extract_protected_tokens("3.5.2"), ["3.5.2"])
        tokens = tokenize("按3.5、3.05、3.5.2执行")
        self.assertEqual(tokens[-3:], ["3.5", "3.05", "3.5.2"])

    def test_unicode_decimal_digits_are_mapped_for_protected_tokens(self):
        self.assertEqual(normalize_unicode_digits("第１６条 3.０5"), "第16条 3.05")
        self.assertEqual(extract_protected_tokens("第１２章"), ["第12章"])
        self.assertEqual(extract_protected_tokens("第٣条"), ["第3条"])

    def test_protected_tokens_follow_source_order(self):
        tokens = tokenize("第一条见3.5，又见第二百条")
        self.assertEqual(tokens[-3:], ["第1条", "3.5", "第200条"])

    def test_base_tokens_precede_protected_tokens(self):
        tokens = tokenize("3.5")
        self.assertEqual(tokens, ["3", "5", "3.5"])


class ChineseNumberTest(unittest.TestCase):
    def test_positional_and_digit_concatenation(self):
        cases = {
            "十六": "16",
            "一六": "16",
            "零一六": "16",
            "十": "10",
            "二十三": "23",
            "一百零八": "108",
            "一百一十": "110",
            "一百十六": "116",
            "二百五": "205",
            "016": "16",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(chinese_number_body_to_ascii(source), expected)

    def test_article_label_canonicalization(self):
        self.assertEqual(canonical_article_label("第十六条"), "第16条")
        self.assertEqual(canonical_article_label("第１６条\u3000"), "第16条")


class FtsQueryTest(unittest.TestCase):
    def test_parameter_phrases_are_quoted(self):
        self.assertEqual(build_match_expression(["第16条", "3.5"]), '"第16条" "3.5"')
        self.assertEqual(build_match_expression(['a"b']), '"a""b"')

    def test_reference_extraction_ignores_leading_label(self):
        text = "第十六条  依照本规定第十七条、第１８条执行。"
        body = strip_leading_article_label(text)
        self.assertEqual(extract_article_references(body), ["第17条", "第18条"])

    def test_range_reference_keeps_both_endpoints(self):
        refs = extract_article_references("违反第十条至第十二条的，依照第二十条处理。")
        self.assertEqual(refs, ["第10条", "第12条", "第20条"])


if __name__ == "__main__":
    unittest.main()