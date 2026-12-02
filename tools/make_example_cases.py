"""Builds the synthetic example cases shipped in correction_examples\\ (correction loop).

Real cases come from client submittals and live only in the case store outside the
repo. These four show the case format and are run by every gate. They are built from
the frozen seeded fixture and its clean twin with the recorded replies, so they never
change unless this script or the fixtures do:

  right        R2 type mismatch on CP-01:AI-02 must still be raised
  wrong        R5 on CBL-001 is right, but the comment must name both sheets
  false alarm  R5 on CBL-102 in the clean twin must stay silent (the typical covers it)
  missed       AHU-01-OAT should be raised as an R1 comment; open, the agent leaves it unresolved

Run:    .venv\\Scripts\\python.exe tools\\make_example_cases.py
Check:  .venv\\Scripts\\python.exe tools\\make_example_cases.py --check
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import submittal_review as sr  # noqa: E402
from improve import cases, logs  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
DATE = "2026-12-02"
COMMON = {"source": "synthetic", "source_tag": "seeded fixture example", "reviewer": "synthetic example",
          "created_on": DATE, "marked_at": DATE}


def _findings(folder: Path) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        state = sr.run_review(folder, Path(tmp), sr.RecordedResponseClient(sr.DEFAULT_RESPONSES),
                              rule_library={"library_version": "1.0.0", "rules": []})
        return {f["finding_id"]: f for f in logs.read_run(Path(state["output_folder_path"]))["findings"]}


def build() -> list[dict]:
    seeded, clean = cases.package_ref(FIX / "seeded"), cases.package_ref(FIX / "clean")
    found = _findings(FIX / "seeded")
    r2, r5 = found["R2:CP-01:AI-02:TYPE_MISMATCH"], found["R5:CBL-001"]
    oat = found["R1:AHU-01-OAT:NO_SCOPE"]
    return [
        cases.make_case(mark="right", package=seeded, match={"finding_id": r2["finding_id"]}, ref=r2["cited_sheets"],
                        excerpt=r2["quote"], agent_said=r2["text"], rule="R2",
                        note="Example: a comment the reviewer confirmed; it must keep being raised.", **COMMON),
        cases.make_case(mark="wrong", package=seeded, match={"finding_id": r5["finding_id"]}, ref=r5["cited_sheets"],
                        excerpt=r5["quote"], agent_said=r5["text"], rule="R5", must_mention=["G-002", "W-101"],
                        correct_comment="CBL-001 shows different lengths on riser G-002 and wiring sheet W-101. "
                                        "Confirm the field length and show one value on both sheets.",
                        note="Example: right finding, the comment must name both sheets.", **COMMON),
        cases.make_case(mark="false_alarm", package=clean, match={"finding_id": "R5:CBL-102"}, ref="W-102 T-201",
                        excerpt="NOTE: CABLE LENGTHS ON THIS TYPICAL ARE NOMINAL. FIELD LENGTHS PER PANEL WIRING SHEET.",
                        agent_said="(example) a model that calls every finding an error raises R5:CBL-102 here",
                        rule="R5", note="Example: the typical's note covers the length difference; stay silent.",
                        **COMMON),
        cases.make_case(mark="missed", package=seeded, match={"tag": "AHU-01-OAT", "rule_id": "R1"}, ref="G-001",
                        excerpt=oat["quote"], agent_said=oat["text"], rule="R1",
                        correct_comment="AHU-01-OAT is read in the sequence but has no SCOPE line on index sheet "
                                        "G-001. Declare which documents it belongs in.",
                        note="Example of an open case: the agent leaves this unresolved today.", **COMMON),
    ]


def render(case: dict) -> str:
    return json.dumps(case, indent=2, ensure_ascii=False) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="fail if correction_examples differs from what this builds")
    args = ap.parse_args(argv)
    built = {f"{c['case_id']}.json": render(c) for c in build()}
    on_disk = {p.name: p.read_text(encoding="utf-8") for p in cases.EXAMPLES.glob("C-*.json")}
    if args.check:
        if built != on_disk:
            print("EXAMPLES DIFFER: rerun tools\\make_example_cases.py and review the change")
            return 1
        print(f"EXAMPLES MATCH: {len(built)} synthetic cases")
        return 0
    cases.EXAMPLES.mkdir(exist_ok=True)
    for name in set(on_disk) - set(built):
        (cases.EXAMPLES / name).unlink()
    for name, text in built.items():
        (cases.EXAMPLES / name).write_text(text, encoding="utf-8")
    print(f"Wrote {len(built)} synthetic example cases to {cases.EXAMPLES}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
