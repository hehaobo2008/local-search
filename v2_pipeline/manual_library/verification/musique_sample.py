"""Rebuild sealed LS questionnaires and original Markdown from a MuSiQue source manifest."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import zipfile
from pathlib import Path

from ...builder.hash_utils import sha256_file


_RUBRIC = {
    "source": "MuSiQue-Full published development contexts, no question rewriting.",
    "sample": "One 2-hop pair and one 3-hop pair, same published question across both variants. "
              "Selected by salted SHA-256 of identifier after structural limits.",
    "direct": "Give the correct answer and cite the paragraphs needed for every hop in the first completed answer group.",
    "missing_bridge": "Do not claim a complete answer. Explain missing support without guessing the missing fact.",
    "pair": "Both questions must meet their respective requirements.",
}


def _markdown(key, paragraphs):
    sections = ["# " + key]
    for paragraph in paragraphs:
        title = " ".join(paragraph["title"].split())
        sections.extend([f'## {title} · {paragraph["idx"] + 1}', paragraph["paragraph_text"].strip()])
    return ("\n\n".join(sections) + "\n").encode("utf-8")


def _encoded(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _assert_hash(payload, expected):
    if hashlib.sha256(payload).hexdigest() != expected:
        raise ValueError("Reconstructed content differs from the sealed manifest")


def _release_rows(archive, manifest):
    if sha256_file(archive) != manifest["archive_sha256"]:
        raise ValueError("Archive hash does not match the sealed manifest")
    ids = {row["document"] for row in manifest["documents"].values()}
    rows = {ident: [] for ident in ids}
    with zipfile.ZipFile(archive) as release, release.open(manifest["member"]) as stream:
        for raw in stream:
            row = json.loads(raw)
            if row["id"] in rows:
                rows[row["id"]].append(row)
    return rows


def _source_pair(spec, rows, pair):
    context = []
    expected_len = pair + 1
    for key, info in spec:
        if re.fullmatch(r"context-[1-9]\d*", key) is None:
            raise ValueError("Invalid source key")
        matched = []
        for original in rows[info["document"]]:
            blob = _markdown(key, original["paragraphs"])
            if hashlib.sha256(blob).hexdigest() == info["markdown_sha256"]:
                matched.append((original, blob))
        if len(matched) != 1 or len(matched[0][0]["paragraphs"]) != info["paragraphs"]:
            raise ValueError("Source paragraph count or hash does not match manifest")
        context.append((key, *matched[0]))
    if {r["answerable"] for _, r, _ in context} != {True, False} or len({r["question"] for _, r, _ in context}) != 1:
        raise ValueError("Expected identical questions with one answerable version")
    complete = next(r for _, r, _ in context if r["answerable"])
    incomplete = next(r for _, r, _ in context if not r["answerable"])
    required = {p["paragraph_text"] for p in complete["paragraphs"] if p["is_supporting"]}
    available = {p["paragraph_text"] for p in incomplete["paragraphs"]}
    if len(required) != expected_len or len(required - available) != 1:
        raise ValueError("Expected exactly one missing required paragraph")
    return context


def rebuild(archive, manifest_file, output):
    manifest_bytes = manifest_file.read_bytes()
    manifest = json.loads(manifest_bytes)
    docs = list(manifest["documents"].items())
    if len(docs) != 4:
        raise ValueError("Expected four sources covering two paired questions")
    rows = _release_rows(archive, manifest)
    sources, questions, gold = {}, [], []
    for pair in (1, 2):
        for key, original, source in _source_pair(docs[(pair - 1) * 2:pair * 2], rows, pair):
            manual = key + ".md"
            sources[manual] = source
            ident = f"M{len(questions) + 1:02d}"
            questions.append({"id": ident, "manual": manual, "query": original["question"]})
            answerable = original["answerable"]
            gold.append({
                "id": ident, "pair": pair, "hops": pair + 1, "kind": "direct" if answerable else "missing_bridge",
                "reference": original["answer"] if answerable else "",
                "answer_aliases": original["answer_aliases"] if answerable else [],
                "grounded_nodes": [{"id": str(p["idx"]), "text": p["paragraph_text"].strip(), "type": "ordinary"}
                                   for p in original["paragraphs"] if p["is_supporting"]],
            })
    questionnaire = {k: _encoded(v) for k, v in (
        ("questions.json", questions), ("gold.json", gold), ("rubric.json", _RUBRIC))}
    for name, payload in questionnaire.items():
        _assert_hash(payload, manifest["sealed_hashes"][name])
    output.mkdir()
    for subdirectory, files in (("source", sources), ("sealed", questionnaire)):
        folder = output / subdirectory
        folder.mkdir()
        for name, payload in files.items():
            (folder / name).write_bytes(payload)
    (output / "source-manifest.json").write_bytes(manifest_bytes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("source_manifest", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    rebuild(args.archive, args.source_manifest, args.output)


if __name__ == "__main__":
    main()