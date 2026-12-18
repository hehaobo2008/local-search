"""隐性多跳候选资格回归：用合成小图验证新规则，不依赖真实库、不产出正式集。

term_bridge 严格等值三元组：源 defined_terms 某项 = bridge_term = 目标 scope_tag；
源 scope_tag 允许不同（定级条文范围常为目标等级的上位对象）；目标 scope 必须已验证。
覆盖点：
  * 任意方向存在显式 reference 边一律排除（含“term_bridge + 反向 reference”混合情形）；
  * 同一 doc_id 但 version_id 不同排除；
  * 源 scope 不同但确实定义目标 scope 的合法链必须保留；
  * 目标 scope 占位/未验证、源未定义该术语、目标 scope≠bridge 均排除；
  * curated_semantic 按已验证适用范围（两端 scope 具体且严格等值）处理。
"""

import json
import unittest

from v2_pipeline.eval.formal_chains import build_chain_candidates

SCOPE_PLACEHOLDER = "同版适用范围"


def _clause(article_id, doc_id, version_id="v1", chapter="ch1", article_no="第一条",
            text="本条规定的具体要求。", scope_tag=SCOPE_PLACEHOLDER,
            defined_terms=None, split="eval"):
    return {
        "article_id": article_id,
        "doc_id": doc_id,
        "version_id": version_id,
        "chapter": chapter,
        "chapter_key": "%s|%s" % (doc_id, chapter),
        "article_no": article_no,
        "text": text,
        "scope_tag": scope_tag,
        "defined_terms_json": json.dumps(list(defined_terms or []), ensure_ascii=False),
        "split": split,
    }


def _link(from_id, to_id, link_type, bridge_term="", df_count=2, link_id=0):
    return {
        "id": link_id,
        "from_id": from_id,
        "to_id": to_id,
        "link_type": link_type,
        "bridge_term": bridge_term,
        "df_count": df_count,
    }


class FakeBundle:
    def __init__(self, clauses, links):
        self._clauses = {clause["article_id"]: clause for clause in clauses}
        self.links = links
        self.identity = {"identity_sha256": "synthetic-identity"}
        self._split = {clause["article_id"]: clause.get("split", "eval") for clause in clauses}

    def clause(self, article_id):
        return self._clauses[article_id]

    def ids_by_split(self, split):
        return [aid for aid, value in self._split.items() if value == split]

    def documents(self):
        docs = {}
        for clause in self._clauses.values():
            entry = docs.setdefault(
                clause["doc_id"],
                {
                    "doc_id": clause["doc_id"],
                    "doc_title": clause["doc_id"],
                    "version_id": clause["version_id"],
                    "split": clause.get("split", "eval"),
                    "article_count": 0,
                    "chapters": set(),
                },
            )
            entry["article_count"] += 1
            entry["chapters"].add(clause["chapter"])
        return list(docs.values())


def _multihop_pairs(candidates):
    pairs = []
    for chain in candidates["chains"]:
        if chain["category"] == "implicit_multihop":
            pairs.append(tuple(sorted(chain["required_ids"])))
    return sorted(pairs)


def _rejected(candidates, reason):
    return candidates["multihop_diagnostics"]["rejected_by_reason"].get(reason, 0)


class ImplicitMultihopEligibilityTest(unittest.TestCase):
    def test_explicit_reference_forward_direction_is_excluded(self):
        bundle = FakeBundle(
            [
                _clause("a", "docA", chapter="ch1"),
                _clause("b", "docA", chapter="ch2"),
            ],
            [_link("a", "b", "reference", link_id=1)],
        )
        candidates = build_chain_candidates(bundle)
        self.assertEqual(_multihop_pairs(candidates), [])
        self.assertGreaterEqual(_rejected(candidates, "explicit_reference_either_direction"), 1)

    def test_explicit_reference_reverse_direction_is_excluded(self):
        bundle = FakeBundle(
            [
                _clause("a", "docA", chapter="ch1"),
                _clause("b", "docA", chapter="ch2"),
            ],
            [_link("b", "a", "reference", link_id=1)],
        )
        candidates = build_chain_candidates(bundle)
        self.assertEqual(_multihop_pairs(candidates), [])
        self.assertGreaterEqual(_rejected(candidates, "explicit_reference_either_direction"), 1)

    def test_term_bridge_with_reverse_reference_is_excluded(self):
        bundle = FakeBundle(
            [
                _clause("a", "docA", chapter="ch1", scope_tag="铁路旅客运输",
                        defined_terms=["席位"]),
                _clause("b", "docA", chapter="ch2", scope_tag="席位"),
            ],
            [
                _link("a", "b", "term_bridge", bridge_term="席位", link_id=1),
                _link("b", "a", "reference", link_id=2),
            ],
        )
        candidates = build_chain_candidates(bundle)
        self.assertEqual(_multihop_pairs(candidates), [])
        self.assertGreaterEqual(_rejected(candidates, "explicit_reference_either_direction"), 1)

    def test_same_doc_different_version_is_excluded(self):
        bundle = FakeBundle(
            [
                _clause("a", "docA", version_id="v1", chapter="ch1",
                        scope_tag="铁路旅客运输", defined_terms=["席位"]),
                _clause("b", "docA", version_id="v2", chapter="ch2", scope_tag="席位"),
            ],
            [_link("a", "b", "term_bridge", bridge_term="席位", link_id=1)],
        )
        candidates = build_chain_candidates(bundle)
        self.assertEqual(_multihop_pairs(candidates), [])
        self.assertGreaterEqual(_rejected(candidates, "same_doc_different_version"), 1)

    def test_source_scope_differs_but_defines_target_scope_is_kept(self):
        # 关键回归：源 scope（上位对象“铁路旅客运输”）≠ 目标 scope（“高速铁路旅客运输”），
        # 但源 defined_terms 定义了该术语，且边 bridge_term == 目标 scope_tag。
        a = _clause("a", "docA", version_id="v1", chapter="ch1",
                    scope_tag="铁路旅客运输", defined_terms=["高速铁路旅客运输"])
        b = _clause("b", "docB", version_id="v9", chapter="ch1",
                    scope_tag="高速铁路旅客运输")
        self.assertNotEqual(a["scope_tag"], b["scope_tag"])
        bundle = FakeBundle(
            [a, b],
            [_link("a", "b", "term_bridge", bridge_term="高速铁路旅客运输", link_id=1)],
        )
        candidates = build_chain_candidates(bundle)
        self.assertEqual(_multihop_pairs(candidates), [("a", "b")])
        chain = next(c for c in candidates["chains"] if c["category"] == "implicit_multihop")
        self.assertEqual(chain["provenance"]["type"], "term_bridge")
        self.assertEqual(chain["provenance"]["bridge_term"], "高速铁路旅客运输")
        self.assertEqual(chain["required_ids"], ["a", "b"])

    def test_same_doc_same_version_term_bridge_is_kept(self):
        bundle = FakeBundle(
            [
                _clause("a", "docA", version_id="v1", chapter="ch1",
                        scope_tag="铁路旅客运输", defined_terms=["席位"]),
                _clause("b", "docA", version_id="v1", chapter="ch2", scope_tag="席位"),
            ],
            [_link("a", "b", "term_bridge", bridge_term="席位", link_id=1)],
        )
        candidates = build_chain_candidates(bundle)
        self.assertEqual(_multihop_pairs(candidates), [("a", "b")])

    def test_target_scope_placeholder_is_excluded(self):
        bundle = FakeBundle(
            [
                _clause("a", "docB", chapter="ch1", scope_tag="铁路旅客运输",
                        defined_terms=["席位"]),
                _clause("b", "docA", chapter="ch2", scope_tag=SCOPE_PLACEHOLDER),
            ],
            [_link("a", "b", "term_bridge", bridge_term="席位", link_id=1)],
        )
        candidates = build_chain_candidates(bundle)
        self.assertEqual(_multihop_pairs(candidates), [])
        self.assertEqual(candidates["counts"]["implicit_multihop"], 0)
        self.assertGreaterEqual(_rejected(candidates, "target_scope_not_verified"), 1)

    def test_source_not_defining_bridge_term_is_excluded(self):
        bundle = FakeBundle(
            [
                _clause("a", "docB", chapter="ch1", scope_tag="铁路旅客运输",
                        defined_terms=[]),
                _clause("b", "docA", chapter="ch2", scope_tag="席位"),
            ],
            [_link("a", "b", "term_bridge", bridge_term="席位", link_id=1)],
        )
        candidates = build_chain_candidates(bundle)
        self.assertEqual(_multihop_pairs(candidates), [])
        self.assertGreaterEqual(_rejected(candidates, "source_not_defining_bridge_term"), 1)

    def test_target_scope_not_equal_bridge_term_is_excluded(self):
        bundle = FakeBundle(
            [
                _clause("a", "docB", chapter="ch1", scope_tag="铁路旅客运输",
                        defined_terms=["席位"]),
                _clause("b", "docA", chapter="ch2", scope_tag="高速铁路运输"),
            ],
            [_link("a", "b", "term_bridge", bridge_term="席位", link_id=1)],
        )
        candidates = build_chain_candidates(bundle)
        self.assertEqual(_multihop_pairs(candidates), [])
        self.assertGreaterEqual(_rejected(candidates, "target_scope_not_equal_bridge_term"), 1)

    def test_curated_semantic_verified_equal_scope_is_kept(self):
        bundle = FakeBundle(
            [
                _clause("a", "docB", version_id="v1", chapter="ch1", scope_tag="高速铁路运输"),
                _clause("b", "docA", version_id="v2", chapter="ch1", scope_tag="高速铁路运输"),
            ],
            [_link("a", "b", "curated_semantic", bridge_term="新技术", link_id=1)],
        )
        candidates = build_chain_candidates(bundle)
        self.assertEqual(_multihop_pairs(candidates), [("a", "b")])
        chain = next(c for c in candidates["chains"] if c["category"] == "implicit_multihop")
        self.assertEqual(chain["provenance"]["type"], "curated_semantic")

    def test_curated_semantic_placeholder_scope_is_excluded(self):
        bundle = FakeBundle(
            [
                _clause("a", "docB", version_id="v1", chapter="ch1", scope_tag=SCOPE_PLACEHOLDER),
                _clause("b", "docA", version_id="v2", chapter="ch1", scope_tag=SCOPE_PLACEHOLDER),
            ],
            [_link("a", "b", "curated_semantic", bridge_term="新技术", link_id=1)],
        )
        candidates = build_chain_candidates(bundle)
        self.assertEqual(_multihop_pairs(candidates), [])
        self.assertGreaterEqual(_rejected(candidates, "scope_not_verified_equal"), 1)

    def test_missing_bridge_term_is_excluded(self):
        bundle = FakeBundle(
            [
                _clause("a", "docB", chapter="ch1", scope_tag="铁路旅客运输", defined_terms=["席位"]),
                _clause("b", "docA", chapter="ch2", scope_tag="席位"),
            ],
            [_link("a", "b", "term_bridge", bridge_term="", link_id=1)],
        )
        candidates = build_chain_candidates(bundle)
        self.assertEqual(_multihop_pairs(candidates), [])
        self.assertGreaterEqual(_rejected(candidates, "missing_bridge_term"), 1)


if __name__ == "__main__":
    unittest.main()