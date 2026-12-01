"""Where job data lives. Job data never lives in the repo.

The jobs folder is, in order: --jobs-dir, the SUBMITTAL_JOBS_DIR environment
variable, jobs_dir in local_settings.json (written by setup.ps1, never committed),
then Documents\\submittal_review_jobs in the user's home folder.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Optional

from improve import ROOT

LOCAL_SETTINGS = ROOT / "local_settings.json"


def documents_folder() -> Path:
    """The user's Documents folder, as Windows reports it (it may be redirected), else home\\Documents."""
    if os.name == "nt":
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:  # 5 = CSIDL_PERSONAL
            return Path(buf.value)
    return Path.home() / "Documents"


DEFAULT_JOBS_DIR = documents_folder() / "submittal_review_jobs"
PROPOSALS = "_proposals"  # folder in the jobs root for pending, rejected and approved drafts
JOB_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
LOG_NAME = "findings_log.jsonl"


def inside_repo(path: Path) -> bool:
    path = Path(path).resolve()
    return path == ROOT or ROOT in path.parents


def jobs_root(arg: Optional[str] = None) -> Path:
    raw = arg or os.environ.get("SUBMITTAL_JOBS_DIR")
    if not raw and LOCAL_SETTINGS.is_file():
        raw = json.loads(LOCAL_SETTINGS.read_text(encoding="utf-8-sig")).get("jobs_dir")
    root = Path(raw).expanduser().resolve() if raw else DEFAULT_JOBS_DIR
    if inside_repo(root):
        raise SystemExit(f"The jobs folder {root} is inside the repo. Job data never lives in the repo; "
                         "pick a folder outside it (--jobs-dir or SUBMITTAL_JOBS_DIR).")
    return root


def job_dir(root: Path, name: str, create: bool = True) -> Path:
    if not JOB_NAME.match(name or "") or name.startswith("_"):
        raise SystemExit(f"Job name {name!r} must be letters, digits, dot, dash or underscore, "
                         "start with a letter or digit, and be 64 characters or fewer.")
    path = root / name
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def proposals_dir(root: Path) -> Path:
    path = root / PROPOSALS
    path.mkdir(parents=True, exist_ok=True)
    return path


def job_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("_") and (p / LOG_NAME).is_file())
