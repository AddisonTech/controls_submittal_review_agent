"""Rule proposals from the verdict and miss logs. Nothing reaches the library on its own.

Repeat false alarms: rejected comments from the v1 review with the same rule, the same
finding kind and the same entity shape (digits generalized, letters kept), on two or
more distinct findings, become a drafted suppress rule. A pattern that also covers an
accepted or edited finding is not drafted, since holding it back would hide a real error.

Repeat misses: issues a person found in the same document, of the same category, on
tags of the same shape, two or more times, become a drafted check rule. The scope is
drafted from the tags; the field and the pattern the field must (or must not) match
are a reviewer's call, given to `approve` with --field and --must-match or
--must-not-match.

Drafts go to <jobs>\\_proposals\\pending.json with the evidence behind each one.
`approve` adds one draft to rules/library.json only when the gate passes with it in,
and the library keeps counts, never the raw evidence (which stays with the job data).
`reject` keeps the draft and the reason in rejected.jsonl so it is not proposed again.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Optional

import rule_library as rl
from improve import logs
from improve.paths import proposals_dir

MIN_REPEATS = 2
V1_RULES = ("R1", "R2", "R3", "R4", "R5")


def _escape(text: str) -> str:
    return re.escape(text).replace("\\-", "-").replace("\\ ", " ")


def tokens(text: str) -> list[str]:
    return re.findall(r"\d+|\D+", text)


def shape(text: str) -> str:
    return "^" + "".join(r"\d+" if t.isdigit() else _escape(t) for t in tokens(text)) + "$"


def refined_regex(values: list[str]) -> str:
    """One regex for values of one shape: a digit run shared by all stays literal, others become \\d+."""
    split = [tokens(v) for v in values]
    out = []
    for i, tok in enumerate(split[0]):
        if tok.isdigit():
            out.append(_escape(tok) if all(s[i] == tok for s in split) else r"\d+")
        else:
            out.append(_escape(tok))
    return "^" + "".join(out) + "$"


def signature(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()[:12]


def _files(root: Path) -> tuple[Path, Path, Path]:
    d = proposals_dir(root)
    return d / "pending.json", d / "rejected.jsonl", d / "approved.jsonl"


def load_pending(root: Path) -> dict:
    pending, _, _ = _files(root)
    return json.loads(pending.read_text(encoding="utf-8")) if pending.is_file() else {"next_id": 1, "proposals": {}}


def save_pending(root: Path, data: dict) -> None:
    pending, _, _ = _files(root)
    pending.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()] if path.is_file() else []


def _append(path: Path, record: dict) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def false_alarm_groups(records: list[dict]) -> tuple[list[dict], list[str]]:
    verdicts = [v for v in logs.latest_verdicts(records)
                if v.get("review") == "submittal_review" and v.get("section") == "comment" and v.get("rule_id") in V1_RULES]
    groups: dict[tuple, dict] = {}
    for v in verdicts:
        kind = rl.finding_kind(v["finding_id"], v["rule_id"], v["entity"])
        key = (v["rule_id"], kind, shape(v["entity"]))
        g = groups.setdefault(key, {"rejected": {}, "kept": {}})
        bucket = "rejected" if v["verdict"] == "rejected" else "kept"
        g[bucket][(v["job"], v["finding_id"])] = v
    drafts, notes = [], []
    for (rule_id, kind, shp), g in sorted(groups.items()):
        if len(g["rejected"]) < MIN_REPEATS:
            continue
        rejected = list(g["rejected"].values())
        regex = refined_regex([v["entity"] for v in rejected])
        conflicts = [v for v in g["kept"].values() if re.fullmatch(regex, v["entity"])]
        if conflicts:
            notes.append(f"not drafted: {len(rejected)} rejected {rule_id} {kind or '(no kind)'} findings on {shp} share the "
                         f"pattern with {len(conflicts)} accepted or edited finding(s)")
            continue
        reason = Counter(v["reason"] for v in rejected).most_common(1)[0][0]
        drafts.append({
            "signature": signature("suppress", rule_id, kind, shp), "kind": "suppress", "status": "ready",
            "summary": f"hold back {rule_id} {kind or ''} comments on entities like {regex}".replace("  ", " "),
            "rule": {"kind": "suppress", "rule_id": rule_id, "finding_kind": kind, "entity_regex": regex,
                     "reason": f"repeat false alarm: {reason}"},
            "counts": {"records": len(rejected), "jobs": len({v["job"] for v in rejected})},
            "evidence": [{k: v.get(k) for k in ("job", "run_id", "finding_id", "entity", "verdict", "reason", "reviewer",
                                                "at", "library_version")} for v in rejected]})
    return drafts, notes


def miss_groups(records: list[dict]) -> tuple[list[dict], list[str]]:
    groups: dict[tuple, dict] = {}
    other = 0
    for m in (r for r in records if r.get("type") == "miss"):
        if m["document"] not in rl.CHECK_DOCUMENTS:
            other += 1
            continue
        key = (m["document"], m["category"], shape(m["tag"]))
        groups.setdefault(key, {})[(m["job"], m["tag"], m["where"])] = m
    drafts = []
    for (doc, category, shp), g in sorted(groups.items()):
        if len(g) < MIN_REPEATS:
            continue
        misses = list(g.values())
        regex = refined_regex([m["tag"] for m in misses])
        drafts.append({
            "signature": signature("check", doc, category, shp), "kind": "check", "status": "needs_condition",
            "summary": f"check {doc} records on tags like {regex} for: {category}",
            "rule": {"kind": "check", "document": doc, "scope_regex": regex, "field": None, "condition": None,
                     "category": category, "message": Counter(m["what"] for m in misses).most_common(1)[0][0]},
            "to_complete": f"approve with --field ({', '.join(rl.CHECK_DOCUMENTS[doc])}) and --must-match or "
                           "--must-not-match PATTERN, the test a reviewer would apply",
            "counts": {"records": len(misses), "jobs": len({m["job"] for m in misses})},
            "evidence": [{k: m.get(k) for k in ("job", "document", "where", "tag", "category", "what", "reviewer", "at",
                                                "library_version")} for m in misses]})
    notes = [f"{other} miss record(s) in spec or other documents are logged but have no check rule kind yet"] if other else []
    return drafts, notes


def propose(root: Path, library: dict) -> tuple[dict, list[str]]:
    records = logs.all_records(root)
    fa, notes_a = false_alarm_groups(records)
    ms, notes_b = miss_groups(records)
    pending = load_pending(root)
    _, rejected_path, _ = _files(root)
    rejected = {r["signature"] for r in _jsonl(rejected_path)}
    in_library = {r.get("signature") for r in library.get("rules", [])}
    by_sig = {p["signature"]: pid for pid, p in pending["proposals"].items()}
    notes, new, refreshed = notes_a + notes_b, 0, 0
    for draft in fa + ms:
        sig = draft["signature"]
        if sig in rejected or sig in in_library:
            notes.append(f"skipped {draft['summary']}: already {'rejected' if sig in rejected else 'in the library'}")
            continue
        draft["drafted_on"] = date.today().isoformat()
        if sig in by_sig:
            old = pending["proposals"][by_sig[sig]]
            for k in ("field", "condition"):
                if old["rule"].get(k) is not None:
                    draft["rule"][k] = old["rule"][k]
            pending["proposals"][by_sig[sig]] = {**old, **draft}
            refreshed += 1
        else:
            pid = f"P-{pending['next_id']:04d}"
            pending["next_id"] += 1
            pending["proposals"][pid] = {"proposal_id": pid, **draft}
            new += 1
    save_pending(root, pending)
    notes.insert(0, f"{new} new draft(s), {refreshed} refreshed, {len(pending['proposals'])} pending")
    return pending, notes


def complete_rule(proposal: dict, field: Optional[str], op: Optional[str], pattern: Optional[str]) -> dict:
    rule = copy.deepcopy(proposal["rule"])
    if rule["kind"] == "check":
        if field:
            rule["field"] = field
        if op and pattern is not None:
            rule["condition"] = {"op": op, "pattern": pattern}
        if not rule.get("field") or not rule.get("condition"):
            raise SystemExit(f"{proposal['proposal_id']} needs a field and a condition: {proposal['to_complete']}")
    elif field or op:
        raise SystemExit(f"{proposal['proposal_id']} is a suppress rule; --field and --must-match do not apply")
    return rule


def next_rule_id(library: dict) -> str:
    nums = [int(r["id"].split("-")[1]) for r in library.get("rules", []) if re.fullmatch(r"L-\d{4}", r.get("id", ""))]
    return f"L-{(max(nums) + 1) if nums else 1:04d}"


def candidate_library(library: dict, proposal: dict, rule: dict, reviewer: str, reason: str, prompt_version: str) -> dict:
    cand = copy.deepcopy(library)
    entry = {"id": next_rule_id(library), **rule, "signature": proposal["signature"],
             "proposal_id": proposal["proposal_id"], "approved_by": reviewer, "approved_on": date.today().isoformat(),
             "approval_reason": reason, "evidence_counts": proposal["counts"]}
    problems = rl.validate_rule(entry)
    if problems:
        raise SystemExit("The completed rule is not valid: " + "; ".join(problems))
    cand["rules"].append(entry)
    cand["library_version"] = rl.bump(library["library_version"])
    cand["prompt_version"] = prompt_version
    return cand


def mark_gate(root: Path, pid: str, result: dict) -> None:
    pending = load_pending(root)
    if pid in pending["proposals"]:
        pending["proposals"][pid]["last_gate"] = result
        save_pending(root, pending)


def close(root: Path, pid: str, outcome: str, record: dict) -> None:
    pending = load_pending(root)
    proposal = pending["proposals"].pop(pid)
    save_pending(root, pending)
    _, rejected_path, approved_path = _files(root)
    _append(rejected_path if outcome == "rejected" else approved_path,
            {"signature": proposal["signature"], "proposal": proposal, "at": logs.now(), **record})


def get(root: Path, pid: str) -> dict:
    pending = load_pending(root)
    if pid not in pending["proposals"]:
        raise SystemExit(f"No pending proposal {pid}. Run python -m improve propose to list them.")
    return pending["proposals"][pid]
