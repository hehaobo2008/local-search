"""Build pilot-only BM25 / BGE indices from an explicit allow-list of independent PDFs.

No questions, answers or gold spans enter the index. Source pages also remain available
for exhaustive review of alternative evidence. The final-evaluation vault is never opened.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3

import numpy as np
import pymupdf

from ..builder.bge_onnx_embedder import BgeOnnxEmbedder
from ..builder.fts_query import quote_fts_phrase
from ..builder.token_flow import tokenize, tokenize_to_fts_column
from ..eval.retrieval import QUERY_INSTRUCTION, _bge_dir
from .pool import canonical, check, digest, load, save, sentences


def plain(text, lang):
    return ("" if lang == "zh" else " ").join(text.split())


def excerpts(page, lang, headers):
    blocks = [b[4] for b in page.get_text("blocks") if b[6] == 0]
    lines = [line.strip() for b in blocks for line in b.splitlines() if line.strip()]
    if lang == "zh":
        # The Chinese publications use one block per physical line.
        lines = [line for line in lines if line not in headers and
                 not line.strip("- ").isdigit()]
        buf = ""
        for line in lines:
            if line.startswith("（") and "）" in line[:6] and buf:
                yield buf
                buf = ""
            buf += plain(line, lang)
            if buf.endswith(("。", "；", "：", "！", "？")):
                yield buf
                buf = ""
        if buf:
            yield buf
    else:
        # Keep English prose paragraphs together until sentence segmentation.
        for block in blocks:
            value = plain(block, lang)
            if value and value not in headers and not value.isdigit():
                yield value


def pages_and_records(pdf, lang):
    repeated = Counter()
    for page in pdf:
        lines = [s.strip() for s in page.get_text().splitlines() if s.strip()]
        repeated.update(set(lines[:2] + lines[-1:]))
    headers = {s for s, n in repeated.items() if n >= max(4, len(pdf) // 3) and len(s) < 50}
    rows, pages = [], []
    for num, page in enumerate(pdf, 1):
        raw = page.get_text()
        pages.append(raw)
        compact = "".join(raw.split())
        count = 0
        for para in excerpts(page, lang, headers):
            for a, b in sentences(para):
                text = para[a:b].strip()
                key = "".join(text.split())
                # Number only text with unique coordinates on the original page.
                if len(key) < (7 if lang == "zh" else 14) or compact.count(key) != 1:
                    continue
                count += 1
                rows.append({"sid": f"{num}.{count}", "quote": text, "page": num})
    return pages, rows


def encode(encoder, texts, query=False):
    source = [QUERY_INSTRUCTION + t for t in texts] if query else texts
    # Avoid padding all sentences to the length of the longest table or code snippet.
    order = sorted(range(len(source)), key=lambda n: len(source[n]))
    vec = encoder.encode_documents([source[i] for i in order])
    return vec[np.argsort(order)]


def build(source, meta, out, encoder):
    check(meta["sha256"] == digest(source), "Unpinned PDF")
    out.mkdir(parents=True, exist_ok=False)
    with pymupdf.open(source) as doc:
        pages, rows = pages_and_records(doc, meta["lang"])
    check(len(pages) == meta["pages"] and rows, "Empty or changed source")
    save(out / "pages.json", pages)
    with (out / "sentences.jsonl").open("x", encoding="utf8", newline="\n") as file:
        for row in rows:
            file.write(canonical(row) + "\n")
    with closing(sqlite3.connect(out / "passages.db")) as db:
        db.execute("""CREATE VIRTUAL TABLE texts USING fts5(tokens, tokenize="unicode61 tokenchars '.-'")""")
        db.executemany("INSERT INTO texts(rowid,tokens) VALUES(?,?)",
                       ((n, tokenize_to_fts_column(r["quote"])) for n, r in enumerate(rows, 1)))
        db.commit()
    print(out.name, len(rows), "passages", flush=True)
    vectors = encode(encoder, [r["quote"] for r in rows])
    check(vectors.shape == (len(rows), 512) and np.isfinite(vectors).all(), "Embedding failure")
    vectors.astype("<f4").tofile(out / "vectors.f32")
    files = {p.name: digest(p) for p in out.iterdir()}
    save(out / "seal.json", {"document": meta, "sentences": len(rows), "hashes": files,
                            "model": encoder.onnx_sha256, "tokenizer": encoder.tokenizer_sha256})


class Index:
    """Query-time ranks are independent of the answers. No oracle insertion or label balancing."""

    def __init__(self, folder, encoder):
        meta = load(folder / "seal.json")
        for k, v in meta["hashes"].items():
            check(digest(folder / k) == v, "Pilot index changed")
        check(encoder.onnx_sha256 == meta["model"] and
              encoder.tokenizer_sha256 == meta["tokenizer"], "Different BGE model")
        self.document = meta["document"]
        self.rows = [json.loads(line) for line in (folder / "sentences.jsonl").read_text("utf8").splitlines()]
        self.vec = np.memmap(folder / "vectors.f32", mode="r", dtype="<f4", shape=(len(self.rows), 512))
        self.db = (folder / "passages.db").resolve().as_uri() + "?mode=ro&immutable=1"

    def search(self, query, vector, depth=40):
        terms = dict.fromkeys(t for t in tokenize(query) if t.strip())
        check(terms, "Empty retrieval query")
        expression = " OR ".join(map(quote_fts_phrase, terms))
        with closing(sqlite3.connect(self.db, uri=True)) as db:
            text = [r[0] - 1 for r in db.execute(
                "SELECT rowid FROM texts WHERE texts MATCH ? ORDER BY bm25(texts),rowid LIMIT ?",
                (expression, depth))]
        scores = np.einsum("ij,j->i", self.vec, vector)
        dense = np.argsort(-scores, kind="stable")[:depth].tolist()
        ranks = {}
        for method, order in (("bm25", text), ("bge", dense)):
            for n, idx in enumerate(order, 1):
                ranks.setdefault(idx, {})[method] = n
        fusion = {i: sum(1 / (60 + k) for k in rank.values()) for i, rank in ranks.items()}
        return [{**self.rows[i], "rank": n, **ranks[i]} for n, i in enumerate(
            sorted(ranks, key=lambda i: (-fusion[i], min(ranks[i].values()), i)), 1)]


def from_manifest(source, out, manifest, bge=None):
    allow = load(manifest)
    encoder = BgeOnnxEmbedder(_bge_dir(bge))
    for key, sha in allow["sources"].items():
        check(Path(key).name == key and key not in allow["excluded_families"] and
              sha not in allow["excluded_hashes"], "Split violation")
        meta = load(source / (key + ".json"))
        check(meta["family"] == key and meta["sha256"] == sha, "Wrong manual")
        if (out / key / "seal.json").exists():
            current = Index(out / key, encoder)
            check(current.document == meta, "Mismatched source index")
            continue
        build(source / (key + ".pdf"), meta, out / key, encoder)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("manifest", type=Path)
    ap.add_argument("--bge")
    from_manifest(**vars(ap.parse_args()))
