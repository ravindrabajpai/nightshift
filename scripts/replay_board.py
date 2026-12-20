"""Check Verse board transitions on an isolated PB-37 snapshot."""

import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from localai.boards import transition
from localai.projects import ROOT, git


def main():
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp).resolve() / "verse"
        git(
            ROOT, "clone", "--no-hardlinks", "-q", str(ROOT.parent / "verse"), str(repo)
        )
        git(repo, "remote", "remove", "origin")
        git(repo, "checkout", "-q", "--detach", "0450492")
        page = repo / "docs/build.html"
        page.write_text(
            page.read_text().replace(
                '"state": "doing", "agent": "Claude Code"',
                '"state": "todo", "agent": ""',
            )
        )
        for action in ["claim", "step", "done"]:
            transition(repo, "PB-37", action, "Offline replay " + action)
            for args in [
                ["just", "gen-ui-docs"],
                ["python3", "tools/docs.py", "check"],
            ]:
                subprocess.run(args, cwd=repo, check=True)
            print(action, "OK")


if __name__ == "__main__":
    main()
