"""Exercise the actual autonomous loop against small, offline historical edit oracles."""

import argparse
import json
import tempfile
import time
import tomllib
from pathlib import Path

from acceptance import ROOT, cases, git

from localai import build

NAMES = {
    "docs": "links.html",
    "rust": "api.rs",
    "typescript": "client.ts",
    "migration": "migration.sql",
    "recovery": "gen.py",
}
# Installed in a disposable fixture. Only inspect text, never execute generated code.
CHECK = """
from pathlib import Path
import sys
import re
s=Path(sys.argv[1]).read_text()
case=sys.argv[2]
if case=='docs':
    assert s.strip()==Path('expected').read_text().strip(), 'Change only href="#PB-37" to href="done.html#PB-37"'
elif case=='rust':
    assert 'header::CACHE_CONTROL' in s and 'app.fallback(web_missing)' in s
    assert re.search(r'SetResponseHeader::overriding\\s*\\(\\s*ServeDir::new\\(web_dir\\).fallback\\(ServeFile::new\\(index\\)\\),\\s*header::CACHE_CONTROL,\\s*HeaderValue::from_static\\("no-cache"\\)',s), 'Wrap the whole ServeDir service, then header::CACHE_CONTROL, then HeaderValue::from_static("no-cache")'
elif case=='typescript':
    assert all(x in s for x in ['investigate:', 'InvestigateIssue','json<StartedInvestigation>', '/issues/{issue}/investigations', 'JSON.stringify(input)','proposeRule:'])
elif case=='migration':
    assert s.startswith(Path('expected').read_text().rstrip()), 'Append after the final comment without replacing or removing any existing lines.'
    assert re.sub(r'\\s+','',s).endswith("CREATEINDEXinvocations_investigationsONinvocations((subject->>'project'),created_at)WHEREaction='investigate';"), 'Use plain CREATE INDEX without extra modifiers and terminate with semicolon.'
elif case=='recovery':
    assert s.strip()==Path('expected').read_text().strip(), 'Only remove comma and strict=True'
"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", default="direct")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--case")
    args = parser.parse_args()
    cfg = tomllib.loads((ROOT / "settings.toml").read_text())
    cfg.update(worker=args.worker, model=cfg["models"]["fast"])
    for case, source, goal, _ in cases(ROOT.parent / "verse"):
        if args.case and case != args.case:
            continue
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            git(repo, "init", "-q", "-b", "main")
            file = NAMES[case]
            (repo / file).write_text(source.rstrip() + "\n")
            (repo / "verify.py").write_text(CHECK)
            (repo / "expected").write_text(
                source.replace('href="#PB-37"', 'href="done.html#PB-37"').replace(
                    ", strict=True", ""
                )
            )
            git(repo, "add", ".")
            git(
                repo,
                "-c",
                "user.name=Benchmark",
                "-c",
                "user.email=bench@example.invalid",
                "commit",
                "-qm",
                "fixture",
            )
            for trial in range(args.trials):
                start = time.monotonic()
                key = build.start(
                    repo,
                    goal,
                    cfg,
                    files=[file],
                    check=["python3", "verify.py", file, case],
                )
                result = build.execute(key)
                print(
                    json.dumps(
                        {
                            "id": key,
                            "worker": args.worker,
                            "case": case,
                            "trial": trial + 1,
                            "passed": result["status"] == "finished",
                            "attempts": len(result["attempts"]),
                            "seconds": round(time.monotonic() - start, 2),
                        }
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    main()
