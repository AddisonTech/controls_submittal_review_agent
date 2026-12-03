"""Scrub check: nothing private goes into a commit of this public repo.

Scans the files about to be committed (staged by default) for:
  - email addresses (example.com, .org and .net are allowed) and Windows user profile paths
  - API keys, tokens and private key blocks
  - IP addresses other than localhost and the documentation ranges
  - em and en dash characters (house style: plain hyphens only)
  - correction cases: any case file outside correction_examples, any example not marked
    synthetic, and any file under a case store folder (csra_cases, _gate)
  - every term in a private terms file (--terms or the CSRA_SCRUB_TERMS environment
    variable; the file must live outside the repo). A hit names the term's line number in
    that file and never prints the term or the line it was found on.
Package files that are not text (.pdf, .xlsx) are accepted only when their SHA-256 is in
a frozen synthetic dataset manifest or the public benchmark manifest.

Run:  .venv\\Scripts\\python.exe tools\\scrub_check.py                 staged files
      .venv\\Scripts\\python.exe tools\\scrub_check.py --since origin/main
      .venv\\Scripts\\python.exe tools\\scrub_check.py --files a.py b.json
Ends with SCRUB PASS or SCRUB FAIL (exit 1).
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
BINARY = {".pdf", ".xlsx", ".xls", ".docx", ".png", ".jpg", ".jpeg", ".gif", ".zip", ".gguf", ".bin"}
MANIFESTS = (ROOT / "tests" / "fixtures" / "datasets.json", ROOT / "eval_sets" / "datasets.json")
BENCH_MANIFEST = ROOT / "benchmarks" / "public" / "manifest.json"  # the public benchmark lists its files per submittal
EXAMPLES = "correction_examples/"
STORE_DIRS = ("csra_cases/", "case_store/", "_gate/")

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})")
ALLOWED_EMAIL_DOMAINS = {"example.com", "example.org", "example.net"}
USER_PATH = re.compile(r"\b[A-Za-z]:[\\/]+Users[\\/]+([^\\/\s\"'<>%{}]+)", re.IGNORECASE)
GENERIC_USERS = {"public", "default", "you", "user", "username", "name"}
SECRETS = [re.compile(p) for p in (
    r"sk-ant-[A-Za-z0-9_-]{8,}", r"\bsk-[A-Za-z0-9]{32,}", r"\bAKIA[0-9A-Z]{16}\b", r"\bgh[pousr]_[A-Za-z0-9]{20,}",
    r"\bxox[abprs]-[A-Za-z0-9-]{10,}", r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"(?i)\b(?:api[_-]?key|secret|password|passwd|token)\s*[:=]\s*[\"'][^\"'\s]{12,}[\"']")]
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
DOC_NETS = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "0.0.0.0/32", "192.0.2.0/24", "198.51.100.0/24",
                                              "203.0.113.0/24")]
DASHES = re.compile("[" + chr(0x2013) + chr(0x2014) + "]")  # en dash, em dash


def _git(*args: str) -> list[str]:
    out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [line.strip() for line in out.splitlines() if line.strip()]


def staged() -> list[str]:
    return _git("diff", "--cached", "--name-only", "--diff-filter=ACMR")


def since(ref: str) -> list[str]:
    return sorted(set(_git("diff", "--name-only", "--diff-filter=ACMR", ref)) |
                  set(_git("ls-files", "--others", "--exclude-standard")))


def frozen_hashes() -> set[str]:
    known = set()
    for manifest in MANIFESTS:
        if manifest.is_file():
            for info in json.loads(manifest.read_text(encoding="utf-8")).get("datasets", {}).values():
                known.update(info.get("files", {}).values())
    if BENCH_MANIFEST.is_file():
        for info in json.loads(BENCH_MANIFEST.read_text(encoding="utf-8")).get("submittals", {}).values():
            known.update(info.get("files", {}).values())
    return known


def load_terms(path: Optional[str]) -> list[str]:
    raw = path or os.environ.get("CSRA_SCRUB_TERMS")
    if not raw:
        return []
    p = Path(raw).expanduser().resolve()
    if p == ROOT or ROOT in p.parents:
        raise SystemExit("The private terms file must live outside the repo.")
    if not p.is_file():
        raise SystemExit(f"Terms file not found: {p}")
    return [line.strip() for line in p.read_text(encoding="utf-8-sig").splitlines()
            if line.strip() and not line.strip().startswith("#")]


def _mask(text: str) -> str:
    return text[:3] + "***" if len(text) > 3 else "***"


def _ip_ok(text: str) -> bool:
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return True  # not an address (e.g. 999.1.1.1)
    return any(ip in net for net in DOC_NETS)


def scan_text(rel: str, text: str, terms: list[str]) -> list[str]:
    hits = []
    term_res = [(n, re.compile(r"(?<!\w)" + re.escape(t) + r"(?!\w)", re.IGNORECASE)) for n, t in enumerate(terms, 1)]
    for ln, line in enumerate(text.splitlines(), start=1):
        where = f"{rel}:{ln}"
        for m in EMAIL.finditer(line):
            if m.group(1).lower() not in ALLOWED_EMAIL_DOMAINS:
                hits.append(f"{where}: email address {_mask(m.group(0))}")
        for m in USER_PATH.finditer(line):
            if m.group(1).lower() not in GENERIC_USERS:
                hits.append(f"{where}: Windows user profile path ({_mask(m.group(1))})")
        for rx in SECRETS:
            for m in rx.finditer(line):
                hits.append(f"{where}: key, token or secret ({_mask(m.group(0))})")
        for m in IPV4.finditer(line):
            if not _ip_ok(m.group(0)):
                hits.append(f"{where}: IP address {m.group(0)}")
        for m in DASHES.finditer(line):
            hits.append(f"{where}: em or en dash at column {m.start() + 1}")
        for n, rx in term_res:
            if rx.search(line):
                hits.append(f"{where}: private term on line {n} of the terms file")
    return hits


def scan_case(rel: str, text: str) -> list[str]:
    if not rel.endswith(".json") or '"case_version"' not in text:
        return []
    if not rel.startswith(EXAMPLES):
        return [f"{rel}: a correction case outside {EXAMPLES}; real cases live in the case store outside the repo"]
    try:
        case = json.loads(text)
    except json.JSONDecodeError:
        return [f"{rel}: a correction case that is not valid JSON"]
    if case.get("source") != "synthetic":
        return [f"{rel}: correction case {case.get('case_id')} is not marked synthetic"]
    return []


def scan(files: list[str], terms: list[str]) -> tuple[list[str], int, int]:
    hits, text_n, binary_n = [], 0, 0
    known = None
    for rel in sorted({f.replace("\\", "/") for f in files}):
        path = ROOT / rel
        if not path.is_file():
            continue
        if any(rel.startswith(d) or f"/{d}" in rel for d in STORE_DIRS):
            hits.append(f"{rel}: a file from a case store folder")
            continue
        if path.suffix.lower() in BINARY:
            binary_n += 1
            known = known if known is not None else frozen_hashes()
            if hashlib.sha256(path.read_bytes()).hexdigest() not in known:
                hits.append(f"{rel}: a {path.suffix} file that is not part of a frozen synthetic dataset")
            continue
        text_n += 1
        text = path.read_text(encoding="utf-8", errors="replace")
        hits += scan_case(rel, text) + scan_text(rel, text, terms)
    return hits, text_n, binary_n


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Scrub check for files about to be committed")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--staged", action="store_true", help="staged files (the default)")
    g.add_argument("--since", metavar="REF", help="every file changed since a commit, e.g. origin/main, plus untracked")
    g.add_argument("--files", nargs="+", help="these files, relative to the repo")
    ap.add_argument("--terms", help="private terms file outside the repo (default: CSRA_SCRUB_TERMS)")
    args = ap.parse_args(argv)
    files = args.files or (since(args.since) if args.since else staged())
    terms = load_terms(args.terms)
    hits, text_n, binary_n = scan(files, terms)
    for h in hits:
        print(h)
    note = f"{text_n} text file(s), {binary_n} package file(s), {len(terms)} private term(s)" + \
        ("" if terms else " (set CSRA_SCRUB_TERMS to a terms file outside the repo to check client names)")
    print(f"SCRUB FAIL: {len(hits)} hit(s) in {note}" if hits else f"SCRUB PASS: {note}")
    return 1 if hits else 0


if __name__ == "__main__":
    raise SystemExit(main())
