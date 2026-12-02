"""Tests for the correction loop: mark, case store, gate and accept (python -m improve).

No test calls a real model: replies come from the recorded set or the test-only oracle.
Jobs, the case store, scorecards and every run live in pytest's temporary folders. No
test runs or reads a holdout set; the holdout refusals are checked by folder name.
"""

from __future__ import annotations

import builtins
import json
import shutil
import sys
from pathlib import Path

import openpyxl
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tools"))

import make_example_cases  # noqa: E402
import submittal_review as sr  # noqa: E402
from improve import case_gate, cases, cli, logs, mark  # noqa: E402
from oracle import OracleClient  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
RECORDED = sr.RecordedResponseClient(sr.DEFAULT_RESPONSES)
EMPTY = {"library_version": "1.0.0", "rules": []}
TBD_CHECK = {"id": "L-0001", "kind": "check", "document": "points", "scope_regex": r"^AHU-\d+-SAT$",
             "field": "description", "condition": {"op": "must_not_match", "pattern": "TBD"},
             "category": "placeholder description", "message": "description is TBD"}


@pytest.fixture
def env(tmp_path):
    lib = tmp_path / "library.json"
    lib.write_text(json.dumps(EMPTY), encoding="utf-8")

    def run(command, *args, client=None):
        base = ["--jobs-dir", str(tmp_path / "jobs"), "--cases-dir", str(tmp_path / "cases"), "--library", str(lib),
                "--scorecards-dir", str(tmp_path / "cards"), "--runs-dir", str(tmp_path / "runs"),
                "--registry", str(tmp_path / "registry.json"), "--results-dir", str(tmp_path / "results")]
        return cli.main([command, *base, *args], client=client)
    run.tmp, run.lib, run.jobs, run.cases, run.cards = tmp_path, lib, tmp_path / "jobs", tmp_path / "cases", tmp_path / "cards"
    return run


def review(env, job: str, folder: Path, client=RECORDED) -> dict:
    assert env("run", "--job", job, "--input", str(folder), client=client) == 0
    return logs.read_run(logs.resolve_run(env.jobs / job, "latest"))


def tbd_package(dest: Path) -> Path:
    """A non-frozen copy of the seeded fixture whose supply air temperature descriptions say TBD (a 'real' package)."""
    shutil.copytree(FIX / "seeded", dest, ignore=shutil.ignore_patterns("*.json"))
    wb = openpyxl.load_workbook(dest / "points.xlsx")
    for row in wb["Points"].iter_rows(min_row=2):
        if str(row[0].value).endswith("-SAT"):
            row[4].value = "TBD"
    wb.save(dest / "points.xlsx")
    return dest


def by_id(run: dict, finding_id: str) -> dict:
    return next(f for f in run["findings"] if f["finding_id"] == finding_id)


def saved(env) -> dict:
    return {c["case_id"]: c for c in cases.load_cases(env.cases)}


def set_library(env, rules: list, version: str) -> None:
    env.lib.write_text(json.dumps({"library_version": version, "rules": rules}), encoding="utf-8")


# ---- mark tool -------------------------------------------------------------------------

def test_mark_right_and_wrong_save_cases_and_log_verdicts(env, capsys):
    run = review(env, "job_a", FIX / "seeded")
    r2, r5 = by_id(run, "R2:CP-01:AI-02:TYPE_MISMATCH"), by_id(run, "R5:CBL-001")
    assert env("mark", "--job", "job_a", "--id", r2["stable_id"], "--as", "right", "--reviewer", "Reviewer One") == 0
    assert env("mark", "--job", "job_a", "--id", r5["finding_id"], "--as", "wrong", "--correct",
               "Name both sheets  G-002 and W-101", "--must-mention", "G-002, W-101", "--standard", "spec 2.4") == 0
    got = {c["mark"]: c for c in saved(env).values()}
    right, wrong = got["right"], got["wrong"]
    assert right["expect"] == "finding" and right["match"] == {"finding_id": "R2:CP-01:AI-02:TYPE_MISMATCH"}
    assert right["ref"] == "IO-101" and right["ties_to"]["rule"] == "R2" and right["excerpt"].startswith("TAG: AHU-01-RAT")
    assert right["source"] == "synthetic" and right["package"]["path"] == "tests/fixtures/seeded"
    assert right["created_on"] and right["from_run"]["job"] == "job_a" and right["reviewer"] == "Reviewer One"
    assert wrong["correct_comment"] == "Name both sheets G-002 and W-101" and wrong["must_mention"] == ["G-002", "W-101"]
    assert wrong["ties_to"] == {"rule": "R5", "standard": "spec 2.4"} and wrong["agent_said"] == r5["text"]
    log = logs.read_log(env.jobs / "job_a")
    assert [(r["verdict"], r["case_id"]) for r in log] == [("accepted", right["case_id"]), ("edited", wrong["case_id"])]
    assert log[1]["corrected_text"] == "Name both sheets G-002 and W-101"
    assert (env.cases / "marks.jsonl").read_text(encoding="utf-8").count("\n") == 2
    # marking the same finding again replaces the case and keeps the history
    assert env("mark", "--job", "job_a", "--id", r2["stable_id"], "--as", "false-alarm", "--note", "IO sheet is right") == 0
    assert saved(env)[right["case_id"]]["mark"] == "false_alarm" and len(saved(env)) == 2
    assert (env.cases / "marks.jsonl").read_text(encoding="utf-8").count("\n") == 3
    assert env("mark", "--job", "job_a", "--list") == 0 and "false_alarm" in capsys.readouterr().out


def test_mark_false_alarm_and_missed_and_their_checks(env):
    run = review(env, "job_a", FIX / "seeded")
    r3, oat = by_id(run, "R3:CP-02:DO"), by_id(run, "R1:AHU-01-OAT:NO_SCOPE")
    assert env("mark", "--job", "job_a", "--id", r3["stable_id"], "--as", "false-alarm") == 0
    assert env("mark", "--job", "job_a", "--missed", "--tag", "ahu-01-sat", "--ref", "points row 3", "--correct",
               "Description is missing units", "--standard", "spec 23 09 23 2.1", "--document", "points",
               "--category", "Missing Units") == 0
    assert env("mark", "--job", "job_a", "--id", oat["stable_id"], "--as", "missed", "--correct",
               "Ask for a SCOPE line", "--ref", "G-001") == 0
    got = sorted(saved(env).values(), key=lambda c: c["marked_at"] + c["mark"])
    fa = next(c for c in got if c["mark"] == "false_alarm")
    assert fa["expect"] == "silence" and fa["match"] == {"finding_id": "R3:CP-02:DO"}
    tag_case = next(c for c in got if c["match"].get("tag"))
    assert tag_case["match"] == {"tag": "AHU-01-SAT"} and tag_case["ties_to"]["standard"] == "spec 23 09 23 2.1"
    assert tag_case["ref"] == "points row 3" and tag_case["expect"] == "finding"
    by_finding = next(c for c in got if c["match"].get("finding_id") == "R1:AHU-01-OAT:NO_SCOPE")
    assert by_finding["mark"] == "missed" and by_finding["ref"] == "G-001"
    log = logs.read_log(env.jobs / "job_a")
    assert [r.get("verdict", r["type"]) for r in log] == ["rejected", "miss", "miss"]
    assert log[1]["document"] == "points" and log[1]["category"] == "missing units" and log[1]["tag"] == "AHU-01-SAT"
    for bad, msg in ((["--id", oat["stable_id"], "--as", "right"], "not issued as a comment"),
                     (["--id", r3["stable_id"], "--as", "missed", "--correct", "x"], "Mark it right or wrong"),
                     (["--id", r3["stable_id"], "--as", "wrong"], "needs the correct comment"),
                     (["--missed", "--tag", "AHU-01-MAT", "--correct", "x", "--ref", "IO-101"], "rule"),
                     (["--missed", "--tag", "AHU-01-MAT", "--correct", "x", "--rule", "R2"], "sheet or page"),
                     (["--missed", "--tag", "AHU-01-MAT", "--correct", "x", "--ref", "a", "--rule", "UFGS"], "R1 to R5"),
                     (["--id", "F-00000000", "--as", "right"], "No finding")):
        with pytest.raises(SystemExit, match=msg):
            env("mark", "--job", "job_a", *bad)
    assert len(saved(env)) == 3


def test_mark_interactive_walk_saves_as_it_goes(env, monkeypatch):
    review(env, "job_a", FIX / "seeded")
    answers = iter(["r",                                       # R1
                    "w", "", "Name the IO sheet", "", "AI-02",  # R2: wrong, empty answer re-asked, ref defaults
                    "f", "spare is fine on CP-02",             # R3
                    "x", "s",                                  # R4: bad key re-asked, then skip
                    "q",                                       # R5: stop walking comments
                    "AHU-01-MAT", "IO-101", "Mixed air temp has no point", "R1", "", "",
                    "AHU-01-ZZZ", "IO-101", "bad rule", "R9", "", "",   # refused, the walk goes on
                    ""])
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(answers))
    assert env("mark", "--job", "job_a") == 0
    marks = sorted(c["mark"] for c in saved(env).values())
    assert marks == ["false_alarm", "missed", "right", "wrong"]
    wrong = next(c for c in saved(env).values() if c["mark"] == "wrong")
    assert wrong["ref"] == "IO-101" and wrong["must_mention"] == ["AI-02"]

    def closed(prompt=""):
        raise EOFError
    monkeypatch.setattr(builtins, "input", closed)
    assert env("mark", "--job", "job_a") == 0  # stdin closed: stops cleanly, nothing lost
    assert len(saved(env)) == 4


def test_mark_page_is_local_and_its_file_imports_all_or_nothing(env, tmp_path):
    run = review(env, "job_a", FIX / "seeded")
    assert env("mark", "--job", "job_a", "--page") == 0
    page = (logs.resolve_run(env.jobs / "job_a", "latest") / "mark_page.html").read_text(encoding="utf-8")
    assert "default-src 'none'" in page and "http://" not in page and "https://" not in page
    assert by_id(run, "R2:CP-01:AI-02:TYPE_MISMATCH")["stable_id"] in page and "--import" in page
    r2, r4 = by_id(run, "R2:CP-01:AI-02:TYPE_MISMATCH"), by_id(run, "R4:IO-102:TITLE_MISMATCH")
    marks = {"run_id": run["run_id"], "job": "job_a", "marks": [
        {"id": r2["stable_id"], "as": "right", "correct": "", "ref": "", "must_mention": "", "standard": "", "note": ""},
        {"id": r4["stable_id"], "as": "wrong", "correct": "", "ref": "", "must_mention": ""},  # no correct text
        {"missed": True, "tag": "AHU-01-MAT", "ref": "IO-101", "correct": "no point", "rule": "R1", "standard": "",
         "document": "drawings", "category": "", "excerpt": ""}]}
    path = tmp_path / "marks.json"
    path.write_text(json.dumps(marks), encoding="utf-8")
    with pytest.raises(SystemExit, match="mark 2 .* Nothing was saved"):
        env("mark", "--job", "job_a", "--import", str(path))
    assert saved(env) == {}
    marks["marks"][1]["correct"] = "Index and header must both read Panel CP-02 IO"
    path.write_text(json.dumps(marks), encoding="utf-8")
    assert env("mark", "--job", "job_a", "--import", str(path)) == 0
    assert sorted(c["mark"] for c in saved(env).values()) == ["missed", "right", "wrong"]
    marks["run_id"] = "run_other"
    path.write_text(json.dumps(marks), encoding="utf-8")
    with pytest.raises(SystemExit, match="not run_"):
        env("mark", "--job", "job_a", "--import", str(path))


def test_a_case_from_a_real_package_is_marked_real_and_refuses_a_changed_package(env):
    pkg = tbd_package(env.tmp / "pkg")
    run = review(env, "job_r", pkg)
    f = next(x for x in run["findings"] if x["section"] == "comment")
    assert env("mark", "--job", "job_r", "--id", f["stable_id"], "--as", "right", "--source-tag", "client job 12") == 0
    case = next(iter(saved(env).values()))
    assert case["source"] == "real" and case["source_tag"] == "client job 12"
    assert Path(case["package"]["path"]).is_absolute() and not cases.inside_repo(Path(case["package"]["path"]))
    (pkg / "sequence.txt").write_text("SEQ: changed\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="changed after this run"):
        env("mark", "--job", "job_r", "--id", f["stable_id"], "--as", "right")


def test_mark_refuses_a_run_on_a_holdout(env):
    review(env, "job_a", FIX / "seeded")
    run_dir = logs.resolve_run(env.jobs / "job_a", "latest")
    log = (run_dir / "run_log.txt").read_text(encoding="utf-8")
    holdout = ROOT / "eval_sets" / "holdout_1"  # named only; never run or read
    (run_dir / "run_log.txt").write_text(log.replace(str(FIX / "seeded"), str(holdout)), encoding="utf-8")
    (run_dir / "run_summary.json").unlink()
    with pytest.raises(SystemExit, match="registered holdout"):
        env("mark", "--job", "job_a", "--list")


# ---- case store ----------------------------------------------------------------------------

def test_case_store_lives_outside_the_repo(tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="inside the repo"):
        cases.cases_root(str(ROOT / "my_cases"))
    monkeypatch.setenv("CSRA_CASES_DIR", str(tmp_path / "store"))
    assert cases.cases_root() == (tmp_path / "store").resolve()
    monkeypatch.setenv("CSRA_CASES_DIR", str(ROOT / "correction_examples"))
    with pytest.raises(SystemExit, match="inside the repo"):
        cases.cases_root()
    assert cases.DEFAULT_CASES_DIR.name == "csra_cases" and not cases.inside_repo(cases.DEFAULT_CASES_DIR)
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "csra_cases/" in ignored and "_gate/" in ignored


def test_case_validation_and_retire(env, capsys):
    pkg = cases.package_ref(FIX / "seeded")
    with pytest.raises(SystemExit, match="needs the correct comment"):
        cases.make_case(mark="wrong", package=pkg, match={"finding_id": "R5:CBL-001"}, source="real",
                        source_tag="t", reviewer="r")
    with pytest.raises(SystemExit, match="source must be"):
        cases.make_case(mark="right", package=pkg, match={"finding_id": "R5:CBL-001"}, source="client",
                        source_tag="t", reviewer="r")
    c = cases.make_case(mark="right", package=pkg, match={"finding_id": "R5:CBL-001"}, source="synthetic",
                        source_tag="t", reviewer="r")
    assert c["case_id"] == cases.case_id(pkg["sha256"], {"finding_id": "R5:CBL-001"})
    cases.save_case(env.cases, c)
    assert env("cases", "--retire", c["case_id"], "--reason", "superseded by the spec revision") == 0
    assert cases.load_cases(env.cases) == [] and cases.load_cases(env.cases, include_retired=True)[0]["retired"]
    assert env("cases", "--all") == 0 and "retired" in capsys.readouterr().out


def test_shipped_examples_are_synthetic_on_fixtures_and_rebuild_exactly(monkeypatch, tmp_path):
    assert make_example_cases.main(["--check"]) == 0
    examples = cases.load_examples()
    assert len(examples) == 4 and {c["mark"] for c in examples} == set(cases.MARKS)
    assert all(c["source"] == "synthetic" and c["package"]["path"].startswith("tests/fixtures/") for c in examples)
    assert all(cases.package_problem(c) is None for c in examples)
    real = dict(examples[0], source="real")
    (tmp_path / f"{real['case_id']}.json").write_text(json.dumps(real), encoding="utf-8")
    monkeypatch.setattr(cases, "EXAMPLES", tmp_path)
    with pytest.raises(SystemExit, match="Real cases never live in the repo"):
        cases.load_examples()


def test_check_case_matching(tmp_path):
    state = sr.run_review(FIX / "seeded", tmp_path, RECORDED, rule_library=EMPTY)
    comments = state["ordered_comments"]
    results = {c["mark"]: cases.check_case(c, comments) for c in cases.load_examples()}
    assert results["right"][0] == "pass" and results["wrong"][0] == "pass"
    assert results["missed"] == ("fail", "not raised")
    pkg = cases.package_ref(FIX / "seeded")

    def case(**kw):
        return cases.make_case(package=pkg, source="synthetic", source_tag="t", reviewer="r", **kw)
    assert cases.check_case(case(mark="false_alarm", match={"finding_id": "R3:CP-02:DO"}), comments)[0] == "fail"
    assert cases.check_case(case(mark="missed", match={"tag": "CBL-001"}, correct_comment="x"), comments)[0] == "pass"
    assert cases.check_case(case(mark="missed", match={"tag": "CBL-00"}, correct_comment="x"), comments)[0] == "fail"
    assert cases.check_case(case(mark="missed", match={"tag": "CBL-001", "rule_id": "R2"}, correct_comment="x"),
                            comments)[0] == "fail"
    status, detail = cases.check_case(case(mark="wrong", match={"finding_id": "R5:CBL-001"}, correct_comment="x",
                                           must_mention=["W-101", "field length"]), comments)
    assert status == "fail" and "does not mention field length" in detail


# ---- gate and accept --------------------------------------------------------------------------

def test_gate_pass_fail_and_accept_round_trip(env, capsys):
    """Open case, newly fixed, accept, then a change that breaks it: the gate fails and accept refuses."""
    assert env("eval", "--accept", client=OracleClient()) == 0
    pkg = tbd_package(env.tmp / "pkg")
    review(env, "job_t", pkg, OracleClient())
    assert env("mark", "--job", "job_t", "--missed", "--tag", "AHU-01-SAT", "--rule", "L-0001", "--ref", "points row 2",
               "--correct", "Description is TBD; give the real description", "--must-mention", "TBD") == 0
    cid = next(iter(saved(env)))

    assert env("gate", client=OracleClient()) == 0  # no case baseline yet: the open case is new, not a failure
    out = capsys.readouterr().out
    assert "CORRECTION GATE PASS" in out and "new            5 (3 pass, 2 open)" in out
    assert "recall 1 (20 of 20), wrong comments 0" in out and "no accepted case baseline yet" in out
    assert env("accept", "--reason", "first baseline", "--reviewer", "Reviewer One") == 0
    base = case_gate.load_baseline(env.cases)
    assert base["results"][cid] == "fail" and base["reviewer"] == "Reviewer One"

    set_library(env, [TBD_CHECK], "1.1.0")  # a reviewed rule change that catches the miss
    assert env("gate", client=OracleClient()) == 0
    out = capsys.readouterr().out
    assert f"newly fixed    1: {cid} (missed)" in out and "newly broken   0" in out
    assert "recall 0.75 (3 of 4 expected findings raised)" in out
    report = json.loads(case_gate.latest_report(env.cases).read_text(encoding="utf-8"))
    assert report["status"] == "PASS" and report["newly_fixed"] == [cid] and report["metrics"]["cases_real"] == 1
    assert env("accept") == 0
    assert case_gate.load_baseline(env.cases)["results"][cid] == "pass"
    assert json.loads((env.cards / "baseline.json").read_text(encoding="utf-8"))["library_version"] == "1.1.0"

    set_library(env, [], "1.2.0")  # a later change that loses the fix
    assert env("gate", client=OracleClient()) == 1
    out = capsys.readouterr().out
    assert f"newly broken   1: {cid} (missed)" in out and "GATE FAIL" in out and "passed in the accepted baseline" in out
    with pytest.raises(SystemExit, match="a gate FAIL; a failing result is never accepted"):
        env("accept")
    assert case_gate.load_baseline(env.cases)["results"][cid] == "pass"


def test_gate_fails_a_false_alarm_coming_back_and_dev_ground_lost(env, capsys):
    assert env("eval", "--accept", client=OracleClient()) == 0
    assert env("gate", client=OracleClient()) == 0
    assert env("accept") == 0
    assert env("gate", client=OracleClient(everything_is_an_error=True)) == 1
    out = capsys.readouterr().out
    report = json.loads(case_gate.latest_report(env.cases).read_text(encoding="utf-8"))
    fa = next(c["case_id"] for c in cases.load_examples() if c["mark"] == "false_alarm")
    assert fa in report["newly_broken"] and "dev clean no comments" in report["newly_broken"]
    assert report["metrics"]["case_wrong_comments"] == 1 and "wrong comments rose" in out
    missed = next(c["case_id"] for c in cases.load_examples() if c["mark"] == "missed")
    assert missed in report["newly_fixed"]  # a noisy model raises everything, so the open case passes


def test_accept_refuses_a_stale_report_and_needs_a_report(env):
    with pytest.raises(SystemExit, match="No gate report yet"):
        env("accept")
    assert env("eval", "--accept", client=OracleClient()) == 0
    assert env("gate", client=OracleClient()) == 0
    review(env, "job_a", FIX / "seeded")
    run = logs.read_run(logs.resolve_run(env.jobs / "job_a", "latest"))
    env("mark", "--job", "job_a", "--id", by_id(run, "R4:IO-102:TITLE_MISMATCH")["stable_id"], "--as", "right")
    with pytest.raises(SystemExit, match="different cases_sha256"):
        env("accept")
    set_library(env, [TBD_CHECK], "1.1.0")
    with pytest.raises(SystemExit, match="library_version, library_sha256, cases_sha256"):
        env("accept")


def test_a_case_whose_package_changed_is_not_run_and_fails_if_it_passed(env, capsys):
    assert env("eval", "--accept", client=OracleClient()) == 0
    pkg = tbd_package(env.tmp / "pkg")
    run = review(env, "job_t", pkg, OracleClient())
    env("mark", "--job", "job_t", "--id", by_id(run, "R2:CP-01:AI-02:TYPE_MISMATCH")["stable_id"], "--as", "right")
    assert env("gate", client=OracleClient()) == 0 and env("accept") == 0
    (pkg / "sequence.txt").write_text("SEQ: revised\n", encoding="utf-8")
    assert env("gate", client=OracleClient()) == 1
    out = capsys.readouterr().out
    assert "not run        1" in out and "changed since the case was marked" in out and "newly broken   1" in out


def test_gate_refuses_a_case_on_a_holdout(env):
    holdout = ROOT / "eval_sets" / "holdout_1"  # named only; refused before any run
    case = cases.make_case(mark="right", package={"path": str(holdout), "sha256": {"drawings.pdf": "0" * 64}},
                           match={"finding_id": "R5:CBL-001"}, source="real", source_tag="t", reviewer="r")
    cases.save_case(env.cases, case)
    ran = []
    real_run = sr.run_review
    sr.run_review = lambda *a, **k: ran.append(a) or real_run(*a, **k)
    try:
        assert env("eval", "--accept", client=OracleClient()) == 0
        ran.clear()
        with pytest.raises(SystemExit, match="registered holdout"):
            env("gate", client=OracleClient())
        assert ran == []
    finally:
        sr.run_review = real_run


def test_example_cases_reuse_the_dev_runs(env, monkeypatch):
    assert env("eval", "--accept", client=OracleClient()) == 0
    calls = []
    real_run = sr.run_review
    monkeypatch.setattr(sr, "run_review", lambda folder, *a, **k: calls.append(Path(folder).name) or real_run(folder, *a, **k))
    assert env("gate", client=OracleClient()) == 0
    assert len(calls) == 8 and "holdout_1" not in calls  # the 8 dev sets; the examples ride on the fixture runs


def test_approve_runs_the_case_gate_and_its_report_can_be_accepted(env, capsys):
    from improve import proposals
    assert env("eval", "--accept", client=OracleClient()) == 0
    noisy = OracleClient(everything_is_an_error=True)
    for job in ("job_a", "job_b"):
        run = review(env, job, FIX / "clean", noisy)
        env("mark", "--job", job, "--id", by_id(run, "R5:CBL-102")["stable_id"], "--as", "false-alarm", "--note",
            "the typical covers cable lengths")
    assert env("propose") == 0
    pid = next(iter(proposals.load_pending(env.jobs)["proposals"]))
    assert env("approve", pid, "--reason", "known typical convention", client=OracleClient()) == 0
    out = capsys.readouterr().out
    assert "CORRECTION GATE PASS" in out and "python -m improve accept" in out
    assert env("accept", "--reason", "rule L-0001 approved") == 0
    assert set(case_gate.load_baseline(env.cases)["results"]) >= {c["case_id"] for c in saved(env).values()}
