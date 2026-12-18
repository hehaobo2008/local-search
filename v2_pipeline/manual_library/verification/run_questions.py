"""Replay a question-only questionnaire through the installed PC product. No expected answers are read."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from ...builder.hash_utils import sha256_file
from ...eval.contract import validate_answer_group
from ..catalog import Catalog


def verify_group_locations(group, catalog):
    from ..proof import PRINTED_NOTE, _spans
    admitted = {}
    optical = set()
    for item in group["items"]:
        source = catalog.get(item["article_id"])
        sid = item["source_id"]
        passage = {"id": sid, "text": source["text"], "kind": source.get("kind"),
                   "location": source["locator"], "pages": source.get("pages")}
        _, spans = _spans([passage])
        legacy = {}
        if len(passage["pages"] or ()) > 1 and PRINTED_NOTE.search(passage["text"]):
            _, legacy = _spans([{**passage, "pages": None}])
        if source.get("kind") == "optical":
            optical.add(sid)
        for segment in item.get("segments", []):
            key = segment["key"]
            versions = [version[key] for version in (spans, legacy) if key in version]
            if not versions:
                raise ValueError("引用片段编号不属于该原文")
            if not any((start, end, text[start:end]) == (segment["start"], segment["end"], segment["quote"])
                       for _, text, start, end in versions):
                raise ValueError("引用位置没有对回本条原文")
            admitted[key] = sid
    steps = group.get("steps", []) if group["completeness"] == "COMPLETE" else group.get("verified_steps", [])
    for step in [*steps, *group.get("candidate_steps", [])]:
        keys = step.get("source_keys", [])
        if (not keys or not set(keys) <= admitted.keys()
                or {admitted[k] for k in keys} != set(step["source_ids"])
                or optical.intersection(step["source_ids"])):
            raise ValueError("步骤缺少已核验的文字层依据")


def main():
    parser = argparse.ArgumentParser(description="用锁定的手册库运行独立问卷")
    parser.add_argument("questions", type=Path)
    parser.add_argument("freeze", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--library", type=Path, required=True)
    args = parser.parse_args()
    frozen = json.loads(args.freeze.read_text(encoding="utf-8"))
    repo = Path(__file__).resolve().parents[3]
    for name, expected in frozen["code_files"].items():
        if sha256_file(repo / name) != expected:
            raise ValueError("运行代码与冻结版本不一致")
    if sha256_file(args.questions) not in frozen["question_hashes"]:
        raise ValueError("问卷与预先登记的文件不一致")
    if args.output.exists():
        raise ValueError("结果文件已存在")
    model = frozen.get("answer_model")
    if model:
        from ...eval.local_model import local_gguf_client
        _, digest = local_gguf_client(model["name"], "manual_answer")
        if digest != model["manifest_sha256"]:
            raise ValueError("本机问答模型与冻结版本不一致")
    questionnaires = json.loads(args.questions.read_text(encoding="utf-8"))
    if any(set(q) != {"id", "manual", "query"} for q in questionnaires):
        raise ValueError("问卷只接受编号、原件名和问题")
    if len({q["id"] for q in questionnaires}) != len(questionnaires):
        raise ValueError("问卷编号重复")
    by_manual = {}
    for q in questionnaires:
        by_manual.setdefault(q["manual"], []).append(q)
    catalog = Catalog(args.library)
    try:
        active = {r["doc_key"]: r for r in catalog.documents()}
        records = []
        for original, questions in by_manual.items():
            known = frozen["manuals"][original]
            key = known["doc_key"]
            current = active[key]
            folder = Path(current["original_file"]).parent
            for file, expected in known["files"].items():
                if sha256_file(folder / file) != expected:
                    raise ValueError("索引或原件在冻结后已更改")
            if current["snapshot_id"] != known["snapshot_id"]:
                raise ValueError("活动版本在冻结后已更改")
            command = [sys.executable, "-X", "utf8", "-m",
                       "v2_pipeline.manual_library.verification.offline_cli", "--library",
                       str(args.library), "--json", "ask", "--doc-key", key]
            if model:
                command.extend(("--model", model["name"]))
            start = time.perf_counter()
            replay = subprocess.run(command, input="".join(q["query"] + "\n" for q in questions),
                                    encoding="utf-8", capture_output=True, env={**os.environ, "PYTHONUTF8": "1"})
            if replay.returncode:
                raise RuntimeError(replay.stderr[:2000])
            answers = [json.loads(line) for line in replay.stdout.splitlines() if line]
            if len(questions) != len(answers):
                raise ValueError("回答与问卷数量不符")
            for q, answer in zip(questions, answers):
                if q["query"] != answer["query"]:
                    raise ValueError("回答与提问顺序不符")
                errors = validate_answer_group(answer, {r["article_id"] for r in answer["candidates"]})
                if errors:
                    raise ValueError(errors)
                for group in answer["groups"]:
                    for item in group["items"]:
                        original_row = catalog.get(item["article_id"])
                        if (not original_row or original_row["doc_key"] != key or
                                original_row["version_id"] != current["version_id"] or
                                original_row["text"] != item["full_text"] or
                                item["snippet"] not in original_row["text"]):
                            raise ValueError("回答不能回到当前手册的精确原文")
                    verify_group_locations(group, catalog)
                records.append({"id": q["id"], "manual": original, "answer": answer,
                                "audit": json.loads(replay.stderr.splitlines()[-1])})
            print(f"{original}　{len(questions)} 个回答　{time.perf_counter() - start:.1f} 秒", flush=True)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(records, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        print(sha256_file(args.output))
    finally:
        catalog.close()


if __name__ == "__main__":
    main()
