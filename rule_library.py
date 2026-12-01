"""Approved rule library for the v1 submittal review (continuous improvement loop).

The built-in rules R1 to R5 live in submittal_review.py and never change here. This
module reads rules/library.json, the rules a person approved through
`python -m improve approve` after the gate passed with them in. Two kinds:

  suppress  a known false alarm pattern: a real_error comment whose rule, finding
            kind and entity match is not issued; it stays in UNRESOLVED with the
            library rule named, so a reviewer can still overrule it.
  check     a code check drafted from repeated human-found misses: every record in
            one document (points, drawings or sequence) whose tag matches the scope
            must have a field that matches (or does not match) a pattern. A record
            that fails is issued as a comment by code, with its row, sheet or line.

An empty library changes nothing: the review is the same as before the library
existed. Nothing in a review run writes this file; only `improve approve` does.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
LIBRARY_PATH = HERE / "rules" / "library.json"
KINDS = ("suppress", "check")
CHECK_DOCUMENTS = {  # document -> fields a check may test
    "points": ("controller", "terminal", "point_type", "description"),
    "drawings": ("panel", "point_type", "terminal"),
    "sequence": ("text",),
}
CHECK_OPS = ("must_match", "must_not_match")
EMPTY = {"library_version": "1.0.0", "rules": []}


def load_library(path: Optional[Path] = None) -> dict:
    path = Path(path) if path else LIBRARY_PATH
    if not path.is_file():
        return json.loads(json.dumps(EMPTY))
    lib = json.loads(path.read_text(encoding="utf-8"))
    problems = validate_library(lib)
    if problems:
        raise ValueError(f"{path.name} is not a valid rule library: " + "; ".join(problems))
    return lib


def library_sha256(lib: dict) -> str:
    """Hash of the rules alone, so a version bump is needed for any rule change."""
    return hashlib.sha256(json.dumps(lib.get("rules", []), sort_keys=True).encode("utf-8")).hexdigest()


def bump(version: str) -> str:
    major, minor, _patch = (int(x) for x in version.split("."))
    return f"{major}.{minor + 1}.0"


def validate_rule(rule: dict) -> list[str]:
    rid = rule.get("id", "?")
    if rule.get("kind") not in KINDS:
        return [f"{rid}: kind must be one of {', '.join(KINDS)}"]
    problems = []
    regex_field = "entity_regex" if rule["kind"] == "suppress" else "scope_regex"
    try:
        re.compile(rule.get(regex_field) or "")
    except re.error as exc:
        problems.append(f"{rid}: {regex_field} does not compile ({exc})")
    if not rule.get(regex_field):
        problems.append(f"{rid}: {regex_field} is empty")
    if rule["kind"] == "suppress":
        if rule.get("rule_id") not in ("R1", "R2", "R3", "R4", "R5"):
            problems.append(f"{rid}: rule_id must be R1 to R5")
        if "finding_kind" not in rule:
            problems.append(f"{rid}: finding_kind is missing")
        return problems
    doc, field, cond = rule.get("document"), rule.get("field"), rule.get("condition") or {}
    if doc not in CHECK_DOCUMENTS:
        problems.append(f"{rid}: document must be one of {', '.join(CHECK_DOCUMENTS)}")
    elif field not in CHECK_DOCUMENTS[doc]:
        problems.append(f"{rid}: field must be one of {', '.join(CHECK_DOCUMENTS[doc])} for {doc}")
    if cond.get("op") not in CHECK_OPS:
        problems.append(f"{rid}: condition op must be one of {', '.join(CHECK_OPS)}")
    try:
        re.compile(cond.get("pattern") or "")
    except re.error as exc:
        problems.append(f"{rid}: condition pattern does not compile ({exc})")
    if not cond.get("pattern"):
        problems.append(f"{rid}: condition pattern is empty")
    if not rule.get("message"):
        problems.append(f"{rid}: message is empty")
    return problems


def validate_library(lib: dict) -> list[str]:
    if not re.fullmatch(r"\d+\.\d+\.\d+", str(lib.get("library_version", ""))):
        return ["library_version must look like 1.0.0"]
    problems, ids = [], set()
    for rule in lib.get("rules", []):
        if rule.get("id") in ids:
            problems.append(f"{rule.get('id')}: duplicate id")
        ids.add(rule.get("id"))
        problems += validate_rule(rule)
    return problems


def finding_kind(finding_id: str, rule_id: str, entity: str) -> str:
    """The part of a v1 finding id after rule and entity, e.g. TYPE_MISMATCH; empty when there is none."""
    prefix = f"{rule_id}:{entity}"
    rest = finding_id[len(prefix):] if finding_id.startswith(prefix) else finding_id.split(":")[-1]
    return rest.lstrip(":")


def suppressing_rule(lib: dict, finding_id: str, rule_id: str, entity: str) -> Optional[dict]:
    kind = finding_kind(finding_id, rule_id, entity)
    for rule in lib.get("rules", []):
        if (rule["kind"] == "suppress" and rule["rule_id"] == rule_id and rule["finding_kind"] == kind
                and re.fullmatch(rule["entity_regex"], entity)):
            return rule
    return None


def _records(document: str, state: dict) -> list[dict]:
    """Plain records for one document: tag, fields, where, sheet and the raw line."""
    out = []
    if document == "points":
        for p in state.get("points_list_records", []):
            out.append({"tag": p.tag_key, "fields": {"controller": p.controller_raw, "terminal": p.terminal_raw,
                                                     "point_type": p.point_type, "description": p.description},
                        "where": f"{p.location.source_file} row {p.location.row_number_1based}", "sheet": None,
                        "raw": p.location.raw_excerpt})
    elif document == "drawings":
        for s in state.get("sheet_records", []):
            for p in s.io_points:
                out.append({"tag": p.tag_key, "fields": {"panel": p.controller_key, "point_type": p.point_type,
                                                         "terminal": p.terminal_key},
                            "where": f"sheet {s.sheet_number} (PDF page {s.pdf_page_number_1based})",
                            "sheet": s.sheet_number, "raw": p.location.raw_excerpt})
    elif document == "sequence":
        for t in state.get("sequence_tags", []):
            out.append({"tag": t.tag_key, "fields": {"text": t.location.raw_excerpt},
                        "where": f"{t.location.source_file} line {t.location.sequence_line_number_1based}",
                        "sheet": None, "raw": t.location.raw_excerpt})
    return out


def run_checks(lib: dict, state: dict) -> list[dict]:
    """Every check rule against the extracted documents. Returns one hit per failing record."""
    hits, seen = [], set()
    for rule in lib.get("rules", []):
        if rule["kind"] != "check":
            continue
        cond = rule["condition"]
        for rec in _records(rule["document"], state):
            if not re.fullmatch(rule["scope_regex"], rec["tag"]):
                continue
            value = rec["fields"].get(rule["field"], "")
            matched = re.search(cond["pattern"], value) is not None
            if matched == (cond["op"] == "must_match"):
                continue
            fid = f"{rule['id']}:{rec['tag']}:{rule['field'].upper()}"
            if fid in seen:
                continue
            seen.add(fid)
            want = "match" if cond["op"] == "must_match" else "not match"
            hits.append({
                "finding_id": fid, "rule_id": rule["id"], "entity": rec["tag"],
                "sheets": [rec["sheet"]] if rec["sheet"] else [],
                "evidence_lines": [f"Source: {rec['where']} | {rec['raw']}",
                                   f"Library rule {rule['id']}: {rule['field']} must {want} /{cond['pattern']}/"],
                "quote": rec["raw"],
                "reason": f"library rule {rule['id']} ({rule.get('category', 'library check')}): {rule['message']}",
                "fix": rule.get("suggested_fix") or f"Correct {rule['field']} for {rec['tag']}: {rule['message']}",
            })
    return hits
