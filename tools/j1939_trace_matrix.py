#!/usr/bin/env python3
"""Requirements traceability matrix for the J1939 HIL work.

Joins requirements/j1939_hil.yaml with three kinds of evidence:

* HIL measurements of the J1939 sequence (sequencer SQLite, final
  attempts), listed per requirement under ``measurements``;
* pytest records written by ``--req-report`` (hilstation/reqtrace.py) for
  the Python unit tests and the sequence steps (``@pytest.mark.req``);
* the firmware's Ztest suites (a twister.json, or the trimmed copy in
  results/j1939/ztest_j1939.json), listed under ``ztest``.

A HIL measurement is judged over every sequence run in the SQLite file
(tools/j1939_evaluate.sh runs the sequence several times): it passes only
if it was within its limit in all runs. Verdicts: PASS (all evidence the
method needs is present and passed), FAIL (any listed measurement, test or
suite failed, in any run), NOT TESTED (some evidence the method needs is
missing and nothing failed).

    tools/j1939_trace_matrix.py --db out/j1939_eval/j1939.sqlite \
        --req-report out/j1939_eval/req_unit.json --req-report out/j1939_eval/req_hil.json \
        --ztest results/j1939/ztest_j1939.json --out results/j1939
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import sqlite3
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def fmt(v) -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.4g}"
    return str(v)


def limit_text(m: dict) -> str:
    if m["expected"] is not None:
        return f"== {m['expected']}"
    u = f" {m['units']}" if m["units"] else ""
    if m["lo"] is not None and m["hi"] is not None:
        return f"{fmt(m['lo'])}..{fmt(m['hi'])}{u}"
    if m["hi"] is not None:
        return f"<= {fmt(m['hi'])}{u}"
    return f">= {fmt(m['lo'])}{u}"


def load_measurements(db: Path, run_id: str | None = None) -> tuple[dict, list]:
    """Final measurements by name, one entry per run (all runs, or one)."""
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    q = "select run_id, serial, result, fw_version, started_utc from runs "
    runs = [dict(r) for r in (con.execute(q + "where run_id=?", (run_id,)) if run_id
                              else con.execute(q + "order by started_utc"))]
    if not runs:
        raise SystemExit(f"no run {run_id or ''} in {db}")
    rows: dict[str, list] = {}
    for run in runs:
        for r in con.execute(
                "select step, name, value, text_value, lo, hi, expected, units, verdict, "
                "attempt from measurements where final=1 and run_id=? order by id",
                (run["run_id"],)):
            rows.setdefault(r["name"], []).append(dict(r))
    return rows, runs


def load_ztest(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    out = {}
    for ts in data.get("testsuites", []):
        if ts.get("platform", "").startswith("native_sim"):
            cases = Counter(tc.get("status", "?") for tc in ts.get("testcases", []))
            out[ts["name"]] = {"status": ts.get("status"), "passed": cases.get("passed", 0),
                               "total": sum(cases.values()),
                               "failed": [tc["identifier"] for tc in ts.get("testcases", [])
                                          if tc.get("status") not in ("passed", "skipped")]}
    return out


def evaluate(req: dict, meas: dict, records: list[dict], ztest: dict) -> dict:
    method = req.get("method", "hil")
    evidence, notes, tests = [], [], []
    failed = missing = False

    names = req.get("measurements") or []
    if names:
        parts = []
        for n in names:
            ms = meas.get(n)
            if not ms:
                missing = True
                parts.append(f"{n}: not measured")
                continue
            m = ms[0]
            ok = sum(x["verdict"] == "PASS" for x in ms)
            nums = [x["value"] for x in ms if x["value"] is not None]
            if nums:
                val = fmt(nums[0]) if len(nums) == 1 else f"{fmt(min(nums))}..{fmt(max(nums))}"
            else:
                texts = sorted({str(x["text_value"]) for x in ms})
                val = " / ".join(texts)
            runs = f"{ok}/{len(ms)} runs" if len(ms) > 1 else m["verdict"]
            parts.append(f"{n}={val} ({limit_text(m)}) {runs}")
            if ok != len(ms):
                failed = True
                bad = [x for x in ms if x["verdict"] != "PASS"]
                notes.append(f"{n} out of limit in {len(bad)} of {len(ms)} runs: "
                             + ", ".join(str(x["text_value"]) if x["value"] is None else fmt(x["value"])
                                         for x in bad))
            if m["step"] not in tests:
                tests.append(m["step"])
        evidence.append("HIL: " + "; ".join(parts))

    recs = [r for r in records if req["id"] in r["reqs"]]
    unit = [r for r in recs if not r["nodeid"].startswith("j1939_tests/")]
    if unit:
        c = Counter(r["outcome"] for r in unit)
        evidence.append(f"pytest: {c.get('passed', 0)}/{len(unit)} passed")
        tests += [r["nodeid"] for r in unit]
        for r in unit:
            if r["outcome"] == "failed":
                failed = True
                notes.append(f"{r['nodeid']}: {r['message'][:300]}")
            elif r["outcome"] == "skipped":
                missing = True
                notes.append(f"{r['nodeid']} skipped: {r['message'][:200]}")
    for r in recs:
        if r["nodeid"].startswith("j1939_tests/") and r["outcome"] == "failed":
            failed = True
            notes.append(f"{r['nodeid']}: {r['message'][:300]}")

    for suite in req.get("ztest") or []:
        z = ztest.get(suite)
        if z is None:
            missing = True
            evidence.append(f"ztest {suite}: no result")
            continue
        evidence.append(f"ztest {suite}: {z['passed']}/{z['total']} passed")
        tests.append(f"ztest {suite}")
        if z["failed"] or z["status"] != "passed":
            failed = True
            notes.append(f"ztest {suite} failed: {', '.join(z['failed'])}")

    needs_hil = method in ("hil", "both") and req.get("measurements")
    needs_unit = method in ("unit", "both")
    if needs_hil and not names:
        missing = True
    if needs_unit and not unit and not any(f"ztest {s}" in tests for s in req.get("ztest") or []):
        missing = True
        notes.append("no unit-test result")
    verdict = "FAIL" if failed else ("NOT TESTED" if missing or not evidence else "PASS")
    return {"id": req["id"], "category": req.get("category", ""),
            "requirement": " ".join(str(req["text"]).split()), "method": method,
            "tests": "; ".join(tests), "verdict": verdict, "evidence": " | ".join(evidence),
            "notes": " | ".join(notes), "rationale": req.get("rationale", "")}


def git_head() -> str:
    try:
        return subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
                                       text=True).strip()
    except Exception:  # pragma: no cover
        return "?"


def write(rows: list[dict], meta: dict, runs: list, out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    count = Counter(r["verdict"] for r in rows)
    cats: dict[str, Counter] = {}
    for r in rows:
        cats.setdefault(r["category"], Counter())[r["verdict"]] += 1
    head = (f"Generated {datetime.now().isoformat(timespec='seconds')} at commit {git_head()}. "
            f"Thresholds frozen on {meta.get('thresholds_frozen_on')}"
            + (f", amended on {meta['amended_on']} " if meta.get("amended_on") else " ")
            + f"(baseline {meta.get('baseline_commit')}). HIL evidence: {len(runs)} sequence "
            f"run(s), {sum(r['result'] == 'PASS' for r in runs)} passed "
            f"(firmware {runs[0]['fw_version']}; first run {runs[0]['run_id']}).")
    tested = count["PASS"] + count["FAIL"]
    total = (f"**{len(rows)} requirements, {tested} verified ({count['PASS']} PASS, "
             f"{count['FAIL']} FAIL), {count['NOT TESTED']} NOT TESTED.**")

    cols = ["id", "category", "requirement", "method", "tests", "verdict", "evidence", "notes"]
    with open(out / "traceability_matrix.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(cols + ["thresholds_frozen_on", "baseline_commit"])
        for r in rows:
            w.writerow([r[c] for c in cols] + [meta.get("thresholds_frozen_on"),
                                               meta.get("baseline_commit")])

    def cell(s: str) -> str:
        return s.replace("|", "\\|")
    md = ["# J1939 requirements traceability matrix", "", head, "", total, "",
          "| Category | Requirements | PASS | FAIL | NOT TESTED |", "|---|---|---|---|---|"]
    for c, n in cats.items():
        md.append(f"| {c} | {sum(n.values())} | {n['PASS']} | {n['FAIL']} | {n['NOT TESTED']} |")
    md += ["", "| ID | Requirement | Method | Tests | Verdict | Evidence | Notes |",
           "|---|---|---|---|---|---|---|"]
    for r in rows:
        md.append(f"| {r['id']} | {cell(r['requirement'])} | {r['method']} | {cell(r['tests'])} "
                  f"| **{r['verdict']}** | {cell(r['evidence'])} | {cell(r['notes'])} |")
    (out / "traceability_matrix.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    color = {"PASS": "#d4edda", "FAIL": "#f8d7da", "NOT TESTED": "#fff3cd"}
    trs = "".join(
        f"<tr><td>{html.escape(r['id'])}</td><td>{html.escape(r['requirement'])}</td>"
        f"<td>{r['method']}</td><td>{html.escape(r['tests'])}</td>"
        f"<td style='background:{color[r['verdict']]}'><b>{r['verdict']}</b></td>"
        f"<td>{html.escape(r['evidence'])}</td><td>{html.escape(r['notes'])}</td></tr>"
        for r in rows)
    page = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>J1939 traceability matrix</title>
<style>body{{font-family:sans-serif;margin:1.5em}}table{{border-collapse:collapse;font-size:13px}}
td,th{{border:1px solid #bbb;padding:4px;vertical-align:top}}th{{background:#eee}}</style></head>
<body><h1>J1939 requirements traceability matrix</h1><p>{html.escape(head)}</p>
<p><b>{len(rows)} requirements, {tested} verified ({count['PASS']} PASS, {count['FAIL']} FAIL),
{count['NOT TESTED']} NOT TESTED.</b></p>
<table><tr><th>ID</th><th>Requirement</th><th>Method</th><th>Tests</th><th>Verdict</th>
<th>Evidence</th><th>Notes</th></tr>{trs}</table></body></html>
"""
    (out / "traceability_matrix.html").write_text(page, encoding="utf-8")
    return {"requirements": len(rows), "PASS": count["PASS"], "FAIL": count["FAIL"],
            "NOT TESTED": count["NOT TESTED"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--requirements", default=str(ROOT / "requirements" / "j1939_hil.yaml"))
    ap.add_argument("--db", required=True, help="sequencer SQLite of the J1939 sequence")
    ap.add_argument("--run-id", help="judge one run only (default: all runs in --db)")
    ap.add_argument("--req-report", action="append", default=[], help="reqtrace JSON (repeat)")
    ap.add_argument("--ztest", help="twister.json with the firmware's Ztest suites")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)

    doc = yaml.safe_load(Path(a.requirements).read_text(encoding="utf-8"))
    meas, runs = load_measurements(Path(a.db), a.run_id)
    records = []
    for p in a.req_report:
        records += json.loads(Path(p).read_text(encoding="utf-8"))["records"]
    ztest = load_ztest(Path(a.ztest)) if a.ztest else {}
    rows = [evaluate(r, meas, records, ztest) for r in doc["requirements"]]
    summary = write(rows, doc.get("meta", {}), runs, Path(a.out))
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
