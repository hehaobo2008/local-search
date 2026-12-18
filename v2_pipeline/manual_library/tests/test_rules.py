import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from v2_pipeline.eval.local_model import InvalidModelOutput, ModelUnavailable
from v2_pipeline.manual_library.rules import build_links, extract_rules


def row(article, text, *, doc="D", version="1", chapter="C", rules=(), number=""):
    return dict(article_id=article, text=text, doc_key=doc, version_id=version,
                chapter=chapter, rules=list(rules), article_no=number)


def rule(quote, **values):
    return dict(quote=quote, **values)


class RuleProperties(unittest.TestCase):
    def call(self, parsed=None, **fields):
        payload = dict(parsed=parsed, error="", invalid_reason="", meta={})
        payload.update(fields)
        return Mock(generate=Mock(return_value=SimpleNamespace(**payload)))

    def test_all_slots_must_belong_to_the_same_exact_quote(self):
        quoted = "α maps to Blue Label"
        whole = quoted + ". β remains separate."
        client = self.call({"rules": [
            rule(quoted, scope="β", condition=15, target="blue label", action="maps",
                 defines=["Blue Label", "absent", "Blue Label", 7], uses="α"),
            rule("no such quote", action="maps"), rule(quoted, uses=[None]), None,
        ]})
        self.assertEqual(extract_rules(whole, client), [{
            "quote": quoted, "scope": "", "condition": "", "action": "maps", "target": "",
            "defines": ["Blue Label"], "uses": [],
        }])
        self.assertEqual(client.generate.call_count, 1)
        self.assertIn("format_schema", client.generate.call_args.kwargs)

    def test_ambiguous_term_role_is_not_promoted_to_a_link(self):
        client = self.call({"rules": [rule("α AB", scope="α", action="α", defines=["AB"], uses=["AB"])]})
        result = extract_rules("α AB", client)
        self.assertEqual((result[0]["defines"], result[0]["uses"]), ([], []))
        self.assertEqual(client.generate.call_count, 1)

    def test_secondary_model_check_requires_a_literal_and_the_applicable_role(self):
        text = "K27 x Ω"
        def answers(subject, role):
            client = Mock()
            client.generate.side_effect = [
                self.call({"rules": [rule(text, action="x")]}).generate.return_value,
                self.call({"subject": subject}).generate.return_value,
                self.call({"role": role}).generate.return_value,
            ]
            return extract_rules(text, client)[0]["uses"]
        self.assertEqual(answers("K27", "适用类别"), ["K27"])
        self.assertEqual(answers("K27", "时间"), [])
        self.assertEqual(answers("other", "适用类别"), [])

    def test_empty_result_and_model_failures_are_distinct(self):
        self.assertEqual(extract_rules("ABC", self.call({"rules": []})), [])
        with self.assertRaises(ModelUnavailable):
            extract_rules("ABC", self.call(error="offline"))
        for call in (self.call({}), self.call(invalid_reason="invalid_json"),
                     self.call({"rules": []}, meta={"done_reason": "length"})):
            with self.assertRaises(InvalidModelOutput):
                extract_rules("ABC", call)

    def test_reference_and_adjacency_respect_boundaries(self):
        rows = [
            row("one", "第一条 见第０２条。参见《外册》第三条。", number="第一条"),
            row("two", "第二条 A", number="第2条"), row("three", "第三条 B", chapter="D"),
            row("diff", "第二条 C", version="0"), row("other", "第三条 D", doc="E"),
        ]
        self.assertEqual(build_links(rows), [
            ("one", "two", "neighbor", "", 0), ("one", "two", "reference", "", 0),
            ("two", "one", "neighbor", "", 0),
        ])
        duplicate = rows + [row("dup", "第二条 Z", chapter="F")]
        self.assertFalse(any(link[2] == "reference" for link in build_links(duplicate)))

    def test_reference_to_an_article_item_targets_the_exact_printed_subitem(self):
        head = {**row("head", "第三条 下列情况可以登记：", number="第三条"),
                "kind": "passage", "article_token": "第3条"}
        first = {**head, "article_id": "first", "text": "（一）登记实物。"}
        fifth = {**head, "article_id": "fifth", "text": "（五）登记电子记录。"}
        reference = row("from", "第八条 除本办法第０３条第5项的情形外，应登记。", number="第八条")
        plain = row("plain", "第九条 依照第三条执行。", number="第九条")
        entries = [head, first, fifth, reference, plain]
        refs = lambda rows: {(a, b) for a, b, kind, _, _ in build_links(rows) if kind == "reference"}
        self.assertEqual(refs(entries + [{**fifth, "article_id": "old", "version_id": "0"}]),
                         {("from", "fifth"), ("plain", "head")})
        self.assertEqual(refs([r for r in entries if r != fifth]), {("plain", "head")})
        self.assertEqual(refs(entries + [{**fifth, "article_id": "duplicate"}]), {("plain", "head")})
        self.assertEqual(refs([*entries[:-1], {**plain, "text": "第九条 按照《外册》第三条第五项办理。"}]),
                         {("from", "fifth")})

    def test_enumerated_references_continue_across_paragraph_and_item_labels(self):
        a = row("head-a", "第十七条 承办人核验材料。")
        b = row("head-b", "第十八条 发送凭证。")
        head = {**row("head-c", "第十九条 以下动作应完成：", number="第十九条"),
                "kind": "passage", "article_token": "第19条"}
        item = {**head, "article_id": "item-b", "text": "（二）在凭证上登记状态。"}
        cited = row("from", "第二十条 按本规定第十七条第２款第１项、第十八条及第十九条第二项办理。")
        unrelated = row("mention", "第二十一条 统计中提到第十七条第一款、第十八条以及第十九条。")
        foreign = row("foreign", "第二十二条 按《其他手册》第十七条第一款、第十八条办理。")
        entries = [a, b, head, item, cited, unrelated, foreign, {**b, "article_id": "previous-b", "version_id": "0"}]
        refs = {(a, b) for a, b, relationship, _, _ in build_links(entries) if relationship == "reference"}
        self.assertEqual(refs, {("from", "head-a"), ("from", "head-b"), ("from", "item-b")})

    def test_bridge_needs_grounded_unique_definition_and_exact_use(self):
        name = "Blue Label"
        source = row("s", "α " + name, rules=[rule("α " + name, scope="α", defines=[name])])
        target = row("t", name + " Ω", rules=[rule(name + " Ω", scope=name, uses=[name])])
        conflict = row("c", "β " + name, rules=[rule("β " + name, scope="β", uses=[name])])
        bridge = lambda rows: [link for link in build_links(rows) if link[2] == "term_bridge"]
        self.assertEqual(bridge([source, target, conflict]), [("s", "t", "term_bridge", name, 3)])
        self.assertEqual(bridge([source, {**target, "version_id": "2"}]), [])
        self.assertEqual(bridge([source, {**target, "doc_key": "E"}]), [])
        self.assertEqual(bridge([source, {**target, "text": "different"}]), [])
        self.assertEqual(bridge([source, target, {**source, "article_id": "duplicate"}]), [])
        self.assertEqual(bridge([source, target] + [row(str(i), "γ " + name) for i in range(4)]), [])

    def test_bridge_uses_the_same_han_term_across_source_line_wraps(self):
        first = "该类型称为边缘\n接点"
        next_page = "边缘接点由巡检岗复核"
        definition = row("first", first, rules=[rule(first, defines=["边缘\n接点"])])
        use = row("use", next_page, rules=[rule(next_page, scope="边缘接点", uses=["边缘接点"])])
        layout_variants = [row("p", "边缘\r\n接点"), row("h", "边缘　\n　接点")]
        bridge = lambda rows: [link for link in build_links(rows) if link[2] == "term_bridge"]
        self.assertEqual(bridge([definition, use, *layout_variants]), [
            ("first", "use", "term_bridge", "边缘接点", 4),
        ])
        self.assertEqual(bridge([definition, use, *layout_variants, row("p2", "边缘\n接点"),
                                 row("p3", "边缘接点")]), [])
        self.assertEqual(bridge([definition, {**use, "version_id": "2"}]), [])
        for separator in ("\n\n", " "):
            text = first.replace("\n", separator)
            conflicting = row("first", text, rules=[rule(text, defines=["边缘" + separator + "接点"])])
            self.assertEqual(bridge([conflicting, use]), [])
        self.assertEqual(bridge([row("en", "Type Blue\nLabel", rules=[rule("Type Blue\nLabel", defines=["Blue\nLabel"])]),
                                 row("en2", "Blue Label", rules=[rule("Blue Label", uses=["Blue Label"])])]), [])

    def test_compact_reference_resolves_a_unique_printed_rule_only_in_the_same_version(self):
        local = {**row("head", "– B 12 c ) 管理员核准。", number="B12c", chapter="一"), "kind": "passage"}
        source = {**row("from", "3s1) 根据规则B12c审批。另见《外册》条款3s2。", number="3s1", chapter="二"),
                  "kind": "passage"}
        continuation = {**local, "article_id": "more", "text": "收存核准文件。"}
        other_version = {**local, "article_id": "previous", "version_id": "0"}
        external = {**row("external", "3s2) 外部申请。", number="3s2", chapter="三"), "kind": "passage"}
        rows = [local, continuation, other_version, source, external]
        links = lambda items: [(a, b) for a, b, kind, _, _ in build_links(items) if kind == "reference"]
        self.assertEqual(links(rows), [("from", "head")])
        self.assertEqual(links([*rows, {**local, "article_id": "duplicate"}]), [])


if __name__ == "__main__":
    unittest.main()
