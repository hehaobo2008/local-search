"""DEV evidence lookup after resolving an ordered stage or a defined activity."""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .contract import ARTICLE_RE, cn_number_to_int, normalize_unicode_digits
from .db_corpus import load_db_bundle
from .dev_definition_bridge_probe import predict_definition_bridge
from .dev_qualification_age_probe import (
    load_qualification_profiles,
    predict_qualification_age,
)
from .formal_model import require_target_model
from .formal_retrieval import DbRetriever
from .local_model import OllamaClient


NUMERAL = r"[0-9零一二两三四五六七八九十百]+"
NUMBERED_STEP = re.compile(rf"第({NUMERAL})(?:个|道|段|步|关|阶段)")
FIRST_STEP = re.compile(r"(?:头一个|头一关|第一关|最先|最早|最前面|开头那)")
LAST_STEP = re.compile(r"(?:最后|收尾|末尾|末关)")
SEQUENCE = re.compile(
    rf"(?P<topic>[\u3400-\u9fff]{{2,32}}?)(?:分为|划分为|依次为)"
    rf"(?P<labels>[^。；\r\n]{{4,100}}?)(?P<count>{NUMERAL})个(?:阶段|步骤|环节)"
)
ORGANIZER = re.compile(r"谁(?:负责|组织|牵头)|由谁|(?:哪[个家一]?)部门(?:负责|组织|牵头)")
INSPECTION = re.compile(r"查验|核查|核对|核实|检查|查什么")
EXTRA_REQUEST = re.compile(r"(?:分|有|总共|一共|共)(?:为)?(?:多少|几)个?(?:阶段|环节|步骤)")
SEQUENCE_EXCEPTION = re.compile(
    r"(?P<conditions>[^。；\r\n]{2,80}?)可以(?:适当)?(?:合并|简化|调整|省略)[^。；\r\n]{0,25}(?:阶段|步骤|环节)"
)
PARTIAL = "PARTIAL"


@dataclass(frozen=True)
class StageSequence:
    article_id: str
    doc_id: str
    version_id: str
    topic: str
    labels: tuple[str, ...]
    quote: str
    exception_applies: bool


def _intent(question: str) -> tuple[int, str] | None:
    question = normalize_unicode_digits(question)
    if len(re.findall(r"[?？]", question)) != 1 or EXTRA_REQUEST.search(question):
        return None
    positions = [cn_number_to_int(match.replace("两", "二")) for match in NUMBERED_STEP.findall(question)]
    if FIRST_STEP.search(question):
        positions.append(1)
    if LAST_STEP.search(question):
        positions.append(-1)
    facets = [name for name, pattern in (("organizer", ORGANIZER), ("inspection", INSPECTION))
              if pattern.search(question)]
    if len(set(positions)) != 1 or len(facets) != 1:
        return None
    return positions[0], facets[0]


def _sequences(clauses: list[dict], question: str) -> list[StageSequence]:
    sequences = {}
    for clause in clauses:
        text = ARTICLE_RE.sub("", clause["text"], count=1) if ARTICLE_RE.match(clause["text"]) else clause["text"]
        for match in SEQUENCE.finditer(text):
            topic = match["topic"]
            if len(topic) < 4 or topic[-4:] not in question:
                continue
            labels = tuple(
                label.strip() for label in re.split(r"、|，|和|及", match["labels"]) if label.strip()
            )
            count = cn_number_to_int(match["count"].replace("两", "二"))
            if count != len(labels) or count < 2 or len(set(labels)) != len(labels):
                continue
            if any(not re.fullmatch(r"[\u3400-\u9fff]{2,12}", label) for label in labels):
                continue
            nearby = text[match.end():].lstrip("。；\r\n ").split("。", 1)[0]
            exception = SEQUENCE_EXCEPTION.search(nearby)
            condition_words = re.split(r"、|，|或|和|及", exception["conditions"]) if exception else []
            exception_applies = any(len(word.strip()) >= 2 and word.strip()[:2] in question
                                    for word in condition_words)
            key = (clause["doc_id"], clause["version_id"], topic, labels)
            if key not in sequences or exception_applies:
                sequences[key] = StageSequence(clause["article_id"], *key, match.group(), exception_applies)
    return list(sequences.values())


def _rule_claim(sequence: StageSequence, stage: str, facet: str, text: str) -> tuple[str, str] | None:
    if facet == "organizer":
        predicate = r"由(?P<answer>[^，；。]{2,40}?)(?:按照[^，；。]{2,24})?(?:负责)?组织(?:实施|开展)?"
    else:
        predicate = r"是对(?P<answer>[^。；\r\n]{2,120}?)进行(?:检查|核查|查验)(?:确认)?的(?:过程|环节)"
    stage_pattern = re.compile(rf"(?P<prefix>[\u3400-\u9fff]{{0,20}}){re.escape(stage)}{predicate}")
    for sentence in re.split(r"[。；\r\n]", text):
        sentence = ARTICLE_RE.sub("", sentence, count=1).strip() if ARTICLE_RE.match(sentence) else sentence.strip()
        match = stage_pattern.fullmatch(sentence)
        if match and (not match["prefix"] or sequence.topic.startswith(match["prefix"])):
            return match["answer"].strip(), match.group()
    return None


def predict_stage_chain(question: str, retriever: DbRetriever, hop1: list[dict]) -> dict:
    """Read the question and ranked clauses only. Labels and target ids are absent."""
    intent = _intent(question)
    if intent is None:
        return {"status": "UNHANDLED", "reason": "outside_single_stage_intent"}
    position, facet = intent
    bundle = retriever.bundle
    sequences = _sequences([bundle.clause(row["article_id"]) for row in hop1[:4]], question)
    if len(sequences) != 1:
        return {"status": PARTIAL, "reason": "sequence_unresolved"}
    sequence = sequences[0]
    if sequence.exception_applies:
        return {"status": PARTIAL, "reason": "sequence_exception_applies"}
    if position == 0 or position > len(sequence.labels):
        return {"status": PARTIAL, "reason": "ordinal_out_of_range"}
    stage = sequence.labels[-1 if position == -1 else position - 1]
    prefix = "组织 牵头" if facet == "organizer" else "检查 核查 确认"
    bridge_query = f"{stage} {prefix}"
    search = retriever.ranking_bm25(bridge_query, top_k=12)
    claims = {}
    for row in search:
        clause = bundle.clause(row["article_id"])
        if row["article_id"] == sequence.article_id or (clause["doc_id"], clause["version_id"]) != (
            sequence.doc_id, sequence.version_id
        ):
            continue
        claim = _rule_claim(sequence, stage, facet, clause["text"])
        if claim is not None:
            claims.setdefault(claim[0], (row["article_id"], claim[1], row["rank"]))
    premise = {"article_id": sequence.article_id, "quote": sequence.quote}
    diagnostics = {
        "bridge": stage, "bridge_query": bridge_query, "premise": premise,
        "second_search_top12": [row["article_id"] for row in search],
    }
    if len(claims) != 1:
        return {"status": PARTIAL, "reason": "same_version_rule_unresolved", **diagnostics}
    answer, (rule_id, quote, rank) = next(iter(claims.items()))
    return {
        "status": "COMPLETE", "answer": answer, **diagnostics,
        "rule": {"article_id": rule_id, "quote": quote, "rank": rank},
        "outside_first_hop": rule_id not in {row["article_id"] for row in hop1},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--builder-artifacts", required=True)
    parser.add_argument("--questions", type=Path, required=True)
    parser.add_argument("--predictions", type=Path, required=True)
    parser.add_argument("--qualification-profile", type=Path,
                        help="Optional JSON profile for the qualification-age branch")
    definition = parser.add_mutually_exclusive_group()
    definition.add_argument("--model", help="Replay the original defined-activity probe with the pinned local model")
    definition.add_argument("--grounded-definition", action="store_true",
                            help="Enable literal work and prerequisite checks for the defined-activity probe")
    args = parser.parse_args(argv)
    questions = json.loads(args.questions.read_text(encoding="utf-8"))
    if not isinstance(questions, list) or not questions or any(
        not isinstance(row, dict) or row.keys() != {"qid", "question"}
        or any(not isinstance(value, str) or not value.strip() for value in row.values())
        for row in questions
    ) or len({row["qid"] for row in questions}) != len(questions):
        parser.error("questions must contain unique qid and question strings only")
    profiles = None
    if args.qualification_profile is not None:
        try:
            profiles = load_qualification_profiles(args.qualification_profile)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    bundle = load_db_bundle(args.builder_artifacts)
    retriever = DbRetriever(bundle)
    client = None
    if args.model:
        require_target_model(args.model, stage="dev_structured_bridge")
        client = OllamaClient("dev_structured_bridge", args.model, timeout=90)
    outputs = {}
    for row in questions:
        question = row["question"]
        first = retriever.ranking_rrf(question, top_k=10)
        prediction = predict_stage_chain(question, retriever, first)
        if prediction["status"] == "UNHANDLED" and (
            client is not None or args.grounded_definition or profiles is not None
        ):
            activity = predict_definition_bridge(question, retriever, first, client)
            if activity["status"] != "UNHANDLED":
                prediction = activity
        if prediction["status"] == "UNHANDLED" and profiles is not None:
            qualification = predict_qualification_age(question, retriever, first, profiles)
            if qualification["status"] != "UNHANDLED":
                prediction = qualification
        outputs[row["qid"]] = {
            "question": question, "hop1": [hit["article_id"] for hit in first],
            **prediction,
        }
    result = {"scope": "DEV only", "db_sha256": bundle.identity["db_sha256"], "predictions": outputs}
    args.predictions.parent.mkdir(parents=True, exist_ok=True)
    args.predictions.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                                encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
