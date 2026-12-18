"""Ask a new question over a PC parent library using the portable five-label reader."""
from __future__ import annotations

import argparse
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from time import perf_counter

import pymupdf

from ..manual_library.catalog import Catalog
from ..manual_library.parent_reader import (ParentIndex, ParentReader, _initial_packet,
                                            model_prompt, _OUTPUT_TOKENS, _TEMPLATE_MARGIN)
from ..manual_library.reranker import CrossEncoder
from .benchmark import infer, model_info
from .budget import Budget, MODELS, window
from .core import answer, targets
from .pool import canonical, check, highlightable, make_blocks, save, verified_pdf_bytes


def retrieve(catalog, parent, question, doc_key):
    """Retain the desktop retrieval envelope; only budgeted source windows reach the LLM."""
    started = perf_counter()
    question = question.strip()
    asks = targets(question)

    def fits(instruction, content):
        return parent.count(model_prompt(instruction, content, compact=True)) <= 8192 - _OUTPUT_TOKENS - _TEMPLATE_MARGIN

    with catalog.read_view():
        check(doc_key in {d["doc_key"] for d in catalog.documents()}, "Select one installed manual")
        index = ParentIndex(catalog)
        hits = index.retrieve(question, doc_key)
        first = perf_counter()
        if hits and parent.reranker:
            hits = index.rerank(question, hits, parent.reranker)
        ranked = perf_counter()
        packet, _ = _initial_packet(index, index.blocks(hits, question), question, hits, fits)
        assembled = perf_counter()
        originals = packet.payload(question, {}, index)["sources"]
        aliases = {name: row for name, (row, _) in packet.aliases.items()}
        rows = {r["article_id"]: r for r in aliases.values()}
        blocks, pdfs = [], {}
        if rows:
            origin = next(iter(rows.values()))
            sha = origin["source_sha256"]
            check(all(row["doc_key"] == doc_key and row["source_sha256"] == sha for row in rows.values()),
                  "Mixed document snapshots")
            pdfs[sha] = origin["original_file"]
            with pymupdf.open(stream=verified_pdf_bytes(origin), filetype="pdf") as pdf:
                blocks = make_blocks(originals, aliases, rows, pdf, {})
    ended = perf_counter()
    timings = {"coarse": first - started, "rerank": ranked - first, "assemble": assembled - ranked,
               "source_bind": ended - assembled, "total": ended - started}
    return {"key": "live", "question": question, "targets": asks, "blocks": blocks,
            "retrieval_sha256": sha256(canonical(originals).encode()).hexdigest()}, pdfs, {
                key: round(value * 1000, 3) for key, value in timings.items()}


def ask(catalog, parent, costs, query, document, model, ctx):
    identity = model_info(model)
    started = perf_counter()
    record, pdfs, timings = retrieve(catalog, parent, query, document)
    plan = costs.pack(record, ctx)
    calls = []
    packet = window(record, plan)
    if plan["indices"][0]:
        card = answer(packet, lambda b, s: infer(model, ctx, plan, b, s, calls), highlightable)
    else:
        # Never let the model answer from memory without a usable source.
        card = {"query": query, "status": "NO_SUPPORT",
                "items": [{"id": k, "question": q, "label": "NO_RULE", "verified": False,
                           "citations": []} for k, q in record["targets"].items()]}
    return {"card": card, "model": identity, "plan": plan, "calls": calls, "pdf_by_sha256": pdfs,
            "retrieval_ms": timings, "elapsed_ms": round(1000 * (perf_counter() - started), 3)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path)
    parser.add_argument("doc_key")
    parser.add_argument("question")
    parser.add_argument("output", type=Path)
    parser.add_argument("q3_tokenizer", type=Path)
    parser.add_argument("q35_tokenizer", type=Path)
    parser.add_argument("--ranker", type=Path)
    parser.add_argument("--parent-tokenizer", type=Path)
    parser.add_argument("--ctx", type=int, choices=[2048, 4096], default=2048)
    parser.add_argument("--model", choices=MODELS, default="1.7b")
    args = parser.parse_args()
    reader = ParentReader(args.parent_tokenizer or args.q35_tokenizer,
                          CrossEncoder(args.ranker) if args.ranker else None)
    budget = Budget(args.q3_tokenizer, args.q35_tokenizer)
    with closing(Catalog(args.library)) as library:
        result = ask(library, reader, budget, args.question, args.doc_key, args.model, args.ctx)
    save(args.output, result)
    print(canonical(result["card"]))
