"""正式评测的模型身份：严格区分目标模型、实际生成器、实际裁决器。

正式指标只允许：
  generator == necessity == decision == qwen2.5:1.5b-instruct
且 pinned_available=true、substitute_used=false、template_fallback_used=false。

任何替代模型、模板回退、规则裁决都不得进入正式指标，只可写入 blocker 或诊断。
"""

from __future__ import annotations

import json

from .local_model import PINNED_MODEL, detect_models


class TargetModelUnavailable(RuntimeError):
    def __init__(self, detail: dict):
        super().__init__("target model unavailable: %s" % json.dumps(detail, ensure_ascii=False))
        self.detail = detail


def target_model_status(model_name: str = PINNED_MODEL) -> dict:
    detected = detect_models()
    names = {model["name"] for model in detected.get("models", [])}
    exact = model_name in names
    return {
        "required_model": model_name,
        "ollama_host": detected.get("ollama_host"),
        "local_only": detected.get("local_only"),
        "reachable": detected.get("reachable"),
        "available_models": sorted(names),
        "exact_available": exact,
        "pinned_available": bool(detected.get("pinned_available")),
        "detected_substitute": detected.get("substitute_model"),
        "compliant": bool(exact and detected.get("pinned_available")),
        "error": detected.get("error", ""),
    }


def require_target_model(model_name: str = PINNED_MODEL, stage: str = "decision") -> dict:
    status = target_model_status(model_name)
    if not status["exact_available"] or not status["pinned_available"]:
        raise TargetModelUnavailable(
            {
                "code": "TARGET_MODEL_UNAVAILABLE",
                "stage": stage,
                "required_model": model_name,
                "exact_available": status["exact_available"],
                "pinned_available": status["pinned_available"],
                "available_models": status["available_models"],
                "detected_substitute": status["detected_substitute"],
                "error": status["error"],
                "formal_metrics_blocked": True,
            }
        )
    return status


def build_formal_model_identity(
    model_name: str,
    generator_model: str | None,
    necessity_model: str | None,
    decision_model: str | None,
    template_fallback_used: bool,
) -> dict:
    same_target = (
        generator_model == model_name
        and necessity_model == model_name
        and decision_model == model_name
    )
    substitute_used = any(
        model is not None and model != model_name
        for model in (generator_model, necessity_model, decision_model)
    )
    formal_eligible = bool(same_target and not template_fallback_used and not substitute_used)
    reasons = []
    if generator_model != model_name:
        reasons.append("generator_not_target")
    if necessity_model != model_name:
        reasons.append("necessity_not_target")
    if decision_model != model_name:
        reasons.append("decision_not_target")
    if template_fallback_used:
        reasons.append("template_fallback_used")
    if substitute_used:
        reasons.append("substitute_model_present")
    return {
        "required_model": model_name,
        "generator_model": generator_model,
        "necessity_model": necessity_model,
        "decision_model": decision_model,
        "same_target_model": same_target,
        "substitute_used": substitute_used,
        "template_fallback_used": template_fallback_used,
        "formal_eligible": formal_eligible,
        "formal_ineligible_reasons": reasons,
        "roles_isolated": True,
        "note": "generator/necessity/decision are separate roles; no model identity is shared or conflated",
    }