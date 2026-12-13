"""HTML reports (Jinja2): one per run, plus a batch summary."""

from __future__ import annotations

import json
import math
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import __version__

TEMPLATES = Path(__file__).resolve().parent / "templates"


def fmt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)):
        if isinstance(v, float) and math.isnan(v):
            return "NaN"
        return f"{v:.6g}"
    return str(v)


def _env() -> Environment:
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)),
                      autoescape=select_autoescape(["html", "j2"]))
    env.globals["fmt"] = fmt
    return env


def _flatten(d: dict, prefix: str = "") -> list[tuple[str, str]]:
    out = []
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out += _flatten(v, key + ".")
        else:
            out.append((key, fmt(v) if not isinstance(v, (list, tuple)) else json.dumps(v)))
    return out


def report_filename(run) -> str:
    return f"{run.serial}_{run.run_id}.html"


def write_run_report(run, out_dir: str | Path, result: str | None = None) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    result = result or run.result()
    images = [(n, p) for n, p in run.attachments.items() if p.endswith(".png")]
    texts = [(n, p) for n, p in run.attachments.items() if not p.endswith(".png")]
    html = _env().get_template("run_report.html.j2").render(
        run=run,
        result=result,
        first_fail=run.first_failure(),
        steps=sorted(run.steps.values(), key=lambda s: s.seq),
        flat_params=_flatten(run.unit_params or {}),
        images=images,
        texts=texts,
        version=__version__,
    )
    path = out_dir / report_filename(run)
    path.write_text(html, encoding="utf-8")
    return path


def write_summary_report(path: str | Path, context: dict) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    html = _env().get_template("summary_report.html.j2").render(version=__version__, **context)
    path.write_text(html, encoding="utf-8")
    return path
