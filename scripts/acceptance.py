"""Historical excerpt probes, never execute completions. Run from the local_ai root."""

import argparse
import json
import re
import sys
import time
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tempfile

from localai import context, editor
from localai.projects import ROOT, git
from localai.runner import edits
from localai.workers import ask


def cases(repo):
    def get(rev, file):
        return git(repo, "show", rev + ":" + file)

    docs = get("0450492", "docs/build.html")
    link = next(s.strip() for s in docs.splitlines() if 'href="#PB-37"' in s)
    yield (
        "docs",
        link,
        "Move the PB-37 link to done.html keeping its fragment and all other text.",
        lambda s: s == link.replace('href="#PB-37"', 'href="done.html#PB-37"'),
    )
    rust = get("0450492", "apps/crates/apps-daemon/src/api.rs")
    yield (
        "rust",
        rust[
            rust.index("    let index = web_dir") : rust.index(
                "    app.layer(middleware::from_fn_with_state"
            )
        ],
        'Use SetResponseHeader::overriding on the static file service for header::CACHE_CONTROL with HeaderValue::from_static("no-cache"). Preserve missing build behavior. Imports already provided.',
        lambda s: all(
            t in s
            for t in (
                "SetResponseHeader::overriding",
                "header::CACHE_CONTROL",
                '"no-cache"',
                "ServeFile::new(index)",
                "app.fallback(web_missing)",
            )
        ),
    )
    ts = get("980171b^", "apps/web/src/api/client.ts")
    yield (
        "typescript",
        "\n".join(ts.splitlines()[197:203]),
        "Before proposeRule add investigate like the adjacent action. Parameters id and issue strings and input InvestigateIssue. Return StartedInvestigation by POST to /api/projects/{id}/issues/{issue}/investigations using the same json helper.",
        lambda s: all(
            t in s
            for t in (
                "investigate:",
                "InvestigateIssue",
                "json<StartedInvestigation>",
                "/issues/{issue}/investigations",
                "JSON.stringify(input)",
                "proposeRule:",
            )
        ),
    )
    sql = get("980171b", "apps/migrations/0013_issue_findings.sql").split(
        "CREATE INDEX"
    )[0]
    yield (
        "migration",
        sql,
        "Append a partial index invocations_investigations on invocations by subject->>'project' then created_at only where action equals 'investigate'.",
        lambda s: (
            s.startswith(sql.rstrip())
            and re.sub(r"\s+", "", s).endswith(
                "CREATEINDEXinvocations_investigationsONinvocations((subject->>'project'),created_at)WHEREaction='investigate';"
            )
        ),
    )
    py = get("b6b26d0^", "tools/gen_ui_docs.py")
    yield (
        "recovery",
        "\n".join(py.splitlines()[57:64]),
        "Finish Python 3.9 compatibility repair by removing the unsupported zip keyword argument only.",
        lambda s: s == "\n".join(py.splitlines()[57:64]).replace(", strict=True", ""),
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", nargs="+", default=["direct", "hermes"])
    parser.add_argument("--settings", type=Path, default=ROOT / "settings.toml")
    parser.add_argument("--repo", type=Path, default=ROOT.parent / "verse")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--lines", action="store_true")
    a = parser.parse_args()
    cfg = tomllib.loads(a.settings.read_text())
    cfg["model"] = cfg["models"]["fast"]
    for worker in a.workers:
        for case, source, goal, check in cases(a.repo):
            for trial in range(a.trials):
                start = time.monotonic()
                prompt = (
                    'No tools. Return ONLY a JSON array [{"path":"file","old":"unique exact substring","new":"replacement"}]. '
                    + goal
                    + "\nSource file:\n"
                    + source
                )
                try:
                    if a.lines:
                        with tempfile.TemporaryDirectory() as tmp:
                            root = Path(tmp).resolve()
                            file = root / "file"
                            file.write_text(source + "\n")
                            data = {"goal": goal, "files": [context.read(root, "file")]}
                            data["files"][0]["last"] = len(
                                file.read_text().splitlines()
                            )
                            editor.numbered(data)
                            answer = ask(
                                editor.RULES + json.dumps(data),
                                dict(cfg, worker=worker),
                            )
                            editor.apply(
                                root, data["files"], editor.parse(answer)["edits"], []
                            )
                            ok = check(file.read_text().rstrip())
                    else:
                        answer = ask(prompt, dict(cfg, worker=worker))
                        ok = check(edits(answer, {"file": source})["file"])
                    error = None
                except (ValueError, TypeError, KeyError, IndexError, OSError) as exc:
                    ok, error = False, type(exc).__name__
                print(
                    json.dumps(
                        {
                            "worker": worker,
                            "case": case,
                            "trial": trial + 1,
                            "passed": ok,
                            "error": error,
                            "seconds": round(time.monotonic() - start, 2),
                        }
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    main()
