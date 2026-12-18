"""Build bounded retrieval hints by selecting literal token spans from the question alone."""
from __future__ import annotations

import json

import jieba

from ..eval.local_model import InvalidModelOutput, ModelUnavailable


_MAX_CONDITIONS = 4
_MAX_QUERIES = 6
_PROMPT = (
    '从问题中的连续词片选择最小有意义范围，返回起止词号。subject 只选对象名称；'
    'conditions 只选已经给定并将影响适用范围的独立特征值（并列拆开），不选动作、语气词或问号；'
    'target 只选被问的字段名称。没有额外条件则 []。'
)
_INTERROGATIVES = {'什么', '哪', '哪个', '哪些', '谁', '怎么', '怎样', '如何', '多少', '是否', '能否'}
_UNBOUND_OPERATORS = {'不', '非', '无', '未', '不含', '不包括', '不超过', '不少于', '不低于', '不高于',
                      '小于', '大于', '等于', '超过', '低于', '高于', '少于', '至少', '至多'}


def _object(fields):
    return {'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}


def _span(value, tokens, question):
    if not isinstance(value, dict):
        return ''
    first, last = value.get('first'), value.get('last')
    if type(first) is not int or type(last) is not int or not 1 <= first <= last <= len(tokens):
        return ''
    text = question[tokens[first - 1][1]:tokens[last - 1][2]].strip()
    return text if any(c.isalnum() for c in text) and text not in _INTERROGATIVES else ''


def _condition(value, tokens, question):
    text = _span(value, tokens, question)
    if not text:
        return ''
    start = tokens[value['first'] - 1][1]
    prefix = question[:start].rstrip()
    # Selecting only the operand must not turn "不含 K3" into "K3".
    operators = [op for op in _UNBOUND_OPERATORS if prefix.endswith(op)]
    if operators:
        start = len(prefix) - max(map(len, operators))
        text = question[start:tokens[value['last'] - 1][2]].strip()
    return text


def plan_question(client, question: str) -> dict:
    """Return question fragments and search strings. Their roles are suggestions, not evidence."""
    question = question.strip()
    fallback = {'facts': [], 'needs': [question] if question else [], 'queries': [question] if question else []}
    if not question or len(question) > 512:
        return fallback
    tokens = list(jieba.tokenize(question))
    if not tokens:
        return fallback
    indices = {'type': 'integer', 'enum': list(range(1, len(tokens) + 1))}
    span = _object({'first': indices, 'last': indices})
    schema = _object({'subject': span, 'conditions': {'type': 'array', 'items': span},
                      'target': span})
    payload = {'问题': question, '词片': {i: t[0] for i, t in enumerate(tokens, 1)}}
    try:
        call = client.generate(_PROMPT + '\n' + json.dumps(payload, ensure_ascii=False),
                               format_schema=schema, max_tokens=180, temperature=0)
    except (InvalidModelOutput, ModelUnavailable):
        return fallback
    if (call.error or call.invalid_reason or (call.meta or {}).get('done_reason') == 'length'
            or not isinstance(call.parsed, dict)):
        return fallback
    raw = call.parsed
    target = _span(raw.get('target'), tokens, question)
    raw_conditions = raw.get('conditions')
    if not target or not isinstance(raw_conditions, list) or len(raw_conditions) > _MAX_CONDITIONS:
        return fallback
    subject = _span(raw.get('subject'), tokens, question)
    conditions = [_condition(v, tokens, question) for v in raw_conditions]
    if any(not value or value == target or value in _UNBOUND_OPERATORS for value in conditions):
        return fallback
    conditions = list(dict.fromkeys(conditions))
    facts = list(dict.fromkeys(x for x in [subject, *conditions] if x and x != target))
    queries = [*conditions, ' '.join(conditions), ' '.join(x for x in [subject, target] if x)]
    if not conditions:
        queries.append(subject)
    queries = list(dict.fromkeys(s for s in queries if s))
    return {'facts': facts, 'needs': [target], 'queries': queries[:_MAX_QUERIES] or [question]}
