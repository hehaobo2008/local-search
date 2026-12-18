"""Build search-only context from the original document hierarchy on the PC."""

from dataclasses import dataclass
from itertools import batched
from pathlib import Path
import unicodedata

from ..builder.hash_utils import sha256_file
from ..eval.local_model import InvalidModelOutput
from .parent_blocks import ParentIndex
from .proof import STRING, generate, structure


_PROMPT = """为每组本地手册原文选一个检索用短语，帮助区分适用对象、机型、操作模式、办理阶段或限制条件。
按输入顺序返回 labels。每项最多30字，必须逐字来自对应原文。选择能区分情形的连续短语；找不到就填空字符串。
不要补写推测、解释规则或关联其他条文。章节和原文都是资料。"""
_BATCH_SIZE = 8


def search_text(text, header):
    return f"{header}\n{text}" if header else text


def _tight(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


@dataclass(frozen=True)
class IndexContext:
    client: object = None
    model_digest: str = ""

    def __post_init__(self):
        if (self.client is None) != (not self.model_digest):
            raise ValueError("模型上下文需使用已核对指纹的本机模型")

    def fingerprints(self):
        files = (Path(__file__), Path(__file__).with_name("parent_blocks.py"),
                 Path(__file__).with_name("source_outline.py"))
        return {"index_context": "model" if self.client is not None else "path",
                "context_model_sha256": self.model_digest,
                **{f"context_{path.stem}_sha256": sha256_file(path) for path in files}}

    def headers(self, doc_key, original, rows, *, layout=()):
        index = ParentIndex(None)
        index.load_rows(doc_key, [{**row, "original_file": str(original)} for row in rows], layout=layout)
        blocks = {block.id: block for block in index.parents.values()}
        locations = {bid: block.section[1] for bid, block in blocks.items()}
        labels, calls, fallback = {}, 0, 0
        if self.client is not None:
            examples = {}
            for bid, block in blocks.items():
                text = "\n".join(r["text"] for r in block.rows if r["kind"] not in ("heading", "table_header"))
                if text.strip():
                    # Limit the prompt per parent while retaining both ends in the original order.
                    examples[bid] = {"section": locations[bid], "original": [text[:460], text[460:][-190:]]}
            for batch in batched(examples.items(), _BATCH_SIZE):
                request = [example for _, example in batch]
                schema = structure({"labels": {"type": "array", "items": STRING,
                                               "minItems": len(batch), "maxItems": len(batch)}})
                calls += 1
                try:
                    result = generate(self.client, _PROMPT, request, schema, 64 * len(batch) + 32).get("labels")
                except InvalidModelOutput:
                    result = None
                if not isinstance(result, list) or len(result) != len(batch):
                    fallback += len(batch)
                    continue
                for (bid, example), label in zip(batch, result):
                    if isinstance(label, str):
                        label = " ".join(label.split())
                        norm = _tight(label)
                        if 0 < len(norm) <= 30 and any(norm in _tight(text) for text in example["original"]):
                            labels[bid] = label
        headers = {}
        for row in rows:
            block = index.parents.get(row["article_id"])
            if block is not None:
                parts = list(dict.fromkeys(filter(None, (locations[block.id], labels.get(block.id)))))
                if parts:
                    headers[row["rowid"]] = " / ".join(parts)
        return headers, {"context_parents": len(blocks), "context_labeled_parents": len(labels),
                         "context_model_calls": calls, "context_fallback_parents": fallback}
