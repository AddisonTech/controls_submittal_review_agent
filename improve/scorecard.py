"""Eval, scorecard and gate for the improvement loop (v2.1).

Runs the v1 agent on the frozen development pairs (the fixtures and dev_a, dev_b,
dev_c, each with its clean twin), scores it against labels the agent never sees, and
builds a scorecard: seeded errors caught, wrong comments, comments on clean twins,
misses by category, run time, and the change from the last saved scorecard. Each
saved scorecard carries the rule library version and hash, the prompt version and
hash, the model and the git commit.

The gate fails when a change catches fewer seeded errors, raises more wrong comments
or puts any comment on a clean twin compared with the saved baseline, or when the
prompt or the library changed without a version bump. The sealed v1 holdout is never
scored here: every set is checked against both holdout registries before it runs.

This file is the metric script pinned by SHA-256 when a new holdout is registered
(improve/holdouts.py).
"""

from __future__ import annotations

import hashlib
import inspect
import json
import subprocess
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Optional

from improve import ROOT
import holdout as v1_holdout  # tools/holdout.py, the sealed v1 holdout guard
import rule_library as rl
import submittal_review as sr

FIX, EVAL = ROOT / "tests" / "fixtures", ROOT / "eval_sets"
DEV_PAIRS = [(FIX / "seeded", FIX / "clean")] + [(EVAL / n, EVAL / f"{n}_clean") for n in ("dev_a", "dev_b", "dev_c")]
SMOKE_PAIRS = DEV_PAIRS[:1]
SCORECARDS = ROOT / "scorecards"
HELD_PREFIX = "not issued: held by library rule"


def prompt_sha256() -> str:
    """Hash of every piece of the N7 prompt and reply format, so a prompt edit is visible."""
    parts = [sr.PROMPT_HEADER, sr.QUESTIONS_CONVENTION, sr.QUESTIONS_NO_CONVENTION, sr.QUOTE_RULES,
             inspect.getsource(sr.build_prompt), inspect.getsource(sr.reply_schema),
             inspect.getsource(sr.convention_clauses), inspect.getsource(sr.allowed_verdicts)]
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def git_commit() -> str:
    try:
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              timeout=10).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, capture_output=True,
                               text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "not a git checkout"
    return (head + ("+uncommitted" if dirty else "")) if head else "not a git checkout"


def score_set(state: dict, labels: dict) -> dict:
    """Caught, missed and wrong for one set. Same counting as tools/benchmark.py (P4-C7)."""
    seeded = {e["finding_id"]: e["rule_id"] for e in labels.get("seeded_errors", [])}
    by_id = {c.finding.finding_id: c for c in state["classified_findings"]}
    issued = state["ordered_comments"]
    caught = {c.finding_id for c in issued if c.finding_id in seeded and c.finding_id in by_id
              and sr.evidence_complete(by_id[c.finding_id].finding)}
    wrong = [c for c in issued if c.finding_id not in caught]
    missed = {f: r for f, r in seeded.items() if f not in caught}
    return {"seeded": len(seeded), "caught": len(caught), "missed": sorted(missed),
            "missed_by_rule": dict(Counter(missed.values())), "wrong": [c.finding_id for c in wrong],
            "wrong_by_rule": dict(Counter(c.rule_id for c in wrong)), "comments": len(issued),
            "unresolved": len(state["unresolved_findings"]), "conventions": len(state["convention_findings"]),
            "held_by_library": sum(c.reason.startswith(HELD_PREFIX) for c in state["unresolved_findings"])}


def refuse_holdouts(folder: Path, tool: str) -> None:
    from improve import holdouts
    v1_holdout.refuse(folder, tool)
    holdouts.refuse(folder, tool)


def run_sets(pairs, client, config: sr.ReviewConfig, library: dict, runs_dir: Path, tool: str = "improve eval") -> list[dict]:
    per_set = []
    for pair in pairs:
        for kind, folder in zip(("seeded", "clean"), pair):
            refuse_holdouts(folder, tool)
            started = time.monotonic()
            state = sr.run_review(folder, runs_dir, client, config, rule_library=library)
            labels = json.loads((folder / "error_labels.json").read_text(encoding="utf-8"))
            per_set.append({"set": folder.name, "kind": kind, "seconds": round(time.monotonic() - started, 1),
                            "dataset": state["run_metadata"].dataset, **score_set(state, labels)})
    return per_set


def totals(per_set: list[dict]) -> dict:
    seeded = [s for s in per_set if s["kind"] == "seeded"]
    clean = [s for s in per_set if s["kind"] == "clean"]
    caught, n = sum(s["caught"] for s in seeded), sum(s["seeded"] for s in seeded)
    wrong = sum(len(s["wrong"]) for s in seeded)
    missed = Counter()
    for s in seeded:
        missed.update(s["missed_by_rule"])
    return {"seeded_errors": n, "caught": caught, "missed": n - caught, "wrong_comments": wrong,
            "clean_twin_comments": sum(s["comments"] for s in clean),
            "recall": round(caught / n, 3) if n else None,
            "precision": round(caught / (caught + wrong), 3) if caught + wrong else None,
            "unresolved": sum(s["unresolved"] for s in per_set),
            "held_by_library": sum(s["held_by_library"] for s in per_set),
            "seeded_misses_by_rule": dict(sorted(missed.items())),
            "seconds": round(sum(s["seconds"] for s in per_set), 1)}


def build(per_set: list[dict], client, library: dict, human: Optional[dict] = None, backend: str = "") -> dict:
    return {"backend": backend, "recorded_at": datetime.now().isoformat(timespec="seconds"), "git_commit": git_commit(),
            "agent_version": sr.VERSION, "library_version": library["library_version"],
            "library_sha256": rl.library_sha256(library), "library_rules": len(library["rules"]),
            "prompt_version": sr.PROMPT_VERSION, "prompt_sha256": prompt_sha256(),
            "model": client.name, "model_digest": getattr(client, "model_digest", "n/a"),
            "sets": [s["set"] for s in per_set], "per_set": per_set, "totals": totals(per_set),
            "human": human or {}}


NUMBERS = ("caught", "seeded_errors", "wrong_comments", "clean_twin_comments", "unresolved", "held_by_library", "seconds")


def delta(card: dict, prev: Optional[dict]) -> dict:
    if not prev:
        return {}
    return {k: round(card["totals"][k] - prev["totals"].get(k, 0), 1) for k in NUMBERS
            if card["totals"][k] != prev["totals"].get(k, 0)}


# Decision: the gate refuses any loss of ground against the saved baseline, and any unversioned prompt or library edit
def compare(card: dict, base: dict) -> list[str]:
    if card["sets"] != base["sets"]:
        return [f"the baseline covers different sets ({', '.join(base['sets'])}); accept a new baseline first"]
    if card.get("backend", "") != base.get("backend", ""):
        return [f"the baseline was made on backend {base.get('backend') or 'default'}, not "
                f"{card.get('backend') or 'default'}; each backend keeps its own baseline"]
    t, b = card["totals"], base["totals"]
    problems = []
    if t["caught"] < b["caught"]:
        problems.append(f"seeded errors caught dropped {b['caught']} -> {t['caught']}")
    if t["wrong_comments"] > b["wrong_comments"]:
        problems.append(f"wrong comments rose {b['wrong_comments']} -> {t['wrong_comments']}")
    if t["clean_twin_comments"] > b["clean_twin_comments"]:
        problems.append(f"comments on clean twins rose {b['clean_twin_comments']} -> {t['clean_twin_comments']}")
    if card["prompt_sha256"] != base["prompt_sha256"] and card["prompt_version"] == base["prompt_version"]:
        problems.append(f"the prompt text changed but PROMPT_VERSION is still {card['prompt_version']}; bump it")
    if card["library_sha256"] != base["library_sha256"] and card["library_version"] == base["library_version"]:
        problems.append(f"the rule library changed but its version is still {card['library_version']}; bump it")
    return problems


# Decision: each backend keeps its own scorecards and baseline, so a change must hold its ground on the backend in
#           use. The default backend (Ollama with the configured model) keeps the original folder and files.
def cards_dir_for(cards_dir: Path, backend: str = "") -> Path:
    return Path(cards_dir) / "backends" / backend if backend else Path(cards_dir)


def baseline(cards_dir: Path) -> Optional[dict]:
    path = cards_dir / "baseline.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def last_saved(cards_dir: Path) -> Optional[dict]:
    saved = sorted(cards_dir.glob("scorecard_*.json"))
    return json.loads(saved[-1].read_text(encoding="utf-8")) if saved else None


def save(card: dict, cards_dir: Path, as_baseline: bool = False) -> Path:
    cards_dir.mkdir(parents=True, exist_ok=True)
    stamp, n = datetime.now().strftime("%Y%m%d_%H%M%S"), 2
    path = cards_dir / f"scorecard_{stamp}.json"
    while path.exists():  # never overwrite an earlier scorecard
        path, n = cards_dir / f"scorecard_{stamp}_{n}.json", n + 1
    card["file"] = path.name
    path.write_text(json.dumps(card, indent=2) + "\n", encoding="utf-8")
    t, h = card["totals"], card.get("human") or {}
    line = {"at": card["recorded_at"], "agent_version": card["agent_version"], "library_version": card["library_version"],
            "prompt_version": card["prompt_version"], "git_commit": card["git_commit"], "model": card["model"],
            "caught": t["caught"], "seeded_errors": t["seeded_errors"], "wrong_comments": t["wrong_comments"],
            "clean_twin_comments": t["clean_twin_comments"], "share_accepted": h.get("share_accepted"),
            "catch_rate": h.get("catch_rate"), "minutes_saved": h.get("minutes_saved"),
            "baseline": as_baseline, "scorecard": path.name}
    with (cards_dir / "history.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(line) + "\n")
    if as_baseline:
        (cards_dir / "baseline.json").write_text(json.dumps(card, indent=2) + "\n", encoding="utf-8")
    return path


def _n(v) -> str:
    return "n/a" if v is None else f"{v:g}" if isinstance(v, (int, float)) else str(v)


def render(card: dict, change: Optional[dict] = None) -> list[str]:
    t, h = card["totals"], card.get("human") or {}
    lines = [f"SCORECARD  agent {card['agent_version']}, library {card['library_version']} ({card['library_rules']} rules), "
             f"prompt {card['prompt_version']}, model {card['model']}, commit {card['git_commit']}",
             f"  seeded errors caught      {t['caught']} of {t['seeded_errors']}",
             f"  wrong comments            {t['wrong_comments']}",
             f"  comments on clean twins   {t['clean_twin_comments']}",
             f"  unresolved                {t['unresolved']} (held by library rules: {t['held_by_library']})",
             "  seeded misses by rule     " + (", ".join(f"{k} {v}" for k, v in t["seeded_misses_by_rule"].items()) or "none"),
             "  human misses by category  " + (", ".join(f"{k} {v}" for k, v in h.get("misses_by_category", {}).items())
                                              or "none logged"),
             f"  run time                  {t['seconds']} s over {len(card['sets'])} sets",
             f"  headline (library {h.get('library_version', card['library_version'])}): share accepted "
             f"{_n(h.get('share_accepted'))}, catch rate vs human found {_n(h.get('catch_rate'))}, "
             f"minutes saved {_n(h.get('minutes_saved'))}"]
    if change is not None:
        lines.append("  change from last saved    " + (", ".join(f"{k} {v:+g}" for k, v in change.items()) or "none"))
    return lines
