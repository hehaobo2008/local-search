"""Bind separately stated requests to printed sections, when their names are unambiguous."""

from collections import defaultdict
from itertools import combinations
import os.path
import re
import unicodedata

from .requested_evidence import _explicit_parts


_SECTION_NUMBER = re.compile(r"^(?:第[一二三四五六七八九十百0-9]+[章节]\s*|[0-9]+(?:\.[0-9]+)+[.、 ]*|[0-9]+[.、 ]+)")
_UNVERIFIED_OBSERVATION = r"(?:不(?:知道|清楚|确定)|(?:没有?|未|有待)(?:核[对实查验]|确认|查[清明过]))"
_UNVERIFIED_STATE = rf"(?:{_UNVERIFIED_OBSERVATION}|(?:没有?|未|有待)选[定择]?)"
_FACT_CHOICE = r"(?:有没有|是否|是不是|还是)"
_UNVERIFIED_FACT = re.compile(rf"{_UNVERIFIED_STATE}.*{_FACT_CHOICE}|{_FACT_CHOICE}.*{_UNVERIFIED_STATE}\s*$")
_UNVERIFIED_STATEMENT = re.compile(rf"{_UNVERIFIED_OBSERVATION}|(?:没有?|未)看[^，,]{{0,40}}是什么")
_ASSURANCE = re.compile(r"(?:能不能|能否|可否|可以|能)保证")


def _normalized(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def named_sections(index, question):
    parts = _explicit_parts(question)
    if len(parts) < 2:
        return {}
    by_parent = defaultdict(dict)
    names = defaultdict(set)
    stems = defaultdict(set)
    outer = {(doc, path.rpartition(" / ")[0]) for doc, path in index.sections}
    for section, blocks in index.sections.items():
        doc, path = section
        parent, _, leaf = path.rpartition(" / ")
        name = _normalized(_SECTION_NUMBER.sub("", unicodedata.normalize("NFKC", leaf)))
        if section not in outer and len(name) >= 4 and any(block.whole for block in blocks):
            names[name].add(section)
            if parent:
                by_parent[doc, parent][section] = name
    for siblings in by_parent.values():
        for (a, left), (b, right) in combinations(siblings.items(), 2):
            suffix = os.path.commonprefix([left[::-1], right[::-1]])
            if len(suffix) >= 2:
                for section, label in ((a, left), (b, right)):
                    stem = label[:-len(suffix)]
                    if len(stem) >= 4:
                        stems[stem].add(section)
    found = {}
    for number, part in enumerate(parts, 1):
        query = _normalized(part["text"])
        matching = ({name: scopes for name, scopes in names.items() if name in query}
                    or {name: scopes for name, scopes in stems.items() if name in query})
        if not matching:
            return {}
        best = max(matching, key=len)
        possible = {scope for name, scopes in matching.items()
                    if name == best or name not in best or name in query.replace(best, "") for scope in scopes}
        if len(possible) != 1:
            return {}
        found[f"Q{number}"] = part["text"].strip(), possible.pop()
    sections = {section for _, section in found.values()}
    return found if len(sections) == len(found) and len({doc for doc, _ in sections}) == 1 else {}


def requested_proofs(packet, requests):
    sections = {section: request for request, (_, section) in requests.items()}
    allowed = defaultdict(list)
    for key, (alias, *_) in packet.spans.items():
        _, block = packet.aliases[alias]
        if request := sections.get(block.section):
            allowed[request].append(key)
    return allowed


def unverified_fact_clauses(question, *, include_statements=False):
    separator = r"[，,。！？!?；;\r\n]+" if include_statements else r"[。！？!?；;\r\n]+"
    return [clause for clause in re.split(separator, question)
            if _UNVERIFIED_FACT.search(clause) or (include_statements and _UNVERIFIED_STATEMENT.search(clause))]


def has_unverified_fact(question, requests):
    if requests:
        return any(unverified_fact_clauses(text) for text, _ in requests.values())
    return bool(_ASSURANCE.search(question) and unverified_fact_clauses(question))


def authorized_bundles(packet, claims, requests):
    """Every request needs a distinct chain within its own authenticated section."""
    bundles = {key: {} for key in requests}
    snapshots = set()
    for label, claim in claims.items():
        request = claim.get("request")
        if request not in requests:
            return {}
        _, section = requests[request]
        origins = [packet.aliases[packet.spans[key][0]] for key in claim["proof"]]
        if any(block.section != section for _, block in origins):
            return {}
        snapshots.update((row["doc_key"], row["snapshot_id"]) for row, _ in origins)
        bundles[request][label] = claim
    return bundles if len(snapshots) == 1 and all(bundles.values()) else {}
