"""本地离线模型适配层（Ollama HTTP，仅 127.0.0.1）。

约束：
  * 不使用任何云端 API；只访问本机 Ollama 服务；
  * 任务指定模型为 Qwen2.5-1.5B-Instruct；若本机缺失，则显式记录
    pinned_available=false 与 substitute_model，不得把替代模型结果写成指定模型结果；
  * 所有调用保留 prompt/响应/耗时/模型指纹，供复现与审计；
  * 测试与无模型环境使用 rules backend（确定性规则），不得冒充模型测量。
"""

from __future__ import annotations

import ipaddress
import json
import os
import time
import urllib.error
import urllib.request
import urllib.parse
from dataclasses import dataclass, field

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
PINNED_MODEL = "qwen2.5:1.5b-instruct"
PINNED_MODEL_ALIASES = [
    "qwen2.5:1.5b-instruct",
    "qwen2.5:1.5b",
    "qwen2.5-1.5b-instruct",
]
SUBSTITUTE_PREFERENCE = ["qwen3.5:9b", "qwen3:8b", "qwen2.5:7b", "qwen2.5:3b"]


class ModelUnavailable(RuntimeError):
    pass


class InvalidModelOutput(RuntimeError):
    pass


@dataclass
class ModelCall:
    role: str
    model: str
    prompt_sha256: str
    prompt: str
    response: str
    parsed: dict | None
    elapsed_ms: float
    load_ms: float = 0.0
    eval_count: int = 0
    error: str = ""
    invalid_reason: str = ""
    meta: dict = field(default_factory=dict)

    def as_log(self) -> dict:
        return {
            "role": self.role,
            "model": self.model,
            "prompt_sha256": self.prompt_sha256,
            "prompt": self.prompt,
            "response": self.response,
            "parsed": self.parsed,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "load_ms": round(self.load_ms, 2),
            "eval_count": self.eval_count,
            "error": self.error,
            "invalid_reason": self.invalid_reason,
            "meta": self.meta,
        }


class _LocalOnlyRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _service_is_local() -> bool:
    base = OLLAMA_HOST if "://" in OLLAMA_HOST else "http://" + OLLAMA_HOST
    try:
        url = urllib.parse.urlsplit(base)
        if (url.scheme not in ("http", "https") or not url.hostname or url.username
                or url.password or url.query or url.fragment or url.path.strip("/")):
            return False
        _ = url.port
        return url.hostname == "localhost" or ipaddress.ip_address(url.hostname).is_loopback
    except ValueError:
        return False


def _http_json(path: str, payload: dict | None = None, timeout: float = 60.0) -> dict:
    if not _service_is_local():
        raise ModelUnavailable("Ollama must be a loopback service")
    base = OLLAMA_HOST if "://" in OLLAMA_HOST else "http://" + OLLAMA_HOST
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = urllib.request.Request(base.rstrip("/") + path, data=data, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _LocalOnlyRedirect())
    with opener.open(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def detect_models(timeout: float = 10.0) -> dict:
    status = {
        "ollama_host": OLLAMA_HOST,
        "local_only": _service_is_local(),
        "reachable": False,
        "pinned_model": PINNED_MODEL,
        "pinned_available": False,
        "substitute_model": None,
        "models": [],
        "error": "",
    }
    if not status["local_only"]:
        status["error"] = "ollama host is not local; refusing non-local inference"
        return status
    try:
        payload = _http_json("/api/tags", timeout=timeout)
    except (urllib.error.URLError, OSError, TimeoutError, json.JSONDecodeError) as exc:
        status["error"] = "%s: %s" % (type(exc).__name__, exc)
        return status
    status["reachable"] = True
    models = payload.get("models", [])
    status["models"] = [
        {
            "name": model.get("name", ""),
            "digest": model.get("digest", ""),
            "size": model.get("size", 0),
            "modified_at": model.get("modified_at", ""),
        }
        for model in models
    ]
    names = {model["name"] for model in status["models"]}
    for alias in PINNED_MODEL_ALIASES:
        if alias in names:
            status["pinned_available"] = True
            status["pinned_model"] = alias
            break
    if status["pinned_available"]:
        status["substitute_model"] = status["pinned_model"]
    else:
        for candidate in SUBSTITUTE_PREFERENCE:
            if candidate in names:
                status["substitute_model"] = candidate
                break
        if not status["substitute_model"] and status["models"]:
            status["substitute_model"] = sorted(names)[0]
    status["compliant"] = bool(status["pinned_available"])
    return status


class OllamaClient:
    def __init__(self, role: str, model: str, timeout: float = 180.0, num_ctx: int = 2048):
        self.role = role
        self.model = model
        self.timeout = timeout
        self.num_ctx = num_ctx

    def generate(
        self,
        prompt: str,
        format_schema: dict | None = None,
        max_tokens: int = 256,
        temperature: float = 0.0,
    ) -> ModelCall:
        from .contract import sha256_text

        payload = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "think": False,
            # Indexing and answering use different context sizes on the same GPU.
            # Let an idle handbook runner release its slot when the other starts.
            "keep_alive": "10s" if self.role in ("manual_answer", "manual_index") else "30m",
            "options": {
                "num_predict": max_tokens,
                "num_ctx": self.num_ctx,
                "temperature": temperature,
            },
        }
        if format_schema is not None:
            payload["format"] = format_schema
        started = time.time()
        call = ModelCall(
            role=self.role,
            model=self.model,
            prompt_sha256=sha256_text(prompt),
            prompt=prompt,
            response="",
            parsed=None,
            elapsed_ms=0.0,
        )
        try:
            response = _http_json("/api/generate", payload, timeout=self.timeout)
        except (urllib.error.URLError, OSError, TimeoutError, json.JSONDecodeError) as exc:
            call.elapsed_ms = (time.time() - started) * 1000.0
            call.error = "%s: %s" % (type(exc).__name__, exc)
            return call
        call.elapsed_ms = (time.time() - started) * 1000.0
        call.load_ms = float(response.get("load_duration", 0)) / 1e6
        call.eval_count = int(response.get("eval_count", 0) or 0)
        call.response = response.get("response", "") or ""
        call.meta = {
            "total_duration_ms": round(float(response.get("total_duration", 0)) / 1e6, 2),
            "prompt_eval_count": response.get("prompt_eval_count", 0),
            "done_reason": response.get("done_reason", ""),
        }
        text = call.response.strip()
        try:
            call.parsed = json.loads(text)
        except json.JSONDecodeError:
            call.invalid_reason = "response_not_json"
        return call


def parse_json_loose(text: str) -> dict | None:
    """容错提取 JSON 对象；仍失败返回 None（不修复语义）。"""
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if "\n" in text:
            text = text.split("\n", 1)[1]
        text = text.strip()
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            return None
        try:
            value = json.loads(text[start:end + 1])
            return value if isinstance(value, dict) else None
        except json.JSONDecodeError:
            return None


class RulesMarker:
    """显式标注确定性规则后端，不代表任何模型输出。"""

    name = "rules"
    is_model = False

    def generate(self, *args, **kwargs):
        raise ModelUnavailable("rules backend does not perform generation")


def write_model_call_log(path, calls: list[ModelCall]) -> None:
    with open(path, "a", encoding="utf-8") as handle:
        for call in calls:
            handle.write(json.dumps(call.as_log(), ensure_ascii=False) + "\n")

def local_gguf_client(model: str, role: str):
    """Resolve an already installed local weight before submitting source passages."""
    status = detect_models()
    if not status["local_only"] or not status["reachable"]:
        raise ModelUnavailable(status.get("error") or "本机 Ollama 服务不可用")
    item = next((m for m in status["models"] if m["name"] == model and m["digest"]), None)
    if not item:
        raise ModelUnavailable(f"本机尚未安装模型 {model}")
    info = _http_json("/api/show", {"model": model})
    if (info.get("remote_model") or info.get("remote_host") or
            info.get("details", {}).get("format") != "gguf"):
        raise ModelUnavailable("需要本机 GGUF 权重")
    return OllamaClient(role, model, num_ctx=16384 if role == "manual_answer" else 8192), item["digest"]
