"""Mark tool: turn a reviewer's corrections on one finished run into regression cases.

For each issued comment the reviewer says right, wrong or false alarm; a wrong mark
carries what the correct comment should say. Anything the agent should have raised
and did not is a missed mark, with its tag, the sheet or page, the correct comment and
the rule or standard it ties to. An unresolved or convention item that should have
been a comment can be marked missed by its id.

Every mark is saved as a case in the case store (outside the repo, improve/cases.py)
and also written to the job's findings_log.jsonl as the matching verdict or miss, so
python -m improve propose keeps working from the same marks:
  right -> accepted   wrong -> edited (with the corrected text)   false alarm -> rejected
  missed -> miss

Three ways to mark: one finding at a time with flags, an interactive walk through the
run, or a local HTML page (no network, nothing leaves the PC) that saves a JSON file
for --import.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Optional

from improve import cases, logs, scorecard

TO_VERDICT = {"right": "accepted", "wrong": "edited", "false_alarm": "rejected"}
CHOICES = ("right", "wrong", "false-alarm", "missed")
DOCUMENTS = logs.MISS_DOCUMENTS


def as_mark(choice: str) -> str:
    mark = (choice or "").strip().lower().replace("-", "_").replace(" ", "_")
    if mark not in cases.MARKS:
        raise SystemExit(f"A mark is one of right, wrong, false-alarm or missed, not {choice!r}")
    return mark


def terms(text) -> list[str]:
    if isinstance(text, list):
        return [str(t).strip() for t in text if str(t).strip()]
    return [t.strip() for t in (text or "").split(",") if t.strip()]


def _clean(text: Optional[str]) -> str:
    return " ".join((text or "").split())


def run_context(run_dir: Path) -> dict:
    """The run, its package and whether the package is a frozen synthetic set."""
    run = logs.read_run(run_dir)
    if run["review"] != "submittal_review":
        raise SystemExit("mark covers the v1 submittal review. Log spec_review findings with python -m improve review.")
    log = logs._key_values(run_dir / "run_log.txt")
    folder = Path(log.get("input_folder", ""))
    if not log.get("input_folder") or not folder.is_dir():
        raise SystemExit(f"The package this run reviewed ({folder}) is not there any more, so its marks could not be "
                         "rerun by the gate. Rerun the review on the package first.")
    summary_path = run_dir / "run_summary.json"
    ran_on = json.loads(summary_path.read_text(encoding="utf-8")).get("source_hashes") if summary_path.is_file() else None
    if ran_on is not None and cases.package_hashes(folder) != ran_on:
        raise SystemExit(f"The package in {folder} changed after this run. Rerun the review, then mark the new run.")
    scorecard.refuse_holdouts(folder, "improve mark")
    source = "synthetic" if log.get("full_text_logging") == "True" else "real"
    return {"run": run, "run_dir": run_dir, "folder": folder, "package": cases.package_ref(folder), "source": source}


def _from_run(job: str, run: dict) -> dict:
    return {"job": job, "run_id": run["run_id"], "library_version": run["library_version"],
            "prompt_version": run["prompt_version"], "model": run["model"]}


def finding_mark(ctx: dict, job: str, finding: dict, mark: str, *, reviewer: str, source_tag: str, correct: str = "",
                 ref: str = "", must_mention=None, standard: str = "", note: str = "") -> tuple[dict, dict]:
    """A mark on one finding of the run: the case and the matching log record (nothing saved yet)."""
    mark, run = as_mark(mark), ctx["run"]
    if mark in TO_VERDICT and finding["section"] != "comment":
        raise SystemExit(f"{finding['stable_id']} was not issued as a comment ({finding['section']}). Mark it missed if "
                         "it should have been one.")
    if mark == "missed" and finding["section"] == "comment":
        raise SystemExit(f"{finding['stable_id']} was issued as a comment. Mark it right or wrong.")
    correct, ref = _clean(correct), _clean(ref) or finding.get("cited_sheets", "")
    case = cases.make_case(
        mark=mark, package=ctx["package"], match={"finding_id": finding["finding_id"]}, source=ctx["source"],
        source_tag=source_tag, reviewer=reviewer, correct_comment=correct, ref=ref, excerpt=finding.get("quote", ""),
        agent_said=finding["text"], must_mention=terms(must_mention), rule=finding["rule_id"], standard=_clean(standard),
        note=_clean(note), from_run=_from_run(job, run), marked_at=logs.now())
    if mark == "missed":
        rec = logs.miss_record("other", ref or "not given", finding["entity"], "missed finding", correct, reviewer,
                               run["library_version"], run)
    else:
        rec = logs.verdict_record(run, finding, TO_VERDICT[mark], _clean(note) or f"marked {mark.replace('_', ' ')}",
                                  reviewer, correct if mark == "wrong" else None)
    return case, {**rec, "case_id": case["case_id"]}


def missed_mark(ctx: dict, job: str, *, tag: str, correct: str, ref: str, reviewer: str, source_tag: str,
                rule: str = "", standard: str = "", document: str = "other", category: str = "", excerpt: str = "",
                must_mention=None) -> tuple[dict, dict]:
    """A finding the agent should have raised and did not, found by tag."""
    run = ctx["run"]
    tag, rule, standard, ref = logs.tag_check(tag).upper(), _clean(rule).upper(), _clean(standard), _clean(ref)
    if rule and not cases.RULE_REF.match(rule):
        raise SystemExit(f"rule {rule!r} must be R1 to R5 or a library rule L-0000; put anything else in --standard")
    if not (rule or standard):
        raise SystemExit("A missed finding needs the rule (R1 to R5, L-0000) or the standard or spec clause it ties to.")
    if not ref:
        raise SystemExit("A missed finding needs the sheet or page reference (--ref).")
    document = (document or "other").lower()
    if document not in DOCUMENTS:
        raise SystemExit(f"document must be one of {', '.join(DOCUMENTS)}")
    match = {"tag": tag, **({"rule_id": rule} if rule else {})}
    case = cases.make_case(
        mark="missed", package=ctx["package"], match=match, source=ctx["source"], source_tag=source_tag,
        reviewer=reviewer, correct_comment=_clean(correct), ref=ref, excerpt=_clean(excerpt),
        must_mention=terms(must_mention), rule=rule, standard=standard, from_run=_from_run(job, run),
        marked_at=logs.now())
    rec = logs.miss_record(document, ref, tag, category or "missed finding", _clean(correct), reviewer,
                           run["library_version"], run)
    return case, {**rec, "case_id": case["case_id"]}


def commit(root: Path, job_path: Path, pairs: list[tuple[dict, dict]]) -> list[dict]:
    for case, rec in pairs:
        cases.save_case(root, case)
        logs.append(job_path, rec)
    return [c for c, _ in pairs]


def find(run: dict, ident: str) -> dict:
    f = next((x for x in run["findings"] if ident in (x["stable_id"], x["finding_id"])), None)
    if f is None:
        raise SystemExit(f"No finding {ident} in run {run['run_id']}. List them with --list.")
    return f


# ---- interactive walk ------------------------------------------------------------------

def _ask_needed(ask: Callable, prompt: str) -> str:
    while True:
        value = ask(prompt).strip()
        if value:
            return value


def interactive(ctx: dict, job: str, root: Path, job_path: Path, reviewer: str, source_tag: str,
                ask: Optional[Callable] = None, say: Callable = print) -> list[dict]:
    """Walk the run's comments, then collect misses. Each mark is saved as soon as it is made."""
    ask = ask or input
    run, made = ctx["run"], []
    comments = [f for f in run["findings"] if f["section"] == "comment"]
    say(f"{len(comments)} comments in run {run['run_id']}. Keys: r right, w wrong, f false alarm, s skip, q go to misses.")
    try:
        for n, f in enumerate(comments, start=1):
            say(f"\n[{n}/{len(comments)}] {f['stable_id']}  {f['rule_id']}  {f['entity']}  sheets {f['cited_sheets'] or '-'}")
            say(f"  {f['text']}")
            key = ""
            while key not in ("r", "w", "f", "s", "q"):
                key = ask("  r/w/f/s/q: ").strip().lower()[:1]
            if key == "q":
                break
            if key == "s":
                continue
            opts = {}
            if key == "w":
                opts = {"correct": _ask_needed(ask, "  correct comment: "),
                        "ref": ask(f"  sheet or page [{f['cited_sheets']}]: ").strip(),
                        "must_mention": ask("  must mention, comma separated (optional): ")}
            elif key == "f":
                opts = {"note": ask("  why (optional): ")}
            mark = {"r": "right", "w": "wrong", "f": "false_alarm"}[key]
            made += commit(root, job_path, [finding_mark(ctx, job, f, mark, reviewer=reviewer, source_tag=source_tag, **opts)])
        say("\nMissed findings: anything the agent should have raised. Leave the tag blank to finish.")
        while True:
            tag = ask("  tag or point: ").strip()
            if not tag:
                break
            try:
                made += commit(root, job_path, [missed_mark(
                    ctx, job, tag=tag, ref=_ask_needed(ask, "  sheet or page: "),
                    correct=_ask_needed(ask, "  correct comment: "),
                    rule=ask("  rule R1 to R5 or L-0000 (optional): "),
                    standard=ask("  standard or spec clause (needed if no rule): "),
                    document=ask("  document drawings/points/sequence/other [other]: ") or "other",
                    reviewer=reviewer, source_tag=source_tag)])
            except SystemExit as exc:
                say(f"  not saved: {exc}")
    except EOFError:
        say("\nInput closed. Every mark made so far is saved.")
    return made


# ---- local HTML page -------------------------------------------------------------------------

PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<title>Mark run __RUN__</title>
<style>
body{font:14px/1.4 "Segoe UI",Arial,sans-serif;margin:20px auto;max-width:1000px;color:#222;padding:0 12px}
h1{font-size:18px}h2{font-size:15px;margin-top:26px}.meta{color:#555;font-size:12px}
.card{border:1px solid #bbb;border-radius:6px;padding:10px;margin:8px 0}.card.done{border-color:#2a7;background:#f6fbf8}
label{margin-right:14px}input[type=text],textarea,select{width:100%;box-sizing:border-box;margin:3px 0;padding:4px}
textarea{height:46px}.hide{display:none}button{padding:6px 12px;margin:4px 4px 4px 0}code{background:#eee;padding:2px 4px}
</style></head><body>
<h1>Mark run <span id="run"></span></h1>
<p class="meta">Job <span id="job"></span>. This page makes no network calls; nothing leaves this PC. Mark each comment,
add anything the agent missed, press Save marks, then import the saved file:<br><code id="cmd"></code></p>
<h2>Comments</h2><div id="comments"></div>
<h2>Not raised (conventions and unresolved)</h2><p class="meta">Mark one missed if it should have been a comment.</p>
<div id="others"></div>
<h2>Missed findings</h2><div id="missed"></div><button id="add">Add a missed finding</button>
<h2>Save</h2><button id="save">Save marks</button> <span id="count" class="meta"></span>
<script type="application/json" id="data">__DATA__</script>
<script>
const D=JSON.parse(document.getElementById('data').textContent);
function el(t,a,kids){const e=document.createElement(t);Object.assign(e,a||{});(kids||[]).forEach(k=>e.append(k));return e;}
function txt(ph){return el('input',{type:'text',placeholder:ph});}
document.getElementById('run').textContent=D.run_id;document.getElementById('job').textContent=D.job;
document.getElementById('cmd').textContent=D.import_cmd;
const cards=[],missed=[];
function card(f,choices){
  const c=el('div',{className:'card'});
  c.append(el('div',{className:'meta',textContent:f.stable_id+'  '+f.rule_id+'  '+f.entity+'  sheets '+(f.cited_sheets||'-')}));
  c.append(el('div',{textContent:f.text}));
  if(f.quote)c.append(el('div',{className:'meta',textContent:'Quote: '+f.quote}));
  const radios=el('div');
  choices.forEach(([v,l])=>radios.append(el('label',{},[el('input',{type:'radio',name:'m_'+f.stable_id,value:v}),' '+l])));
  const extra=el('div',{className:'hide'}),correct=el('textarea',{placeholder:'What the correct comment should say'});
  const ref=txt('Sheet or page reference');ref.value=f.cited_sheets||'';
  const mm=txt('Must mention, comma separated (optional)'),std=txt('Standard or spec clause (optional)');
  const note=txt('Note (optional)');extra.append(correct,ref,mm,std);
  function val(){const r=c.querySelector('input[type=radio]:checked');return r?r.value:'';}
  radios.addEventListener('change',()=>{const v=val();extra.classList.toggle('hide',!(v==='wrong'||v==='missed'));
    c.classList.toggle('done',!!v);counts();});
  c.append(radios,extra,note);
  c.get=()=>{const v=val();if(!v||v==='skip')return null;return {id:f.stable_id,as:v,correct:correct.value.trim(),
    ref:ref.value.trim(),must_mention:mm.value.trim(),standard:std.value.trim(),note:note.value.trim()};};
  return c;
}
D.findings.forEach(f=>{const isC=f.section==='comment';
  const c=card(f,isC?[['right','Right'],['wrong','Wrong'],['false_alarm','False alarm'],['skip','Skip']]
                    :[['missed','Should have been a comment'],['skip','Leave']]);
  cards.push(c);document.getElementById(isC?'comments':'others').append(c);});
document.getElementById('add').onclick=()=>{
  const c=el('div',{className:'card done'}),doc=el('select');
  ['other','drawings','points','sequence'].forEach(o=>doc.append(el('option',{value:o,textContent:'document: '+o})));
  const fs={tag:txt('Tag or point, e.g. AHU-01-SAT'),ref:txt('Sheet or page reference'),
    correct:el('textarea',{placeholder:'What the comment should say'}),rule:txt('Rule R1 to R5 or L-0000 (optional)'),
    standard:txt('Standard or spec clause (needed if no rule)'),document:doc,
    category:txt('Category, e.g. wrong point type (optional)'),excerpt:txt('Excerpt from the package (optional)')};
  const rm=el('button',{textContent:'Remove'});rm.onclick=()=>{c.remove();missed.splice(missed.indexOf(c),1);counts();};
  Object.values(fs).forEach(e=>c.append(e));c.append(rm);
  c.get=()=>{const o={missed:true};for(const k in fs)o[k]=fs[k].value.trim();return o.tag?o:null;};
  c.addEventListener('input',counts);missed.push(c);document.getElementById('missed').append(c);counts();};
function collect(){return cards.map(c=>c.get()).concat(missed.map(c=>c.get())).filter(Boolean);}
function counts(){document.getElementById('count').textContent=collect().length+' marks';}
document.getElementById('save').onclick=()=>{
  const blob=new Blob([JSON.stringify({run_id:D.run_id,job:D.job,marks:collect()},null,2)],{type:'application/json'});
  const a=el('a',{href:URL.createObjectURL(blob),download:'marks_'+D.run_id+'.json'});
  document.body.append(a);a.click();a.remove();};
counts();
</script></body></html>
"""


def write_page(ctx: dict, job: str) -> Path:
    """mark_page.html in the run folder (outside the repo), with the run's findings embedded."""
    run = ctx["run"]
    keep = ("stable_id", "finding_id", "section", "rule_id", "entity", "text", "cited_sheets", "quote")
    data = {"run_id": run["run_id"], "job": job, "findings": [{k: f.get(k, "") for k in keep} for f in run["findings"]],
            "import_cmd": f".venv\\Scripts\\python.exe -m improve mark --job {job} --run {ctx['run_dir']} "
                          f"--import marks_{run['run_id']}.json"}
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    page = PAGE.replace("__RUN__", run["run_id"]).replace("__DATA__", blob)
    path = Path(ctx["run_dir"]) / "mark_page.html"
    path.write_text(page, encoding="utf-8")
    return path


def from_import(ctx: dict, job: str, path: Path, reviewer: str, source_tag: str) -> list[tuple[dict, dict]]:
    """Every mark in a file saved by the page; all are checked before any is saved."""
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if data.get("run_id") != ctx["run"]["run_id"]:
        raise SystemExit(f"{Path(path).name} holds marks for run {data.get('run_id')}, not {ctx['run']['run_id']}. "
                         "Pick that run with --run.")
    pairs = []
    for n, m in enumerate(data.get("marks", []), start=1):
        try:
            if m.get("missed") is True:
                pairs.append(missed_mark(ctx, job, tag=m.get("tag", ""), correct=m.get("correct", ""),
                                         ref=m.get("ref", ""), rule=m.get("rule", ""), standard=m.get("standard", ""),
                                         document=m.get("document", "other"), category=m.get("category", ""),
                                         excerpt=m.get("excerpt", ""), must_mention=m.get("must_mention"),
                                         reviewer=reviewer, source_tag=source_tag))
            else:
                pairs.append(finding_mark(ctx, job, find(ctx["run"], m.get("id", "")), m.get("as", ""),
                                          reviewer=reviewer, source_tag=source_tag, correct=m.get("correct", ""),
                                          ref=m.get("ref", ""), must_mention=m.get("must_mention"),
                                          standard=m.get("standard", ""), note=m.get("note", "")))
        except SystemExit as exc:
            raise SystemExit(f"mark {n} in {Path(path).name}: {exc} Nothing was saved.")
    if not pairs:
        raise SystemExit(f"{Path(path).name} holds no marks.")
    return pairs
