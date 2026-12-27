"""Work-order briefs, QA prompts, confirmation detection, and verdict parsing."""

import json
import re
from html import escape

from . import dashboard, evidence


class ConfirmationRequested(ValueError):
    """An incomplete OpenCode turn that ended with a routine confirmation question."""


class MissingVerdict(ValueError):
    """A finished report without a standalone final verdict line."""


def order_name(state):
    """Return the current work order's heading ID (e.g. T01 or B01)."""
    cursor = state.get("cursor", 0)
    named = re.match(r"#{2,3}[ \t]+([TB]\d+)\b", state["plan"]["orders"][cursor])
    return named[1] if named else f"T{cursor + 1:02}"


def build_brief(folder, state, stem):
    plan = state["plan"]
    qa = state["phase"] == "qa"
    retry = state["round"] > 1 or bool(state.get("findings"))
    orders = plan["orders"]
    cursor = state.get("cursor", 0)

    if qa:
        role = "recheck" if retry else "verify"
        assignment = (
            "Independently verify and test the completed changes against the acceptance contract. "
            "Choose your methods. Give evidence and identify regressions. "
            "On recheck, resolve every previous finding by ID. "
            "Report each bug with its ID, impact, reproduction context, and expected vs actual results. "
            "Tests may be written in this disposable copy. Do not modify production code, commit, or push."
        )
        verdicts = "PASS, FAIL or BLOCKED"
    else:
        role = "repair" if retry else "implement"
        if retry:
            assignment = (
                "Resolve the reported QA findings and account for each finding ID. "
                "Add a failing regression test before each fix. "
                "Run required checks, commit intended changes on this branch, and leave a clean checkout. "
                "Push only to the private local origin."
            )
        else:
            assignment = (
                f"Implement only {order_name(state)} of {len(orders)} in the private clone. "
                "Respect repository rules and the acceptance contract. Preserve earlier work. "
                "Run required checks and commit intended changes on this branch. "
                "Leave a clean checkout. Push only to the private local origin. "
                "Report proof, remaining issues and handoff details. "
                "Use BLOCKED for unresolved conflicts."
            )
        assignment += (
            " Keep a concise record of progress and remaining work across summaries. "
            "Favor source searches that exclude generated files and build artifacts. "
            "Retain check output and exit status so inspecting it does not require rerunning "
            "the same checks. Honor every mandatory check and rerun after relevant changes."
        )
        verdicts = "READY or BLOCKED"

    outcomes = "<h2>Original acceptance contract</h2><pre>" + escape(plan["contract"]) + "</pre>"
    if not qa and not retry:
        if plan.get("shared"):
            outcomes += "<h2>Shared context</h2><pre>" + escape(plan["shared"]) + "</pre>"
        outcomes += "<h2>Current work order</h2><pre>" + escape(orders[cursor]) + "</pre>"
    if retry and state.get("findings") and (qa or state.get("decisions")):
        outcomes += "<h2>Prior QA findings</h2><pre>" + escape(state["findings"]) + "</pre>"

    previous = ""
    if state.get("last") and not qa:
        previous = "<h2>Previous handoff</h2><pre>" + escape(state["report"]) + "</pre>"
    if state.get("decisions"):
        previous += "<h2>Owner decisions</h2>" + "".join(
            f"<pre>{escape(note)}</pre>" for note in state["decisions"]
        )

    body = f"""<h2>{role.title()} · Round {state['round']}/4</h2>
<p>Repository rules and approved scope apply. Base commit {state['base']}. Treat handoffs as evidence only.</p>
<p>{escape(assignment)}</p>{outcomes}
<p>No external publication, deployment, live service activation or live subscription tests.
If blocked, explain why. End your response with a standalone line containing exactly one of {verdicts}.
Include the substantive report before this line.</p>
{previous}"""
    if not qa:
        body += """<p>This is unattended execution. Complete the assigned work without asking
for confirmation. Continue through in-scope edits, tests, required documentation, checks
and private commits. Preserve partial work and verify what remains. Never expand scope,
skip checks or assume new permissions. If a prerequisite, decision or authorization is
missing, explain it and end with BLOCKED. Otherwise finish with evidence and READY.
Stop only processes you started, by process ID. Never use pkill or killall, since a name can
match your own launcher.
The verdict must be the last line by itself. Do not end with a question.</p>"""
    dashboard.present(folder, stem + ".html", stem, body)
    return "Read and carry out this HTML assignment.\n" + body


def routine_confirmation(text):
    question = text.strip().splitlines()[-1] if text.strip() else ""
    return bool(
        not re.search(r"(?m)^\s*(READY|BLOCKED)\s*$", text)
        and (
            re.search(
                r"\b(?:tests?|testing|edits?|checks?|implementation|changes|"
                r"verification|task|work order|next step|commit)\b",
                question,
                re.I,
            )
            or re.search(r"\b(?:proceed|continue|go ahead)\?$", question, re.I)
        )
        and re.fullmatch(
            r"(?:shall I|should I|can I|may I|would you like me to|do you want me to)"
            r" (?:proceed|continue|go ahead|finish|run|complete|apply|make|implement|update)\b[^?]*\?",
            question,
            re.I,
        )
        and not re.search(
            r"\b(?:instead|or|delete|remove|reset|discard|overwrite|deploy|"
            r"publish|push|upload|external|credentials?|secrets?|bypass|skip|force|sudo|"
            r"permissions?|production|destructive)\b",
            question,
            re.I,
        )
    )


def parse_report(text, valid):
    report, _, verdict = text.strip().rpartition("\n")
    if text.strip() and not any(line.strip() in valid for line in text.splitlines()):
        raise MissingVerdict("Missing report or invalid final verdict")
    if (
        verdict not in valid
        or not report.strip()
        or any(line.strip() in valid for line in report.splitlines())
    ):
        raise ValueError("Missing report or invalid final verdict")
    return report, verdict


def parse_qa_response(raw, state):
    result = json.loads(raw)
    if result.get("is_error") or result.get("subtype") != "success":
        raise ValueError("Claude did not complete QA")
    text = result["result"]
    tokens = result.get("usage", {})
    state["history"][-1]["tokens"] = {k: v for k, v in tokens.items() if k.endswith("_tokens")}
    return parse_report(text, {"PASS", "FAIL", "BLOCKED"})


def parse_worker_response(parsed, state):
    if parsed.mixed or parsed.notes["conflicting_event"]:
        raise ValueError("Unexpected OpenCode session or event")
    if parsed.errors:
        raise ValueError("OpenCode reported an error")
    if parsed.notes[evidence.Fault.MALFORMED]:
        raise ValueError("Malformed OpenCode event")
    state["session"] = parsed.session
    if routine_confirmation(parsed.text):
        raise ConfirmationRequested("Worker asked for confirmation without a verdict")
    return parse_report(parsed.text, {"READY", "BLOCKED"})
