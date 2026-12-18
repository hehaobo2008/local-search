"""Run pinned, local Q4 models on a sealed set of identical per-round inputs."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import median
import time

from ..eval import local_model as service
from .budget import MODELS, bank, prompt, window
from .core import INSTRUCTION, answer
from .pool import canonical, check, digest, highlightable, load, save


def model_info(tier):
    check(service._service_is_local(), "Use a loopback Ollama server")
    name = MODELS[tier]
    tag = next((x for x in service._http_json("/api/tags")["models"] if x["name"] == name), None)
    check(tag is not None, "Local GGUF is missing")
    info = service._http_json("/api/show", {"model": name})
    check(info["details"]["quantization_level"] == "Q4_K_M", "Unexpected quantization")
    source, = (line[5:] for line in info["modelfile"].splitlines() if line.startswith("FROM "))
    return {"name": name, "digest": tag["digest"], "weight_sha256": source.split("sha256-")[-1],
            "quant": "Q4_K_M", "ollama": service._http_json("/api/version")["version"]}


def unique_fields(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("Model returned duplicate fields")
    return values


def infer(tier, ctx, plan, body, schema, calls):
    n = len(calls)
    limit = plan["max_output"]
    text = prompt(body, tier)
    options = {"num_ctx": ctx, "num_predict": limit, "temperature": 0, "seed": 42, "repeat_penalty": 1.0}
    request = {"model": MODELS[tier], "prompt": text, "format": schema, "raw": True, "think": False,
               "options": options, "keep_alive": "15m", "stream": False}
    start = time.perf_counter()
    result = service._http_json("/api/generate", request, timeout=240)
    elapsed = round((time.perf_counter() - start) * 1000, 3)
    emitted = result.get("response", "")
    length = result.get("prompt_eval_count", 0)
    expected = plan["counts"][n][tier]
    check(result.get("model") == MODELS[tier] and result.get("done") and length > 0, "Invalid local inference")
    check(length + limit <= ctx and abs(length - expected) <= 8, f"Input changed: {length} versus {expected}")
    try:
        parsed = json.loads(emitted, object_pairs_hook=unique_fields) if result["done_reason"] == "stop" else None
    except (ValueError, TypeError):
        parsed = None
    call = {"hop": n + 1, "request_sha256": sha256(canonical(request).encode()).hexdigest(),
            "input_sha256": sha256(canonical([body, schema]).encode()).hexdigest(),
            "estimated_tokens": expected, "prompt_tokens": length, "output_tokens": result.get("eval_count"),
            "reason": result["done_reason"], "response": emitted, "elapsed_ms": elapsed,
            **{k + "_ms": round(result.get(k + "_duration", 0) / 1e6, 3)
               for k in ("load", "prompt_eval", "eval", "total")}}
    calls.append(call)
    return parsed


def run(path, output, tier, ctx, stamp):
    path, output = path.resolve(), output.resolve()
    plans = load(path / "windows.json", stamp)
    records = bank(path)
    check(plans["bank_sha256"] == digest(path / "bank.json"), "Changed input bank")
    check(plans["instruction"] == INSTRUCTION and plans["models"] == MODELS, "Changed protocol")
    schedule = plans["contexts"][str(ctx)]
    identity = model_info(tier)
    code = {name: digest(Path(__file__).with_name(name)) for name in ("core.py", "budget.py", "pool.py", "benchmark.py")}
    setup = {"tier": tier, "ctx": ctx, "windows_sha256": stamp, "model": identity, "source": code}
    output.mkdir(parents=True, exist_ok=True)
    if (output / "setup.json").exists():
        check(load(output / "setup.json") == setup, "Cannot resume a different experiment")
    else:
        save(output / "setup.json", setup)
    dest = output / "records.jsonl"
    previous = [json.loads(s) for s in dest.read_text("utf8").splitlines()] if dest.exists() else []
    check([r["key"] for r in previous] == [p["key"] for p in schedule[:len(previous)]], "Unexpected prefix")
    check(not (output / "complete.json").exists(), "Run already sealed")
    service._http_json("/api/generate", {"model": MODELS[tier], "stream": False, "keep_alive": "15m",
                                        "options": {"num_ctx": ctx}}, timeout=240)
    rows = list(previous)
    with dest.open("a", encoding="utf8", newline="\n") as out:
        for idx, (record, plan) in enumerate(zip(records, schedule, strict=True)):
            if idx < len(previous):
                continue
            packet = window(record, plan)
            check(sha256(canonical(packet).encode()).hexdigest() == plan["question_and_evidence_sha256"],
                  "Evidence changed")
            calls = []
            start = time.perf_counter()
            result = answer(packet, lambda b, s: infer(tier, ctx, plan, b, s, calls), highlightable)
            ms = round((time.perf_counter() - start) * 1000, 3)
            check(len(calls) <= 2, "Too many calls")
            row = {"key": record["key"], "card": result, "calls": calls, "elapsed_ms": ms}
            out.write(canonical(row) + "\n")
            out.flush()
            rows.append(row)
            print(tier, ctx, idx + 1, row["key"], result["status"], len(calls), ms, flush=True)
    check(identity == model_info(tier), "Model changed during run")
    check(all(digest(Path(__file__).with_name(k)) == v for k, v in code.items()), "Reader changed during run")
    check(len(rows) == len(records), "Incomplete run")
    save(output / "complete.json", {"rows": len(rows), "calls": sum(len(r["calls"]) for r in rows),
         "elapsed_median_ms": median(r["elapsed_ms"] for r in rows),
         "records_sha256": digest(dest), "setup_sha256": digest(output / "setup.json")})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bank", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("model", choices=MODELS)
    parser.add_argument("ctx", type=int, choices=[2048, 4096])
    parser.add_argument("windows_sha")
    args = parser.parse_args()
    run(args.bank, args.output, args.model, args.ctx, args.windows_sha)
