"""Verdict and miss log: one append-only JSONL file per job folder.

Every finding gets a stable id, F- plus eight hex characters of the SHA-256 of the
review name and the finding id. The v1 finding id is built from rule, entity and
kind and the v2 comment id from the error type and anchor, so the same finding in a
later run of the same package keeps the same stable id.

Record types (field "type"):
  verdict   accepted, rejected or edited, with a one line reason and the reviewer;
            an edited verdict keeps the original text and the corrected text
  miss      an issue a person found that the agent did not
  session   reviewer minutes for one run, when the reviewer gives them
A later verdict on the same finding in the same run replaces the earlier one when
the log is read; nothing is ever deleted from the file.
"""

from __future__ import annotations

import csv
import getpass
import hashlib
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Optional

from improve.paths import LOG_NAME, job_dirs

VERDICTS = ("accepted", "rejected", "edited")
CSV_DECISIONS = {"accepted": "accepted", "accept": "accepted", "rejected": "rejected", "reject": "rejected",
                 "edited": "edited", "edit": "edited", "changed": "edited", "change": "edited"}
MISS_DOCUMENTS = ("drawings", "points", "sequence", "spec", "other")
LOG_VERSION = 1


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def reviewer_name(arg: Optional[str]) -> str:
    return (arg or getpass.getuser()).strip()


def stable_id(review: str, finding_id: str) -> str:
    return "F-" + hashlib.sha256(f"{review}|{finding_id}".encode("utf-8")).hexdigest()[:8]


def one_line(text: str, field: str) -> str:
    text = " ".join((text or "").split())
    if not text:
        raise SystemExit(f"{field} must not be empty")
    return text


def _key_values(path: Path) -> dict:
    out = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if ": " in line:
                k, v = line.split(": ", 1)
                out.setdefault(k.strip(), v.strip())
    return out


def resolve_run(job: Path, run: str) -> Path:
    if run == "latest":
        runs = sorted((job / "runs").glob("run_*"), key=lambda p: p.stat().st_mtime)
        if not runs:
            raise SystemExit(f"No runs yet in {job / 'runs'}. Run a review there first (python -m improve run).")
        return runs[-1]
    path = Path(run).resolve()
    if not (path / "review_report.csv").is_file():
        raise SystemExit(f"{path} is not a review run folder (no review_report.csv).")
    return path


# Decision: both reviews write review_report.csv; v1 names the finding_id column, v2 the comment_id column
def read_run(run_dir: Path) -> dict:
    """The findings of one run, each with its stable id, plus what the run was made with."""
    with (run_dir / "review_report.csv").open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    header = rows[0].keys() if rows else []
    if rows and "finding_id" not in header and "comment_id" not in header:
        raise SystemExit(f"{run_dir / 'review_report.csv'} has neither a finding_id nor a comment_id column.")
    if "comment_id" in header or (run_dir / "check_log.jsonl").is_file():
        review = "spec_review"
        summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8")) \
            if (run_dir / "run_summary.json").is_file() else {}
        meta = {"library_version": "n/a (spec review)", "prompt_version": summary.get("prompt_version", "n/a"),
                "model": summary.get("engine", summary.get("model", "n/a"))}
    else:
        review = "submittal_review"
        log = _key_values(run_dir / "run_log.txt")
        lib = log.get("rule_library_version", "")
        meta = {"library_version": lib.split(" ")[0] if lib and lib != "n/a" else "pre-library",
                "prompt_version": log.get("prompt_version", "n/a"), "model": log.get("classifier_name", "n/a")}
    findings = []
    for n, row in enumerate(rows, start=2):
        fid = row.get("finding_id") or row.get("comment_id") or ""
        if review == "submittal_review":
            text = row.get("reason", "") + (f" | Suggested fix: {row['suggested_fix']}" if row.get("suggested_fix") else "")
            entry = {"section": row.get("section", "comment"), "rule_id": row.get("rule_id", ""),
                     "entity": row.get("entity", ""), "quote": row.get("supporting_quote", ""),
                     "cited_sheets": row.get("cited_sheets", "")}
        else:
            text = row.get("reason", "")
            entry = {"section": "comment", "rule_id": row.get("error_type", ""), "entity": row.get("where", ""),
                     "quote": "", "cited_sheets": ""}
        findings.append({"stable_id": stable_id(review, fid), "finding_id": fid, "text": text, "csv_row": n,
                         "decision": (row.get("reviewer_decision") or "").strip().lower(),
                         "note": (row.get("reviewer_note") or "").strip(),
                         "corrected": (row.get("reviewer_corrected") or "").strip(), **entry})
    return {"review": review, "run_id": run_dir.name, "run_dir": str(run_dir), "findings": findings, **meta}


def append(job: Path, record: dict) -> dict:
    record = {"log_version": LOG_VERSION, "at": now(), "job": job.name, **record}
    with (job / LOG_NAME).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def read_log(job: Path) -> list[dict]:
    path = job / LOG_NAME
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def all_records(root: Path) -> list[dict]:
    return [r for job in job_dirs(root) for r in read_log(job)]


def latest_verdicts(records: list[dict]) -> list[dict]:
    """One verdict per finding per run: the last one recorded."""
    latest = {}
    for r in records:
        if r.get("type") == "verdict":
            latest[(r["job"], r["run_id"], r["stable_id"])] = r
    return list(latest.values())


def verdict_record(run: dict, finding: dict, verdict: str, reason: str, reviewer: str,
                   corrected: Optional[str] = None) -> dict:
    if verdict not in VERDICTS:
        raise SystemExit(f"verdict must be one of {', '.join(VERDICTS)}")
    rec = {"type": "verdict", "review": run["review"], "run_id": run["run_id"], "run_dir": run["run_dir"],
           "library_version": run["library_version"], "prompt_version": run["prompt_version"], "model": run["model"],
           "stable_id": finding["stable_id"], "finding_id": finding["finding_id"], "section": finding["section"],
           "rule_id": finding["rule_id"], "entity": finding["entity"], "verdict": verdict,
           "reason": one_line(reason, "reason"), "reviewer": one_line(reviewer, "reviewer"),
           "original_text": finding["text"]}
    if verdict == "edited":
        rec["corrected_text"] = one_line(corrected or "", "corrected text for an edited finding")
    return rec


def miss_record(document: str, where: str, tag: str, category: str, what: str, reviewer: str,
                library_version: str, run: Optional[dict] = None) -> dict:
    if document not in MISS_DOCUMENTS:
        raise SystemExit(f"document must be one of {', '.join(MISS_DOCUMENTS)}")
    rec = {"type": "miss", "document": document, "where": one_line(where, "page or sheet"),
           "tag": one_line(tag, "tag or point").upper(), "category": " ".join(category.lower().split()),
           "what": one_line(what, "what was wrong"), "reviewer": one_line(reviewer, "reviewer"),
           "library_version": run["library_version"] if run else library_version}
    if not rec["category"]:
        raise SystemExit("category must not be empty")
    if run:
        rec.update(review=run["review"], run_id=run["run_id"], run_dir=run["run_dir"])
    return rec


def headline(records: list[dict], library_version: Optional[str] = None) -> dict:
    """The three headline numbers, from verdicts on issued comments and from the miss log.

    share accepted  accepted / every verdict on an issued comment
    catch rate      real issues the agent raised (accepted or edited) /
                    (those + issues a person found that the agent missed)
    minutes saved   sum of (manual estimate - minutes spent) over runs that recorded both
    """
    def keep(r):
        return library_version is None or r.get("library_version") == library_version
    verdicts = [v for v in latest_verdicts(records) if keep(v) and v.get("section") == "comment"]
    misses = [r for r in records if r.get("type") == "miss" and keep(r)]
    sessions = [r for r in records if r.get("type") == "session" and keep(r)]
    counts = Counter(v["verdict"] for v in verdicts)
    total, real = len(verdicts), counts["accepted"] + counts["edited"]
    minutes = [s["minutes_manual_estimate"] - s["minutes_spent"] for s in sessions
               if s.get("minutes_manual_estimate") is not None and s.get("minutes_spent") is not None]
    return {"library_version": library_version or "all", "verdicts": total, "accepted": counts["accepted"],
            "edited": counts["edited"], "rejected": counts["rejected"], "human_misses": len(misses),
            "share_accepted": round(counts["accepted"] / total, 3) if total else None,
            "catch_rate": round(real / (real + len(misses)), 3) if real + len(misses) else None,
            "minutes_saved": round(sum(minutes), 1) if minutes else None,
            "misses_by_category": dict(sorted(Counter(m["category"] for m in misses).items()))}


def tag_check(tag: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/ -]*", tag.strip()):
        raise SystemExit(f"tag or point {tag!r} has characters a tag does not use")
    return tag.strip()
