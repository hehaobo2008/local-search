"""Build an immutable, label-free question bank from previously recorded first-pass retrievals."""
from __future__ import annotations

import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

import pymupdf

from ..manual_library.catalog import _document, _fields, _payload, _readonly
from ..manual_library.pdf_reader import _citation_highlights, verified_pdf_bytes
from .core import targets


def digest(path):
    h = sha256()
    with Path(path).open("rb") as f:
        for data in iter(lambda: f.read(1024 * 1024), b""):
            h.update(data)
    return h.hexdigest()


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def check(condition, message):
    if not condition:
        raise ValueError(message)


def load(path, expected=None):
    if expected:
        check(digest(path) == expected, f"Fingerprint mismatch: {path}")
    return json.loads(Path(path).read_text("utf8"))


def save(path, data):
    with Path(path).open("x", encoding="utf8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def rows_in_snapshot(library, doc, snapshot):
    path = library / "catalog.sqlite3"
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.row_factory = sqlite3.Row
        record = db.execute("SELECT * FROM snapshots WHERE doc_key=? AND snapshot_id=?", (doc, snapshot)).fetchone()
    check(record is not None, f"Snapshot unavailable: {doc}")
    meta = _document(library, record)
    db_path = Path(meta["original_file"]).parent / "ls_corpus.db"
    check(digest(db_path) == record["db_sha256"], "Snapshot database mismatch")
    with closing(_readonly(db_path)) as db:
        rows = [_payload(row, meta) for row in db.execute(_fields(meta) + " ORDER BY c.rowid")]
    return {row["article_id"]: row for row in rows}


def sentences(text, kind="passage"):
    """Split a passage at sentence boundaries, leaving tables, numeric labels and decimals intact."""
    start = 0
    if kind == "passage":
        for pos, ch in enumerate(text):
            stop = ch in "。！？"
            if ch in ".!?" and (pos + 1 == len(text) or text[pos + 1].isspace()):
                word = text[start:pos].split()
                # A decimal can itself end a sentence. Keep clause headings such
                # as "2.3. Scope" and abbreviations such as "e.g." together.
                after = text[pos + 1:].lstrip()[:1]
                decimal_end = (len(word) > 1 and word[-2][-1].isalpha() and after.isupper()
                               and "." in word[-1] and all(x.isdecimal() for x in word[-1].split(".")))
                stop = bool(word and (ch != "." or decimal_end
                                      or len(word[-1]) > 1 and "." not in word[-1]))
            if stop:
                yield start, pos + 1
                start = pos + 1
    if start < len(text):
        yield start, len(text)


def located(pdf, row, start, end):
    text = row["text"]
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    quote = text[start:end]
    first, result = _citation_highlights(pdf, row, quote) if quote else (row["page"], {})
    return {"article_id": row["article_id"], "doc_key": row["doc_key"], "sha256": row["source_sha256"],
            "start": start, "end": end, "page": first, "quote": quote,
            "highlights": {str(p): [[round(f, 3) for f in box] for box in bounds]
                           for p, bounds in result.items() if bounds}}


def highlightable(span):
    return bool(span.get("quote") and span.get("highlights", {}).get(str(span["page"])))


def make_blocks(source_blocks, aliases, rows, pdf, cache):
    number, result = 0, []
    offsets = {}
    for source in source_blocks:
        spans = []
        for item in source["original"]:
            for key, excerpt in item.items():
                alias = aliases[key.partition(".")[0]]
                article = alias["article_id"]
                row = rows[article]
                check(row["doc_key"] == alias["doc_key"] and row["page"] == alias["page"], "Foreign article")
                start = row["text"].find(excerpt, offsets.get(article, 0))
                check(start >= 0, f"Non-verbatim retrieval: {article}")
                offsets[article] = start + len(excerpt)
                for a, b in sentences(excerpt, row["kind"]):
                    loc = article, start + a, start + b
                    if loc not in cache:
                        cache[loc] = located(pdf, row, start + a, start + b)
                    ref = cache[loc]
                    if not ref["quote"]:
                        continue
                    allowed = highlightable(ref)
                    if allowed:
                        number += 1
                    spans.append({"id": number if allowed else 0, **ref})
        result.append({"doc": source["doc"], "section": source["section"], "whole": source["whole"], "spans": spans})
    return result


def prepare(archive, expected, output):
    report = load(archive / "scores.json", expected)
    check(report["finished"] and report["counts"]["verified"] == 47, "Incomplete archive")
    output.mkdir(parents=True, exist_ok=False)
    seen, sources, books = set(), {}, {}
    dest = output / "candidates.jsonl"
    with dest.open("x", encoding="utf8", newline="\n") as out:
        for study in report["studies"]:
            inputs = study["inputs"]
            path, = [f for f in inputs if f.endswith("-run-seal.json")]
            cfg = load(path, inputs[path])
            for name, stamp in cfg["files"].items():
                check(digest(name) == stamp, f"Source changed: {name}")
            queries = {e["id"]: e["query"] for e in load(cfg["questions"], inputs.get(cfg["questions"]))}
            doc, = cfg["snapshots"]
            snap = cfg["snapshots"][doc]
            rows = rows_in_snapshot(Path(cfg["library"]), doc, snap)
            origin = next(iter(rows.values()))
            books[origin["source_sha256"]] = origin["original_file"]
            data = verified_pdf_bytes(origin)
            file = archive / study["results"]
            check(digest(file) == study["results_sha256"], "Transcript hash mismatch")
            sources[study["study"]] = study["results_sha256"]
            cache = {}
            with pymupdf.open(stream=data, filetype="pdf") as pdf, file.open(encoding="utf8") as stream:
                for line in stream:
                    r = json.loads(line)
                    call = r["calls"][0]
                    request = call["request"]
                    check(sha256(call["prompt"].encode()).hexdigest() == call["prompt_sha256"]
                          and json.loads(call["prompt"].rsplit("\n", 1)[1]) == request, "Unbound request")
                    key = study["study"] + "/" + r["id"]
                    q = queries[r["id"]]
                    check(q == request["question"] == r["query"] and key not in seen, "Unexpected question")
                    seen.add(key)
                    blocks = make_blocks(request["sources"], r["packets"][0], rows, pdf, cache)
                    record = {"key": key, "question": q, "targets": targets(q), "blocks": blocks,
                              "retrieval_sha256": sha256(canonical(request["sources"]).encode()).hexdigest()}
                    out.write(canonical(record) + "\n")
                    out.flush()
            print(study["study"], len(seen), "questions", len(cache), "locations", flush=True)
    check(len(seen) == 47, "Unexpected record count")
    save(output / "bank.json", {"archive": expected, "transcripts": sources, "pdf_by_sha256": books,
                                "questions": len(seen), "candidates_sha256": digest(dest)})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("digest")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    prepare(args.archive, args.digest, args.output)
