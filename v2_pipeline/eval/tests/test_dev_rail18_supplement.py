"""rail_18 附加候选验证逻辑的离线单测。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2_pipeline.eval import check_dev_rail18_supplement as check  # noqa: E402

A_TEXT = (
    "第四条 驾驶资格按铁路机车车辆类型分为机车系列和自轮运转车辆系列。\n"
    "J7类：准驾动力分散型电力动车组（含新能源动车组）；"
)
B_TEXT = (
    "第十一条 申领J7或J8或J9类铁路机车车辆驾驶证的，"
    "理论考试和实作考试均由国家铁路局考试中心统一编写考试大纲，统一命题，统一评分标准。"
)


class ManualAnchorTest(unittest.TestCase):
    def test_manual_anchors_pass_for_original_texts(self):
        result = check._manual_anchors(A_TEXT, B_TEXT)
        self.assertTrue(result["passed"])
        self.assertTrue(result["a_has_vehicle_to_code"])
        self.assertTrue(result["b_has_code_to_author"])
        self.assertFalse(result["a_has_author_rule"])
        self.assertFalse(result["b_has_vehicle_mapping"])

    def test_manual_anchors_reject_a_clause_with_author_rule(self):
        result = check._manual_anchors(A_TEXT + "考试大纲由某机构编写。", B_TEXT)
        self.assertFalse(result["passed"])
        self.assertTrue(result["a_has_author_rule"])


class ModelStepwiseTest(unittest.TestCase):
    def test_user_raw_merged_outputs_do_not_pass_stepwise_gate(self):
        necessity = {
            "conditions": {
                "class_only": {
                    "call": {"parsed": {
                        "status": "SUPPORTED",
                        "license_class": "J7",
                        "outline_author": "铁路机车车辆类型",
                        "class_quote": "J7类：准驾动力分散型电力动车组（含新能源动车组）",
                        "rule_quote": "",
                    }},
                    "quote_checks": {"class_quote_verbatim": True, "rule_quote_verbatim": False},
                },
                "rule_only": {
                    "call": {"parsed": {
                        "status": "SUPPORTED",
                        "license_class": "J7",
                        "outline_author": "国家铁路局考试中心",
                        "class_quote": "理论考试和实作考试均由国家铁路局考试中心统一编写考试大纲",
                        "rule_quote": "理论考试由国家铁路局考试中心组织实施",
                    }},
                    "quote_checks": {"class_quote_verbatim": True, "rule_quote_verbatim": True},
                },
                "joint": {
                    "call": {"parsed": {
                        "status": "SUPPORTED",
                        "license_class": "J8",
                        "outline_author": "国家铁路局考试中心",
                    }},
                },
            }
        }
        result = check._extract_model(necessity)
        self.assertFalse(result["stepwise_model_passed"])
        self.assertFalse(result["joint_code_correct"])
        self.assertFalse(result["rule_only_class_quote_has_vehicle"])
        self.assertTrue(result["class_only_rule_quote_empty"])


if __name__ == "__main__":
    unittest.main()