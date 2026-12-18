import unittest

from v2_pipeline.manual_library.quotes import original_span
from v2_pipeline.manual_library.rules import _ground_rule


class QuoteAlignmentTests(unittest.TestCase):
    def test_only_layout_can_change(self):
        source = '甲可用，乙不  得\n跳过复核。'
        self.assertEqual(original_span('不得跳过复核', source), '不  得\n跳过复核')
        self.assertEqual(original_span('不能跳过复核', source), '')
        self.assertEqual(original_span('甲乙', source), '')
        self.assertEqual(original_span('不跳过', source), '')
        self.assertEqual(original_span('AB', 'A B和A\nB'), '')
        raw = {'quote': '乙不得跳过复核', 'action': '不得跳过', 'uses': [], 'defines': []}
        grounded = _ground_rule(raw, source)
        self.assertIn(grounded['quote'], source)
        self.assertIn(grounded['action'], grounded['quote'])
