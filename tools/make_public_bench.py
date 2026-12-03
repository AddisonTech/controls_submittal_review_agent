"""Build the public benchmark: 12 synthetic controls submittals with planted errors and an answer key.

Everything here is written for this project from public formats (see benchmarks/public/SOURCES.md).
No real site, client, company or person is named anywhere. Deterministic: the same code writes the
same files (the points workbooks differ only in their zip timestamps, so --check compares their cells).

Each submittal folder holds both review inputs for one system:
  drawings.pdf, points.xlsx, sequence.txt        the v1 drawing review (python submittal_review.py)
  spec.txt, submittal_sequence.txt,               the v2 specification compliance review (python spec_review.py)
  submittal_points.csv, drawing_list.csv

The answer key (benchmarks/public/answer_key.json) is kept outside the submittal folders, so the
agent never reads it. Ten submittals carry 3 to 5 planted errors each; two are fully clean. Every
submittal also carries clean look-alikes that a good reviewer must not flag.

Error categories:
  tag_mismatch            a tag spelled differently between two documents
  io_count_mismatch       the drawings and the points list disagree on a panel's IO points
  spare_io_low            a panel left with less than 15 percent spare IO of one type
  index_mismatch          the drawing index and the sheets in the set disagree
  sequence_point_missing  a sequence step names a point that is on no drawing and in no points list
  interlock_missing       a specified interlock left out of, or weakened in, the submittal sequence
  sensor_count_wrong      fewer sensors than the specification requires

  .venv\\Scripts\\python.exe tools\\make_public_bench.py           build and freeze
  .venv\\Scripts\\python.exe tools\\make_public_bench.py --check   confirm the files on disk match, and that every
                                                                  code finding is a planted error or a known look-alike
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import sys
import tempfile
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))

import bench_templates as B  # noqa: E402
import make_v2_sets as V2  # noqa: E402
from make_fixtures import write_pdf, write_points  # noqa: E402

GENERATOR_VERSION = "1.0.0"
BENCH = ROOT / "benchmarks" / "public"
SUBMITTALS_DIR = BENCH / "submittals"
ANSWER_KEY = BENCH / "answer_key.json"
MANIFEST = BENCH / "manifest.json"
V1_FILES = ("drawings.pdf", "points.xlsx", "sequence.txt")
V2_FILES = ("spec.txt", "submittal_sequence.txt", "submittal_points.csv", "drawing_list.csv")
HEADERS = ["tag", "controller", "terminal", "point_type", "description"]
V1_TYPE = {"BI": "DI", "BO": "DO"}
OTHER_TYPE = {"AI": "DI", "AO": "DO", "DI": "AI", "DO": "AO"}
CATEGORIES = {
    "tag_mismatch": "a tag spelled differently between two documents",
    "io_count_mismatch": "the drawings and the points list disagree on a panel's IO points",
    "spare_io_low": "a panel left with less than 15 percent spare IO of one type",
    "index_mismatch": "the drawing index and the sheets in the set disagree",
    "sequence_point_missing": "a sequence step names a point that is on no drawing and in no points list",
    "interlock_missing": "a specified interlock left out of, or weakened in, the submittal sequence",
    "sensor_count_wrong": "fewer sensors than the specification requires",
}
PLANT_CATEGORY = {"tag": "tag_mismatch", "io_missing": "io_count_mismatch", "io_type": "io_count_mismatch",
                  "spare": "spare_io_low", "index": "index_mismatch", "seq_scope": "sequence_point_missing",
                  "seq_noscope": "sequence_point_missing", "v2_interlock": "interlock_missing",
                  "v2_tag": "tag_mismatch", "v2_sensor_missing": "sensor_count_wrong",
                  "v2_sensor_prose": "sensor_count_wrong"}
V2_KIND = {"v2_interlock": "interlock", "v2_tag": "tag", "v2_sensor_missing": "missing", "v2_sensor_prose": "contra"}

# id, template, instance, variant, units style, look-alikes, typical sheet, planted errors (kind, target, mode)
#   units style and look-alikes are the v2 ones (make_v2_sets.py); v1 look-alikes are in every submittal:
#   a network point read over the BAS, an ALIAS line, a trunk cable drawn in metres on one sheet and feet on
#   another, one panel IO type with exactly 15 percent spare, and (typical sheet) a nominal cable length
SUBMITTALS = [
    ("PB01", "vav_cool", 1, 0, "ip", ("local", "extra"), True,
     [("tag", "VAV-1-FLOW", ""), ("spare", "AI", ""), ("v2_interlock", "3.2.3", ""), ("v2_sensor_missing", "VAV-1-ZT3", "")]),
    ("PB02", "pfp", 2, 0, "si", ("di", "alarm_words"), False,
     [("index", "IO", "title"), ("seq_scope", "", ""), ("v2_tag", "PFP-2-FAN-S", ""), ("v2_interlock", "3.3.2", "")]),
    ("PB03", "sfp", 3, 0, "dual", ("extra", "local"), True,
     [("io_missing", "SFP-3-HWV", ""), ("tag", "SFP-3-ZT2", ""), ("spare", "DO", ""), ("v2_sensor_prose", "3.1.2", ""),
      ("v2_interlock", "3.2.2", "")]),
    ("PB04", "ddv", 4, 0, "ip", ("deg", "alarm_words", "local"), False,
     [("index", "M", "missing_from_set"), ("io_type", "DDV-4-HDMP", ""), ("v2_interlock", "3.2.4", ""),
      ("v2_tag", "DDV-4-CFLOW", "")]),
    ("PB05", "doas", 5, 0, "si", ("di", "extra"), True,
     [("seq_noscope", "", ""), ("spare", "DI", ""), ("index", "P", "missing_from_index"),
      ("v2_sensor_missing", "DOAS-5-OAT2", ""), ("v2_interlock", "3.1.1", "")]),
    ("PB06", "cwp", 6, 0, "dual", ("local", "alarm_words", "extra"), True, []),
    ("PB07", "vav_cool", 7, 1, "si", ("alarm_words", "local"), False,
     [("io_missing", "VAV-7-CO2", ""), ("v2_interlock", "3.2.3", ""), ("v2_sensor_prose", "3.1.2", "")]),
    ("PB08", "pfp", 8, 1, "ip", ("deg", "extra"), True,
     [("spare", "AO", ""), ("tag", "PFP-8-HWV", ""), ("v2_interlock", "3.3.2", ""), ("v2_tag", "PFP-8-DAT", "")]),
    ("PB09", "sfp", 9, 1, "si", ("di", "local"), False,
     [("index", "W", "title"), ("seq_scope", "", ""), ("v2_sensor_missing", "SFP-9-ZT3", ""), ("v2_interlock", "3.3.2", "")]),
    ("PB10", "ddv", 10, 1, "dual", ("extra", "alarm_words"), True,
     [("tag", "DDV-10-HFLOW", ""), ("io_type", "DDV-10-CDMP", ""), ("v2_interlock", "3.2.4", ""),
      ("v2_sensor_prose", "3.3.1", "")]),
    ("PB11", "doas", 11, 1, "ip", ("deg", "di", "local"), False,
     [("index", "P", "missing_from_index"), ("spare", "DO", ""), ("v2_tag", "DOAS-11-SF-S", ""),
      ("v2_interlock", "3.4.1", ""), ("seq_noscope", "", "")]),
    ("PB12", "cwp", 12, 1, "ip", ("di", "extra", "local"), False, []),
]


def folder_name(sid: str, template: str) -> str:
    return f"{sid}_{template}"


# ---------------------------------------------------------------------------
# v1 drawing set, points list and sequence
# ---------------------------------------------------------------------------
def near_miss(tag: str) -> str:
    """A plausible mistyped tag: swap the last two letters of the last part, or add a digit."""
    return V2.near_miss(tag)


def build_v1(sid: str, system, v1: B.V1Info, typical: bool, plants: list) -> tuple[dict, list[dict], list[dict]]:
    """The v1 files as data, the v1 errors and the v1 look-alikes."""
    eq = system.eq
    panels = list(dict.fromkeys(pt.ddc for pt in system.points))
    term, count = {}, {}
    for pt in system.points:
        t = V1_TYPE.get(pt.io, pt.io)
        count[(pt.ddc, t)] = count.get((pt.ddc, t), 0) + 1
        term[pt.name] = (pt.ddc, t, f"{t}-{count[(pt.ddc, t)]:02d}")
    pnum = {pn: k for k, pn in enumerate(panels, start=1)}
    errors, looks = [], []
    plant = {k: (t, m) for k, t, m in plants}

    # index and sheets
    index = [("G-001", "Drawing Index"), ("G-002", "Network Riser"), ("G-003", "Legend and General Notes"),
             ("G-004", "Point Scope Schedule")]
    for pn, k in pnum.items():
        index += [(f"M-1{k:02d}", f"{system.title} Control Schematic" if len(panels) == 1 else f"Control Schematic, Panel {pn}"),
                  (f"P-1{k:02d}", f"Panel {pn} Layout"), (f"IO-1{k:02d}", f"Panel {pn} IO"), (f"W-1{k:02d}", f"Panel {pn} Wiring")]
    if typical:
        index.append(("T-201", "Typical Field Wiring"))
    titles = dict(index)
    index_titles = dict(index)
    sheets_in_set = [num for num, _ in index]
    index_lines = [num for num, _ in index]
    if "index" in plant:
        prefix, mode = plant["index"]
        target = f"{prefix}-101"
        if mode == "title":
            index_titles[target] = {"IO": f"Panel {panels[0]} I/O", "W": f"Panel {panels[0]} Field Wiring"}[prefix]
            fid, desc = f"R4:{target}:TITLE_MISMATCH", (f"the index calls {target} '{index_titles[target]}' but the sheet "
                                                         f"is titled '{titles[target]}'")
        elif mode == "missing_from_set":
            sheets_in_set.remove(target)
            fid, desc = f"R4:{target}:MISSING_FROM_SET", f"the index lists {target} but the set has no such sheet"
        else:
            index_lines.remove(target)
            fid, desc = f"R4:{target}:MISSING_FROM_INDEX", f"sheet {target} is in the set but not in the drawing index"
        errors.append({"plant": "index", "anchors": [fid], "description": desc})

    # sequence lines and SCOPE declarations
    seq = list(v1.seq)
    ghost_scope = False
    if "seq_scope" in plant or "seq_noscope" in plant:
        seq.append(v1.ghost_line)
        ghost_scope = "seq_scope" in plant
        if ghost_scope:
            ids = [f"R1:{v1.ghost_tag}:MISSING_FROM_DRAWINGS", f"R1:{v1.ghost_tag}:MISSING_FROM_POINTS"]
            desc = (f"the sequence step '{v1.ghost_line[5:]}' names {v1.ghost_tag}; the scope schedule requires it on "
                    "the drawings and the points list, and neither has it")
        else:
            ids = [f"R1:{v1.ghost_tag}:NO_SCOPE"]
            desc = (f"the sequence step '{v1.ghost_line[5:]}' names {v1.ghost_tag}, which is on no drawing, in no points "
                    "list and in no scope schedule")
        errors.append({"plant": "seq_scope" if ghost_scope else "seq_noscope", "anchors": ids, "description": desc})
    seq.append(v1.network)
    in_seq = {t for line in seq for t in sr_tags(line)}
    scope = []
    for pt in system.points:
        docs = "DRAWINGS,POINTS,SEQUENCE" if pt.name in in_seq else "DRAWINGS,POINTS"
        scope.append(f"SCOPE: {pt.name} | DOCS={docs}")
    if ghost_scope:
        scope.append(f"SCOPE: {v1.ghost_tag} | DOCS=DRAWINGS,POINTS,SEQUENCE")
    net_tag = next(t for t in sr_tags(v1.network))
    looks.append({"part": "v1", "anchor": ["v1", f"R1:{net_tag}:NO_SCOPE", ""], "expected": "unresolved",
                  "description": f"{net_tag} is read from the BAS network, so it has no hardwired point and no scope line"})

    # capacity, reserved and the spare look-alike
    used = {(pn, t): count.get((pn, t), 0) for pn in panels for t in ("AI", "AO", "DI", "DO")}
    cap = {key: max(4, math.ceil(n / 0.7 / 2) * 2) for key, n in used.items()}
    reserved = {key: 0 for key in used}
    spare_type = plant.get("spare", (None, ""))[0]
    exact = next(((panels[0], t) for t in ("DI", "AO", "DO", "AI") if t != spare_type and used[(panels[0], t)]), None)
    if exact:
        cap[exact] = 20
        reserved[exact] = 17 - used[exact]
        looks.append({"part": "v1", "anchor": None, "expected": "no finding",
                      "description": f"panel {exact[0]} {exact[1]}: capacity 20, {used[exact]} used, {reserved[exact]} reserved, "
                                     "exactly 15 percent spare, which meets the 15 percent minimum"})
    if spare_type:
        key = (panels[0], spare_type)
        keep = int(cap[key] * 0.1)
        reserved[key] = cap[key] - used[key] - keep
        spare = 100 * keep / cap[key]
        errors.append({"plant": "spare", "anchors": [f"R3:{panels[0]}:{spare_type}"],
                       "description": f"panel {panels[0]} {spare_type}: capacity {cap[key]}, {used[key]} used, "
                                      f"{reserved[key]} reserved, {spare:.0f} percent spare, under 15 percent"})

    # pages
    trunk = {pn: 220 + 35 * k + 5 * (len(sid) % 3) for pn, k in pnum.items()}
    field = {pn: 45 + 10 * k for pn, k in pnum.items()}
    alias_tag, alias_target = v1.alias
    lines: dict[str, list[str]] = {
        "G-001": [f"INDEX: {num} | {index_titles[num]}" for num in index_lines]
                 + ["NOTE: SEE G-004 FOR THE DOCUMENTS EACH POINT MUST APPEAR IN."],
        "G-002": ["NOTE: BACNET MS/TP TRUNK FROM THE BAS ROUTER TO EACH PANEL."]
                 + [f"CABLE: CBL-{k:03d} | LENGTH_FT: {trunk[pn]}" for pn, k in pnum.items()]
                 + [f"REF: W-1{k:02d}" for k in pnum.values()],
        "G-003": [f"NOTE: TAG FORMAT IS {eq}-POINT.", "NOTE: CABLE LENGTHS IN FEET UNLESS NOTED.",
                  "NOTE: NETWORK POINTS ARE READ OVER BACNET AND ARE NOT SHOWN ON IO SHEETS.",
                  f"ALIAS: {alias_tag} = {alias_target}"],
        "G-004": scope,
    }
    looks.append({"part": "v1", "anchor": None, "expected": "no finding",
                  "description": f"the points list names {alias_target} as {alias_tag}, which the legend declares as an ALIAS"})
    first = panels[0]
    looks.append({"part": "v1", "anchor": None, "expected": "no finding",
                  "description": f"trunk cable CBL-001 is {trunk[first]} ft on G-002 and {trunk[first] / 3.28084:.1f} m on "
                                 "W-101, the same length in two units"})
    for pn, k in pnum.items():
        lines[f"M-1{k:02d}"] = [f"NOTE: {system.title.upper()} CONTROLLED BY PANEL {pn}.", f"REF: IO-1{k:02d}"] + (
            ["REF: T-201"] if typical else [])
        lines[f"P-1{k:02d}"] = [f"BOM: DDC CONTROLLER {pn} | QTY: 1", "BOM: 24VAC TRANSFORMER | QTY: 1",
                                f"CAPACITY: {pn} | " + " | ".join(f"{t}={cap[(pn, t)]}" for t in ("AI", "AO", "DI", "DO")),
                                f"RESERVED: {pn} | " + " | ".join(f"{t}={reserved[(pn, t)]}" for t in ("AI", "AO", "DI", "DO"))]
        lines[f"IO-1{k:02d}"] = [f"TAG: {pt.name} | PANEL: {pn} | TYPE: {term[pt.name][1]} | TERM: {term[pt.name][2]}"
                                 for pt in system.points if pt.ddc == pn] + [f"REF: W-1{k:02d}"]
        trunk_line = (f"CABLE: CBL-{k:03d} | LENGTH_M: {trunk[pn] / 3.28084:.1f}" if k == 1 else
                      f"CABLE: CBL-{k:03d} | LENGTH_FT: {trunk[pn]}")
        lines[f"W-1{k:02d}"] = [trunk_line, f"CABLE: CBL-1{k:02d} | LENGTH_FT: {field[pn]}"]
    if typical:
        lines["T-201"] = ["TYPICAL: APPLIES_TO=" + ",".join(panels),
                          "NOTE: CABLE LENGTHS ON THIS TYPICAL ARE NOMINAL. FIELD LENGTHS PER PANEL WIRING SHEET.",
                          f"CABLE: CBL-101 | LENGTH_FT: {round(field[first] * 0.7)}"]
        looks.append({"part": "v1", "anchor": ["v1", "R5:CBL-101", ""], "expected": "drafting_convention",
                      "description": "T-201 shows CBL-101 at a nominal length; its note says field lengths are on the panel "
                                     "wiring sheet"})

    # points list
    rows = []
    for pt in system.points:
        pn, t, tm = term[pt.name]
        rows.append([alias_tag if pt.name == alias_target else pt.name, pn, tm, t, pt.desc])
    for kind, target, _ in plants:
        if kind not in ("tag", "io_missing", "io_type"):
            continue
        i = next(j for j, r in enumerate(rows) if r[0] == target)
        pn, t, tm = term[target]
        if kind == "tag":
            bad = near_miss(target)
            rows[i][0] = bad
            errors.append({"plant": "tag", "anchors": [f"R1:{target}:MISSING_FROM_POINTS", f"R1:{bad}:NO_SCOPE"],
                           "description": f"the points list spells {target} as {bad} (panel {pn} {tm})"})
        elif kind == "io_missing":
            del rows[i]
            errors.append({"plant": "io_missing", "anchors": [f"R2:{pn}:{tm}:MISSING_IN_POINTS", f"R1:{target}:MISSING_FROM_POINTS"],
                           "description": f"the drawings show {count[(pn, t)]} {t} points on panel {pn}; the points list has "
                                          f"{count[(pn, t)] - 1} ({target} at {tm} is missing)"})
        else:
            rows[i][3] = OTHER_TYPE[t]
            errors.append({"plant": "io_type", "anchors": [f"R2:{pn}:{tm}:TYPE_MISMATCH"],
                           "description": f"{target} at panel {pn} {tm} is {t} on the drawings and {OTHER_TYPE[t]} on the "
                                          f"points list, so the {t} and {OTHER_TYPE[t]} counts disagree"})

    pages = [(num, titles[num], lines[num]) for num in sheets_in_set]
    return {"pages": pages, "rows": rows, "sequence": "\n".join(seq) + "\n"}, errors, looks


def sr_tags(line: str) -> list[str]:
    import submittal_review as sr
    return sr.TAG_IN_TEXT.findall(line)


# ---------------------------------------------------------------------------
# v2 specification package
# ---------------------------------------------------------------------------
def build_v2(sid: str, system, p: dict, style: str, looks: tuple, plants: list, twin: str) -> tuple[dict, list[dict]]:
    v2_plants = [(V2_KIND[k], t, "points" if k == "v2_tag" else "", k) for k, t, _ in plants if k in V2_KIND]
    out = V2._render_twin(sid, system, p, style, set(looks), [(k, t, m) for k, t, m, _ in v2_plants], twin)
    labels = json.loads(out.pop("labels.json"))["errors"]
    errors = []
    for lab in labels:
        targets = {a[1] for a in lab["anchors"]}
        kind = next(orig for k, t, _, orig in v2_plants if t in targets)
        errors.append({"plant": kind, "kind": lab["kind"], "anchors": lab["anchors"], "description": lab["description"]})
    return out, errors


# ---------------------------------------------------------------------------
# One submittal
# ---------------------------------------------------------------------------
def build_submittal(entry: tuple, seeded: bool = True) -> tuple[dict, dict]:
    sid, key, n, v, style, looks, typical, plants = entry
    plants = plants if seeded else []
    system, p, v1 = B.TEMPLATES[key](n, v)
    v1_data, v1_errors, v1_looks = build_v1(sid, deepcopy(system), v1, typical, plants)
    v2_files, v2_errors = build_v2(sid, deepcopy(system), p, style, looks, plants, "seeded" if plants else "clean")
    errors = []
    for e in v1_errors:
        errors.append({"category": PLANT_CATEGORY[e["plant"]], "part": "v1", "kind": "present",
                       "anchors": [["v1", fid, ""] for fid in e["anchors"]], "description": e["description"]})
    for e in v2_errors:
        errors.append({"category": PLANT_CATEGORY[e["plant"]], "part": "v2", "kind": e["kind"], "anchors": e["anchors"],
                       "description": e["description"]})
    for j, e in enumerate(errors, start=1):
        e["error_id"] = f"{sid}-E{j}"
    entry_key = {"submittal": folder_name(sid, key), "system": system.title, "template": key, "units_style": style,
                 "v2_lookalikes": sorted(looks), "typical_sheet": typical, "clean": not plants,
                 "errors": [{k: e[k] for k in ("error_id", "category", "part", "kind", "anchors", "description")} for e in errors],
                 "clean_items": v1_looks}
    return {"v1": v1_data, "v2": v2_files}, entry_key


def write_submittal(folder: Path, files: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    write_pdf(folder / "drawings.pdf", files["v1"]["pages"])
    write_points(folder / "points.xlsx", files["v1"]["rows"], HEADERS)
    (folder / "sequence.txt").write_text(files["v1"]["sequence"], encoding="utf-8", newline="\n")
    for name in V2_FILES:
        (folder / name).write_text(files["v2"][name], encoding="utf-8", newline="\n")


# ---------------------------------------------------------------------------
# Code-only check: every rule finding is a planted error or a known look-alike
# ---------------------------------------------------------------------------
def v1_findings(folder: Path) -> list[str]:
    import submittal_review as sr
    state = {"submittal_folder_path": str(folder), "review_config": sr.ReviewConfig()}
    with redirect_stdout(StringIO()):
        for node in (sr.n1_ingest, sr.n2_validate, sr.n3_extract, sr.n4_cross_reference, sr.n5_rule_checks):
            state.update(node(state))
    return [f.finding_id for f in state["suspected_findings"]]


def v2_candidates(folder: Path) -> list[list]:
    import spec_review as srv
    return [c.anchor for c in srv.table_rules(srv.parse_package(folder))]


def lookalike_candidates(entry: tuple, tmp: Path) -> tuple[list[str], list[list]]:
    """The code findings of the same submittal with nothing planted: every one is a look-alike."""
    files, _ = build_submittal(entry, seeded=False)
    folder = tmp / f"{entry[0]}_clean"
    write_submittal(folder, files)
    return v1_findings(folder), v2_candidates(folder)


def check_consistency(entry: tuple, folder: Path, key_entry: dict, tmp: Path) -> list[str]:
    problems = []
    clean_v1, clean_v2 = lookalike_candidates(entry, tmp)
    expected_v1 = {a[1] for c in key_entry["clean_items"] if c["anchor"] for a in [c["anchor"]]}
    if set(clean_v1) != expected_v1:
        problems.append(f"{folder.name}: clean v1 findings {sorted(clean_v1)} differ from the recorded look-alikes "
                        f"{sorted(expected_v1)}")
    planted_v1 = {a[1] for e in key_entry["errors"] if e["part"] == "v1" for a in e["anchors"]}
    planted_v2 = [a for e in key_entry["errors"] if e["part"] == "v2" for a in e["anchors"]]
    got_v1, got_v2 = v1_findings(folder), v2_candidates(folder)
    for fid in got_v1:
        if fid not in planted_v1 and fid not in expected_v1:
            problems.append(f"{folder.name}: v1 finding {fid} is neither planted nor a look-alike")
    for anchor in got_v2:
        if anchor not in planted_v2 and anchor not in clean_v2:
            problems.append(f"{folder.name}: v2 table difference {anchor} is neither planted nor a look-alike")
    for e in key_entry["errors"]:
        if e["part"] == "v1" and not any(a[1] in got_v1 for a in e["anchors"]):
            problems.append(f"{folder.name}: planted {e['error_id']} ({e['category']}) gives no v1 finding")
        table = [a for a in e["anchors"] if a[0] in ("points", "spec_points", "drawing")]
        if e["part"] == "v2" and table and not any(a in got_v2 for a in table):
            problems.append(f"{folder.name}: planted {e['error_id']} ({e['category']}) gives no table difference")
    key_entry["clean_items"] = key_entry["clean_items"] + [
        {"part": "v2", "anchor": a, "expected": "not_an_error", "description": "table difference that is a correct "
         "look-alike (units in another system, DI or DO for BI or BO, reworded alarm, or a local device with no BAS point)"}
        for a in clean_v2 if a not in planted_v2]
    return problems


# ---------------------------------------------------------------------------
# Build, freeze, check
# ---------------------------------------------------------------------------
def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_all(out: Path) -> tuple[dict, list[str]]:
    key = {"benchmark": "public", "generator": "tools/make_public_bench.py", "generator_version": GENERATOR_VERSION,
           "categories": CATEGORIES, "submittals": {}}
    problems = []
    with tempfile.TemporaryDirectory() as tmp:
        for entry in SUBMITTALS:
            files, key_entry = build_submittal(entry)
            folder = out / key_entry["submittal"]
            write_submittal(folder, files)
            problems += check_consistency(entry, folder, key_entry, Path(tmp))
            key["submittals"][key_entry["submittal"]] = key_entry
    errs = [e for s in key["submittals"].values() for e in s["errors"]]
    key["totals"] = {"submittals": len(SUBMITTALS), "clean_submittals": sum(1 for s in SUBMITTALS if not s[7]),
                     "planted_errors": len(errs),
                     "per_category": {c: sum(e["category"] == c for e in errs) for c in CATEGORIES},
                     "clean_items": sum(len(s["clean_items"]) for s in key["submittals"].values())}
    return key, problems


def manifest(folder: Path) -> dict:
    subs = {}
    for sub in sorted(p for p in folder.iterdir() if p.is_dir()):
        subs[sub.name] = {"files": {f.name: sha(f) for f in sorted(sub.iterdir()) if f.is_file()}}
    return {"benchmark": "public", "generator_version": GENERATOR_VERSION,
            "answer_key_sha256": sha(ANSWER_KEY) if ANSWER_KEY.is_file() else None, "submittals": subs}


def xlsx_rows(path: Path) -> list[list]:
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    rows = [list(r) for r in wb["Points"].iter_rows(values_only=True)]
    wb.close()
    return rows


def check() -> list[str]:
    problems = []
    with tempfile.TemporaryDirectory() as tmp:
        fresh = Path(tmp) / "fresh"
        key, problems = build_all(fresh)
        on_disk = json.loads(ANSWER_KEY.read_text(encoding="utf-8")) if ANSWER_KEY.is_file() else None
        if on_disk != key:
            problems.append("answer_key.json does not match the generator")
        for entry in SUBMITTALS:
            name = folder_name(entry[0], entry[1])
            for f in V1_FILES + V2_FILES:
                a, b = SUBMITTALS_DIR / name / f, fresh / name / f
                if not a.is_file():
                    problems.append(f"{name}/{f} is missing")
                elif f == "points.xlsx":
                    if xlsx_rows(a) != xlsx_rows(b):
                        problems.append(f"{name}/{f} cells differ from the generator")
                elif a.read_bytes() != b.read_bytes():
                    problems.append(f"{name}/{f} differs from the generator")
    man = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.is_file() else {}
    if man != manifest(SUBMITTALS_DIR):
        problems.append("manifest.json does not match the files on disk")
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build or check the public benchmark")
    ap.add_argument("--check", action="store_true", help="confirm the files on disk match the generator")
    args = ap.parse_args(argv)
    if args.check:
        problems = check()
        for p in problems:
            print(f"[check] {p}")
        print("CHECK PASS" if not problems else f"CHECK FAIL: {len(problems)} problem(s)")
        return 0 if not problems else 1
    if SUBMITTALS_DIR.exists():
        shutil.rmtree(SUBMITTALS_DIR)
    key, problems = build_all(SUBMITTALS_DIR)
    if problems:
        for p in problems:
            print(f"[build] {p}")
        print("BUILD FAIL: the answer key and the code findings disagree; nothing frozen")
        return 1
    ANSWER_KEY.write_text(json.dumps(key, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    MANIFEST.write_text(json.dumps(manifest(SUBMITTALS_DIR), indent=2) + "\n", encoding="utf-8", newline="\n")
    t = key["totals"]
    print(f"Wrote {t['submittals']} submittals ({t['clean_submittals']} clean), {t['planted_errors']} planted errors, "
          f"{t['clean_items']} clean look-alikes to {BENCH}")
    print("Per category: " + ", ".join(f"{c} {n}" for c, n in t["per_category"].items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
