"""Model-independent packing. Both tokenizers must admit the *same* uncut blocks."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path

from tokenizers import Tokenizer

from .core import INSTRUCTION, message, render_block
from .pool import canonical, check, digest, load, save

MODELS = {"9b": "ls-research-qwen35:9b", "4b": "ls-research-qwen3-4b:2507",
          "1.7b": "ls-research-qwen3:1.7b-q4"}


def prompt(body, tier):
    suffix = "" if tier == "4b" else "<think>\n\n</think>\n\n"
    return ("<|im_start|>system\n" + INSTRUCTION + "<|im_end|>\n<|im_start|>user\n" + body
            + "<|im_end|>\n<|im_start|>assistant\n" + suffix)


def output_budget(asks):
    return 48 + 44 * len(asks)


class Budget:
    def __init__(self, q3, q35):
        self.paths = {"qwen3": q3, "qwen35": q35}
        self.q3 = Tokenizer.from_file(str(q3))
        self.q35 = Tokenizer.from_file(str(q35))
        for tokenizer in (self.q3, self.q35):
            tokenizer.no_truncation()
            tokenizer.no_padding()

    def counts(self, text):
        return {k: len((self.q35 if k == "9b" else self.q3).encode(prompt(text, k),
                                                                  add_special_tokens=False).ids)
                for k in MODELS}

    def pack(self, record, ctx):
        blocks = record["blocks"]
        snippets = [render_block(b) for b in blocks]
        asks, question = record["targets"], record["question"]
        free = ctx - output_budget(asks) - 24

        def choose(order):
            ids, counts = [], {}
            for i in order:
                if not any(part["id"] for part in blocks[i]["spans"]):
                    continue
                body = message(question, asks, (snippets[n] for n in [*ids, i]))
                lengths = self.counts(body)
                if max(lengths.values()) <= free:
                    ids.append(i)
                    counts = lengths
            return ids, counts

        # No truncation, no gold: preserve rank. Only unread blocks get priority in the fallback.
        order = list(range(len(blocks)))
        first, lengths = choose(order)
        second, extra = choose([i for i in order if i not in first] + first)
        schedule, counts = [first], [lengths]
        if set(second) - set(first):
            schedule.append(second)
            counts.append(extra)
        return {"key": record["key"], "budget": ctx, "indices": schedule,
                "counts": counts, "max_output": output_budget(asks)}


def window(record, plan):
    check(record["key"] == plan["key"], "Unexpected question order")
    return {"question": record["question"], "targets": record["targets"],
            "rounds": [[record["blocks"][i] for i in ids] for ids in plan["indices"]]}


def bank(path):
    meta = load(path / "bank.json")
    src = path / "candidates.jsonl"
    check(digest(src) == meta["candidates_sha256"], "Candidate bank changed")
    records = [json.loads(line) for line in src.read_text("utf8").splitlines()]
    check(len(records) == len({r["key"] for r in records}) == meta["questions"], "Incomplete bank")
    return records


def freeze(path, costs, contexts):
    records = bank(path)
    output = {"bank_sha256": digest(path / "bank.json"), "instruction": INSTRUCTION,
              "models": MODELS, "tokenizers": {k: digest(v) for k, v in costs.paths.items()},
              "contexts": {}}
    for ctx in contexts:
        rows = []
        for entry in records:
            plan = costs.pack(entry, ctx)
            sample = window(entry, plan)
            plan["question_and_evidence_sha256"] = sha256(canonical(sample).encode()).hexdigest()
            rows.append(plan)
        print(ctx, len(rows), "questions,", sum(len(r["indices"]) > 1 for r in rows), "have a second window,",
              sum(not r["indices"][0] for r in rows), "without a fitting block")
        output["contexts"][str(ctx)] = rows
    save(path / "windows.json", output)
    print("Windows SHA-256", digest(path / "windows.json"))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("path", type=Path)
    ap.add_argument("q3", type=Path)
    ap.add_argument("q35", type=Path)
    args = ap.parse_args()
    freeze(args.path, Budget(args.q3, args.q35), [2048, 4096])
