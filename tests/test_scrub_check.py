"""Tests for tools/scrub_check.py. Every sample hit is assembled at run time, so this file itself scans clean."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import scrub_check  # noqa: E402

AT, DASH = "@", chr(0x2014)  # em dash


def test_text_rules_hit_private_content_and_pass_ordinary_content():
    bad = "\n".join([
        "contact " + "jane.doe" + AT + "corp-client.us",
        "path C:" + "\\Users\\" + "jdoe" + "\\Documents\\job",
        "key = " + "sk-" + "ant-" + "a1b2c3d4e5f6g7h8",
        "controller at " + "10.20" + ".30.40",
        "a long dash " + DASH + " here",
        "password: '" + "hunter2hunter2" + "'",
    ])
    hits = scrub_check.scan_text("x.txt", bad, [])
    kinds = " | ".join(hits)
    for k in ("email address", "user profile path", "key, token or secret", "IP address 10.20." + "30.40", "em or en dash"):
        assert k in kinds
    assert len(hits) == 6 and "jane.doe" not in kinds and "hunter2hunter2" not in kinds
    ok = "\n".join(["someone" + AT + "example.com", "C:" + "\\Users\\" + "<you>" + "\\Documents",
                    "http://localhost:11434 and 127.0.0.1 and 203.0.113.6", "plain - hyphen, version 2.1.0"])
    assert scrub_check.scan_text("ok.txt", ok, []) == []


def test_private_terms_hit_without_ever_printing_the_term(tmp_path, monkeypatch, capsys):
    terms = tmp_path / "terms.txt"
    terms.write_text("# client names\nAcme" + "Widget\n\nNorth Plant\n", encoding="utf-8")
    (tmp_path / "repo").mkdir()
    f = tmp_path / "repo" / "note.txt"
    f.write_text("Built for the acme" + "widget north plant job\nNorthPlantX is fine\n", encoding="utf-8")
    monkeypatch.setattr(scrub_check, "ROOT", tmp_path / "repo")
    assert scrub_check.main(["--files", "note.txt", "--terms", str(terms)]) == 1
    out = capsys.readouterr().out
    assert "line 1 of the terms file" in out and "line 2 of the terms file" in out and "SCRUB FAIL: 2 hit(s)" in out
    assert "acme" not in out.lower() and "north" not in out.lower()
    inside = tmp_path / "repo" / "terms.txt"
    inside.write_text("x\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="outside the repo"):
        scrub_check.load_terms(str(inside))


def test_cases_and_case_store_files_and_unknown_packages_are_refused(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "correction_examples").mkdir(parents=True)
    (repo / "notes").mkdir()
    (repo / "csra_cases").mkdir()
    case = {"case_version": 1, "case_id": "C-00000000", "source": "real"}
    (repo / "correction_examples" / "C-00000000.json").write_text(json.dumps(case), encoding="utf-8")
    (repo / "notes" / "C-11111111.json").write_text(json.dumps(dict(case, source="synthetic")), encoding="utf-8")
    (repo / "csra_cases" / "anything.txt").write_text("x\n", encoding="utf-8")
    (repo / "notes" / "package.pdf").write_bytes(b"%PDF-1.4 not frozen")
    monkeypatch.setattr(scrub_check, "ROOT", repo)
    monkeypatch.setattr(scrub_check, "MANIFESTS", ())
    hits, _, _ = scrub_check.scan(["correction_examples/C-00000000.json", "notes/C-11111111.json",
                                   "csra_cases/anything.txt", "notes/package.pdf"], [])
    text = " | ".join(hits)
    assert "not marked synthetic" in text and "outside correction_examples" in text
    assert "case store folder" in text and "not part of a frozen synthetic dataset" in text and len(hits) == 4


def test_the_shipped_correction_files_scan_clean():
    files = ["improve/cases.py", "improve/mark.py", "improve/case_gate.py", "improve/cli.py", "tools/scrub_check.py",
             "tools/make_example_cases.py", "tests/test_correction_loop.py", "tests/test_scrub_check.py",
             "tests/fixtures/seeded/drawings.pdf", "tests/fixtures/seeded/points.xlsx"] + \
        [str(p.relative_to(ROOT)) for p in (ROOT / "correction_examples").glob("C-*.json")]
    hits, text_n, binary_n = scrub_check.scan(files, [])
    assert hits == [] and binary_n == 2 and text_n >= 12
