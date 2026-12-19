import json
import re
import subprocess
import tomllib
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], text=True).rstrip('\n')


class Board(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.blocks = {}
        self.opened = []
        self.feed(page)
        self.close()
        if self.opened:
            raise ValueError('Incomplete board section')

    def handle_starttag(self, tag, attrs):
        keys = dict(attrs)
        key = keys.get('id')
        if (key in ('tasks', 'tasks-done', 'section-agent-rules')
                or (tag == 'details' and 'spec' in keys.get('class', '').split() and key)):
            if key in self.blocks:
                raise ValueError('Duplicate board section ' + key)
            self.blocks[key] = ''
            self.opened.append([tag, key, 1])
        elif tag == 'article' and 'handoff' in keys.get('class', '').split() and 'latest' not in self.blocks:
            self.blocks['latest'] = ''
            self.opened.append([tag, 'latest', 1])
        elif self.opened and tag == self.opened[-1][0]:
            self.opened[-1][2] += 1

    def handle_data(self, data):
        for _, key, _ in self.opened:
            self.blocks[key] += data + ' '

    def handle_endtag(self, tag):
        if self.opened and self.opened[-1][0] == tag:
            self.opened[-1][2] -= 1
            if not self.opened[-1][2]:
                self.opened.pop()


def select(tasks, done, profile, dirty):
    ids = [row['id'] for row in tasks]
    if len(ids) != len(set(ids)) or set(ids) & done:
        raise ValueError('Inconsistent board IDs')
    active = [t for t in tasks if t['state'] == 'doing']
    if dirty:
        return None, 'recover uncommitted work first'
    if len(active) > 1:
        return None, 'resolve multiple active tasks'
    for task in active or tasks:
        key = task['id']
        if key in profile['held'] or key not in profile['approved']:
            continue
        if task['state'] in ('doing', 'todo') and set(task['deps']) <= done:
            return key, 'resume' if active else 'ready'
    return None, 'no eligible approved work'


def inspect(repo, profile=None):
    if Path(git(repo, 'rev-parse', '--show-toplevel')).resolve() != repo:
        raise ValueError('Pass the repository root with --repo')
    files = ['AGENTS.md', 'Cargo.toml', 'package.json', 'pyproject.toml', 'justfile']
    result = dict(repo=str(repo), revision=git(repo, 'rev-parse', 'HEAD'),
                  files=[name for name in files if (repo/name).is_file()])
    if profile is None:
        profile = 'verse' if repo == (ROOT.parent / 'verse').resolve() else 'generic'
    cfg = {} if profile == 'generic' else tomllib.loads((ROOT/'profiles'/f'{profile}.toml').read_text())
    ignored = {'?? ' + name for name in cfg.get('ignore_untracked', [])}
    changes = git(repo, 'status', '--porcelain', '-uall').splitlines()
    result.update(profile=profile, dirty=[s for s in changes if s not in ignored])
    if cfg.get('reader') == 'verse':
        board = Board((repo/'docs/build.html').read_text()).blocks
        archive = Board((repo/'docs/done.html').read_text()).blocks
        tasks = json.loads(board['tasks'])
        done = {t['id'] for t in json.loads(archive['tasks-done']) if t['state'] == 'done'}
        key, reason = select(tasks, done, cfg, result['dirty'])
        result.update(task=key, reason=reason, held=cfg['held'], open=len(tasks),
                      handoff=' '.join(board['latest'].split()))
        if key:
            result.update(spec=board[key], rules=board['section-agent-rules'])
    elif cfg.get('reader'):
        raise ValueError('Unknown project reader')
    return result


def paths(repo, names):
    tracked = set(git(repo, 'ls-files', '-z').split('\0'))
    for name in names:
        file = repo/name
        if (not name or name not in tracked or file.resolve() != file or not file.is_file()
                or re.search(r'(^|/)(\.env.*|.*\.(pem|key)|id_rsa|credentials.*)$', name, re.I)):
            raise ValueError(f'Expected regular tracked source file: {name}')
    return list(dict.fromkeys(names))


def search(repo, term, limit=12):
    """Literal lookup in committed text. Bound both retrieval and displayed excerpts."""
    if not term.strip() or '\n' in term:
        raise ValueError('Provide a single nonempty search term')
    argv = ['git', '-C', str(repo), 'grep', '-I', '-n', '-i', '-F', '-z',
            '--max-count=2', '-e', term, 'HEAD', '--', '*.rs', '*.py', '*.ts', '*.tsx',
            '*.js', '*.sql', '*.go', '*.java', '*.swift', '*.c', '*.cpp', '*.md']
    results = []
    with subprocess.Popen(argv, stdout=subprocess.PIPE) as proc:
        for line in proc.stdout:
            name, number, text = line.decode(errors='replace').split('\0', 2)
            name = name.removeprefix('HEAD:')
            if re.search(r'(^|/)(credentials|secrets?|generated-data)[./]', name, re.I):
                continue
            i = max(0, text.lower().find(term.lower()) - 100)
            results.append(dict(path=name, line=int(number), excerpt=text[i:i+300].strip()))
            if len(results) >= limit:
                proc.terminate()
                break
    if len(results) < limit and proc.returncode not in (0, 1):
        raise ValueError('git grep failed')
    return results
