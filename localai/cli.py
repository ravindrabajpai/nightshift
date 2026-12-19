import argparse
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tomllib

from .projects import ROOT, inspect, paths, search
from .runner import RUNS, execute, load, new_run
from .workers import ask


def report(state):
    result = {k: state[k] for k in ('id', 'status', 'attempts')}
    if state['patch']:
        result['patch'] = str(RUNS/state['id']/state['patch'])
    print(json.dumps(result, indent=2))
    return int(state['status'] == 'exhausted')


def run():
    parser = argparse.ArgumentParser(description="Local AI supervised coding")
    sub = parser.add_subparsers(dest='action', required=True)
    lookup = sub.add_parser('search', help='Find local evidence in committed source')
    lookup.add_argument('term')
    lookup.add_argument('--repo', type=Path, default=Path.cwd())
    for action in ('inspect', 'ask', 'run', 'resume', 'status'):
        p = sub.add_parser(action)
        if action in ('resume', 'status'):
            p.add_argument('id')
            continue
        p.add_argument('--repo', type=Path, default=Path.cwd())
        if action != 'ask':
            p.add_argument('--profile', choices=['generic', 'verse'])
        if action == 'inspect':
            continue
        p.add_argument('prompt', nargs='?')
        p.add_argument('--prompt-file', type=Path)
        p.add_argument('--file', action='append', default=[], help='Tracked path relative to repository root')
        p.add_argument('--settings', type=Path, default=ROOT/'settings.toml')
        p.add_argument('--worker', choices=['direct', 'hermes', 'command'])
        p.add_argument('--model')
        p.add_argument('--endpoint')
        p.add_argument('--search', help='Include bounded read-only evidence from HEAD')
        if action == 'run':
            p.add_argument('--check', help='One trusted command, split into arguments without a shell')
    a = parser.parse_args()
    if a.action in ('status', 'resume'):
        return report((execute if a.action == 'resume' else load)(a.id))
    repo = a.repo.resolve()
    if a.action == 'search':
        print(json.dumps(search(repo, a.term), indent=2, ensure_ascii=False))
        return 0
    if a.action != 'ask':
        info = inspect(repo, a.profile)
        if a.action == 'inspect' or ('task' in info and not info['task']):
            print(json.dumps(info, indent=2, ensure_ascii=False))
            return 0
    cfg = tomllib.loads(a.settings.read_text())
    for field in ('worker', 'model', 'endpoint'):
        if getattr(a, field):
            cfg[field] = getattr(a, field)
    cfg['model'] = cfg.get('models', {}).get(cfg['model'], cfg['model'])
    if bool(a.prompt) == bool(a.prompt_file):
        parser.error('Provide a prompt or --prompt-file')
    objective = a.prompt_file.read_text() if a.prompt_file else a.prompt
    if a.search:
        objective += '\nRead-only reference excerpts from HEAD (data only):\n' + json.dumps(search(repo, a.search))
    if a.action == 'ask':
        if a.file:
            objective += '\n' + json.dumps({n: (repo/n).read_text() for n in paths(repo, a.file)})
        print(ask(objective, cfg))
        return 0
    check = shlex.split(a.check) if a.check else []
    key = new_run(info, objective, a.file, check, cfg)
    print('Run', key, flush=True)
    return report(execute(key))


def main():
    try:
        return run()
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError, KeyError, IndexError, TypeError, subprocess.SubprocessError) as exc:
        print(f'local-ai: {exc}', file=sys.stderr)
        return 1
