"""FMEA worksheet generator.

Reads failure modes from YAML, computes the risk priority number
RPN = S x O x D (1..10 scales, classic AIAG FMEA 4th edition), links every
mode to the end-of-line measurements that detect it (checked against the
limits file), and writes CSV and HTML worksheets sorted by RPN.

The AIAG-VDA FMEA handbook (2019) replaces RPN ranking with an Action
Priority (AP) table; that table is not reproduced here. RPN is reported
together with S, O, D so high-severity modes are visible even with a
moderate RPN, and any mode with S >= 9 is flagged regardless of RPN.
"""

from __future__ import annotations

import csv
import html
from dataclasses import dataclass, field
from pathlib import Path

import yaml

SCALE = range(1, 11)


@dataclass
class FailureMode:
    id: str
    item: str
    function: str
    mode: str
    effect: str
    cause: str
    severity: int
    occurrence: int
    detection: int
    prevention: str = ""
    detection_control: str = ""
    detected_by: list[str] = field(default_factory=list)
    action: str = ""
    evidence: str = ""

    def __post_init__(self) -> None:
        for name in ("severity", "occurrence", "detection"):
            v = getattr(self, name)
            if not isinstance(v, int) or v not in SCALE:
                raise ValueError(f"{self.id}: {name} must be an integer 1..10, got {v!r}")

    @property
    def rpn(self) -> int:
        return self.severity * self.occurrence * self.detection

    @property
    def high_severity(self) -> bool:
        return self.severity >= 9


def load_fmea(path: str | Path) -> tuple[dict, list[FailureMode]]:
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    meta = {k: v for k, v in data.items() if k != "failure_modes"}
    modes = [FailureMode(**fm) for fm in data["failure_modes"]]
    ids = [m.id for m in modes]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise ValueError(f"duplicate failure-mode ids: {sorted(dup)}")
    return meta, modes


def check_links(modes: list[FailureMode], measurement_names) -> list[str]:
    """Return problems: detected_by entries that are not EOL measurements."""
    known = set(measurement_names)
    problems = []
    for m in modes:
        for name in m.detected_by:
            if name not in known:
                problems.append(f"{m.id}: '{name}' is not a measurement in the limits file")
    return problems


def coverage(modes: list[FailureMode]) -> dict:
    covered = [m for m in modes if m.detected_by]
    return {
        "n_modes": len(modes),
        "n_covered_by_eol": len(covered),
        "uncovered": [m.id for m in modes if not m.detected_by],
    }


COLUMNS = ["id", "item", "function", "mode", "effect", "cause", "prevention",
           "detection_control", "detected_by", "evidence", "severity", "occurrence", "detection",
           "rpn", "action"]


def rows(modes: list[FailureMode]) -> list[dict]:
    out = []
    for m in sorted(modes, key=lambda m: (-m.rpn, -m.severity, m.id)):
        out.append({
            "id": m.id, "item": m.item, "function": m.function, "mode": m.mode,
            "effect": m.effect, "cause": m.cause, "prevention": m.prevention,
            "detection_control": m.detection_control,
            "detected_by": "; ".join(m.detected_by), "severity": m.severity,
            "occurrence": m.occurrence, "detection": m.detection, "rpn": m.rpn,
            "action": m.action, "evidence": m.evidence,
        })
    return out


def write_csv(modes: list[FailureMode], path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows(modes))
    return path


def write_html(meta: dict, modes: list[FailureMode], path: str | Path,
               observed: dict[str, int] | None = None) -> Path:
    """HTML worksheet. ``observed`` optionally maps measurement name -> number
    of units that failed it in a batch, shown next to the detecting tests."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    e = html.escape
    cov = coverage(modes)
    head = "".join(f"<th>{e(c.replace('_', ' '))}</th>" for c in COLUMNS)
    body = []
    for r, m in zip(rows(modes), sorted(modes, key=lambda m: (-m.rpn, -m.severity, m.id))):
        cls = ' class="sev"' if m.high_severity else ""
        cells = []
        for c in COLUMNS:
            val = r[c]
            if c == "detected_by" and observed is not None and m.detected_by:
                parts = [f"{e(n)} ({observed.get(n, 0)})" for n in m.detected_by]
                val_html = "<br>".join(parts)
            else:
                val_html = e(str(val))
            cells.append(f"<td>{val_html}</td>")
        body.append(f"<tr{cls}>{''.join(cells)}</tr>")
    note = ("Numbers in brackets: units in the simulated batch whose final result failed "
            "that measurement." if observed is not None else "")
    doc = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{e(meta.get('title', 'FMEA'))}</title>
<style>
body {{ font-family: system-ui, sans-serif; margin: 20px; }}
table {{ border-collapse: collapse; font-size: 12px; }}
th, td {{ border: 1px solid #d0d7de; padding: 3px 6px; vertical-align: top; }}
th {{ background: #f6f8fa; }} tr.sev td {{ background: #fff8c5; }}
</style></head><body>
<h1>{e(meta.get('title', 'FMEA'))}</h1>
<p>{e(str(meta.get('scope', '')))}</p>
<p>RPN = S x O x D, sorted by RPN. Rows with severity &ge; 9 are highlighted.
{cov['n_covered_by_eol']} of {cov['n_modes']} failure modes are covered by at least one
end-of-line measurement. {e(note)}</p>
<table><tr>{head}</tr>
{''.join(body)}
</table>
<p>Ratings: {e(str(meta.get('rating_basis', '')))}</p>
</body></html>
"""
    path.write_text(doc, encoding="utf-8")
    return path
