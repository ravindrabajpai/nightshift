"""Read only. Send historical PB-37 excerpts to local MLX, never execute the answer."""
import argparse
import difflib
import json
from pathlib import Path
import re
import subprocess

from bench_mlx import complete

BEFORE = '0450492'
AFTER = '79b2a27'
API = 'apps/crates/apps-daemon/src/api.rs'
CARGO = 'apps/Cargo.toml'


def snapshot(repo, ref, path):
    return subprocess.check_output(['git', '-C', str(repo), 'show', ref + ':' + path], text=True)


def normalized(code):
    return re.sub(r'\s+', ' ', re.sub(r'(?m)^\s*// PB-37:.*$', '', code)).strip()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[2] / 'verse')
    p.add_argument('--port', type=int, default=8080)
    p.add_argument('--grounded', action='store_true', help='Include feature and export from installed crate')
    p.add_argument('--retry', action='store_true', help='Give one targeted retry for a missing feature or import')
    args = p.parse_args()
    before = {path: snapshot(args.repo, BEFORE, path) for path in (API, CARGO)}
    brief = snapshot(args.repo, BEFORE, 'docs/build.html').split('id="PB-37">', 1)[1].split('</details>', 1)[0]
    excerpt = before[API].split('async fn check_origin(', 1)[0]
    dep = next(line for line in before[CARGO].splitlines() if line.startswith('tower-http ='))
    prompt = f"""Historical Rust exercise, Apps server production code only. Implement the fix
described below, preserving API cache behavior, SPA fallback and missing-build behavior.
Use tower-http's SetResponseHeader::overriding around the static file service. Include
any required import and Cargo feature. Exclude tests, docs and other services from this exercise.
Respond with only a JSON array of minimal edits. Each must have string keys path, old, new.
Each old string must occur exactly once in the supplied source. Use the full paths as given.
{brief}
--- {CARGO} (dependency excerpt)
{dep}
--- {API} (first portion)
{excerpt}"""
    if args.grounded:
        src = next((Path.home() / '.cargo/registry/src').glob('*/tower-http-0.7.1/src'))
        lib = (src / 'lib.rs').read_text().splitlines()
        i = lib.index('pub mod set_header;')
        exports = (src / 'set_header/mod.rs').read_text().split('pub use self::{')[1].split('};')[0]
        prompt += '\nInstalled tower-http 0.7.1 src/lib.rs:\n' + '\n'.join(lib[i-1:i+1])
        prompt += '\nsrc/set_header/mod.rs:\npub use self::{' + exports + '};'
    messages = [dict(role='user', content=prompt)]
    for attempt in range(1 + int(args.retry)):
        answer, stats = complete(args.port, 'default_model', messages, 1200)
        print(json.dumps(stats))
        candidate = apply_edits(before, answer)
        feature = '"set-header"' in next((s for s in candidate[CARGO].splitlines()
                                         if s.startswith('tower-http =')), '')
        imported = 'use tower_http::set_header::SetResponseHeader;' in candidate[API]
        print('Feature enabled:', feature, 'correct import:', imported)
        if feature and imported:
            break
        if attempt == 0 and args.retry:
            errors = []
            if not feature:
                errors.append('The tower-http dependency still lacks the feature gating the module.')
            if not imported:
                errors.append('The import does not match the installed tower-http exports.')
            messages.extend([dict(role='assistant', content=answer), dict(role='user', content=
                ' '.join(errors) + ' Return all edits against the original input, including both files.')])
    for path in before:
        expected = snapshot(args.repo, AFTER, path)
        print(path, 'matches reference ignoring PB-37 comment and whitespace runs:',
              normalized(candidate[path]) == normalized(expected))
        print(''.join(difflib.unified_diff(before[path].splitlines(True),
                                           candidate[path].splitlines(True), n=1)))


def apply_edits(before, answer):
    edits = json.loads(re.sub(r'^\s*```(?:json)?\s*|\s*```\s*$', '', answer))
    candidate = before.copy()
    if not isinstance(edits, list) or not 1 <= len(edits) <= 10:
        raise ValueError('Expected one to ten edits')
    for edit in edits:
        path, old, new = (edit[k] for k in ('path', 'old', 'new'))
        if path not in before or not old or candidate[path].count(old) != 1:
            raise ValueError('Unknown file or non-unique search text')
        candidate[path] = candidate[path].replace(old, new, 1)
    return candidate


if __name__ == '__main__':
    main()
