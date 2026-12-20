"""Bounded local source discovery. Cache names and line numbers, never file bodies."""

import hashlib
import json
import re
from pathlib import Path

from .projects import git

SYMBOL = re.compile(
    r"\b(?:def|class|fn|struct|enum|trait|function|interface|type|const|mod|CREATE TABLE)\s+(\w+)"
)
SOURCE = {
    ".py",
    ".rs",
    ".js",
    ".tsx",
    ".ts",
    ".sql",
    ".go",
    ".swift",
    ".java",
    ".md",
    ".toml",
    ".html",
    ".css",
    ".txt",
    ".json",
    ".c",
    ".cpp",
}
PRIVATE = re.compile(
    r"(^|/)(\.git|\.env|\.ssh|\.aws|\.npmrc|\.netrc|.*(?:secret|credential|password|private.key|token|id_rsa)|.*\.(?:key|pem|p12|pfx)$)",
    re.IGNORECASE,
)
# Keys and tokens have no spaces, so quoted prose is allowed. Passwords may have spaces.
# sk- must start a word, also after an escaped newline because prompts are checked as JSON.
KEY = re.compile(
    r'BEGIN .*PRIVATE KEY|password\s*[:=]\s*["\x27][^"\x27]{8,}'
    r'|(?:api[_-]?key|secret|token)\s*[:=]\s*["\x27][^"\x27\s]{8,}(?:["\x27]|$)'
    r"|(?:(?:(?<![a-zA-Z0-9])|(?<=\\[nrt]))sk-|ghp_|AKIA)[a-zA-Z0-9_-]{16,}",
    re.IGNORECASE | re.MULTILINE,
)


def safe(repo, name):
    path = repo / name
    return (
        bool(name)
        and not PRIVATE.search(name)
        and not Path(name).is_absolute()
        and path.resolve() == path
        and path.is_relative_to(repo)
        and not any(p.startswith(".") for p in Path(name).parts)
        and path.is_file()
        and path.stat().st_size < 600000
    )


def read(repo, name, start=1, count=150):
    if not safe(repo, name) or start < 1 or not 1 <= count <= 500:
        raise ValueError("Unsafe path or line range")
    raw = (repo / name).read_bytes()
    text = raw.decode()
    if KEY.search(text) or "\0" in text:
        raise ValueError("Sensitive or binary content")
    return {
        "path": name,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "start": start,
        "text": "".join(text.splitlines(True)[start - 1 : start - 1 + count]),
    }


def index(repo, cache):
    target = cache / (git(repo, "rev-parse", "HEAD^{tree}") + ".json")
    if target.exists():
        return json.loads(target.read_text())
    result = {}
    names = git(repo, "ls-files", "-z", "--cached").split("\0")
    excluded = set(git(repo, "ls-files", "-z", "-ci", "--exclude-standard").split("\0"))
    for name in names:
        if name in excluded or Path(name).suffix not in SOURCE or not safe(repo, name):
            continue
        try:
            source = (repo / name).read_text()
        except UnicodeError:
            continue
        if KEY.search(source) or "\0" in source:
            continue
        result[name] = {
            m[1]: i
            for i, line in enumerate(source.splitlines(), 1)
            if (m := SYMBOL.search(line))
        }
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(result))
    tmp.replace(target)
    return result


def rank(mapping, query):
    words = set(re.findall(r"[a-z0-9_]{3,}", query.lower())) - {
        "the",
        "and",
        "for",
        "file",
        "this",
        "with",
        "from",
        "that",
        "test",
    }

    def score(name):
        path = set(re.findall(r"\w+", name.lower()))
        return (
            100 * (name in query)
            + 3 * len(words & path)
            + 5 * len(words & {s.lower() for s in mapping[name]})
        )

    return sorted(mapping, key=lambda n: (-score(n), n))


def evidence(repo, mapping, query, scope, extra, room=46000):
    allowed = [
        n
        for n in mapping
        if not scope or any(n == s or n.startswith(s.rstrip("/") + "/") for s in scope)
    ]
    ranked = rank({n: mapping[n] for n in allowed}, query)
    seen, excerpts, guides = set(), [], {}
    for name, start in extra + [(n, None) for n in ranked[:10]]:
        if name not in allowed:
            raise ValueError("Requested path outside task scope")
        if start is None:
            line = next(
                (v for k, v in mapping[name].items() if k.lower() in query.lower()), 1
            )
            start = max(1, line - 30)
        item = read(repo, name, start)
        key = (item["sha256"], start)
        if key in seen:
            continue
        seen.add(key)
        for parent in Path(name).parents:
            guide = str(parent / "AGENTS.md")
            if guide not in guides and (repo / guide).exists():
                if not safe(repo, guide) or KEY.search((repo / guide).read_text()):
                    raise ValueError("Cannot safely include repository instructions")
                guides[guide] = (repo / guide).read_text()
        cap = 8000 if name.endswith(".html") else 15000
        if len(item["text"]) > cap:
            # Cut between lines. An edit to half a line would lose the rest of it.
            end = item["text"].rfind("\n", 0, cap) + 1
            item["text"] = item["text"][: end or cap]
        size = sum(len(x["text"]) for x in excerpts)
        # Requested excerpts may use more space than automatic suggestions.
        limit = room if (name, start) in extra else 36000
        if excerpts and size + len(item["text"]) > limit:
            continue
        excerpts.append(item)
    return {"files": excerpts, "instructions": guides, "paths": ranked[:80]}


def declarations(query):
    """Look up named Rust library exports in the local Cargo source cache."""
    result = []
    for crate, module, symbol in re.findall(r"\b(\w+)::(\w+)::(\w+)", query)[:4]:
        if crate in ("self", "super", "crate"):
            continue
        roots = sorted(
            (Path.home() / ".cargo/registry/src").glob(
                "*/" + crate.replace("_", "-") + "-*/src"
            )
        )
        if roots:
            root = roots[-1]
            for path in (
                root / "lib.rs",
                root / module / "mod.rs",
                root / (module + ".rs"),
            ):
                if not path.is_file() or path.resolve() != path:
                    continue
                lines = path.read_text().splitlines()
                for i, line in enumerate(lines):
                    if "mod " + module + ";" in line or symbol in line:
                        result.append([root.parent.name, lines[max(0, i - 1) : i + 2]])
                        break
    return result
