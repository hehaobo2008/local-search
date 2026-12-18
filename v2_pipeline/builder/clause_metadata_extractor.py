import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .hash_utils import sha256_text

SCOPE_BEFORE_PATTERN = re.compile(r"(?:本|该)(?:规程|条例|办法|规定|细则|规则|标准|制度)[^。；\n]{0,30}?(?<!不)适用于([^。；\n]{1,80})")
SCOPE_AFTER_PATTERN = re.compile(r"([^。；\n]{1,100}?)[，,]?\s*(?<!不)适用(?:于)?(?:本|该)(?:规程|条例|办法|规定|细则|规则|标准|制度)")
DEFINED_TERM_PATTERN = re.compile(r"所称(?:的)?([^，。；、\s]{1,24}?)[，,]?(?:是指|指|包括)")
ACTION_PATTERN = re.compile(r"(应当|不得|必须|可以|禁止|严禁)([^，。；\n]{1,40})")
CLAUSE_KEY = re.compile(r"^第[一二三四五六七八九十百零0-9]+[条章节]")

HEURISTIC_PROVENANCE = "heuristic_rules_v1"
LOCAL_MODEL_PROVENANCE = "local_llm_json_v1"
CLAUSE_METADATA_SCHEMA = {
    "type": "object",
    "properties": {
        "scope_tag": {"type": "string"},
        "defined_terms": {"type": "array", "items": {"type": "string"}},
        "actions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["scope_tag", "defined_terms", "actions"],
    "additionalProperties": False,
}


@dataclass
class MetadataResult:
    scope_tag: str
    defined_terms: list[str]
    actions: list[str]
    provenance: str
    model: str


def dedupe_keep_order(values):
    seen = set()
    result = []
    for value in values:
        if value and value not in seen:
            result.append(value)
            seen.add(value)
    return result


def strip_leading_label(text: str) -> str:
    return CLAUSE_KEY.sub("", text.strip(), count=1).strip()


class HeuristicMetadataExtractor:
    provenance = HEURISTIC_PROVENANCE
    model = "deterministic_rules"

    def extract(self, article_text: str) -> MetadataResult:
        body = strip_leading_label(article_text)
        scope_match = SCOPE_BEFORE_PATTERN.search(body)
        if scope_match:
            scope_tag = scope_match.group(1).strip()
        else:
            scope_match = SCOPE_AFTER_PATTERN.search(body)
            scope_tag = scope_match.group(1).strip() if scope_match else ""
        terms = [match.group(1).strip() for match in DEFINED_TERM_PATTERN.finditer(body)]
        actions = []
        for match in ACTION_PATTERN.finditer(body):
            action = (match.group(1) + match.group(2)).strip()
            if len(action) >= 3:
                actions.append(action)
        return MetadataResult(
            scope_tag=scope_tag,
            defined_terms=dedupe_keep_order(terms)[:16],
            actions=dedupe_keep_order(actions)[:16],
            provenance=self.provenance,
            model=self.model,
        )


class LocalOllamaExtractor:
    provenance = LOCAL_MODEL_PROVENANCE

    def __init__(self, model: str, host: str = "127.0.0.1", port: int = 11434, timeout_seconds: int = 90):
        self.model = model
        self.host = host
        self.port = port
        self.timeout_seconds = timeout_seconds

    def _prompt(self, article_text: str) -> str:
        return (
            "你是条款元数据抽取器。只处理下面这一条条款，不要引用其他条款。\n"
            "只输出严格 JSON，不要输出解释。格式：\n"
            '{"scope_tag": "同版适用范围", "defined_terms": ["术语"], "actions": ["规范性动作"]}\n'
            "没有内容时使用空字符串或空数组。\n"
            "条款原文：\n" + article_text
        )

    def extract(self, article_text: str) -> MetadataResult:
        payload = json.dumps({
            "model": self.model,
            "prompt": self._prompt(article_text),
            "stream": False,
            "format": CLAUSE_METADATA_SCHEMA,
            "options": {"temperature": 0, "num_predict": 384},
        }, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            f"http://{self.host}:{self.port}/api/generate",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                body = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            raise LocalModelUnavailable(f"ollama endpoint unavailable: {error}") from error
        raw = body.get("response", "")
        parsed = parse_model_json(raw)
        return MetadataResult(
            scope_tag=str(parsed.get("scope_tag", "")).strip(),
            defined_terms=dedupe_keep_order([str(item).strip() for item in parsed.get("defined_terms", [])])[:16],
            actions=dedupe_keep_order([str(item).strip() for item in parsed.get("actions", [])])[:16],
            provenance=self.provenance,
            model=self.model,
        )


class LocalModelUnavailable(RuntimeError):
    pass


def parse_model_json(raw: str) -> dict:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("model output is not JSON")
    payload = json.loads(text[start:end + 1])
    if not isinstance(payload, dict):
        raise ValueError("model output JSON is not an object")
    for key in ("defined_terms", "actions"):
        value = payload.get(key, [])
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise ValueError(f"model output field {key} is not a string array")
    if not isinstance(payload.get("scope_tag", ""), str):
        raise ValueError("model output scope_tag is not a string")
    return payload


class MetadataCache:
    def __init__(self, cache_path: Path):
        self.cache_path = Path(cache_path)
        self.entries = {}
        if self.cache_path.is_file():
            with open(self.cache_path, "r", encoding="utf-8") as handle:
                for line in handle:
                    if line.strip():
                        item = json.loads(line)
                        self.entries[item["article_id"]] = item

    def get(self, article_id: str, input_sha256: str, mode: str, model: str):
        item = self.entries.get(article_id)
        if not item:
            return None
        if item.get("input_sha256") != input_sha256:
            return None
        if item.get("mode") != mode:
            return None
        if mode == "llm" and item.get("model") != model:
            return None
        return MetadataResult(
            scope_tag=item["output"]["scope_tag"],
            defined_terms=item["output"]["defined_terms"],
            actions=item["output"]["actions"],
            provenance=item["provenance"],
            model=item["model"],
        )

    def put(self, article_id: str, input_sha256: str, mode: str, result: MetadataResult) -> None:
        self.entries[article_id] = {
            "article_id": article_id,
            "input_sha256": input_sha256,
            "mode": mode,
            "model": result.model,
            "provenance": result.provenance,
            "output": {
                "scope_tag": result.scope_tag,
                "defined_terms": result.defined_terms,
                "actions": result.actions,
            },
            "extracted_at_utc": datetime.now(timezone.utc).isoformat(),
        }

    def save(self) -> str:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        ordered = [self.entries[key] for key in sorted(self.entries)]
        text = "\n".join(json.dumps(item, ensure_ascii=False, sort_keys=True) for item in ordered)
        if text:
            text += "\n"
        staging = self.cache_path.with_name(self.cache_path.name + ".tmp")
        with open(staging, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        staging.replace(self.cache_path)
        return sha256_text(text)


class ClauseMetadataExtractor:
    def __init__(self, mode: str, cache_path: Path, use_cache: bool = True,
                 ollama_model: str = "qwen2.5:7b", host: str = "127.0.0.1", port: int = 11434):
        self.mode = mode
        self.cache = MetadataCache(cache_path)
        self.use_cache = use_cache
        self.heuristic = HeuristicMetadataExtractor()
        self.local = LocalOllamaExtractor(ollama_model, host=host, port=port)
        self.fallback_reason = ""
        self.records = []

    def _extract_one(self, article) -> MetadataResult:
        input_sha256 = sha256_text(article.text)
        if self.use_cache:
            cached = self.cache.get(article.article_id, input_sha256, self.mode, self.local.model)
            if cached is not None:
                return cached
        if self.mode == "heuristic":
            result = self.heuristic.extract(article.text)
        elif self.mode == "llm":
            result = self.local.extract(article.text)
            self.cache.put(article.article_id, input_sha256, "llm", result)
            return result
        else:
            raise ValueError(f"unknown metadata mode: {self.mode}")
        self.cache.put(article.article_id, input_sha256, "heuristic", result)
        return result

    def fill(self, articles) -> dict:
        counts = {"llm": 0, "heuristic": 0}
        try:
            for index, article in enumerate(articles, start=1):
                result = self._extract_one(article)
                article.scope_tag = result.scope_tag or f"{article.doc_id}:{article.version_id}"
                article.defined_terms = result.defined_terms
                article.actions = result.actions
                counts[result.provenance == HEURISTIC_PROVENANCE and "heuristic" or "llm"] += 1
                self.records.append({
                    "article_id": article.article_id,
                    "provenance": result.provenance,
                    "model": result.model,
                    "scope_tag": result.scope_tag,
                    "defined_terms": result.defined_terms,
                    "actions": result.actions,
                })
                if self.mode == "llm" and index % 25 == 0:
                    self.cache.save()
        finally:
            self.cache.save()
        return counts


def auto_extractor(cache_path: Path, use_cache: bool, ollama_model: str,
                   host: str, port: int) -> ClauseMetadataExtractor:
    llm = ClauseMetadataExtractor("llm", cache_path, use_cache=use_cache,
                                  ollama_model=ollama_model, host=host, port=port)
    try:
        probe = LocalOllamaExtractor(ollama_model, host=host, port=port, timeout_seconds=2)
        probe.extract("第一条 本条规定用于探测本地模型。")
    except LocalModelUnavailable as error:
        extractor = ClauseMetadataExtractor("heuristic", cache_path, use_cache=use_cache,
                                           ollama_model=ollama_model, host=host, port=port)
        extractor.fallback_reason = str(error)
        return extractor
    return llm