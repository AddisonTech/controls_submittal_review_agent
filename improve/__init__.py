"""Continuous improvement loop for the Controls Submittal Review Agent (v2.1).

The model does not change. What improves is the approved rule library
(rules/library.json), the prompts and the test sets, and only through a human gate:

  review / miss      a reviewer records a verdict on each finding and every issue the
                     agent missed, in a JSONL log kept per job folder outside the repo
  propose            repeat misses and repeat false alarms become drafted rules in a
                     pending file, with the evidence behind each one
  approve / reject   a person moves one drafted rule into the library, only if the
                     gate passes with it in; a rejected draft is never proposed again
  eval / gate        the agent on the frozen development sets, a saved scorecard per
                     run, and a gate that refuses any loss of ground

Run:  .venv\\Scripts\\python.exe -m improve --help
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT, ROOT / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
