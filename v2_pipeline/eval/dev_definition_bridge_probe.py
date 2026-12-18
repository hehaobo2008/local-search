"""DEV-only bridge from an activity description to its stated prerequisite."""

from __future__ import annotations

import re

from .contract import ARTICLE_RE
from .formal_retrieval import DbRetriever
from .local_model import OllamaClient


DEFINITION = re.compile(
    r"(?:本[\u3400-\u9fff]{2,8}所称|所谓)(?P<name>[\u3400-\u9fff]{2,25})"
    r"[，,]?(?:是指|指|系指)(?P<description>[^。；\r\n]{8,240})"
)
ASKS_PREREQUISITE = re.compile(r"(?:什么|(?<=到)哪|哪一步|何时)[^?？]{0,36}(?:才能|方可)")
PRIOR_REQUEST = re.compile(r"什么|哪[些个一几家种]|几(?:个|步|类)|谁|如何|怎么|何时")
SCOPE_EXCEPTION = re.compile(r"简易|简化|特殊情形|例外")
CJK_RUN = re.compile(r"[\u3400-\u9fff]+")
RECORD_NOUNS = r"成果|结果|记录|材料|报告|文件|数据"
RECORD_IN_CONDITION = re.compile(RECORD_NOUNS)
WAITING_RECORD = re.compile(
    rf"(?:{RECORD_NOUNS})"
    r"(?:得|要|须|需要)?(?:达到|走到|办到|做到|到|达|经过|完成)?\s*$"
)


def _model_choice(context: str, options: dict, client: OllamaClient) -> tuple[str | None, dict]:
    menu = "\n".join(f"{key}：{match['name']}；{match['description']}"
                     for key, (_, match) in options.items())
    prompt = (
        "在选项中选题面所问的工作叫什么，只做定义匹配。"
        "要找的是一件什么时候才可开始的工作本身，区别于它需要等待的前置工作。不要回答时间。"
        "例如‘得等检测结果出来才能开始装设备’要匹配安装，不匹配检测。"
        "如果选项都没有描述那件工作，就填 NONE。只能输出 JSON。"
        "\n工作描述：" + context + "\n可选定义：\n" + menu + "\nchoice 是选项代码。"
    )
    schema = {"type": "object", "properties": {
        "choice": {"type": "string", "enum": [*options, "NONE"]},
    }, "required": ["choice"]}
    call = client.generate(prompt, format_schema=schema, max_tokens=49, temperature=0)
    choice = call.parsed.get("choice") if isinstance(call.parsed, dict) else None
    diagnostics = {"selector_call": call.as_log()}
    if not isinstance(choice, str) or choice not in options or call.error or call.invalid_reason:
        return None, diagnostics
    return choice, diagnostics


def _bigrams(text: str) -> set[str]:
    return {run[index:index + 2] for run in CJK_RUN.findall(text)
            for index in range(len(run) - 1)}


def _unique_phrases(text: str, options: dict) -> dict[str, list[str]]:
    """Return merged literal matches unique to one competing definition."""
    vocabularies = {key: _bigrams(match["description"]) for key, (_, match) in options.items()}
    phrases = {}
    for key, vocabulary in vocabularies.items():
        common = set().union(*(terms for other, terms in vocabularies.items() if other != key))
        unique = vocabulary - common
        matches = set()
        for run in CJK_RUN.findall(text):
            # One contiguous run of overlapping bigrams counts as one phrase.
            start = None
            distinctive = False
            for index in range(len(run)):
                term = run[index:index + 2]
                if term in vocabulary:
                    if start is None:
                        start = index
                    distinctive |= term in unique
                elif start is not None:
                    if distinctive:
                        matches.add(run[start:index + 1])
                    start = None
                    distinctive = False
        phrases[key] = sorted(matches)
    return phrases


def _supports_waiting_object(waiting: str, answer: str, choice: str, options: dict) -> dict:
    # The prerequisite must name a second activity defined in the same article.
    first, _ = options[choice]
    related = {}
    for key, (clause, definition) in options.items():
        name = definition["name"]
        if key == choice or clause["article_id"] != first["article_id"]:
            continue
        for length in range(len(name), 1, -1):
            if answer.startswith(name[-length:]):
                related[key] = answer[length:]
                break
    phrases = _unique_phrases(waiting, options)
    found = [key for key, matches in phrases.items() if matches]
    # An overlap on the field (e.g. geology) alone does not establish a
    # reference to the result or record being checked.
    record_named = any(RECORD_IN_CONDITION.match(value) for value in related.values())
    record_supported = not record_named or bool(WAITING_RECORD.search(waiting))
    return {"supported": len(related) == 1 and found == list(related) and record_supported,
            "condition_definitions": list(related), "waiting_phrases": phrases,
            "record_supported": record_supported}


def predict_definition_bridge(question: str, retriever: DbRetriever, hop1: list[dict],
                              client: OllamaClient | None = None) -> dict:
    parts = re.split(r"[，,；;]", question)
    context = "，".join(parts[:-1])
    ask = ASKS_PREREQUISITE.search(parts[-1])
    if (
        not context or len(re.findall(r"[?？]", question)) != 1
        or ask is None or PRIOR_REQUEST.search(context)
    ):
        return {"status": "UNHANDLED", "reason": "outside_single_prerequisite_intent"}

    bundle = retriever.bundle
    options = {}
    for row in hop1[:4]:
        clause = bundle.clause(row["article_id"])
        for match in DEFINITION.finditer(clause["text"]):
            options[f"X{len(options) + 1}"] = (clause, match)
    if not options:
        return {"status": "PARTIAL", "reason": "definition_unresolved"}
    prediction = {"options": {key: match["name"] for key, (_, match) in options.items()}}
    if client is not None:
        choice, diagnostics = _model_choice(context, options, client)
        prediction.update(diagnostics)
    else:
        phrases = _unique_phrases(context, options)
        supported = [key for key, matches in phrases.items() if matches]
        prediction["definition_phrases"] = phrases
        choice = supported[0] if len(supported) == 1 and len(phrases[supported[0]]) >= 2 else None
    if choice is None:
        return {"status": "PARTIAL", "reason": "definition_unresolved", **prediction}
    first, definition = options[choice]
    name = definition["name"]
    if name in question:
        return {"status": "UNHANDLED", "reason": "already_named", **prediction}

    bridge_query = f"{name} 开展 开始 之前 前置条件"
    search = retriever.ranking_bm25(bridge_query, top_k=12)
    predicate = re.compile(re.escape(name) + r"在(?P<condition>[^，。；\r\n]{2,65})后(?:方可|才能)?开展")
    claims = {}
    for row in search:
        clause = bundle.clause(row["article_id"])
        if row["article_id"] == first["article_id"] or (clause["doc_id"], clause["version_id"]) != (
            first["doc_id"], first["version_id"]
        ):
            continue
        for sentence in re.split(r"[。；\r\n]", clause["text"]):
            text = sentence.strip().split("，", 1)[0]
            if ARTICLE_RE.match(text):
                text = ARTICLE_RE.sub("", text, count=1).strip()
            match = predicate.fullmatch(text)
            if match is None:
                continue
            exceptions = set(SCOPE_EXCEPTION.findall(question))
            rule_exceptions = set(SCOPE_EXCEPTION.findall(clause["text"]))
            if (exceptions & rule_exceptions) or (client is None and exceptions and rule_exceptions):
                return {"status": "PARTIAL", "reason": "prerequisite_exception_in_scope", **prediction}
            claims.setdefault(match["condition"], {
                "article_id": row["article_id"], "rank": row["rank"], "quote": match.group(),
            })
    prediction.update({
        "bridge": name,
        "bridge_query": bridge_query,
        "premise": {"article_id": first["article_id"], "quote": definition.group()},
        "second_search_top12": [row["article_id"] for row in search],
    })
    if len(claims) != 1:
        return {"status": "PARTIAL", "reason": "same_version_rule_unresolved", **prediction}
    answer, rule = next(iter(claims.items()))
    if client is None:
        waiting = _supports_waiting_object(parts[-1][:ask.start()], answer, choice, options)
        prediction["waiting_object"] = waiting
        if not waiting["supported"]:
            return {"status": "PARTIAL", "reason": "waiting_object_unresolved", **prediction}
    return {"status": "COMPLETE", "answer": answer, "rule": rule,
            "outside_first_hop": rule["article_id"] not in {row["article_id"] for row in hop1}, **prediction}
