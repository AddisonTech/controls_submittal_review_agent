"""Command line for the improvement loop: python -m improve <command> --help."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Optional

import rule_library as rl
import submittal_review as sr
import engines as en
from improve import ROOT, case_gate, cases, holdouts, logs, mark, proposals, scorecard
from improve.paths import job_dir, job_dirs, jobs_root

EVAL_RUNS = ROOT / "scorecards" / "runs"  # synthetic dev set runs, never committed


def _backend(args, config) -> tuple[str, str]:
    """(backend, model) from --backend/--model and api_config.json; recorded replies count as the default backend."""
    if args.classifier == "recorded":
        return "ollama", config.model_name
    return en.resolve_backend(args.backend, args.model, config, en.load_api_config(Path(args.api_config)))


def _key(args, config=None) -> str:
    """The backend's name for its own baselines: empty for the default, so earlier files stay the default's."""
    config = config or sr.load_config(Path(args.config))
    return en.backend_key(*_backend(args, config), config)


def _cards(args, config=None) -> Path:
    return scorecard.cards_dir_for(Path(args.scorecards_dir), _key(args, config))


def _client(args, config, client, folders=()):
    if client is not None:
        return client
    if args.classifier == "recorded":
        return sr.RecordedResponseClient(sr.DEFAULT_RESPONSES)
    backend, model = _backend(args, config)
    if backend == "claude":
        for folder in folders:  # a package that is not a frozen public or synthetic set stays local without --allow-cloud
            en.check_cloud_allowed(model, Path(folder), args.allow_cloud)
    return en.make_backend(backend, model, config, args.ollama_url, api=en.load_api_config(Path(args.api_config)),
                           run_label=f"improve {args.command}")


def _spend(c) -> None:
    if en.spend_line(c):
        print(en.spend_line(c))


def _library(args) -> dict:
    return rl.load_library(Path(args.library))


def _human(args, library: dict) -> dict:
    root = jobs_root(args.jobs_dir)
    return logs.headline(logs.all_records(root), library["library_version"]) if root.is_dir() else \
        logs.headline([], library["library_version"])


def _eval(args, client, library: dict, tool: str) -> dict:
    config = sr.load_config(Path(args.config))
    c = _client(args, config, client)
    per_set = scorecard.run_sets(scorecard.DEV_PAIRS, c, config, library, Path(args.runs_dir), tool)
    _spend(c)
    return scorecard.build(per_set, c, library, _human(args, library), _key(args, config))


def _gate(args, client, library: dict, tool: str) -> tuple[dict, Path]:
    """The correction gate (every case plus the dev set) with this library; the report is saved in the case store."""
    config = sr.load_config(Path(args.config))
    root = cases.cases_root(args.cases_dir)
    key = _key(args, config)
    folders = [cases.package_folder(c) for c in case_gate.active_cases(root) if cases.package_folder(c).is_dir()]
    c = _client(args, config, client, folders)
    report = case_gate.run(c, config, library, root, Path(args.runs_dir), _cards(args, config), Path(args.config),
                           _human(args, library), tool, key)
    _spend(c)
    return report, case_gate.save_report(root, report, key)


# ---------------------------------------------------------------------------
# review, miss, run
# ---------------------------------------------------------------------------

def cmd_run(args, client) -> int:
    job = job_dir(jobs_root(args.jobs_dir), args.job)
    config = sr.load_config(Path(args.config))
    state = sr.run_review(Path(args.input), job / "runs", _client(args, config, client, [Path(args.input)]), config,
                          rule_library=_library(args))
    run_dir = Path(state["output_folder_path"])
    print(f"Run {run_dir.name} saved in job {job.name}: {len(state['ordered_comments'])} comments. "
          f"Next: python -m improve review --job {job.name} --run latest --list")
    return 0


def cmd_review(args, client) -> int:
    job = job_dir(jobs_root(args.jobs_dir), args.job)
    run = logs.read_run(logs.resolve_run(job, args.run))
    if args.list:
        done = {v["stable_id"]: v["verdict"] for v in logs.latest_verdicts(logs.read_log(job)) if v["run_id"] == run["run_id"]}
        print(f"{run['review']} run {run['run_id']} in job {job.name} (library {run['library_version']}, "
              f"prompt {run['prompt_version']}): {len(run['findings'])} findings")
        for f in run["findings"]:
            print(f"  {f['stable_id']}  {f['section']:<10} {f['rule_id']:<6} {f['entity']:<24} "
                  f"{done.get(f['stable_id'], '-'):<9} {f['text'][:70]}")
        return 0
    reviewer = logs.reviewer_name(args.reviewer)
    records = []
    if args.from_csv:
        for f in run["findings"]:
            if not f["decision"]:
                continue
            verdict = logs.CSV_DECISIONS.get(f["decision"])
            if not verdict:
                raise SystemExit(f"review_report.csv row {f['csv_row']}: reviewer_decision {f['decision']!r} is not "
                                 "accepted, rejected or edited")
            if not f["note"]:
                raise SystemExit(f"review_report.csv row {f['csv_row']}: reviewer_note must hold the one line reason")
            if verdict == "edited" and not f["corrected"]:
                raise SystemExit(f"review_report.csv row {f['csv_row']}: an edited finding needs the corrected text in "
                                 "a reviewer_corrected column")
            records.append(logs.verdict_record(run, f, verdict, f["note"], reviewer, f["corrected"]))
        if not records:
            raise SystemExit("No row of review_report.csv has a reviewer_decision.")
    elif args.id:
        f = next((x for x in run["findings"] if args.id in (x["stable_id"], x["finding_id"])), None)
        if f is None:
            raise SystemExit(f"No finding {args.id} in run {run['run_id']}. List them with --list.")
        if not args.verdict or not args.reason:
            raise SystemExit("--verdict and --reason are required with --id")
        records.append(logs.verdict_record(run, f, args.verdict, args.reason, reviewer, args.corrected))
    if args.minutes_spent is not None or args.minutes_manual is not None:
        records.append({"type": "session", "review": run["review"], "run_id": run["run_id"],
                        "library_version": run["library_version"], "reviewer": reviewer,
                        "minutes_spent": args.minutes_spent, "minutes_manual_estimate": args.minutes_manual})
    if not records:
        raise SystemExit("Nothing to record: give --id with --verdict and --reason, --from-csv, or reviewer minutes.")
    for r in records:
        logs.append(job, r)
    kinds = ", ".join(f"{r['stable_id']} {r['verdict']}" if r["type"] == "verdict" else "reviewer minutes" for r in records)
    print(f"Recorded {len(records)} entr{'y' if len(records) == 1 else 'ies'} in {job / 'findings_log.jsonl'}: {kinds}")
    return 0


def cmd_miss(args, client) -> int:
    job = job_dir(jobs_root(args.jobs_dir), args.job)
    run = logs.read_run(logs.resolve_run(job, args.run)) if args.run else None
    rec = logs.miss_record(args.document, args.where, logs.tag_check(args.tag), args.category, args.what,
                           logs.reviewer_name(args.reviewer), _library(args)["library_version"], run)
    logs.append(job, rec)
    print(f"Recorded a miss in {job / 'findings_log.jsonl'}: {rec['document']} {rec['where']}, {rec['tag']}, {rec['category']}")
    return 0


# ---------------------------------------------------------------------------
# mark and the case store (correction loop)
# ---------------------------------------------------------------------------

def cmd_mark(args, client) -> int:
    job = job_dir(jobs_root(args.jobs_dir), args.job, create=False)
    if not job.is_dir():
        raise SystemExit(f"No job {args.job} in {job.parent}. Review a package first: python -m improve run.")
    ctx = mark.run_context(logs.resolve_run(job, args.run))
    root = cases.cases_root(args.cases_dir)
    reviewer, tag = logs.reviewer_name(args.reviewer), args.source_tag or job.name
    run = ctx["run"]
    if args.list:
        saved = {c["case_id"]: c["mark"] for c in cases.load_cases(root)}
        print(f"Run {run['run_id']} in job {job.name}: {len(run['findings'])} findings ({ctx['source']} package). "
              f"Cases go to {root}")
        for f in run["findings"]:
            cid = cases.case_id(ctx["package"]["sha256"], {"finding_id": f["finding_id"]})
            print(f"  {f['stable_id']}  {f['section']:<10} {f['rule_id']:<6} {f['entity']:<22} "
                  f"{saved.get(cid, '-'):<11} {f['text'][:64]}")
        return 0
    if args.page:
        path = mark.write_page(ctx, job.name)
        print(f"Open {path} in a browser, mark, press Save marks, then run the import command shown on the page.")
        return 0
    if args.import_file:
        made = mark.commit(root, job, mark.from_import(ctx, job.name, Path(args.import_file), reviewer, tag))
    elif args.missed:
        if not (args.tag and args.correct):
            raise SystemExit("--missed needs --tag, --correct and --ref, and --rule or --standard")
        made = mark.commit(root, job, [mark.missed_mark(
            ctx, job.name, tag=args.tag, correct=args.correct, ref=args.ref or "", rule=args.rule or "",
            standard=args.standard or "", document=args.document, category=args.category or "",
            excerpt=args.excerpt or "", must_mention=args.must_mention, reviewer=reviewer, source_tag=tag)])
    elif args.id:
        if not args.as_:
            raise SystemExit("--id needs --as right, wrong, false-alarm or missed")
        made = mark.commit(root, job, [mark.finding_mark(
            ctx, job.name, mark.find(run, args.id), args.as_, reviewer=reviewer, source_tag=tag,
            correct=args.correct or "", ref=args.ref or "", must_mention=args.must_mention,
            standard=args.standard or "", note=args.note or "")])
    else:
        made = mark.interactive(ctx, job.name, root, job, reviewer, tag)
    for c in made:
        print(f"  saved {c['case_id']}  {cases.describe(c)}")
    print(f"{len(made)} case(s) saved in {root / 'cases'}; verdicts and misses also in {job / logs.LOG_NAME}. "
          "They count from the next python -m improve gate.")
    return 0


def cmd_cases(args, client) -> int:
    root = cases.cases_root(args.cases_dir)
    if args.retire:
        if not args.reason:
            raise SystemExit("--retire needs --reason")
        c = cases.retire(root, args.retire, logs.one_line(args.reason, "reason"), logs.reviewer_name(args.reviewer),
                         logs.now())
        print(f"{c['case_id']} retired and kept with its reason; the gate no longer runs it.")
        return 0
    base = (case_gate.load_baseline(root, _key(args)) or {}).get("results", {})
    rows = cases.load_cases(root, include_retired=args.all)
    examples = [c for c in cases.load_examples() if c["case_id"] not in {r["case_id"] for r in rows}]
    print(f"Case store {root}: {len(rows)} case(s); {len(examples)} synthetic example(s) from the repo")
    for c in rows + examples:
        state = "retired" if c.get("retired") else base.get(c["case_id"], "not accepted yet")
        print(f"  {c['case_id']}  {c['source']:<9} {c['created_on']}  {cases.describe(c):<58} {state:<16} "
              f"{c.get('ref', '')[:24]}  {c.get('source_tag', '')}")
    return 0


# ---------------------------------------------------------------------------
# propose, approve, reject
# ---------------------------------------------------------------------------

def cmd_propose(args, client) -> int:
    root = jobs_root(args.jobs_dir)
    pending, notes = proposals.propose(root, _library(args))
    for n in notes:
        print(n)
    for pid, p in pending["proposals"].items():
        status = p["status"] if p["kind"] == "suppress" or not p["rule"].get("condition") else "ready"
        print(f"  {pid}  {p['kind']:<8} {status:<16} {p['summary']} ({p['counts']['records']} records, "
              f"{p['counts']['jobs']} jobs)")
        if p.get("to_complete") and status != "ready":
            print(f"         to complete: {p['to_complete']}")
        if p.get("last_gate"):
            print(f"         last gate: {p['last_gate']['result']} {'; '.join(p['last_gate']['problems'])}")
    print(f"Pending drafts: {root / '_proposals' / 'pending.json'}. Nothing enters the library until approved.")
    return 0


def cmd_approve(args, client) -> int:
    root = jobs_root(args.jobs_dir)
    proposal = proposals.get(root, args.proposal)
    op = "must_match" if args.must_match is not None else "must_not_match" if args.must_not_match is not None else None
    pattern = args.must_match if args.must_match is not None else args.must_not_match
    rule = proposals.complete_rule(proposal, args.field, op, pattern)
    library = _library(args)
    reviewer = logs.reviewer_name(args.reviewer)
    reason = logs.one_line(args.reason, "reason")
    cand = proposals.candidate_library(library, proposal, rule, reviewer, reason, sr.PROMPT_VERSION)
    base = scorecard.baseline(_cards(args))
    if not base:
        raise SystemExit("No saved baseline scorecard for this backend. Run python -m improve eval --accept first.")
    report, report_path = _gate(args, client, cand, "improve approve")  # every saved case plus the dev set
    card, problems = report["card"], report["problems"]
    print("\n".join(scorecard.render(card, scorecard.delta(card, base))))
    print("\n".join(case_gate.render(report)))
    if problems:
        proposals.mark_gate(root, args.proposal, {"at": logs.now(), "result": "FAIL", "problems": problems})
        print(f"GATE FAIL with {args.proposal} in: " + "; ".join(problems))
        print("Not approved. The draft stays pending; the live library is unchanged.")
        return 1
    Path(args.library).write_text(json.dumps(cand, indent=2) + "\n", encoding="utf-8")
    saved = scorecard.save(card, _cards(args), as_baseline=True)
    new = cand["rules"][-1]
    proposals.close(root, args.proposal, "approved", {"rule_id": new["id"], "library_version": cand["library_version"],
                                                       "reviewer": reviewer, "reason": reason, "scorecard": saved.name})
    print(f"GATE PASS. {args.proposal} approved as {new['id']}; library {library['library_version']} -> "
          f"{cand['library_version']}; scorecard {saved.name} is the new dev baseline.")
    print(f"Gate report {report_path.name}. Make it the case baseline with python -m improve accept.")
    return 0


def cmd_reject(args, client) -> int:
    root = jobs_root(args.jobs_dir)
    proposals.get(root, args.proposal)
    proposals.close(root, args.proposal, "rejected", {"reviewer": logs.reviewer_name(args.reviewer),
                                                      "reason": logs.one_line(args.reason, "reason")})
    print(f"{args.proposal} rejected and kept with its reason; it will not be proposed again.")
    return 0


# ---------------------------------------------------------------------------
# eval, gate, history, smoke, holdouts
# ---------------------------------------------------------------------------

def cmd_eval(args, client) -> int:
    library = _library(args)
    cards = _cards(args)
    card = _eval(args, client, library, "improve eval")
    prev, base = scorecard.last_saved(cards), scorecard.baseline(cards)
    print("\n".join(scorecard.render(card, scorecard.delta(card, prev))))
    problems = scorecard.compare(card, base) if base else []
    if base:
        print("Against the baseline: " + ("no ground lost" if not problems else "; ".join(problems)))
    if args.accept and problems and not problems[0].startswith("the baseline covers different sets"):
        print("Not accepted as the baseline: a new baseline may not lose ground.")
        return 1
    if not args.no_save:
        path = scorecard.save(card, cards, as_baseline=args.accept)
        print(f"Saved {path}" + (" as the baseline" if args.accept else ""))
    return 1 if problems else 0


def cmd_gate(args, client) -> int:
    base = scorecard.baseline(_cards(args))
    if not base:
        print("GATE FAIL: no saved baseline scorecard for this backend (python -m improve eval --accept)")
        return 1
    report, path = _gate(args, client, _library(args), "improve gate")
    card, problems = report["card"], report["problems"]
    print("\n".join(scorecard.render(card, scorecard.delta(card, base))))
    print("\n".join(case_gate.render(report)))
    if args.save:
        scorecard.save(card, _cards(args))
    print(f"Report: {path.with_suffix('.txt')}")
    if problems:
        print("GATE FAIL: " + "; ".join(problems))
        return 1
    print("GATE PASS: nothing that passed before fails now. To promote this result: python -m improve accept")
    return 0


def cmd_accept(args, client) -> int:
    root = cases.cases_root(args.cases_dir)
    key = _key(args)
    path = Path(args.report) if args.report else case_gate.latest_report(root, key)
    current = case_gate.fingerprint(_library(args), Path(args.config), case_gate.active_cases(root), key)
    reason = logs.one_line(args.reason or "accepted after a gate pass", "reason")
    base = case_gate.accept(root, path, current, _cards(args), logs.reviewer_name(args.reviewer), reason, key)
    passing = sum(s == "pass" for s in base["results"].values())
    print(f"Accepted {path.name} as the baseline for backend {key or 'default'}: {len(base['results'])} case(s), "
          f"{passing} passing. Case baseline {case_gate.gate_dir(root, key) / 'baseline.json'}; dev baseline "
          f"{_cards(args) / 'baseline.json'}.")
    return 0


def cmd_history(args, client) -> int:
    path = _cards(args) / "history.jsonl"
    lines = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()] if path.is_file() else []
    latest = {}
    for h in lines:
        latest[(h["library_version"], h["prompt_version"])] = h
    print("library  prompt  commit             caught  wrong  clean  share_acc  catch_rate  min_saved  scorecard")
    for (lv, pv), h in latest.items():
        print(f"{lv:<8} {pv:<7} {h['git_commit']:<18} {h['caught']:>3}/{h['seeded_errors']:<3} {h['wrong_comments']:>5} "
              f"{h['clean_twin_comments']:>6}  {scorecard._n(h['share_accepted']):>9}  {scorecard._n(h['catch_rate']):>10}  "
              f"{scorecard._n(h['minutes_saved']):>9}  {h['scorecard']}{'  (baseline)' if h.get('baseline') else ''}")
    root = jobs_root(args.jobs_dir)
    records = logs.all_records(root) if root.is_dir() else []
    versions = sorted({r.get("library_version") for r in records if r.get("library_version")})
    if versions:
        print("From the logs now (verdicts on issued comments and human-found misses):")
    for v in versions:
        h = logs.headline(records, v)
        print(f"  library {v}: {h['verdicts']} verdicts, share accepted {scorecard._n(h['share_accepted'])}, "
              f"catch rate {scorecard._n(h['catch_rate'])} ({h['human_misses']} misses), "
              f"minutes saved {scorecard._n(h['minutes_saved'])}")
    return 0


def cmd_smoke(args, client) -> int:
    root = jobs_root(args.jobs_dir)
    job = job_dir(root, "sample_job")
    config = sr.load_config(Path(args.config))
    library = _library(args)
    c = _client(args, config, client)
    seeded, clean = scorecard.SMOKE_PAIRS[0]
    per_set = scorecard.run_sets([(clean, seeded)], c, config, library, job / "runs", "improve smoke")
    for s, kind in zip(per_set, ("clean", "seeded")):  # clean first, so the seeded run is the job's latest
        s["kind"] = kind
    card = scorecard.build(per_set, c, library, logs.headline(logs.read_log(job), library["library_version"]))
    t = card["totals"]
    ok = t["caught"] == t["seeded_errors"] and t["wrong_comments"] == 0 and t["clean_twin_comments"] == 0
    print("\n".join(scorecard.render(card)))
    print(f"Sample job: {job}")
    print("SMOKE PASS" if ok else "SMOKE FAIL")
    return 0 if ok else 1


def cmd_holdout_register(args, client) -> int:
    entry = holdouts.register(args.name, Path(args.seeded), Path(args.clean), Path(args.registry))
    print(f"Registered holdout {args.name} on {entry['registered_on']} with the metric script "
          f"{entry['metric_script_sha256'][:12]}. Score it once with python -m improve holdout-score --name {args.name}.")
    return 0


def cmd_holdout_score(args, client) -> int:
    config = sr.load_config(Path(args.config))
    card = holdouts.score_once(args.name, _client(args, config, client), config, _library(args),
                               Path(args.runs_dir), Path(args.registry), Path(args.results_dir))
    print("\n".join(scorecard.render(card)))
    print(f"Holdout {args.name} scored once and recorded; it will not be scored again.")
    return 0


COMMANDS = {"run": cmd_run, "review": cmd_review, "miss": cmd_miss, "mark": cmd_mark, "cases": cmd_cases,
            "propose": cmd_propose, "approve": cmd_approve, "reject": cmd_reject, "eval": cmd_eval, "gate": cmd_gate,
            "accept": cmd_accept, "history": cmd_history, "smoke": cmd_smoke,
            "holdout-register": cmd_holdout_register, "holdout-score": cmd_holdout_score}


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m improve", description="Continuous improvement loop (v2.1)")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--jobs-dir", help="jobs folder (default: SUBMITTAL_JOBS_DIR, local_settings.json, "
                                           "or Documents\\submittal_review_jobs)")
    common.add_argument("--cases-dir", help="case store outside the repo (default: CSRA_CASES_DIR, local_settings.json, "
                                            "or Documents\\csra_cases)")
    common.add_argument("--library", default=str(rl.LIBRARY_PATH), help="approved rule library")
    common.add_argument("--scorecards-dir", default=str(scorecard.SCORECARDS))
    common.add_argument("--runs-dir", default=str(EVAL_RUNS), help="where eval and holdout runs are written")
    common.add_argument("--registry", default=str(holdouts.REGISTRY), help="future holdout registry")
    common.add_argument("--results-dir", default=str(holdouts.RESULTS))
    common.add_argument("--config", default=str(sr.DEFAULT_CONFIG))
    common.add_argument("--classifier", choices=("ollama", "recorded"), default="ollama")
    common.add_argument("--ollama-url", default=sr.DEFAULT_OLLAMA_URL)
    en.add_backend_args(common)
    common.add_argument("--allow-cloud", action="store_true",
                        help="let the Claude backend send packages that are not frozen public or synthetic sets")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("run", parents=[common], help="run the v1 review on a package into a job folder")
    p.add_argument("--job", required=True)
    p.add_argument("--input", required=True, help="folder with drawings.pdf, points.xlsx, sequence.txt")

    p = sub.add_parser("review", parents=[common], help="record verdicts on a run's findings")
    p.add_argument("--job", required=True)
    p.add_argument("--run", default="latest", help="run folder, or latest in the job (default)")
    p.add_argument("--list", action="store_true", help="list the findings with their stable ids")
    p.add_argument("--from-csv", action="store_true", help="read reviewer_decision and reviewer_note from review_report.csv")
    p.add_argument("--id", help="one finding: its stable id (F-...) or finding id")
    p.add_argument("--verdict", choices=logs.VERDICTS)
    p.add_argument("--reason", help="one line reason")
    p.add_argument("--corrected", help="the corrected text, for an edited finding")
    p.add_argument("--reviewer", help="reviewer name (default: the Windows user name)")
    p.add_argument("--minutes-spent", type=float, help="minutes the reviewer spent on this run")
    p.add_argument("--minutes-manual", type=float, help="estimated minutes for the same review by hand")

    p = sub.add_parser("miss", parents=[common], help="record an issue a person found that the agent did not")
    p.add_argument("--job", required=True)
    p.add_argument("--document", required=True, choices=logs.MISS_DOCUMENTS)
    p.add_argument("--where", required=True, help="page, sheet, row or line")
    p.add_argument("--tag", required=True, help="tag or point")
    p.add_argument("--category", required=True, help="kind of issue, e.g. wrong point type")
    p.add_argument("--what", required=True, help="what was wrong, one line")
    p.add_argument("--run", help="the run that missed it (folder or latest), when known")
    p.add_argument("--reviewer")

    p = sub.add_parser("mark", parents=[common], help="mark a run's comments right, wrong or false alarm, add misses; "
                                                      "each mark becomes a regression case (no flags: walk the run)")
    p.add_argument("--job", required=True)
    p.add_argument("--run", default="latest", help="run folder, or latest in the job (default)")
    p.add_argument("--list", action="store_true", help="list the findings with their stable ids and marks")
    p.add_argument("--page", action="store_true", help="write a local HTML page to mark the run in a browser")
    p.add_argument("--import", dest="import_file", help="marks saved from the page")
    p.add_argument("--id", help="one finding: its stable id (F-...) or finding id")
    p.add_argument("--as", dest="as_", choices=mark.CHOICES, help="the mark for --id")
    p.add_argument("--missed", action="store_true", help="a finding the agent should have raised (with --tag)")
    p.add_argument("--tag", help="missed: the tag or point")
    p.add_argument("--correct", help="what the correct comment should say (needed for wrong and missed)")
    p.add_argument("--ref", help="sheet or page reference (default for comments: the cited sheets)")
    p.add_argument("--rule", help="missed: the rule it ties to, R1 to R5 or a library rule L-0000")
    p.add_argument("--standard", help="the standard or spec clause it ties to")
    p.add_argument("--must-mention", help="words the comment must contain to pass, comma separated")
    p.add_argument("--document", default="other", choices=logs.MISS_DOCUMENTS, help="missed: where it was found")
    p.add_argument("--category", help="missed: kind of issue, e.g. wrong point type")
    p.add_argument("--excerpt", help="missed: the line from the package")
    p.add_argument("--note", help="optional note")
    p.add_argument("--source-tag", help="label for where the case came from (default: the job name)")
    p.add_argument("--reviewer")

    p = sub.add_parser("cases", parents=[common], help="list the saved cases, or retire one")
    p.add_argument("--retire", metavar="CASE_ID")
    p.add_argument("--reason")
    p.add_argument("--reviewer")
    p.add_argument("--all", action="store_true", help="include retired cases")

    sub.add_parser("propose", parents=[common], help="draft rules from repeat misses and false alarms")

    p = sub.add_parser("approve", parents=[common], help="move one draft into the library if the gate passes")
    p.add_argument("proposal")
    p.add_argument("--reason", required=True)
    p.add_argument("--reviewer")
    p.add_argument("--field", help="check drafts: the field to test")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--must-match", help="check drafts: regex the field must match")
    g.add_argument("--must-not-match", help="check drafts: regex the field must not match")

    p = sub.add_parser("reject", parents=[common], help="reject one draft and keep the reason")
    p.add_argument("proposal")
    p.add_argument("--reason", required=True)
    p.add_argument("--reviewer")

    p = sub.add_parser("eval", parents=[common], help="run the frozen dev sets and print and save a scorecard")
    p.add_argument("--accept", action="store_true", help="make this scorecard the baseline (refused if it loses ground)")
    p.add_argument("--no-save", action="store_true")

    p = sub.add_parser("gate", parents=[common], help="every saved case plus the dev set; fail if anything that "
                                                      "passed in the accepted baseline fails now")
    p.add_argument("--save", action="store_true", help="also save the scorecard")

    p = sub.add_parser("accept", parents=[common], help="make the latest passing gate report the accepted baseline")
    p.add_argument("--report", help="a gate report JSON (default: the latest)")
    p.add_argument("--reason")
    p.add_argument("--reviewer")

    sub.add_parser("history", parents=[common], help="scorecards per version and the headline numbers")
    sub.add_parser("smoke", parents=[common], help="one synthetic job end to end, PASS or FAIL")

    p = sub.add_parser("holdout-register", parents=[common], help="register a new holdout pair before any run")
    p.add_argument("--name", required=True)
    p.add_argument("--seeded", required=True)
    p.add_argument("--clean", required=True)

    p = sub.add_parser("holdout-score", parents=[common], help="score a registered holdout, once")
    p.add_argument("--name", required=True)
    return ap


def main(argv: Optional[list[str]] = None, client=None) -> int:
    args = parser().parse_args(argv)
    try:
        return COMMANDS[args.command](args, client)
    except (sr.ModelUnavailableError, ValueError, FileNotFoundError, en.BudgetExceeded) as exc:
        print(f"[stopped] {exc}")
        return 1
