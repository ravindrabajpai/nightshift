"""Standalone HTML dashboard renderer for run progress and step reports."""

import json
import time
from html import escape

from . import usage
from .git_ops import write


def page(title, body):
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)}</title><style>
body{{max-width:72rem;margin:5vh auto;padding:1rem;background:#f8fafc;color:#0f172a;
font:17px/1.6 system-ui;overflow-wrap:anywhere}}a,b{{color:#0f766e}}
article,pre{{padding:1rem;background:white;border:1px solid #cbd5e1;border-radius:10px}}
dl{{display:grid;grid-template-columns:minmax(7rem,1fr) minmax(8rem,2fr);gap:.18rem .6rem;font-size:.88rem}}
dt{{color:#475569}}dd{{margin:0}}pre{{white-space:pre-wrap}}h1{{line-height:1.12;letter-spacing:-.04em}}
</style><body><b>nightshift</b><h1>{escape(title)}</h1>{body}</body></html>"""


def report_error(folder, exc):
    try:
        write(folder / "report-error.json", json.dumps({"type": type(exc).__name__, "at": time.time()}))
    except OSError:
        pass


def present(folder, filename, title, body):
    try:
        write(folder / filename, page(title, body))
    except Exception as exc:
        report_error(folder, exc)


def render(folder, state):
    stats = usage.summary(folder, state)
    write(folder / "timing.json", json.dumps(stats, indent=2))
    links = "".join(
        f'<li><a href="{p.name}">{p.stem}</a></li>'
        for p in sorted(folder.glob("[0-9]*.html"))
    )
    body = (
        '<p><a href="plan.md">Plan</a> · <a href="contract.md">Acceptance contract</a>'
        ' · <a href="timing.json">Time and tokens</a></p>'
        f'<p>{escape(state["reason"])}</p>'
        f'<p>Round {state["round"]}/4 · Phase {escape(state["phase"])} · '
        f'Orders {stats["orders_completed"]}/{stats["orders_total"]}</p>'
        f'<p>Worker: {escape(str(state["plan"].get("implementation", "")))} · '
        f'QA: {escape(str(state["plan"].get("qa", "")))}</p>'
        f"<ol>{links}</ol>"
        f'<h2>Run history</h2><pre>{escape(json.dumps(state["history"], indent=2))}</pre>'
    )
    html = page(state["status"].title(), body)
    if state["status"] == "running":
        html = html.replace("<title>", '<meta http-equiv="refresh" content="10"><title>', 1)
    write(folder / "index.html", html)
