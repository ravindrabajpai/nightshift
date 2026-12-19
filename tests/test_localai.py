import json
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from localai import runner, workers
from localai.projects import Board, git, inspect, paths, select, search


class Policy(unittest.TestCase):
    def test_scheduling(self):
        tasks = [dict(id='A', deps=['X'], state='todo'), dict(id='B', deps=[], state='todo')]
        cfg = dict(approved=['A', 'B'], held=['B'])
        self.assertIsNone(select(tasks, set(), cfg, [])[0])
        self.assertEqual(select(tasks, {'X'}, cfg, []), ('A','ready'))
        self.assertIsNone(select(tasks, {'X'}, cfg, ['dirty'])[0])
        tasks[1]['state'] = 'doing'
        self.assertIsNone(select(tasks, {'X'}, cfg, [])[0])
        cfg['held'] = []
        self.assertEqual(select(tasks, {'X'}, cfg, []), ('B','resume'))
        tasks[0]['state'] = 'doing'
        self.assertIsNone(select(tasks, {'X'}, cfg, [])[0])

    def test_board(self):
        b = Board('<script id="tasks">[]</script><article class="handoff">ok</article>')
        self.assertEqual(json.loads(b.blocks['tasks']), [])
        self.assertEqual(b.blocks['latest'].strip(), 'ok')
        with self.assertRaises(ValueError):
            Board('<script id="tasks">')

    def test_scope(self):
        for response in ('[]', 'bad', '[{"path":"../x","old":"a","new":"b"}]',
                         '[{"path":"x","old":"a","new":"b"}]'):
            with self.assertRaises(ValueError):
                runner.edits(response, {'x':'aa'})

    def test_endpoint(self):
        for url in ['https://example.org', 'http://127.0.0.1@host/v1']:
            with self.assertRaises(ValueError):
                workers.address(url)

    def test_external(self):
        cfg = dict(worker='command', command=[sys.executable, '-c', 'print(input().upper())'],
                   timeout=3, model='test', endpoint='http://127.0.0.1:9999/v1')
        self.assertEqual(workers.ask('hello', cfg), 'HELLO')

    def test_timeout(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            workers.command([sys.executable, '-c', 'import time;time.sleep(10)'], '.', .1)


def edit(a, b):
    return json.dumps([dict(path='value', old=a, new=b)])


class Integration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name).resolve()
        self.enterContext(patch.object(runner, 'RUNS', self.repo.parent/(self.repo.name+'-runs')))
        self.addCleanup(shutil.rmtree, runner.RUNS, True)
        git(self.repo, 'init', '-q')
        (self.repo/'value').write_text('bad\n')
        (self.repo/'link').symlink_to('value')
        git(self.repo, 'add', '.')
        git(self.repo, '-c', 'user.email=test@example.invalid', '-c', 'user.name=Fixture', 'commit', '-qm', 'base')
        self.check = [sys.executable, '-c', 'assert open("value").read().strip()=="good"']

    def start(self, check=True):
        return runner.new_run(inspect(self.repo), 'fix', ['value'], self.check if check else [],
                              dict(timeout=5, repairs=1))

    def test_search(self):
        (self.repo/'demo.py').write_text('my_symbol = 123\n' * 3)
        git(self.repo, 'add', 'demo.py')
        git(self.repo, '-c', 'user.email=test@example.invalid', '-c', 'user.name=Fixture', 'commit', '-qm', 'code')
        self.assertEqual(len(search(self.repo, 'my_symbol')), 2)
        self.assertEqual(search(self.repo, 'my_symbol', 1)[0]['line'], 1)
        self.assertEqual(search(self.repo, 'missing'), [])

    def test_changed_revision(self):
        key = self.start()
        git(self.repo, '-c', 'user.email=test@example.invalid', '-c', 'user.name=Fixture',
            'commit', '--allow-empty', '-qm', 'other')
        with self.assertRaises(ValueError):
            runner.execute(key)

    def test_retry(self):
        with patch.object(runner, 'ask', side_effect=[edit('bad','wrong'), edit('wrong','good')]):
            result = runner.execute(self.start())
        self.assertEqual(result['status'], 'verified')
        self.assertEqual([a['check_exit'] for a in result['attempts']], [1,0])
        self.assertEqual(git(self.repo, 'status', '--porcelain'), '')
        git(self.repo, 'apply', '--check', str(runner.RUNS/result['id']/result['patch']))

    def test_recovery(self):
        key = self.start()
        with patch.object(runner, 'ask', return_value=edit('bad','good')), \
                patch.object(runner, 'command', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                runner.execute(key)
        self.assertEqual(runner.load(key)['status'], 'interrupted')
        with patch.object(runner, 'ask', side_effect=AssertionError):
            self.assertEqual(runner.execute(key)['status'], 'verified')
            self.assertEqual(runner.execute(key)['status'], 'verified')

    def test_invalid(self):
        with patch.object(runner, 'ask', return_value='[]'):
            self.assertEqual(runner.execute(self.start())['status'], 'exhausted')

    def test_no_check(self):
        with patch.object(runner, 'ask', return_value=edit('bad','good')):
            self.assertEqual(runner.execute(self.start(False))['status'], 'proposed')

    def test_dirty_and_symlink(self):
        with self.assertRaises(ValueError):
            paths(self.repo, ['link'])
        key = self.start()
        (self.repo/'value').write_text('other')
        with self.assertRaises(ValueError):
            runner.execute(key)
        with self.assertRaises(ValueError):
            self.start()
