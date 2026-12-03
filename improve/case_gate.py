"""Correction gate: the agent against every saved case plus the dev set, item by item.

Items are every active case in the store, the synthetic example cases in the repo, and
the dev set broken into items: each seeded error in each dev set must be caught, each
seeded set must carry no wrong comment, each clean twin must carry no comment. The
agent runs once per package; a case on a dev package reuses that run.

The gate passes only when nothing that passed in the last accepted baseline now fails,
and the dev totals lose no ground (improve/scorecard.py compare: seeded errors caught,
wrong comments, clean twin comments, and no prompt or library edit without a version
bump). A case that never passed is open: it is listed, and it does not block.

Every gate run writes a report to <cases>\\_gate\\reports. Nothing becomes the baseline
until a person runs python -m improve accept, which refuses a failing report and a
report made with other code, prompt, library, config or cases than the ones in place.
The case baseline lives in the case store, outside the repo; accept also saves the dev
scorecard as scorecards\\baseline.json so python -m improve eval agrees with it.

Holdouts are never run: every package is checked against both holdout registries.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from improve import cases, scorecard
import rule_library as rl
import submittal_review as sr

GATE = "_gate"
DEV_FOLDERS = {f.name: f for pair in scorecard.DEV_PAIRS for f in pair}
CODE_FILES = (Path(sr.__file__), Path(rl.__file__))


def gate_dir(root: Path, backend: str = "") -> Path:
    """The gate folder for one backend. The default backend keeps <cases>\\_gate; others get _gate\\backends\\<name>."""
    return root / GATE / "backends" / backend if backend else root / GATE


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fingerprint(library: dict, config_path: Path, active: list[dict], backend: str = "") -> dict:
    """What a gate result was made with. accept refuses a report whose fingerprint no longer matches."""
    return {"backend": backend or "default", "agent_version": sr.VERSION, "code_sha256": _sha(b"".join(p.read_bytes() for p in CODE_FILES)),
            "prompt_version": sr.PROMPT_VERSION, "prompt_sha256": scorecard.prompt_sha256(),
            "library_version": library["library_version"], "library_sha256": rl.library_sha256(library),
            "config_sha256": _sha(Path(config_path).read_bytes()) if Path(config_path).is_file() else "defaults",
            "cases_sha256": cases.cases_sha256(active)}


def active_cases(root: Path) -> list[dict]:
    """The store's active cases, then the shipped examples; a store case with an example's id replaces it."""
    store = cases.load_cases(root)
    ids = {c["case_id"] for c in store}
    return store + [c for c in cases.load_examples() if c["case_id"] not in ids]


def dev_items(per_set: list[dict]) -> dict[str, str]:
    items = {}
    for s in per_set:
        name = s["set"]
        if s["kind"] == "seeded":
            labels = json.loads((DEV_FOLDERS[name] / "error_labels.json").read_text(encoding="utf-8"))
            for e in labels["seeded_errors"]:
                items[f"dev {name} {e['finding_id']}"] = "fail" if e["finding_id"] in s["missed"] else "pass"
            items[f"dev {name} no wrong comments"] = "fail" if s["wrong"] else "pass"
        else:
            items[f"dev {name} no comments"] = "fail" if s["comments"] else "pass"
    return items


def load_baseline(root: Path, backend: str = "") -> Optional[dict]:
    path = gate_dir(root, backend) / "baseline.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def run(client, config: sr.ReviewConfig, library: dict, root: Path, dev_runs_dir: Path, scorecards_dir: Path,
        config_path: Path, human: Optional[dict] = None, tool: str = "improve gate", backend: str = "") -> dict:
    active = active_cases(root)
    for c in active:  # refuse before any run, so a holdout is never reviewed
        if cases.package_folder(c).is_dir():
            scorecard.refuse_holdouts(cases.package_folder(c), tool)
    states, per_set = {}, []
    for pair in scorecard.DEV_PAIRS:
        for kind, folder in zip(("seeded", "clean"), pair):
            scorecard.refuse_holdouts(folder, tool)
            started = time.monotonic()
            state = sr.run_review(folder, dev_runs_dir, client, config, rule_library=library)
            labels = json.loads((folder / "error_labels.json").read_text(encoding="utf-8"))
            per_set.append({"set": folder.name, "kind": kind, "seconds": round(time.monotonic() - started, 1),
                            "dataset": state["run_metadata"].dataset, **scorecard.score_set(state, labels)})
            states[json.dumps(cases.package_hashes(folder), sort_keys=True)] = state
    card = scorecard.build(per_set, client, library, human, backend)

    results = {}
    for c in active:
        entry = {"mark": c["mark"], "expect": c["expect"], "source": c["source"], "what": cases.describe(c),
                 "ref": c.get("ref", ""), "source_tag": c.get("source_tag", "")}
        problem = cases.package_problem(c)
        if problem:
            results[c["case_id"]] = {**entry, "status": "not run", "detail": problem}
            continue
        key = cases.package_key(c)
        if key not in states:
            states[key] = sr.run_review(cases.package_folder(c), gate_dir(root, backend) / "runs", client, config,
                                        rule_library=library)
        status, detail = cases.check_case(c, states[key]["ordered_comments"])
        results[c["case_id"]] = {**entry, "status": status, "detail": detail}
    return compare(card, results, library, root, scorecards_dir, config_path, active, tool, backend)


def _metrics(card: dict, results: dict) -> dict:
    t = card["totals"]
    ran = [r for r in results.values() if r["status"] != "not run"]
    find = [r for r in ran if r["expect"] == "finding"]
    silent = [r for r in ran if r["expect"] == "silence"]
    found = sum(r["status"] == "pass" for r in find)
    return {"dev_recall": t["recall"], "dev_caught": t["caught"], "dev_seeded": t["seeded_errors"],
            "dev_wrong_comments": t["wrong_comments"], "dev_clean_twin_comments": t["clean_twin_comments"],
            "cases_active": len(results), "cases_real": sum(r["source"] == "real" for r in results.values()),
            "case_recall": round(found / len(find), 3) if find else None, "case_found": found, "case_expected": len(find),
            "case_wrong_comments": sum(r["status"] != "pass" for r in silent), "case_false_alarm_cases": len(silent),
            "cases_open": sum(r["status"] != "pass" for r in ran), "cases_not_run": len(results) - len(ran)}


def compare(card: dict, results: dict, library: dict, root: Path, scorecards_dir: Path, config_path: Path,
            active: list[dict], tool: str, backend: str = "") -> dict:
    base_card, base_cases = scorecard.baseline(scorecards_dir), load_baseline(root, backend)
    problems = scorecard.compare(card, base_card) if base_card else \
        ["no saved dev baseline scorecard (python -m improve eval --accept)"]
    prev = {}
    if base_card and base_card["sets"] == card["sets"]:
        prev.update(dev_items(base_card["per_set"]))
    if base_cases:
        prev.update(base_cases["results"])
    now = {**dev_items(card["per_set"]), **{cid: r["status"] for cid, r in results.items()}}
    passed = lambda s: s == "pass"  # noqa: E731
    broken = sorted(i for i in now if i in prev and passed(prev[i]) and not passed(now[i]))
    fixed = sorted(i for i in now if i in prev and not passed(prev[i]) and passed(now[i]))
    same_pass = sorted(i for i in now if i in prev and passed(prev[i]) and passed(now[i]))
    same_fail = sorted(i for i in now if i in prev and not passed(prev[i]) and not passed(now[i]))
    new = sorted(i for i in now if i not in prev)
    if broken:
        problems.append(f"{len(broken)} item(s) that passed in the accepted baseline now fail: {', '.join(broken)}")
    status = "FAIL" if problems else "PASS"
    return {"report_version": 1, "at": datetime.now().isoformat(timespec="seconds"), "tool": tool, "status": status,
            "problems": problems, "fingerprint": fingerprint(library, config_path, active, backend),
            "case_baseline": (base_cases or {}).get("accepted_at"), "dev_baseline": (base_card or {}).get("recorded_at"),
            "newly_fixed": fixed, "newly_broken": broken, "unchanged_pass": same_pass, "unchanged_fail": same_fail,
            "new_pass": [i for i in new if passed(now[i])], "new_open": [i for i in new if not passed(now[i])],
            "dropped": sorted(i for i in prev if i not in now and not i.startswith("dev ")),
            "items": now, "cases": results, "metrics": _metrics(card, results), "card": card}


def _n(v) -> str:
    return "n/a" if v is None else f"{v:g}"


def render(report: dict) -> list[str]:
    m, card, cs = report["metrics"], report["card"], report["cases"]

    def named(ids):
        return ", ".join(f"{i} ({cs[i]['what'].split()[0]})" if i in cs else i for i in ids) or "none"
    lines = [f"CORRECTION GATE {report['status']}  agent {card['agent_version']}, library {card['library_version']}, "
             f"prompt {card['prompt_version']}, model {card['model']}, commit {card['git_commit']}",
             f"  dev set        recall {_n(m['dev_recall'])} ({m['dev_caught']} of {m['dev_seeded']}), wrong comments "
             f"{m['dev_wrong_comments']}, comments on clean twins {m['dev_clean_twin_comments']}",
             f"  cases          {m['cases_active']} active ({m['cases_real']} real), recall {_n(m['case_recall'])} "
             f"({m['case_found']} of {m['case_expected']} expected findings raised), wrong comments "
             f"{m['case_wrong_comments']} (of {m['case_false_alarm_cases']} false alarm cases), open {m['cases_open']}",
             f"  newly fixed    {len(report['newly_fixed'])}: {named(report['newly_fixed'])}",
             f"  newly broken   {len(report['newly_broken'])}: {named(report['newly_broken'])}",
             f"  unchanged      {len(report['unchanged_pass']) + len(report['unchanged_fail'])} "
             f"({len(report['unchanged_pass'])} pass, {len(report['unchanged_fail'])} still open)",
             f"  new            {len(report['new_pass']) + len(report['new_open'])} "
             f"({len(report['new_pass'])} pass, {len(report['new_open'])} open)"]
    if m["cases_not_run"]:
        lines.append(f"  not run        {m['cases_not_run']}: " + "; ".join(
            f"{i} {r['detail']}" for i, r in cs.items() if r["status"] == "not run"))
    if report["dropped"]:
        lines.append(f"  no longer in the set (retired): {', '.join(report['dropped'])}")
    open_now = [(i, r) for i, r in cs.items() if r["status"] == "fail"]
    for i, r in open_now[:20]:
        lines.append(f"  open {i} {r['what']}: {r['detail']}")
    if not report["case_baseline"]:
        lines.append("  no accepted case baseline yet: every case counts as new until python -m improve accept")
    lines += [f"  problem: {p}" for p in report["problems"]]
    return lines


def save_report(root: Path, report: dict, backend: str = "") -> Path:
    folder = gate_dir(root, backend) / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    stamp, n = datetime.now().strftime("%Y%m%d_%H%M%S"), 2
    path = folder / f"gate_{stamp}.json"
    while path.exists():
        path, n = folder / f"gate_{stamp}_{n}.json", n + 1
    report["file"] = path.name
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    path.with_suffix(".txt").write_text("\n".join(render(report)) + "\n", encoding="utf-8")
    return path


def latest_report(root: Path, backend: str = "") -> Path:
    reports = sorted((gate_dir(root, backend) / "reports").glob("gate_*.json"), key=lambda p: p.stat().st_mtime)
    if not reports:
        raise SystemExit("No gate report yet. Run python -m improve gate first.")
    return reports[-1]


def accept(root: Path, report_path: Path, current: dict, scorecards_dir: Path, reviewer: str, reason: str,
           backend: str = "") -> dict:
    """Make one gate report the accepted baseline. Refuses a failing or stale report."""
    report = json.loads(Path(report_path).read_text(encoding="utf-8"))
    if report["status"] != "PASS":
        raise SystemExit(f"{Path(report_path).name} is a gate FAIL; a failing result is never accepted. Fix the change "
                         "or retire a case that no longer holds, then run the gate again.")
    if report["fingerprint"].get("backend", "default") != (backend or "default"):
        raise SystemExit(f"{Path(report_path).name} was made on backend {report['fingerprint'].get('backend')}, not "
                         f"{backend or 'default'}. Each backend accepts only its own gate reports.")
    stale = [k for k, v in current.items() if report["fingerprint"].get(k) != v]
    if stale:
        raise SystemExit(f"{Path(report_path).name} was made with a different {', '.join(stale)} than what is in place "
                         "now. Run python -m improve gate again and accept that report.")
    base = {"accepted_at": datetime.now().isoformat(timespec="seconds"), "reviewer": reviewer, "reason": reason,
            "report": Path(report_path).name, "fingerprint": report["fingerprint"],
            "results": {cid: r["status"] for cid, r in report["cases"].items()}}
    folder = gate_dir(root, backend)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "baseline.json").write_text(json.dumps(base, indent=2) + "\n", encoding="utf-8")
    with (folder / "accepted.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({k: base[k] for k in ("accepted_at", "reviewer", "reason", "report")}) + "\n")
    dev = scorecard.baseline(scorecards_dir)
    if not dev or dev.get("recorded_at") != report["card"]["recorded_at"]:
        scorecard.save(report["card"], scorecards_dir, as_baseline=True)
    return base
