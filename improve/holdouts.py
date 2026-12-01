"""Registry for future holdout sets, kept the same way as the first one (P5-C2).

The v1 holdout (eval_sets/holdout_registration.json, scored 2026-11-17) stays sealed
and is never read here except to refuse it. A new holdout is registered before any
run: the SHA-256 of its inputs and sealed labels and of the metric script
(improve/scorecard.py) go into eval_sets/holdout_registry.json. It is scored once
with `improve holdout-score`, which refuses if anything changed since registration
or if it was already scored, and records the result. eval, gate and approve refuse
every registered holdout folder.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from improve import ROOT
import submittal_review as sr

REGISTRY = ROOT / "eval_sets" / "holdout_registry.json"
METRIC_SCRIPT = ROOT / "improve" / "scorecard.py"
RESULTS = ROOT / "validation" / "results"
FILES = tuple(sr.REQUIRED_FILES.values())
LABELS = "error_labels.json"


def sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load(path: Optional[Path] = None) -> dict:
    path = path or REGISTRY
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"holdouts": {}}


def _rel(folder: Path) -> str:
    folder = Path(folder).resolve()
    return str(folder.relative_to(ROOT)).replace("\\", "/") if ROOT in folder.parents else str(folder)


def _abs(stored: str) -> Path:
    p = Path(stored)
    return p if p.is_absolute() else ROOT / p


def _known_sets() -> dict[str, str]:
    """Input hashes of every frozen set already seen in development, by file hash."""
    seen = {}
    for manifest in (sr.FROZEN_DATASETS, sr.FROZEN_EVAL_SETS):
        if manifest.is_file():
            for name, info in json.loads(manifest.read_text(encoding="utf-8")).get("datasets", {}).items():
                for h in info.get("files", {}).values():
                    seen[h] = name
    return seen


def is_registered(folder: Path, registry: Optional[Path] = None) -> bool:
    folder = Path(folder).resolve()
    for h in load(registry).get("holdouts", {}).values():
        for case in (h["seeded"], h["clean"]):
            if _abs(case["folder"]).resolve() == folder:
                return True
            if all((folder / n).is_file() for n in case["inputs"]) and all(
                    sha256(folder / n) == v for n, v in case["inputs"].items()):
                return True
    return False


def refuse(folder: Path, tool: str, registry: Optional[Path] = None) -> None:
    if is_registered(folder, registry):
        raise SystemExit(f"{tool}: {Path(folder).name} is a registered holdout. It is scored once, with "
                         "python -m improve holdout-score, and never used for tuning.")


def _case(folder: Path, kind: str) -> dict:
    missing = [n for n in FILES + (LABELS,) if not (folder / n).is_file()]
    if missing:
        raise SystemExit(f"{folder} is missing {', '.join(missing)}")
    return {"folder": _rel(folder), "kind": kind, "inputs": {n: sha256(folder / n) for n in FILES},
            "labels": {LABELS: sha256(folder / LABELS)}}


def register(name: str, seeded: Path, clean: Path, registry: Optional[Path] = None) -> dict:
    path = registry or REGISTRY
    reg = load(path)
    if name in reg["holdouts"]:
        raise SystemExit(f"{name} is already registered. A holdout is registered once; pick a new name.")
    seen = _known_sets()
    cases = {"seeded": _case(Path(seeded).resolve(), "seeded"), "clean": _case(Path(clean).resolve(), "clean")}
    for case in cases.values():
        used = {seen[h] for h in case["inputs"].values() if h in seen}
        if used:
            raise SystemExit(f"{case['folder']} shares files with {', '.join(sorted(used))}, which development has "
                             "already seen. A holdout must be new.")
    entry = {"registered_on": date.today().isoformat(), "metric_script": _rel(METRIC_SCRIPT),
             "metric_script_sha256": sha256(METRIC_SCRIPT), **cases, "final_run": None}
    reg["holdouts"][name] = entry
    path.write_text(json.dumps(reg, indent=2) + "\n", encoding="utf-8")
    return entry


def untouched(entry: dict) -> list[str]:
    problems = []
    for kind in ("seeded", "clean"):
        case = entry[kind]
        folder = _abs(case["folder"])
        for fname, h in {**case["inputs"], **case["labels"]}.items():
            if not (folder / fname).is_file() or sha256(folder / fname) != h:
                problems.append(f"{kind}: {fname} changed since registration")
    if sha256(METRIC_SCRIPT) != entry["metric_script_sha256"]:
        problems.append("improve/scorecard.py changed since this holdout was registered")
    return problems


def score_once(name: str, client, config, library: dict, runs_dir: Path, registry: Optional[Path] = None,
               results_dir: Optional[Path] = None) -> dict:
    from improve import scorecard
    path = registry or REGISTRY
    reg = load(path)
    entry = reg["holdouts"].get(name)
    if not entry:
        raise SystemExit(f"No holdout named {name} is registered.")
    if entry.get("final_run"):
        raise SystemExit(f"{name} was already scored on {entry['final_run']['at']}. One final evaluation is allowed; "
                         "register a new holdout for a later revision.")
    changed = untouched(entry)
    if changed:
        raise SystemExit("Refusing the holdout run: " + "; ".join(changed))
    per_set = []
    for kind in ("seeded", "clean"):
        folder = _abs(entry[kind]["folder"])
        started = time.monotonic()
        state = sr.run_review(folder, runs_dir, client, config, rule_library=library)
        labels = json.loads((folder / LABELS).read_text(encoding="utf-8"))
        per_set.append({"set": folder.name, "kind": kind, "seconds": round(time.monotonic() - started, 1), "dataset": state["run_metadata"].dataset,
                        **scorecard.score_set(state, labels)})
    card = scorecard.build(per_set, client, library)
    card["holdout"] = name
    out_dir = results_dir or RESULTS
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"holdout_{name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(card, indent=2) + "\n", encoding="utf-8")
    entry["final_run"] = {"at": datetime.now().isoformat(timespec="seconds"), "result": out.name,
                          "library_version": library["library_version"], "prompt_version": sr.PROMPT_VERSION}
    path.write_text(json.dumps(reg, indent=2) + "\n", encoding="utf-8")
    return card
