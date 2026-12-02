"""Case store for the correction loop: every reviewer correction becomes a regression case.

A case is one JSON file. It names the package the agent reviewed (its folder and the
SHA-256 of its three files), what the agent must do there (raise a finding, or stay
silent), the rule or standard the case ties to, the sheet or page reference, an input
excerpt, what the correct comment says, the date, and where the case came from.

Real cases come from client submittals and never live in this repo. The store is a
folder outside it: --cases-dir, the CSRA_CASES_DIR environment variable, cases_dir in
local_settings.json, then Documents\\csra_cases. A store inside the repo is refused.
The repo ships only synthetic example cases built from the seeded fixtures
(correction_examples\\, written by tools\\make_example_cases.py), and each says so.

Store layout:
  cases\\C-xxxxxxxx.json   one file per case; marking the same thing again replaces it
  marks.jsonl             every mark ever made, append only
  _gate\\                  gate reports, the accepted case baseline and the gate's runs
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path
from typing import Optional

from improve import ROOT
from improve.paths import LOCAL_SETTINGS, documents_folder, inside_repo
import submittal_review as sr

CASE_VERSION = 1
MARKS = ("right", "wrong", "false_alarm", "missed")
EXPECT = {"right": "finding", "wrong": "finding", "false_alarm": "silence", "missed": "finding"}
SOURCES = ("real", "synthetic")
EXAMPLES = ROOT / "correction_examples"
DEFAULT_CASES_DIR = documents_folder() / "csra_cases"
RULE_REF = re.compile(r"^(R[1-5]|L-\d{4})$")
PACKAGE_FILES = tuple(sr.REQUIRED_FILES.values())


def cases_root(arg: Optional[str] = None) -> Path:
    raw = arg or os.environ.get("CSRA_CASES_DIR")
    if not raw and LOCAL_SETTINGS.is_file():
        raw = json.loads(LOCAL_SETTINGS.read_text(encoding="utf-8-sig")).get("cases_dir")
    root = Path(raw).expanduser().resolve() if raw else DEFAULT_CASES_DIR
    if inside_repo(root):
        raise SystemExit(f"The case store {root} is inside the repo. Real cases never live in the repo; pick a folder "
                         "outside it (--cases-dir or CSRA_CASES_DIR).")
    return root


# ---- packages ----------------------------------------------------------------------

def package_hashes(folder: Path) -> dict:
    folder = Path(folder)
    return {n: hashlib.sha256((folder / n).read_bytes()).hexdigest() for n in PACKAGE_FILES if (folder / n).is_file()}


def package_ref(folder: Path) -> dict:
    folder = Path(folder).resolve()
    path = str(folder.relative_to(ROOT)).replace("\\", "/") if inside_repo(folder) else str(folder)
    return {"path": path, "sha256": package_hashes(folder)}


def package_folder(case: dict) -> Path:
    p = Path(case["package"]["path"])
    return (p if p.is_absolute() else ROOT / p).resolve()


def package_key(case: dict) -> str:
    return json.dumps(case["package"]["sha256"], sort_keys=True)


def package_problem(case: dict) -> Optional[str]:
    """Why the case's package cannot be run as it was marked, or None."""
    folder = package_folder(case)
    if not folder.is_dir():
        return f"package folder {folder} is gone"
    if package_hashes(folder) != case["package"]["sha256"]:
        return f"package files in {folder} changed since the case was marked"
    return None


# ---- cases ---------------------------------------------------------------------------

def case_id(package_sha: dict, match: dict) -> str:
    key = json.dumps([package_sha, match], sort_keys=True)
    return "C-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]


def make_case(*, mark: str, package: dict, match: dict, source: str, source_tag: str, reviewer: str,
              correct_comment: str = "", ref: str = "", excerpt: str = "", agent_said: str = "",
              must_mention: Optional[list[str]] = None, rule: str = "", standard: str = "", note: str = "",
              from_run: Optional[dict] = None, created_on: Optional[str] = None, marked_at: Optional[str] = None) -> dict:
    case = {"case_version": CASE_VERSION, "case_id": case_id(package["sha256"], match), "source": source,
            "source_tag": source_tag, "created_on": created_on or date.today().isoformat(),
            "marked_at": marked_at or created_on or date.today().isoformat(), "reviewer": reviewer,
            "review": "submittal_review", "package": package, "from_run": from_run, "mark": mark,
            "expect": EXPECT.get(mark), "match": match, "must_mention": [t for t in (must_mention or []) if t],
            "ties_to": {"rule": rule, "standard": standard}, "ref": ref, "excerpt": excerpt,
            "agent_said": agent_said, "correct_comment": correct_comment, "note": note, "retired": None}
    problems = validate_case(case)
    if problems:
        raise SystemExit("Not a valid case: " + "; ".join(problems))
    return case


def validate_case(case: dict) -> list[str]:
    cid, problems = case.get("case_id", "?"), []
    if case.get("case_version") != CASE_VERSION:
        problems.append(f"{cid}: case_version must be {CASE_VERSION}")
    if case.get("mark") not in MARKS:
        problems.append(f"{cid}: mark must be one of {', '.join(MARKS)}")
    elif case.get("expect") != EXPECT[case["mark"]]:
        problems.append(f"{cid}: a {case['mark']} mark expects {EXPECT[case['mark']]}")
    if case.get("source") not in SOURCES:
        problems.append(f"{cid}: source must be real or synthetic")
    match = case.get("match") or {}
    if not (match.get("finding_id") or match.get("tag")):
        problems.append(f"{cid}: match needs a finding_id or a tag")
    if match.get("rule_id") and not RULE_REF.match(match["rule_id"]):
        problems.append(f"{cid}: rule_id must be R1 to R5 or a library rule L-0000")
    if case.get("mark") in ("wrong", "missed") and not case.get("correct_comment"):
        problems.append(f"{cid}: a {case.get('mark')} mark needs the correct comment")
    if not (case.get("package") or {}).get("sha256"):
        problems.append(f"{cid}: package hashes are missing")
    return problems


def _cases_dir(root: Path) -> Path:
    return root / "cases"


def save_case(root: Path, case: dict) -> Path:
    folder = _cases_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{case['case_id']}.json"
    path.write_text(json.dumps(case, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    with (root / "marks.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(case, ensure_ascii=False) + "\n")
    return path


def _load_folder(folder: Path) -> list[dict]:
    if not folder.is_dir():
        return []
    out = []
    for path in sorted(folder.glob("C-*.json")):
        case = json.loads(path.read_text(encoding="utf-8"))
        problems = validate_case(case)
        if problems:
            raise SystemExit(f"{path} is not a valid case: " + "; ".join(problems))
        out.append(case)
    return out


def load_cases(root: Path, include_retired: bool = False) -> list[dict]:
    return [c for c in _load_folder(_cases_dir(root)) if include_retired or not c.get("retired")]


def load_examples() -> list[dict]:
    """The synthetic examples shipped in the repo. Every one must say synthetic."""
    cases = _load_folder(EXAMPLES)
    real = [c["case_id"] for c in cases if c["source"] != "synthetic"]
    if real:
        raise SystemExit(f"correction_examples holds cases not marked synthetic: {', '.join(real)}. Real cases never "
                         "live in the repo.")
    return cases


def get_case(root: Path, cid: str) -> dict:
    path = _cases_dir(root) / f"{cid}.json"
    if not path.is_file():
        raise SystemExit(f"No case {cid} in {_cases_dir(root)}. List them with python -m improve cases.")
    return json.loads(path.read_text(encoding="utf-8"))


def retire(root: Path, cid: str, reason: str, reviewer: str, at: str) -> dict:
    case = get_case(root, cid)
    case["retired"] = {"at": at, "reviewer": reviewer, "reason": reason}
    save_case(root, case)
    return case


def cases_sha256(cases: list[dict]) -> str:
    """Hash of what the active cases ask for, so accept can tell when the case set changed after a gate."""
    keys = sorted(json.dumps([c["case_id"], c["expect"], c["match"], c["must_mention"], c["package"]["sha256"]],
                             sort_keys=True) for c in cases)
    return hashlib.sha256("\n".join(keys).encode("utf-8")).hexdigest()


# ---- checking a case against a review ------------------------------------------------------

def _mentions(tag: str, text: str) -> bool:
    return re.search(r"(?<![A-Z0-9-])" + re.escape(tag.upper()) + r"(?![A-Z0-9-])", text.upper()) is not None


def comment_text(c) -> str:
    return " | ".join([c.affected_entity_key, c.reason, c.suggested_fix, c.supporting_quote or "",
                       " ".join(c.cited_sheets), *c.evidence_lines])


def check_case(case: dict, comments: list) -> tuple[str, str]:
    """pass or fail for one case against the issued comments of one review, with a short reason."""
    match = case["match"]
    if match.get("finding_id"):
        hits = [c for c in comments if c.finding_id == match["finding_id"]]
    else:
        hits = [c for c in comments if _mentions(match["tag"], " ".join([c.affected_entity_key, c.supporting_quote or "",
                                                                          *c.evidence_lines]))]
    if match.get("rule_id"):
        hits = [c for c in hits if c.rule_id == match["rule_id"]]
    if case["expect"] == "silence":
        return ("pass", "silent") if not hits else ("fail", f"still raised as {hits[0].finding_id}")
    if not hits:
        return "fail", "not raised"
    terms = case.get("must_mention") or []
    for c in hits:
        missing = [t for t in terms if t.lower() not in comment_text(c).lower()]
        if not missing:
            return "pass", f"raised as {c.finding_id}"
    return "fail", f"raised as {hits[0].finding_id} but does not mention {', '.join(missing)}"


def describe(case: dict) -> str:
    m = case["match"]
    what = m.get("finding_id") or f"tag {m['tag']}" + (f" ({m['rule_id']})" if m.get("rule_id") else "")
    return f"{case['mark']:<11} expects {case['expect']:<7} {what}"
