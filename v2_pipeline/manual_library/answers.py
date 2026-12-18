"""Evidence-backed answers over a published local catalog. No evaluation data is used."""
from __future__ import annotations

import re
import time
from itertools import zip_longest

from ..eval.local_model import InvalidModelOutput
from .cases import assemble_cases, step_text
from .attributed_reading import attributed_case
from .conditional_answers import conditional_case
from .continuations import boundary_pairs, complete_source_keys, recall_continuations
from .coverage_pool import definition_unit, gather, headed_enumeration, numbered_reference_units
from .document_scan import scan_document
from .requested_evidence import requested_parts, recover_requirements
from .obligations import prepare_requirements
from .proof import _spans, citation_from_keys, plan_sources
from .query_intent import plan_question
from .quotes import original_span
from .scope_checks import different_model_in_section, stated_device
from .scope_resolution import document_scope_question, resolve_scope, scope_question
from .sources import ARTICLE_START


def _source_kind(row):
    kind = row.get("kind", "passage")
    if kind == "passage" and ARTICLE_START.fullmatch(row["text"].strip().rstrip("：:").rstrip()):
        return "heading"
    return kind


def _packet(pool, source_ids):
    material = []
    for row in pool:
        rules = row.get("rules") or []
        # The model may only cite the original passage. Terms from the index are hints.
        terms = list(dict.fromkeys(term for rule in rules for k in ("defines", "uses")
                                   for term in rule.get(k, []) if isinstance(term, str)))
        scopes = list(dict.fromkeys(rule[k] for rule in rules for k in ("scope", "condition")
                                    if rule.get(k) and rule[k] in row["text"]))
        material.append({"id": source_ids[row["article_id"]], "location": row.get("locator", ""),
                         "document": row.get("doc_title", ""), "chapter": row.get("chapter", ""),
                         "scope_terms": scopes[:5], "kind": _source_kind(row), "text": row["text"], "index_terms": terms[:6]})
    return material


def _citations(plan, material, limit=5):
    allowed = {r["id"]: r["text"] for r in material}
    selected, seen = [], set()
    entries = plan.get("citations")
    if not isinstance(entries, list) or len(entries) > limit:
        return []
    _, spans = _spans(material)
    for c in entries:
        if not isinstance(c, dict):
            return []
        sid, quote, role = c.get("id"), c.get("quote"), c.get("role")
        if (not isinstance(sid, str) or sid not in allowed or sid in seen or not isinstance(quote, str)
                or not isinstance(role, str) or not role.strip()):
            return []
        if len(role) > 40 or re.search(r"\[\s*S\d+(?:\.\d+)?\s*\]|[\x00-\x1f]", role):
            role = "原文依据"
        if "segments" in c:
            segments = c["segments"]
            if (not isinstance(segments, list) or not segments or
                    any(not isinstance(s, dict) or not isinstance(s.get("key"), str)
                        or s["key"] not in spans or spans[s["key"]][0] != sid for s in segments)):
                return []
            citation = citation_from_keys(sid, [s["key"] for s in segments], role, spans)
            if citation["segments"] != segments or citation["quote"] != quote:
                return []
        else:
            quote = original_span(quote, allowed[sid])
            if not quote:
                return []
            citation = {"id": sid, "quote": quote, "role": role}
        seen.add(sid)
        selected.append(citation)
    return selected


def _source_order(row):
    suffix = row["article_id"].rpartition(":p")[2]
    return (int(suffix) if suffix.isdigit() else 0, row.get("page", -1), row.get("line_start", 0))


def _item(row, citation, added_ids):
    return {"source_id": citation["id"], "role_tag": citation["role"], "article_id": row["article_id"],
            "doc_id": row["doc_key"], "doc_title": row["doc_title"], "version_id": row["version_id"],
            "article_no": row.get("article_no") or row["locator"], "chapter": row.get("chapter") or "",
            "pdf_page_start": row.get("page", -1), "locator": row["locator"],
            "snippet": citation["quote"], "full_text": row["text"], "truncated": False,
            **({"segments": citation["segments"]} if "segments" in citation else {}),
            "hop": 2 if row["article_id"] in added_ids else 1}


def _ms(start):
    return round((time.perf_counter() - start) * 1000)


def group_answer_lines(group):
    if group["completeness"] == "COMPLETE":
        steps = group.get("steps", [])
        if steps and all(s.get("source_keys") for s in steps):
            return list(dict.fromkeys(step_text(s) + " " + "".join(f"[{k}]" for k in s["source_keys"]) for s in steps))
        return [group["summary"]["text"]]
    lines = ["已核实　" + step_text(step) + " " + "".join(f"[{k}]" for k in step["source_keys"])
             for step in group.get("verified_steps", [])]
    lines.extend("待核对原文　" + step_text(step) + " " + "".join(f"[{k}]" for k in step["source_keys"])
                 for step in group.get("candidate_steps", []))
    return [*dict.fromkeys(lines), "依据不足　" + group["missing_note"]]


def _only_list_introductions(items, by_id):
    """Look at the cited text itself, including separate excerpts in one passage."""
    introduced = False
    for item in items:
        source = by_id[item["source_id"]]
        quotes = [segment["quote"] for segment in item.get("segments", [])] or [item["snippet"]]
        lead = all(quote.rstrip().endswith(("：", ":")) for quote in quotes)
        if not lead and source.get("kind") != "heading":
            return False
        if source.get("kind") == "code":
            return False
        introduced = introduced or lead
    return introduced


def _display_step_gap(line, by_id, question, excerpts):
    if not any(sid in by_id and _source_kind(by_id[sid]) != "heading" for sid in line["source_ids"]):
        return "有一项结论只引用了标题，仍需核对正文依据。"
    text = line["text"].strip()
    repeated_question = text.endswith(("？", "?")) and text in question
    repeated_premise = text.endswith(("。", "！", ".", "!")) and re.search(
        r"(?:^|[。？！.!?\n])\s*" + re.escape(text), question
    )
    if (repeated_question or repeated_premise) and not any(
            original_span(text, excerpts.get(key, ("", ""))[1]) for key in line["source_keys"]):
        return "有一项回复重复了题面，仍需核对实际结果。"
    return ""


def _combine_passages(initial, expanded, nominated, continuations=(), enumeration=()):
    """Keep short lists and split passages intact, with a separate original location per row."""
    first = initial[0]
    scope = (first["doc_key"], first["version_id"], first.get("snapshot_id"))
    family = {r["article_id"]: unit for unit in continuations for r in unit}
    ranked = [*nominated[:4], *[u[0] for u in continuations if u], *nominated[4:]]
    if enumeration:
        # A list member can also have a continuation. Keep its source boundaries in joined separately.
        members = {r["article_id"]: r for row in enumeration for r in family.get(row["article_id"], [row])}
        for aid in members:
            family[aid] = members.values()
        ranked.insert(min(4, len(ranked)), enumeration[0])
    ranked.extend(r for pair in zip_longest(initial, expanded) for r in pair if r)
    pool, seen, used = [], set(), 0
    for row in ranked:
        unit = [r for r in family.get(row["article_id"], [row]) if r["article_id"] not in seen]
        if any((r["doc_key"], r["version_id"], r.get("snapshot_id")) != scope for r in unit):
            continue
        size = sum(len(r["text"]) for r in unit)
        if used + size <= 8640 and len(pool) + len(unit) <= 18:
            pool.extend(unit)
            seen.update(r["article_id"] for r in unit)
            used += size
    return sorted(pool, key=_source_order)


def _conditional_with_verified(finding, earlier, packet, parts):
    """Preserve separately proved asks; never mix unqualified steps into an undecided branch."""
    steps = list(finding["verified_steps"])
    covered = {s["need"] for s in steps}
    asked = finding.get("conditional_requests", [p["text"] for p in parts])
    qualifiers = {s["scope"] for s in steps if s.get("scope")}
    seen = {(s["text"], s["scope"], tuple(s["source_keys"])) for s in steps}
    for case in earlier:
        for step in case.get("verified_steps", []):
            tag = (step["text"], step["scope"], tuple(step["source_keys"]))
            independent = step["need"] in asked and step["need"] not in covered
            if tag not in seen and (step.get("scope") in qualifiers or independent):
                steps.append(step)
                seen.add(tag)
    _, spans = _spans(packet)
    used = {}
    for step in steps:
        for key in step["source_keys"]:
            used.setdefault(spans[key][0], []).append(key)
    note = finding["missing"]
    unaddressed = [text.strip(" ，,。？?") for text in asked if text not in {s["need"] for s in steps}]
    if unaddressed:
        note += "。另需核实：" + "、".join(unaddressed)
    return {**finding, "missing": note, "verified_steps": steps, "citations": [
        citation_from_keys(sid, keys, "条件与对应做法", spans) for sid, keys in used.items()]}


def _recover_case(client, question, parts, packet, cases, prepared, joined):
    if joined:
        _, spans = _spans(packet)
        boundaries = boundary_pairs(spans, joined)
        checked = []
        for c in cases:
            lines = c.get("verified_steps", [])
            intact = [s for s in lines if set(s["source_keys"]) == set(complete_source_keys(s["source_keys"], boundaries))]
            if len(intact) != len(lines):
                c = {**c, "complete": False, "steps": [], "verified_steps": intact, "referenced_answer": "", "answer": "",
                     "missing": "有一句依据跨段，尚需核对完整原句。"}
            checked.append(c)
        cases = checked
    complete = any(c["complete"] for c in cases)
    if complete and prepared.get("scope_mode") != "unknown":
        return cases
    missing_rule = next((c for c in cases if c.get("missing_request_ids")), None)
    if missing_rule:
        proved = {step["need"] for step in missing_rule["verified_steps"]}
        remaining = [p for p in parts if p["id"] not in missing_rule["missing_request_ids"] and p["text"] not in proved]
        if remaining and (condition := conditional_case(client, question, packet, remaining, joined=joined)):
            finding = _conditional_with_verified(condition, cases, packet, parts)
            finding["missing"] = missing_rule["missing"] + "。" + finding["missing"]
            return [finding]
        return cases
    condition = conditional_case(client, question, packet, parts, joined=joined)
    if condition:
        return [_conditional_with_verified(condition, cases, packet, parts)]
    if complete:
        return cases
    direct = attributed_case(client, question, parts, packet, joined=joined)
    if not direct:
        return cases
    # A readable fallback cannot erase a gap found by the separate evidence checklist.
    interrupted = prepared.get("verification_incomplete")
    unmet = any(r.get("scope_unverified") or r.get("state") in ("unknown_fact", "missing_rule")
                for r in prepared.get("requirements", []))
    conflict = any(c.get("unresolved_conflict") for c in cases)
    if direct["complete"] and (interrupted or unmet or conflict):
        if interrupted and prepared.get("unverified_parts") and not unmet and not conflict:
            # A failed lookup for a named request still prevents a complete result.
            # Each line from the other reader has passed the separate source and outcome reviews.
            return [{**direct, "complete": False, "steps": [], "answer": "", "referenced_answer": "",
                     "missing": prepared["missing"]}]
        if not interrupted and not unmet and cases and all(c.get("unanchored_omission") for c in cases):
            # The independent reader confirmed these lines. The unresolved nomination still blocks completeness.
            return [{**direct, "complete": False, "steps": [], "answer": "", "referenced_answer": "",
                     "missing": cases[0]["missing"]}]
        return cases or [{**direct, "complete": False, "verified_steps": [], "steps": [],
                          "answer": "", "referenced_answer": "",
                          "missing": prepared.get("missing") or "还有所问事项缺少已核对的依据。"}]
    if direct["complete"] or not cases or not any(c.get("verified_steps") for c in cases):
        return [direct]
    return cases


def _make_checklist(client, question, parts, intent, packet):
    asked = recover_requirements(client, question, parts, packet)
    if any(r.get("supports") for r in asked.get("requirements", [])):
        return asked
    independent = prepare_requirements(client, question, intent, packet)
    if any(r.get("supports") for r in independent.get("requirements", [])):
        # The independent reader can recover evidence; all user requests still need a direct answer.
        return {**independent, "requested_parts": parts}
    return asked if asked.get("requirements") else independent


def _unanswered_notice(prepared, parts, *, require_explicit=False):
    requirements = prepared.get("requirements", [])
    if prepared.get("verification_incomplete") or not requirements:
        return ""
    if require_explicit:
        checked = {r["part_id"] for r in requirements if r.get("explicit_gap")}
        if checked != {p["id"] for p in parts} or any(r["state"] == "unknown_fact" for r in requirements):
            return ""
    else:
        if any(r["state"] != "missing_rule" for r in requirements):
            return ""
        checked = {r.get("part_id") for r in requirements}
    requests = [p["text"].strip(" ，,。？！?!") for p in parts if len(parts) == 1 or p["id"] in checked]
    return "已核对的原文未查到「" + "、".join(requests) + "」所需的规定" if requests else ""


def ask(catalog, client, question, doc_key=None):
    """Return answer groups with authorized, verbatim citations and persistent article IDs."""
    question = question.strip()
    if not question or len(question) > 512:
        raise ValueError("问题长度应为 1 至 512 个字符")
    start = time.perf_counter()
    first = catalog.search(question, limit=12, doc_key=doc_key)
    timings = {"hop1_retrieve": _ms(start), "hop1_decide": 0, "hop2_retrieve": 0, "hop2_decide": 0}
    groups, candidates, sids, review_passages = [], [], {}, []
    documents = {}
    for hit in first:
        documents.setdefault((hit["doc_key"], hit["version_id"]), []).append(hit)

    begin = time.perf_counter()
    intent = plan_question(client, question) if first else {"facts": [], "needs": [], "queries": []}
    parts = requested_parts(client, question) if first else []
    scope_requested = any(scope_question(part["text"]) for part in parts)
    document_scope_requested = any(document_scope_question(part["text"]) for part in parts)
    intent["queries"] = list(dict.fromkeys([*(p["text"] for p in parts), *intent.get("queries", [])]))
    timings["hop1_decide"] += _ms(begin)

    def authorize(rows):
        for row in rows:
            key = row["article_id"]
            if key not in sids:
                sids[key] = "S" + str(len(sids) + 1)
                candidates.append({"article_id": key, "doc_title": row["doc_title"], "locator": row["locator"],
                                   "snippet": row["text"][:200]})

    notices, scan_ranges = [], []
    device = stated_device(question)
    for initial in list(documents.values())[:3]:
        pool = initial[:8]
        authorize(pool)
        packet = _packet(pool, sids)
        begin = time.perf_counter()
        try:
            seed_plan = plan_sources(client, question, intent, packet)
        except InvalidModelOutput:
            seed_plan = {"citations": [], "bridge_query": ""}
        hints = _citations(seed_plan, packet)
        timings["hop1_decide"] += _ms(begin)

        # A plausible first answer can omit a separately stated exception or last step.
        # Always search for connections before building the independent checklist.
        begin = time.perf_counter()
        seed_sources = {c["id"] for c in hints}
        seeds = [r["article_id"] for r in pool if sids[r["article_id"]] in seed_sources]
        more = gather(catalog, question, {**intent, "bridge_query": seed_plan.get("bridge_query", "")},
                      pool, seeds, include_definitions=scope_requested)
        base_rows = list(pool)
        anchor = base_rows[0]
        more = [r for r in more if all(r.get(k) == anchor.get(k) for k in ("doc_key", "version_id", "snapshot_id"))]
        scan = scan_document(catalog, client, question, intent, [*base_rows, *more], limit=10)
        scan_ranges.append({"doc_key": anchor["doc_key"], "scope": scan["scope"],
                            "scanned_rows": scan.get("scanned_rows", 0), "eligible_rows": scan.get("eligible_rows", 0)})
        seams = recall_continuations(catalog, question, intent, [*scan["rows"], *base_rows, *more])
        enumeration, closing = headed_enumeration(catalog, base_rows)
        seam_ids = {row["article_id"] for unit in seams for row in unit}
        linked = [unit for unit in numbered_reference_units(catalog, base_rows)
                  if all(row["article_id"] not in seam_ids for row in unit)]
        units = [*seams, *linked]
        if scope_requested:
            occupied = {row["article_id"] for unit in units for row in unit}
            if definition := definition_unit(catalog, base_rows, occupied, include_document_scope=document_scope_requested):
                units.append(definition)
        pool = _combine_passages(base_rows, more, scan["rows"], units, enumeration + closing)
        if linked:
            admitted = {row["article_id"] for row in pool}
            scan_ranges[-1]["numbered_reference_candidates"] = [
                [row["article_id"] for row in unit] for unit in linked if all(row["article_id"] in admitted for row in unit)]
        if not pool:
            notices.append("检索到的原文超出单次核验容量。")
            continue
        authorize(pool)
        packet = _packet(pool, sids)
        timings["hop2_retrieve"] += _ms(begin)

        begin = time.perf_counter()
        pool_ids = {r["article_id"] for r in pool}
        joined = [[sids[r["article_id"]] for r in unit] for unit in seams
                  if all(r["article_id"] in pool_ids for r in unit)]
        scoped = resolve_scope(client, question, parts, packet, joined=joined)
        prepared = {}
        if scoped:
            cases = [scoped]
        else:
            prepared = _make_checklist(client, question, parts, intent, packet)
            prepared["requested_parts"] = parts
            cases = assemble_cases(client, question, packet, hints, intent=intent, prepared=prepared)
            cases = _recover_case(client, question, parts, packet, cases, prepared, joined)
        if prepared.get("missing") and not any(c["complete"] for c in cases):
            notices.append(prepared["missing"])
        no_basis_found = (not hints and seed_plan.get("status") in ("PARTIAL", "NO_SUPPORT")
                          and not any(c["complete"] or c.get("verified_steps") or c.get("conditional_requests") for c in cases))
        if (not cases or no_basis_found) and (gap := _unanswered_notice(prepared, parts, require_explicit=bool(cases))):
            cases = []
            notices.append(gap)
        timings["hop2_decide"] += _ms(begin)
        by_id = {sids[row["article_id"]]: row for row in [*base_rows, *pool]}
        first_ids = {r["article_id"] for r in base_rows}
        added_ids = pool_ids - first_ids
        review = {c["id"]: _item(by_id[c["id"]], c, added_ids) for c in hints}
        has_basis = any(case.get("citations") for case in cases)
        if not has_basis:
            # Offer original passages for manual checking without turning them into answer citations.
            for unit in scan.get("units", []):
                for aid, role in unit["roles"].items():
                    if role == "context" or aid not in pool_ids or sids[aid] in review or len(review) >= 5:
                        continue
                    sid = sids[aid]
                    source = by_id[sid]
                    review[sid] = _item(source, {"id": sid, "role": "待核对原文", "quote": source["text"]}, added_ids)
        if not has_basis and scan["scope"] in ("partial", "failed"):
            notices.append("已检索的条文未给出直接依据，整本手册仍有部分内容待核实。")
        for case in cases:
            cited = []
            items = []
            verified = _citations(case, packet, limit=len(packet))
            if not verified:
                if case.get("missing_request_ids"):
                    notices.append(case["missing"])
                continue
            excluded = False
            for c in verified:
                source = by_id[c["id"]]
                item = _item(source, c, added_ids)
                if different_model_in_section(device, source.get("chapter")):
                    review[c["id"]] = {**item, "role_tag": "其他型号的原文"}
                    excluded = True
                    continue
                review[c["id"]] = item
                cited.append(c["id"])
                items.append(item)
            if not items:
                notices.append("已命中的规定属于其他型号，当前型号的直接依据尚未核实。")
                continue
            complete = case["complete"] and not excluded
            note = "已排除其他型号的条文，当前型号还缺少依据。" if excluded else case["missing"]
            used_ids = {i["article_id"] for i in items}
            incomplete_units = [u for u in scan.get("units", []) if used_ids.intersection(u["article_ids"])
                                and (set(u.get("missing_nominated_ids", [])) | set(u["article_ids"])) - pool_ids]
            if complete and incomplete_units:
                complete, note = False, "相关步骤还有原文未纳入本次核对。"
            list_introduction_only = _only_list_introductions(items, by_id)
            if complete and list_introduction_only:
                complete, note = False, "目前只有清单引导，具体条目尚未核对。"
            if complete and all(_source_kind(by_id[item["source_id"]]) == "heading" for item in items):
                complete, note = False, "目前只有条号或标题，仍需核对正文依据。"
            excerpts = {s["key"]: (i["source_id"], s["quote"]) for i in items for s in i.get("segments", [])
                        if by_id[i["source_id"]].get("kind") != "optical"}
            if complete:
                for line in case["steps"]:
                    step_gap = _display_step_gap(line, by_id, question, excerpts)
                    if step_gap:
                        complete, note = False, step_gap
                        break
            citation_error = complete and set(re.findall(r"\[(S[1-9]\d?)\]", case["referenced_answer"])) != set(cited)
            if citation_error:
                complete, note = False, "答复中的引用还没有逐项核对。"
            if complete and any(by_id[s].get("kind") == "optical" for s in cited):
                complete = False
                note = "有一步依赖从图形识别的文字，需打开原页核对。"
            summary = {"status": "done" if complete else "skipped",
                       "text": case["referenced_answer"] if complete else "",
                       "cited_ids": cited if complete else []}
            group = {"group_id": "g" + str(len(groups) + 1),
                     "scenario_label": case["scope"] or pool[0]["doc_title"],
                     "completeness": "COMPLETE" if complete else "PARTIAL", "summary": summary, "items": items}
            if complete:
                group["steps"] = case["steps"]
            else:
                group["missing_note"] = note
                if not citation_error and not list_introduction_only:
                    group["verified_steps"] = [line for line in case.get("verified_steps", [])
                                               if line["source_keys"] and all(k in excerpts for k in line["source_keys"])
                                               and {excerpts[k][0] for k in line["source_keys"]} == set(line["source_ids"])
                                               and not _display_step_gap(line, by_id, question, excerpts)]
            groups.append(group)
        review_passages.extend(review.values())
    groups.sort(key=lambda g: g["completeness"] != "COMPLETE")
    mode = "no_support" if not groups else "group"
    if len(groups) == 1 and groups[0]["completeness"] == "COMPLETE" and len(groups[0]["items"]) == 1:
        mode = "single"
    timings["total_to_cards"] = _ms(start)
    return {"mode": mode, "query": question, "groups": groups, "timings_ms": timings,
            "notice": "；".join(dict.fromkeys(notices)) if notices else ("" if groups else "当前检索范围内缺少可核对的直接依据。"),
            "candidates": candidates, "review_passages": review_passages, "scan_coverage": scan_ranges}
