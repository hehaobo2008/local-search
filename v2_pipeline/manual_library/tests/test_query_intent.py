import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from v2_pipeline.eval.local_model import ModelUnavailable
from v2_pipeline.manual_library.query_intent import plan_question


def response(data, truncated=False):
    return SimpleNamespace(parsed=data, error='', invalid_reason='', meta={'done_reason': 'length' if truncated else 'stop'})


def selections(question, obj, conditions, target):
    def choose(prompt, **opts):
        body = json.loads(prompt.split('\n', 1)[1])
        assert body['问题'] == question
        menu = body['词片']
        def find(text):
            for first in range(1, len(menu) + 1):
                joined = ''
                for last in range(first, len(menu) + 1):
                    joined += menu[str(last)]
                    if joined == text:
                        return {'first': first, 'last': last}
                    if len(joined) >= len(text):
                        break
            raise AssertionError('test input must span full tokens')
        return response({'subject': find(obj), 'conditions': [find(v) for v in conditions], 'target': find(target)})
    return Mock(generate=Mock(side_effect=choose))


class QuestionIntentTests(unittest.TestCase):
    def test_conditional_slices_and_searches_are_literal(self):
        q = 'A0 低于 17 且不含 K3 时 Q5 怎么取？'
        c = selections(q, 'A0', ['低于 17', '不含 K3'], 'Q5')
        r = plan_question(c, q)
        self.assertEqual(r['facts'], ['A0', '低于 17', '不含 K3'])
        self.assertEqual(r['needs'], ['Q5'])
        self.assertIn('不含 K3', r['queries'])
        self.assertIn('低于 17 不含 K3', r['queries'])
        self.assertIn('A0 Q5', r['queries'])
        self.assertLessEqual(len(r['queries']), 6)
        self.assertEqual(c.generate.call_count, 1)

    def test_no_added_qualifier(self):
        q = 'A0 的 Q5 是多少？'
        r = plan_question(selections(q,'A0',[],'Q5'), q)
        self.assertEqual(r['facts'], ['A0'])
        self.assertEqual(r['needs'], ['Q5'])

    def test_operand_alone_keeps_adjacent_negation_and_comparison(self):
        q = 'A0 低于 17 且不含 K3 时 Q5 怎么取？'
        r = plan_question(selections(q, 'A0', ['17', 'K3'], 'Q5'), q)
        self.assertEqual(r['facts'], ['A0', '低于 17', '不含 K3'])
        broken = plan_question(selections(q, 'A0', ['不含'], 'Q5'), q)
        self.assertEqual(broken['needs'], [q])

    def test_unusable_plans_keep_the_original_question(self):
        q, span = '需要哪项？', {'first': 1, 'last': 1}
        fallback = {'facts': [], 'needs': [q], 'queries': [q]}
        for call in [response({'subject':span,'conditions':[],'target':{'first':99,'last':100}}),
                     response({'subject':span,'conditions':[{'first':False,'last':1}],'target':span}),
                     response({}, truncated=True), response(None)]:
            self.assertEqual(plan_question(Mock(generate=Mock(return_value=call)), q), fallback)
        self.assertEqual(plan_question(Mock(generate=Mock(side_effect=ModelUnavailable())),q), fallback)
        c = Mock()
        self.assertEqual(plan_question(c,'  '), {'facts': [], 'needs': [], 'queries': []})
        c.generate.assert_not_called()

    def test_question_mark_alone_is_not_the_requested_field(self):
        q = 'A0 Q5？'
        self.assertEqual(plan_question(selections(q,'A0',[],'？'), q)['needs'], [q])
