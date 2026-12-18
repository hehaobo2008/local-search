"""Add local Chinese search terms for English text during PC import."""
from itertools import batched
from pathlib import Path
from time import perf_counter
import json

from ..builder.hash_utils import sha256_file, sha256_text
from .index_context import IndexContext


def _english(text):
    latin = sum(ch.isascii() and ch.isalpha() for ch in text)
    han = sum("\u3400" <= ch <= "\u9fff" for ch in text)
    return latin >= 12 and latin >= 4 * han


class LocalizedIndexContext:
    def __init__(self, package):
        self.package = Path(package).expanduser().resolve()
        manifest = json.loads((self.package / "metadata.json").read_text("utf8"))
        if (manifest.get("from_code"), manifest.get("to_code")) != ("en", "zh"):
            raise ValueError("检索翻译需要本机英文到简体中文的模型")
        self.base = IndexContext()

    def fingerprints(self):
        paths = ["metadata.json", "sentencepiece.model", "model/model.bin",
                 "model/config.json", "model/shared_vocabulary.json"]
        components = {name: sha256_file(self.package / name) for name in paths}
        return {**self.base.fingerprints(), "index_context": "local_translation",
                "context_model_sha256": components["model/model.bin"],
                "context_translation_package_sha256": sha256_text(json.dumps(components, sort_keys=True)),
                "context_translation_impl_sha256": sha256_file(Path(__file__))}

    def _translate(self, sources):
        if not sources:
            return {}
        try:
            import ctranslate2
            import sentencepiece
        except ImportError as error:
            raise ValueError("使用本机检索翻译前需要安装 ctranslate2 和 sentencepiece") from error

        tokenizer = sentencepiece.SentencePieceProcessor(model_file=str(self.package / "sentencepiece.model"))
        model = ctranslate2.Translator(str(self.package / "model"), device="cpu", compute_type="int8",
                                     intra_threads=4)
        translated = {}
        for batch in batched(sources, 120):
            pieces = tokenizer.encode(list(batch), out_type=str)
            chunks = [list(batched(tokens, 180)) for tokens in pieces]
            tokens = [segment for spans in chunks for segment in spans]
            results = iter(model.translate_batch(tokens, beam_size=2, max_batch_size=4096, batch_type="tokens",
                                                 max_decoding_length=240))
            for source, spans in zip(batch, chunks, strict=True):
                output = (tokenizer.decode(next(results).hypotheses[0]) for _ in spans)
                translated[source] = " ".join(text for text in output if text.strip())
        return translated

    def headers(self, doc_key, original, rows, *, layout=()):
        paths, stats = self.base.headers(doc_key, original, rows, layout=layout)
        sources = dict.fromkeys(" ".join(text.split())
                               for text in [*paths.values(), *(row["text"] for row in rows)] if _english(text))
        started = perf_counter()
        translated = self._translate(sources)
        headers = dict(paths)
        count = 0
        for row in rows:
            key = row["rowid"]
            path = paths.get(key, "")
            body_zh = translated.get(" ".join(row["text"].split()), "")
            path_zh = translated.get(" ".join(path.split()), "")
            if path_zh or body_zh:
                headers[key] = " / ".join(dict.fromkeys(filter(None, (body_zh, path_zh, path))))
                count += bool(body_zh)
        return headers, {**stats, "translated_rows": count, "translation_unique_items": len(translated),
                         "translation_ms": round((perf_counter() - started) * 1000)}
