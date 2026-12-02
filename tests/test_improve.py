"""Tests for the v2.1 continuous improvement loop (python -m improve).

Every model reply comes from recorded replies or the test-only oracle; no test calls
a real model. Job data, logs, the library copy, scorecards and registries all live in
pytest's temporary folders, never in the repo.
"""

from __future__ import annotations

import csv
import json
import shutil
import sys
from pathlib import Path

import openpyxl
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tools"))

import holdout as v1_holdout  # noqa: E402
import make_eval_sets  # noqa: E402
import rule_library as rl  # noqa: E402
import submittal_review as sr  # noqa: E402
from improve import cli, holdouts, logs, proposals, scorecard  # noqa: E402
from improve.paths import jobs_root  # noqa: E402
from oracle import OracleClient  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
RECORDED = sr.RecordedResponseClient(sr.DEFAULT_RESPONSES)


@pytest.fixture
def env(tmp_path):
    lib = tmp_path / "library.json"
    shutil.copyfile(rl.LIBRARY_PATH, lib)

    def run(command, *args, client=None):
        base = ["--jobs-dir", str(tmp_path / "jobs"), "--cases-dir", str(tmp_path / "cases"),
                "--library", str(lib), "--scorecards-dir", str(tmp_path / "cards"),
                "--runs-dir", str(tmp_path / "runs"), "--registry", str(tmp_path / "registry.json"),
                "--results-dir", str(tmp_path / "results")]
        return cli.main([command, *base, *args], client=client)
    run.tmp, run.lib, run.jobs, run.cards = tmp_path, lib, tmp_path / "jobs", tmp_path / "cards"
    return run


def job_run(env, job: str, folder: Path, client) -> Path:
    assert env("run", "--job", job, "--input", str(folder), client=client) == 0
    return sorted((env.jobs / job / "runs").glob("run_*"))[-1]


def synthetic_job_package(dest: Path) -> Path:
    """A copy of the seeded fixture whose two supply air temperature points say TBD: a planted issue R1 to R5 miss."""
    shutil.copytree(FIX / "seeded", dest, ignore=shutil.ignore_patterns("*.json"))
    wb = openpyxl.load_workbook(dest / "points.xlsx")
    for row in wb["Points"].iter_rows(min_row=2):
        if str(row[0].value).endswith("-SAT"):
            row[4].value = "TBD"
    wb.save(dest / "points.xlsx")
    return dest


# ---- rule library ---------------------------------------------------------------

def test_the_live_library_is_empty_and_valid():
    lib = rl.load_library()
    assert lib["library_version"] == "1.0.0" and lib["rules"] == [] and not rl.validate_library(lib)


def test_an_empty_library_leaves_the_review_unchanged(tmp_path):
    a = sr.run_review(FIX / "seeded", tmp_path / "a", RECORDED, rule_library={"library_version": "1.0.0", "rules": []})
    b = sr.run_review(FIX / "seeded", tmp_path / "b", RECORDED)
    assert [c.model_dump() for c in a["ordered_comments"]] == [c.model_dump() for c in b["ordered_comments"]]
    assert a["library_events"] == [] and "rule_library_version: 1.0.0 (0 rules)" in \
        Path(a["review_outputs"].run_log_path).read_text(encoding="utf-8")


def test_a_suppress_rule_holds_a_comment_back_as_unresolved(tmp_path):
    lib = {"library_version": "1.1.0", "rules": [{"id": "L-0001", "kind": "suppress", "rule_id": "R2",
                                                  "finding_kind": "TYPE_MISMATCH", "entity_regex": r"^CP-\d+:AI-\d+$",
                                                  "reason": "test"}]}
    state = sr.run_review(FIX / "seeded", tmp_path, RECORDED, rule_library=lib)
    assert "R2:CP-01:AI-02:TYPE_MISMATCH" not in [c.finding_id for c in state["ordered_comments"]]
    held = [c for c in state["unresolved_findings"] if c.finding.finding_id == "R2:CP-01:AI-02:TYPE_MISMATCH"]
    assert held and held[0].reason.startswith("not issued: held by library rule L-0001")
    audit = (Path(state["output_folder_path"]) / "audit_log.jsonl").read_text(encoding="utf-8")
    assert '"event": "library_rule_fired"' in audit and '"action": "held"' in audit


def test_a_check_rule_issues_a_comment_with_its_source_row(tmp_path):
    pkg = synthetic_job_package(tmp_path / "pkg")
    lib = {"library_version": "1.1.0", "rules": [{"id": "L-0001", "kind": "check", "document": "points",
                                                  "scope_regex": r"^AHU-\d+-SAT$", "field": "description",
                                                  "condition": {"op": "must_not_match", "pattern": "TBD"},
                                                  "category": "placeholder description", "message": "description is TBD"}]}
    state = sr.run_review(pkg, tmp_path / "out", RECORDED, rule_library=lib)
    issued = [c for c in state["ordered_comments"] if c.rule_id == "L-0001"]
    assert sorted(c.affected_entity_key for c in issued) == ["AHU-01-SAT", "AHU-02-SAT"]
    assert "points.xlsx row" in issued[0].evidence_lines[0] and "TBD" in issued[0].supporting_quote


def test_library_validation_and_version_bump():
    assert rl.bump("1.0.0") == "1.1.0" and rl.bump("1.4.2") == "1.5.0"
    bad = {"library_version": "1.0.0", "rules": [{"id": "L-0001", "kind": "check", "document": "points",
                                                  "scope_regex": "(", "field": "colour", "condition": {}}]}
    problems = rl.validate_library(bad)
    assert any("does not compile" in p for p in problems) and any("field must be one of" in p for p in problems)
    assert rl.finding_kind("R2:CP-01:AI-02:TYPE_MISMATCH", "R2", "CP-01:AI-02") == "TYPE_MISMATCH"
    assert rl.finding_kind("R3:CP-02:DO", "R3", "CP-02:DO") == ""


# ---- verdict and miss logs -------------------------------------------------------------

def test_stable_ids_hold_across_runs_of_the_same_package(env):
    first = logs.read_run(job_run(env, "job_a", FIX / "seeded", RECORDED))
    second = logs.read_run(job_run(env, "job_a", FIX / "seeded", RECORDED))
    assert [f["stable_id"] for f in first["findings"]] == [f["stable_id"] for f in second["findings"]]
    assert all(f["stable_id"].startswith("F-") and len(f["stable_id"]) == 10 for f in first["findings"])
    assert first["library_version"] == "1.0.0" and first["prompt_version"] == sr.PROMPT_VERSION


def test_review_records_each_verdict_and_an_edit_keeps_both_texts(env, capsys):
    run = job_run(env, "job_a", FIX / "seeded", RECORDED)
    found = logs.read_run(run)["findings"]
    comment = next(f for f in found if f["section"] == "comment")
    assert env("review", "--job", "job_a", "--list") == 0
    assert comment["stable_id"] in capsys.readouterr().out
    assert env("review", "--job", "job_a", "--id", comment["stable_id"], "--verdict", "edited", "--reason",
               "right finding, fix wording", "--corrected", "Change AI-02 to DI on the points list", "--reviewer",
               "Reviewer One") == 0
    rec = logs.read_log(env.jobs / "job_a")[-1]
    assert rec["verdict"] == "edited" and rec["original_text"] == comment["text"]
    assert rec["corrected_text"] == "Change AI-02 to DI on the points list" and rec["reviewer"] == "Reviewer One"
    with pytest.raises(SystemExit, match="corrected text"):
        env("review", "--job", "job_a", "--id", comment["stable_id"], "--verdict", "edited", "--reason", "x")


def test_review_reads_decisions_from_the_report_csv(env):
    run = job_run(env, "job_a", FIX / "seeded", RECORDED)
    path = run / "review_report.csv"
    rows = list(csv.DictReader(path.open(encoding="utf-8", newline="")))
    rows[0].update(reviewer_decision="accepted", reviewer_note="confirmed on the IO sheet")
    rows[1].update(reviewer_decision="rejected", reviewer_note="spare is fine on this panel")
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    assert env("review", "--job", "job_a", "--from-csv", "--reviewer", "Reviewer One",
               "--minutes-spent", "20", "--minutes-manual", "75") == 0
    recs = logs.read_log(env.jobs / "job_a")
    assert [r["verdict"] for r in recs if r["type"] == "verdict"] == ["accepted", "rejected"]
    h = logs.headline(recs, "1.0.0")
    assert h["share_accepted"] == 0.5 and h["minutes_saved"] == 55 and h["catch_rate"] == 1.0


def test_miss_is_recorded_in_the_same_log(env):
    job_run(env, "job_a", FIX / "seeded", RECORDED)
    assert env("miss", "--job", "job_a", "--document", "points", "--where", "row 2", "--tag", "ahu-01-sat",
               "--category", "Placeholder  Description", "--what", "description says TBD", "--run", "latest") == 0
    rec = logs.read_log(env.jobs / "job_a")[-1]
    assert rec["type"] == "miss" and rec["tag"] == "AHU-01-SAT" and rec["category"] == "placeholder description"
    assert rec["library_version"] == "1.0.0" and rec["run_id"].startswith("run_")


def test_job_data_is_refused_inside_the_repo():
    with pytest.raises(SystemExit, match="inside the repo"):
        jobs_root(str(ROOT / "jobs"))


# ---- proposals ---------------------------------------------------------------

def _verdict(job, fid, rule, entity, verdict, reason="false alarm"):
    return {"type": "verdict", "job": job, "run_id": "run_1", "stable_id": logs.stable_id("submittal_review", fid),
            "review": "submittal_review", "section": "comment", "finding_id": fid, "rule_id": rule, "entity": entity,
            "verdict": verdict, "reason": reason, "reviewer": "R", "at": "t", "library_version": "1.0.0"}


def test_repeat_false_alarms_are_grouped_and_a_single_one_is_not():
    recs = [_verdict("j1", "R3:CP-03:DO", "R3", "CP-03:DO", "rejected"),
            _verdict("j2", "R3:CP-07:DO", "R3", "CP-07:DO", "rejected"),
            _verdict("j1", "R4:IO-101:TITLE_MISMATCH", "R4", "IO-101", "rejected")]
    drafts, _ = proposals.false_alarm_groups(recs)
    assert len(drafts) == 1 and drafts[0]["rule"]["entity_regex"] == r"^CP-\d+:DO$"
    assert drafts[0]["counts"] == {"records": 2, "jobs": 2}
    recs.append(_verdict("j3", "R3:CP-09:DO", "R3", "CP-09:DO", "accepted"))
    drafts, notes = proposals.false_alarm_groups(recs)
    assert drafts == [] and "accepted or edited" in notes[0]


def test_repeat_misses_draft_a_check_that_needs_a_condition():
    recs = [{"type": "miss", "job": j, "document": "points", "where": w, "tag": t, "category": "placeholder description",
             "what": "description says TBD", "reviewer": "R", "at": "t", "library_version": "1.0.0"}
            for j, w, t in (("j1", "row 2", "AHU-01-SAT"), ("j2", "row 7", "AHU-02-SAT"))]
    drafts, _ = proposals.miss_groups(recs)
    assert len(drafts) == 1 and drafts[0]["status"] == "needs_condition"
    assert drafts[0]["rule"]["scope_regex"] == r"^AHU-\d+-SAT$" and drafts[0]["rule"]["condition"] is None
    with pytest.raises(SystemExit, match="needs a field and a condition"):
        proposals.complete_rule({"proposal_id": "P-0001", **drafts[0]}, None, None, None)


# ---- eval, gate, history ---------------------------------------------------------

def test_eval_prints_and_saves_a_scorecard_and_accepts_a_baseline(env, capsys):
    assert env("eval", "--accept", client=OracleClient()) == 0
    out = capsys.readouterr().out
    assert "seeded errors caught      20 of 20" in out and "wrong comments            0" in out
    base = scorecard.baseline(env.cards)
    assert base["totals"]["clean_twin_comments"] == 0 and base["library_version"] == "1.0.0"
    assert base["prompt_version"] == sr.PROMPT_VERSION and base["git_commit"] and len(base["sets"]) == 8
    assert "holdout_1" not in " ".join(base["sets"])
    assert env("eval", client=OracleClient()) == 0
    assert "change from last saved    " in capsys.readouterr().out
    history = (env.cards / "history.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(history) == 2 and json.loads(history[0])["baseline"] is True
    assert env("history") == 0 and "1.0.0" in capsys.readouterr().out


def test_gate_passes_unchanged_and_fails_on_lost_ground(env, capsys):
    assert env("gate", client=OracleClient()) == 1  # no baseline yet
    assert env("eval", "--accept", client=OracleClient()) == 0
    assert env("gate", client=OracleClient()) == 0
    assert "GATE PASS" in capsys.readouterr().out
    assert env("gate", client=OracleClient(everything_is_an_error=True)) == 1
    assert "wrong comments rose" in capsys.readouterr().out


def test_gate_fails_an_unversioned_prompt_or_library_change(env, capsys):
    assert env("eval", "--accept", client=OracleClient()) == 0
    base_path = env.cards / "baseline.json"
    base = json.loads(base_path.read_text(encoding="utf-8"))
    base["prompt_sha256"] = "0" * 64
    base_path.write_text(json.dumps(base), encoding="utf-8")
    assert env("gate", client=OracleClient()) == 1
    assert "bump it" in capsys.readouterr().out
    lib = json.loads(env.lib.read_text(encoding="utf-8"))
    lib["rules"].append({"id": "L-0001", "kind": "suppress", "rule_id": "R4", "finding_kind": "X",
                         "entity_regex": "^NONE$", "reason": "hand edit"})
    env.lib.write_text(json.dumps(lib), encoding="utf-8")
    assert env("gate", client=OracleClient()) == 1
    assert "the rule library changed but its version is still 1.0.0" in capsys.readouterr().out


def test_eval_and_gate_refuse_a_holdout(tmp_path):
    with pytest.raises(SystemExit, match="registered holdout"):
        scorecard.refuse_holdouts(ROOT / "eval_sets" / "holdout_1", "improve eval")


# ---- holdouts -----------------------------------------------------------------

def _new_pair(tmp_path) -> tuple[Path, Path]:
    seeded, clean = tmp_path / "holdout_new", tmp_path / "holdout_new_clean"
    make_eval_sets.write_set(seeded, make_eval_sets.build(2, "ECY-600", False, 4242, True))
    make_eval_sets.write_set(clean, make_eval_sets.build(2, "ECY-600", False, 4242, False))
    return seeded, clean


def test_a_new_holdout_is_registered_scored_once_and_refused_for_tuning(env, capsys):
    seeded, clean = _new_pair(env.tmp)
    assert env("holdout-register", "--name", "holdout_2", "--seeded", str(seeded), "--clean", str(clean)) == 0
    reg = holdouts.load(env.tmp / "registry.json")["holdouts"]["holdout_2"]
    assert reg["final_run"] is None and reg["metric_script_sha256"] == holdouts.sha256(holdouts.METRIC_SCRIPT)
    with pytest.raises(SystemExit, match="registered holdout"):
        holdouts.refuse(seeded, "improve eval", env.tmp / "registry.json")
    assert env("holdout-score", "--name", "holdout_2", client=OracleClient(everything_is_an_error=True)) == 0
    assert "scored once" in capsys.readouterr().out
    assert holdouts.load(env.tmp / "registry.json")["holdouts"]["holdout_2"]["final_run"]["result"].startswith("holdout_")
    with pytest.raises(SystemExit, match="already scored"):
        env("holdout-score", "--name", "holdout_2", client=OracleClient())


def test_a_holdout_must_be_new_and_unchanged(env):
    with pytest.raises(SystemExit, match="development has already seen"):
        env("holdout-register", "--name", "bad", "--seeded", str(FIX / "seeded"), "--clean", str(FIX / "clean"))
    seeded, clean = _new_pair(env.tmp)
    env("holdout-register", "--name", "holdout_3", "--seeded", str(seeded), "--clean", str(clean))
    (seeded / "sequence.txt").write_text("SEQ: changed\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="changed since registration"):
        env("holdout-score", "--name", "holdout_3", client=OracleClient())


def test_the_sealed_v1_holdout_is_untouched():
    assert v1_holdout.untouched() == []
    assert v1_holdout.registration()["final_run"]["result"] == "final_holdout_20261117_132843.json"
    assert not (ROOT / "eval_sets" / "holdout_registry.json").exists() or \
        "holdout_1" not in json.dumps(holdouts.load())


# ---- the full loop ---------------------------------------------------------------

def test_full_loop_run_verdicts_misses_propose_approve_gate(env, capsys):
    """Run, record verdicts and misses, propose, approve, gate, on a small synthetic job."""
    assert env("eval", "--accept", client=OracleClient()) == 0

    # 1. Two jobs on the clean twin with a model that calls everything an error: the reviewer rejects the
    #    false alarm on CBL-102 in each, and records the TBD descriptions the agent never flags.
    noisy = OracleClient(everything_is_an_error=True)
    pkg = synthetic_job_package(env.tmp / "pkg")
    for job in ("job_a", "job_b"):
        run = logs.read_run(job_run(env, job, FIX / "clean", noisy))
        alarm = next(f for f in run["findings"] if f["finding_id"] == "R5:CBL-102")
        assert env("review", "--job", job, "--id", alarm["stable_id"], "--verdict", "rejected", "--reason",
                   "cable length note on the typical covers it", "--reviewer", "Reviewer One") == 0
    tbd = logs.read_run(job_run(env, "job_c", pkg, RECORDED))
    assert not any("TBD" in f["text"] for f in tbd["findings"])
    for row, tag in (("row 2", "AHU-01-SAT"), ("row 7", "AHU-02-SAT")):
        assert env("miss", "--job", "job_c", "--document", "points", "--where", row, "--tag", tag, "--category",
                   "placeholder description", "--what", "description says TBD", "--run", "latest") == 0

    # 2. Propose: one suppress draft and one check draft, nothing in the library yet.
    assert env("propose") == 0
    pending = proposals.load_pending(env.jobs)["proposals"]
    by_kind = {p["kind"]: pid for pid, p in pending.items()}
    assert set(by_kind) == {"suppress", "check"} and rl.load_library(env.lib)["rules"] == []

    # 3. Approve the suppress draft: the gate passes, the library goes to 1.1.0.
    assert env("approve", by_kind["suppress"], "--reason", "known typical convention", "--reviewer", "Reviewer One",
               client=OracleClient()) == 0
    lib = rl.load_library(env.lib)
    assert lib["library_version"] == "1.1.0" and lib["rules"][0]["id"] == "L-0001"
    assert lib["rules"][0]["evidence_counts"] == {"records": 2, "jobs": 2} and "evidence" not in lib["rules"][0]

    # 4. A check that would fire on the development sets is refused by the gate and stays pending.
    assert env("approve", by_kind["check"], "--reason", "units in description", "--field", "description",
               "--must-match", "DEG F", client=OracleClient()) == 1
    assert "GATE FAIL" in capsys.readouterr().out and rl.load_library(env.lib)["library_version"] == "1.1.0"
    assert proposals.load_pending(env.jobs)["proposals"][by_kind["check"]]["last_gate"]["result"] == "FAIL"

    # 5. The reviewer's real test passes the gate: library 1.2.0, and the job's issue is now caught.
    assert env("approve", by_kind["check"], "--reason", "placeholder text is never acceptable", "--field",
               "description", "--must-not-match", "TBD", client=OracleClient()) == 0
    assert rl.load_library(env.lib)["library_version"] == "1.2.0"
    rerun = logs.read_run(job_run(env, "job_c", pkg, RECORDED))
    assert rerun["library_version"] == "1.2.0"
    assert sorted(f["entity"] for f in rerun["findings"] if f["rule_id"] == "L-0002") == ["AHU-01-SAT", "AHU-02-SAT"]
    clean = logs.read_run(job_run(env, "job_a", FIX / "clean", noisy))
    assert next(f for f in clean["findings"] if f["finding_id"] == "R5:CBL-102")["section"] == "unresolved"

    # 6. The gate still passes on the dev sets, the history has each version, and nothing is proposed twice.
    assert env("gate", client=OracleClient()) == 0
    assert env("propose") == 0
    assert proposals.load_pending(env.jobs)["proposals"] == {}
    assert "already in the library" in capsys.readouterr().out
    versions = [json.loads(l)["library_version"] for l in (env.cards / "history.jsonl").read_text().splitlines()]
    assert versions == ["1.0.0", "1.1.0", "1.2.0"]


def test_a_rejected_draft_is_kept_and_never_proposed_again(env, capsys):
    noisy = OracleClient(everything_is_an_error=True)
    for job in ("job_a", "job_b"):
        run = logs.read_run(job_run(env, job, FIX / "clean", noisy))
        alarm = next(f for f in run["findings"] if f["finding_id"] == "R5:CBL-102")
        env("review", "--job", job, "--id", alarm["stable_id"], "--verdict", "rejected", "--reason", "noise")
    env("propose")
    pid = next(iter(proposals.load_pending(env.jobs)["proposals"]))
    assert env("reject", pid, "--reason", "rather keep seeing these", "--reviewer", "Reviewer One") == 0
    rejected = (env.jobs / "_proposals" / "rejected.jsonl").read_text(encoding="utf-8")
    assert "rather keep seeing these" in rejected
    env("propose")
    assert proposals.load_pending(env.jobs)["proposals"] == {}
    assert "already rejected" in capsys.readouterr().out


def test_approve_refuses_a_rule_that_hides_a_seeded_error(env, capsys):
    assert env("eval", "--accept", client=OracleClient()) == 0
    for job in ("job_a", "job_b"):
        run = logs.read_run(job_run(env, job, FIX / "seeded", RECORDED))
        f = next(x for x in run["findings"] if x["finding_id"] == "R2:CP-01:AI-02:TYPE_MISMATCH")
        env("review", "--job", job, "--id", f["stable_id"], "--verdict", "rejected", "--reason", "mistaken reviewer")
    env("propose")
    pid = next(iter(proposals.load_pending(env.jobs)["proposals"]))
    assert env("approve", pid, "--reason", "try it", client=OracleClient()) == 1
    assert "seeded errors caught dropped 20 -> 19" in capsys.readouterr().out
    assert rl.load_library(env.lib)["rules"] == []


def test_smoke_runs_one_synthetic_job(env, capsys):
    assert env("smoke", "--classifier", "recorded") == 0
    out = capsys.readouterr().out
    assert "SMOKE PASS" in out and "seeded errors caught      5 of 5" in out
    assert logs.read_run(logs.resolve_run(env.jobs / "sample_job", "latest"))["findings"]


# ---- setup.ps1 and the jobs folder setting ------------------------------------------

def test_setup_script_links_only_official_pages_and_downloads_no_installer():
    import re
    text = (ROOT / "setup.ps1").read_text(encoding="utf-8")
    urls = set(re.findall(r"https?://[^\s\"')]+", text))
    assert urls == {"https://www.python.org/downloads/windows/", "https://git-scm.com/download/win",
                    "https://ollama.com/download/windows", "http://localhost:11434/api/tags"}
    for word in ("Invoke-WebRequest", "Start-BitsTransfer", "DownloadFile", "curl ", "wget ", "winget ", "choco "):
        assert word not in text
    assert "ollama pull $Model" in text and "improve smoke" in text and '$Model = "gemma3:4b"' in text


def test_local_settings_choose_the_jobs_folder_and_stay_out_of_git(tmp_path, monkeypatch):
    from improve import paths
    settings = tmp_path / "local_settings.json"
    settings.write_text(json.dumps({"jobs_dir": str(tmp_path / "jobs")}), encoding="utf-8-sig")  # PowerShell may add a BOM
    monkeypatch.setattr(paths, "LOCAL_SETTINGS", settings)
    monkeypatch.delenv("SUBMITTAL_JOBS_DIR", raising=False)
    assert paths.jobs_root() == (tmp_path / "jobs").resolve()
    assert "local_settings.json" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert paths.DEFAULT_JOBS_DIR.name == "submittal_review_jobs" and not paths.inside_repo(paths.DEFAULT_JOBS_DIR)
