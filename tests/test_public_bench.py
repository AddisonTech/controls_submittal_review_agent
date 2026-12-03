"""Public benchmark tests: the frozen files, the answer key, scoring, and the runner's spend stop.

No test calls a real model or the Anthropic API: the runner tests use a fake client and a ledger in a
temporary folder.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import engines as en  # noqa: E402
import make_public_bench as mpb  # noqa: E402
import run_public_bench as rpb  # noqa: E402

KEY = json.loads((ROOT / "benchmarks" / "public" / "answer_key.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def no_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """Results, runs and the scorecard go to a temporary folder; the ledger goes there through an api config."""
    monkeypatch.setattr(rpb, "RESULTS", tmp_path / "results")
    monkeypatch.setattr(rpb, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(rpb, "SCORECARD", tmp_path / "SCORECARD.md")
    cfg = tmp_path / "api_config.json"
    cfg.write_text(json.dumps({"spend_cap_usd": 30.0, "spend_ledger": str(tmp_path / "ledger.jsonl")}), encoding="utf-8")
    return tmp_path, cfg


class FakeMessages:
    """Answers like a reviewer that comments on nothing: unresolved in v1, not an error in v2, no prose issues."""

    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        props = kwargs["output_config"]["format"]["schema"]["properties"]
        if "issues" in props:
            text = json.dumps({"issues": []})
        elif "not_an_error" in props["verdict"]["enum"]:
            text = json.dumps({"verdict": "not_an_error", "supporting_quote": "", "reason": "test"})
        else:
            text = json.dumps({"verdict": "unresolved", "supporting_quote": None, "reason": "test"})
        usage = SimpleNamespace(input_tokens=500, cache_creation_input_tokens=0, cache_read_input_tokens=0, output_tokens=100)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], usage=usage, stop_reason="end_turn",
                               id="msg_test", _request_id="req_test")


# ---- the benchmark itself ---------------------------------------------------------------------

def test_benchmark_shape_meets_the_brief():
    t = KEY["totals"]
    assert t["submittals"] >= 10 and t["clean_submittals"] >= 1 and t["planted_errors"] >= 30
    assert set(KEY["categories"]) == {"tag_mismatch", "io_count_mismatch", "spare_io_low", "index_mismatch",
                                      "sequence_point_missing", "interlock_missing", "sensor_count_wrong"}
    assert all(n > 0 for n in t["per_category"].values())
    for name, s in KEY["submittals"].items():
        assert (ROOT / "benchmarks" / "public" / "submittals" / name).is_dir()
        assert s["clean"] == (not s["errors"])
        assert any(c["expected"] != "no finding" for c in s["clean_items"])  # every submittal has look-alikes
        for e in s["errors"]:
            assert e["anchors"] and e["description"] and e["category"] in KEY["categories"]


def test_no_real_names_and_no_dashes_in_the_benchmark_files():
    for p in (ROOT / "benchmarks" / "public").rglob("*"):
        if p.is_file() and p.suffix in (".txt", ".csv", ".json", ".md"):
            text = p.read_text(encoding="utf-8")
            assert chr(0x2014) not in text and chr(0x2013) not in text, p.name


def test_files_on_disk_match_the_generator_and_every_code_finding_is_accounted_for():
    assert mpb.check() == []


def test_the_answer_key_stays_out_of_the_submittal_folders():
    for folder in (ROOT / "benchmarks" / "public" / "submittals").iterdir():
        assert sorted(p.name for p in folder.iterdir()) == sorted(mpb.V1_FILES + mpb.V2_FILES)


def test_frozen_benchmark_submittals_may_go_to_claude_and_an_edited_copy_may_not(tmp_path):
    src = ROOT / "benchmarks" / "public" / "submittals" / "PB01_vav_cool"
    assert en.public_benchmark_submittal(src) and en.frozen_public_set(src)
    en.check_cloud_allowed("claude-sonnet-5-5", src, allow_cloud=False)
    copy = tmp_path / "PB01_vav_cool"
    shutil.copytree(src, copy)
    (copy / "sequence.txt").write_text("SEQ: edited\n", encoding="utf-8")
    assert not en.public_benchmark_submittal(copy)
    with pytest.raises(ValueError, match="stays on this machine"):
        en.check_cloud_allowed("claude-sonnet-5-5", copy, allow_cloud=False)


# ---- scoring ------------------------------------------------------------------------------------

def test_scoring_counts_catches_duplicates_and_wrong_comments():
    entry = KEY["submittals"]["PB01_vav_cool"]
    tag = next(e for e in entry["errors"] if e["category"] == "tag_mismatch")
    interlock = next(e for e in entry["errors"] if e["category"] == "interlock_missing")
    first, second = tag["anchors"][0][1], tag["anchors"][1][1]
    comments = [
        {"comment_id": first, "source": "table", "anchor": ["v1", first, ""], "summary": "a"},
        {"comment_id": second, "source": "table", "anchor": ["v1", second, ""], "summary": "b"},  # same error again
        {"comment_id": "R1:AHU-1-SF-STS:NO_SCOPE", "source": "table", "anchor": ["v1", "R1:AHU-1-SF-STS:NO_SCOPE", ""],
         "summary": "network point flagged"},  # a look-alike: wrong
        {"comment_id": "P:3.2:3.2.2:3.2.3", "source": "prose", "sub_para": "3.2.2", "spec_para": "3.2.3", "summary": "c"},
    ]
    s = rpb.score_submittal(comments, entry)
    assert s["caught"] == {tag["error_id"]: first, interlock["error_id"]: "P:3.2:3.2.2:3.2.3"}  # absent paragraph, quoted
    assert s["duplicates"] == [second] and s["wrong"] == ["network point flagged"]
    assert s["planted"] == len(entry["errors"]) and len(s["missed"]) == len(entry["errors"]) - 2


def test_every_comment_on_a_clean_submittal_is_wrong():
    entry = KEY["submittals"]["PB06_cwp"]
    assert entry["clean"]
    s = rpb.score_submittal([{"comment_id": "x", "source": "prose", "spec_para": "3.1.1", "sub_para": "3.1.1",
                              "summary": "x"}], entry)
    assert s["wrong"] == ["x"] and s["planted"] == 0


# ---- the runner ---------------------------------------------------------------------------------

def test_runner_scores_a_claude_run_and_prints_the_running_spend(sandbox, capsys):
    tmp, cfg = sandbox
    client = SimpleNamespace(messages=FakeMessages())
    code = rpb.main(["--backend", "claude", "--model", "claude-haiku-5-5", "--api-config", str(cfg),
                     "--submittals", "PB01_vav_cool", "PB06_cwp"], client=client)
    out = capsys.readouterr().out
    assert code == 0 and out.count("of the $30.00 cap spent so far") == 2
    result = json.loads((tmp / "results" / "claude-claude-haiku-5-5.json").read_text(encoding="utf-8"))
    assert result["status"] == "complete" and result["model"] == "claude-haiku-5-5"
    s = result["summary"]
    assert s["caught"] == 0 and s["wrong"] == 0 and s["planted"] == len(KEY["submittals"]["PB01_vav_cool"]["errors"])
    assert s["usd_total"] > 0 and abs(s["usd_total"] - en.SpendGuard(tmp / "ledger.jsonl", 30).spent()) < 1e-6
    assert "| claude-haiku-5-5 (2 of 12 run) |" in (tmp / "SCORECARD.md").read_text(encoding="utf-8")


def test_runner_stops_before_a_call_that_would_cross_the_cap_and_names_what_did_not_run(sandbox, capsys):
    tmp, cfg = sandbox
    cfg.write_text(json.dumps({"spend_cap_usd": 0.05, "spend_ledger": str(tmp / "ledger.jsonl")}), encoding="utf-8")
    client = SimpleNamespace(messages=FakeMessages())
    code = rpb.main(["--backend", "claude", "--model", "claude-opus-5-5", "--api-config", str(cfg),
                     "--submittals", "PB01_vav_cool"], client=client)
    out = capsys.readouterr().out
    assert code == 2 and "Not run: claude-opus-5-5" in out and "raise spend_cap_usd" in out
    assert client.messages.calls == []  # worst case of one Opus call is over $0.05, so nothing was sent
    assert "Not run (the spend cap stopped the run before them): claude-opus-5-5" in (tmp / "SCORECARD.md").read_text(encoding="utf-8")


def test_runner_without_the_key_stops_and_says_how_to_set_it(sandbox, capsys):
    _, cfg = sandbox
    code = rpb.main(["--backend", "claude", "--api-config", str(cfg), "--submittals", "PB01_vav_cool"])
    out = capsys.readouterr().out
    assert code == 1 and "ANTHROPIC_API_KEY is not set" in out and "setx ANTHROPIC_API_KEY" in out
