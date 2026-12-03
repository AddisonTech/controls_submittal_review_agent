"""Run the public benchmark on one backend and model, score it against the answer key, and write the scorecard.

Each submittal goes through both reviews with the same engine: the v1 drawing review (drawings.pdf,
points.xlsx, sequence.txt) and the v2 specification compliance review (spec.txt and the three submittal
files). Their comments are scored together against benchmarks/public/answer_key.json:

  caught    the first comment that points at a planted error (by v1 finding ID, or by the v2 anchor rules
            in tools/score_v2.py, which this script imports and does not change)
  duplicate a later comment on an error already caught (not a wrong comment)
  wrong     every other comment, including every comment on a clean submittal

Claude calls are priced from their usage and written to benchmarks/public/spend_ledger.jsonl. A call that
could take the ledger total past spend_cap_usd in api_config.json is refused before it is sent; the run
stops there and says which models did not run. The running total is printed after each submittal.

  .venv\\Scripts\\python.exe tools\\run_public_bench.py --backend ollama
  .venv\\Scripts\\python.exe tools\\run_public_bench.py --backend claude --model claude-haiku-5-5
  .venv\\Scripts\\python.exe tools\\run_public_bench.py --all          gemma3:4b, then Haiku, Sonnet, Opus, under the cap
  .venv\\Scripts\\python.exe tools\\run_public_bench.py --score-only   rewrite SCORECARD.md from saved results
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from contextlib import redirect_stdout
from datetime import datetime
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import engines as en  # noqa: E402
import score_v2  # noqa: E402
import spec_review as srv  # noqa: E402
import submittal_review as sr  # noqa: E402

BENCH = ROOT / "benchmarks" / "public"
SUBMITTALS = BENCH / "submittals"
ANSWER_KEY = BENCH / "answer_key.json"
RESULTS = BENCH / "results"
SCORECARD = BENCH / "SCORECARD.md"
RUNS = BENCH / "runs"  # full run folders, ignored by git
PLAN = [("ollama", None), ("claude", "claude-haiku-5-5"), ("claude", "claude-sonnet-5-5"), ("claude", "claude-opus-5-5")]


class Stopped(RuntimeError):
    pass


def run_name(backend: str, model: str) -> str:
    return f"{backend}-{model}".replace(":", "-").replace("/", "-")


def load_key() -> dict:
    return json.loads(ANSWER_KEY.read_text(encoding="utf-8"))


def git_commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              timeout=5).stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------
def v1_comment(c) -> dict:
    return {"comment_id": c.finding_id, "source": "table", "part": "v1", "anchor": ["v1", c.finding_id, ""],
            "summary": f"{c.finding_id}: {c.reason}"[:300]}


def v2_comment(c: dict) -> dict:
    out = {k: c.get(k) for k in ("comment_id", "source", "anchor", "sub_para", "spec_para", "error_type")}
    out["part"] = "v2"
    out["summary"] = f"{c['comment_id']} ({c.get('error_type')}): {c.get('reason', '')}"[:300]
    return out


def score_submittal(comments: list[dict], entry: dict) -> dict:
    s = score_v2.score_twin(comments, entry["errors"])
    return {"planted": len(entry["errors"]), "caught": {eid: c["comment_id"] for eid, c in s["caught"].items()},
            "missed": [e["error_id"] for e in s["missed"]], "wrong": [c["summary"] for c in s["wrong"]],
            "duplicates": [c["comment_id"] for c in s["duplicates"]]}


def summarize(result: dict, key: dict) -> dict:
    cats = {c: {"planted": 0, "caught": 0} for c in key["categories"]}
    errors = {e["error_id"]: e for s in key["submittals"].values() for e in s["errors"]}
    done = result["submittals"]
    for name, r in done.items():
        for e in key["submittals"][name]["errors"]:
            cats[e["category"]]["planted"] += 1
            cats[e["category"]]["caught"] += e["error_id"] in r["score"]["caught"]
    n = len(done)
    planted = sum(r["score"]["planted"] for r in done.values())
    caught = sum(len(r["score"]["caught"]) for r in done.values())
    wrong = sum(len(r["score"]["wrong"]) for r in done.values())
    clean = [name for name, s in key["submittals"].items() if s["clean"] and name in done]
    return {"submittals_run": n, "planted": planted, "caught": caught, "wrong": wrong,
            "wrong_on_clean": sum(len(done[c]["score"]["wrong"]) for c in clean),
            "duplicates": sum(len(r["score"]["duplicates"]) for r in done.values()),
            "recall": round(caught / planted, 4) if planted else None,
            "seconds_per_submittal": round(sum(r["seconds"] for r in done.values()) / n, 1) if n else None,
            "usd_total": round(sum(r["cost_usd"] for r in done.values()), 4),
            "usd_per_submittal": round(sum(r["cost_usd"] for r in done.values()) / n, 4) if n else None,
            "per_category": cats,
            "missed": sorted(eid for r in done.values() for eid in r["score"]["missed"]),
            "missed_by_category": {c: sorted(eid for r in done.values() for eid in r["score"]["missed"]
                                             if errors[eid]["category"] == c) for c in key["categories"]}}


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------
def check_frozen(names: list[str]) -> None:
    bad = [n for n in names if not en.public_benchmark_submittal(SUBMITTALS / n)]
    if bad:
        raise Stopped(f"{', '.join(bad)} do not match benchmarks/public/manifest.json. Rebuild with "
                      "tools/make_public_bench.py, or restore the files; nothing was run.")


def run_one(backend: str, model: str, api: en.ApiConfig, names: list[str], config: sr.ReviewConfig,
            ollama_url: str, quiet: bool, client=None) -> dict:
    key = load_key()
    check_frozen(names)
    label = run_name(backend, model)
    if backend == "claude" and client is None and not os.environ.get("ANTHROPIC_API_KEY"):
        raise Stopped(en.KEY_HELP)
    engine = en.make_backend(backend, model, config, ollama_url, api=api, client=client, run_label=f"public_bench {label}")
    result = {"benchmark": "public", "run": label, "backend": backend, "model": model, "engine_name": engine.name,
              "model_digest": getattr(engine, "model_digest", "n/a"), "started_at": datetime.now().isoformat(timespec="seconds"),
              "git_commit": git_commit(), "agent_version": sr.VERSION, "v1_prompt_version": sr.PROMPT_VERSION,
              "v2_prompt_version": srv.PROMPT_VERSION_V2, "answer_key_generator": key["generator_version"],
              "prices_checked_on": en.PRICES_CHECKED_ON if backend == "claude" else None,
              "spend_cap_usd": api.spend_cap_usd if backend == "claude" else None, "status": "running", "submittals": {}}
    out = RUNS / label
    print(f"[bench] {label}: {len(names)} submittals" + (f", cap ${api.spend_cap_usd:.2f}, spent so far "
                                                         f"${engine.guard.spent():.4f}" if backend == "claude" else ""))
    try:
        for i, name in enumerate(names, 1):
            folder = SUBMITTALS / name
            spent0 = engine.guard.spent() if backend == "claude" else 0.0
            t0 = time.monotonic()
            sink = StringIO() if quiet else sys.stdout
            with redirect_stdout(sink):
                state = sr.run_review(folder, out / name / "v1", engine, config)
                t1 = time.monotonic()
                v2 = srv.run_spec_review(folder, out / name / "v2", engine, config, tag=f"{label}/{name}")
            t2 = time.monotonic()
            comments = [v1_comment(c) for c in state["ordered_comments"]] + [v2_comment(c) for c in v2["comments"]]
            score = score_submittal(comments, key["submittals"][name])
            cost = (engine.guard.spent() - spent0) if backend == "claude" else 0.0
            result["submittals"][name] = {"seconds": round(t2 - t0, 1), "v1_seconds": round(t1 - t0, 1),
                                          "v2_seconds": round(t2 - t1, 1), "cost_usd": round(cost, 6),
                                          "v1_unresolved": len(state.get("unresolved_findings") or []),
                                          "v2_unresolved": len(v2["unresolved"]), "comments": comments, "score": score}
            print(f"[bench {i}/{len(names)}] {name}: caught {len(score['caught'])} of {score['planted']}, "
                  f"wrong {len(score['wrong'])}, {t2 - t0:.0f} s"
                  + (f", ${cost:.4f}; " + en.spend_line(engine)[len('[spend] '):] if backend == "claude" else ""))
            save(result)
        result["status"] = "complete"
    except en.BudgetExceeded as exc:
        result["status"] = "stopped at the spend cap"
        result["stop_reason"] = str(exc)
        save(result)
        raise
    except KeyboardInterrupt:
        result["status"] = "cancelled"
        save(result)
        raise
    finally:
        result["finished_at"] = datetime.now().isoformat(timespec="seconds")
    result["summary"] = summarize(result, key)
    save(result)
    return result


def save(result: dict) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    if result["submittals"]:
        result["summary"] = summarize(result, load_key())
    path = RESULTS / f"{result['run']}.json"
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return path


# ---------------------------------------------------------------------------
# Scorecard
# ---------------------------------------------------------------------------
ORDER = ["ollama-gemma3-4b", "claude-claude-haiku-5-5", "claude-claude-sonnet-5-5", "claude-claude-opus-5-5"]
SHORT = {"tag_mismatch": "tag", "io_count_mismatch": "IO count", "spare_io_low": "spare IO", "index_mismatch": "index",
         "sequence_point_missing": "seq point", "interlock_missing": "interlock", "sensor_count_wrong": "sensor count"}


def write_scorecard(not_run: list[str] | None = None) -> str:
    key = load_key()
    results = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(RESULTS.glob("*.json"))} if RESULTS.is_dir() else {}
    names = sorted(results, key=lambda n: (ORDER.index(n) if n in ORDER else len(ORDER), n))
    t = key["totals"]
    lines = ["# Public benchmark scorecard", "",
             f"{t['submittals']} synthetic submittals ({t['clean_submittals']} fully clean), {t['planted_errors']} planted "
             f"errors, {t['clean_items']} clean look-alikes. Each submittal is run through the v1 drawing review and the v2 "
             "specification review with the same model; their comments are scored together against answer_key.json.", "",
             "Caught: planted errors that got a comment. Wrong: comments that match no planted error (every comment on "
             "a clean submittal is wrong). Time and dollars are per submittal, averaged over the submittals run.", "",
             "| Model | Caught | Wrong comments | Wrong on clean submittals | Misses by category | Seconds per submittal | Dollars per submittal |",
             "|---|---|---|---|---|---|---|"]
    for n in names:
        r, s = results[n], results[n].get("summary") or {}
        if not s:
            continue
        misses = ", ".join(f"{SHORT[c]} {len(v)}" for c, v in s["missed_by_category"].items() if v) or "none"
        partial = "" if s["submittals_run"] == t["submittals"] else f" ({s['submittals_run']} of {t['submittals']} run)"
        lines.append(f"| {r['model']}{partial} | {s['caught']} of {s['planted']} | {s['wrong']} | {s['wrong_on_clean']} | "
                     f"{misses} | {s['seconds_per_submittal']} | ${s['usd_per_submittal']:.4f} |")
    lines += ["", "Caught by category (caught of planted):", "",
              "| Model | " + " | ".join(SHORT[c] for c in key["categories"]) + " |",
              "|---|" + "---|" * len(key["categories"])]
    for n in names:
        s = results[n].get("summary") or {}
        if s:
            lines.append(f"| {results[n]['model']} | " + " | ".join(
                f"{v['caught']} of {v['planted']}" for v in s["per_category"].values()) + " |")
    total = sum((results[n].get("summary") or {}).get("usd_total", 0) for n in names)
    lines += ["", f"Benchmark spend on Claude: ${total:.4f} (every call is in spend_ledger.jsonl). Prices from the "
              f"Anthropic pricing page, checked {en.PRICES_CHECKED_ON}."]
    if not_run:
        lines += ["", "Not run (the spend cap stopped the run before them): " + ", ".join(not_run)]
    lines += ["", "Run details, every comment and every miss: results/<backend>-<model>.json. Rebuild this file with "
              "tools/run_public_bench.py --score-only.", ""]
    text = "\n".join(lines)
    SCORECARD.write_text(text, encoding="utf-8", newline="\n")
    return text


def main(argv=None, client=None) -> int:
    ap = argparse.ArgumentParser(description="Run and score the public benchmark")
    en.add_backend_args(ap)
    ap.add_argument("--ollama-url", default=sr.DEFAULT_OLLAMA_URL)
    ap.add_argument("--config", default=str(sr.DEFAULT_CONFIG))
    ap.add_argument("--all", action="store_true", help="gemma3:4b, then claude-haiku-5-5, claude-sonnet-5-5 and claude-opus-5-5")
    ap.add_argument("--submittals", nargs="*", help="run only these submittal folders")
    ap.add_argument("--score-only", action="store_true", help="rewrite SCORECARD.md from saved results")
    ap.add_argument("--verbose", action="store_true", help="show every review step")
    args = ap.parse_args(argv)
    if args.score_only:
        print(write_scorecard())
        return 0
    config = sr.load_config(Path(args.config))
    api = en.load_api_config(Path(args.api_config))
    names = args.submittals or sorted(load_key()["submittals"])
    plan = [(b, m or config.model_name) for b, m in PLAN] if args.all else [en.resolve_backend(args.backend, args.model, config, api)]
    for i, (backend, model) in enumerate(plan):
        try:
            run_one(backend, model, api, names, config, args.ollama_url, quiet=not args.verbose, client=client)
        except (en.BudgetExceeded, Stopped, sr.ModelUnavailableError) as exc:
            not_run = [m for _, m in plan[i:]]
            print(f"[stopped] {exc}")
            if isinstance(exc, en.BudgetExceeded):
                print(f"[stopped] The ${api.spend_cap_usd:.2f} cap in api_config.json would be crossed. Not run: "
                      f"{', '.join(not_run)}. To go on, raise spend_cap_usd in api_config.json and run again.")
            write_scorecard(not_run)
            return 2 if isinstance(exc, en.BudgetExceeded) else 1
    print(write_scorecard())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
