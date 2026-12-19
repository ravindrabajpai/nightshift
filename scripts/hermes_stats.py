"""Summarize logged foreground model calls for a project. Never print messages."""
import argparse
import collections
import json
from pathlib import Path
import re
import sqlite3

CALL = re.compile(r'API call #([0-9]+): model=(\S+) .*?in=(\d+) out=(\d+) total=\d+ latency=([\d.]+)s')
TOOL = re.compile(r'tool (\w+) completed \(([\d.]+)s, (\d+) chars\)')
SESSION = re.compile(r'\[(local-[0-9a-f]+)\]')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', type=Path, default=Path.home() / '.hermes')
    parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[2] / 'verse')
    args = parser.parse_args()
    path = (args.home / 'state.db').resolve().as_uri()
    with sqlite3.connect(path + '?mode=ro', uri=True) as db:
        sessions = {r[0] for r in db.execute('SELECT id FROM sessions WHERE cwd=?',
                                            (str(args.repo.resolve()),))}
    logs = sorted((args.home / 'logs').glob('agent.log*'), key=lambda f: f.stat().st_mtime)
    turns = {}
    for file in logs:
        with file.open(errors='replace') as lines:
            for line in lines:
                match = SESSION.search(line)
                if not match or match[1] not in sessions:
                    continue
                key = match[1]
                if 'agent.turn_context: conversation turn:' in line:
                    turns[key] = dict(start=line[:19], calls=[], tools=collections.Counter())
                if key not in turns:
                    continue
                turn = turns[key]
                call = CALL.search(line)
                tool = TOOL.search(line)
                if call:
                    cache = re.search(r' cache=(\d+)/', line)
                    turn['model'] = call[2]
                    turn['calls'].append((int(call[3]), int(call[4]), float(call[5]),
                                          int(cache[1]) if cache else 0))
                elif tool:
                    turn['tools'][tool[1]] += 1
                    turn['tool_s'] = turn.get('tool_s', 0) + float(tool[2])
                    if tool[1] == 'read_file':
                        turn['read_chars'] = turn.get('read_chars', 0) + int(tool[3])
                elif 'Turn ended: reason=' in line:
                    turn = turns.pop(key)
                    if 'origin=background_review' in line or not turn['calls']:
                        continue
                    inputs, outputs, times, hits = zip(*turn.pop('calls'))
                    turn.update(end=line[:19], stop=line.split('reason=', 1)[1].split()[0],
                                calls=len(inputs), initial_prompt=inputs[0], max_prompt=max(inputs),
                                cached_pct=round(100 * sum(hits) / max(sum(inputs), 1), 2),
                                output=sum(outputs), max_output=max(outputs),
                                model_s=round(sum(times), 1), longest_s=max(times),
                                tool_s=round(turn.get('tool_s', 0), 1))
                    print(json.dumps(turn))


if __name__ == '__main__':
    main()
