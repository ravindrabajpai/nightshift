import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from localai import boards, build, context, editor, runner
from localai.projects import git


def answer(value):
    return json.dumps(
        {
            "summary": "set " + value,
            "edits": [{"path": "value.py", "start": 1, "end": 1, "text": value}],
        }
    )


class Build(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.enterContext(patch.object(runner, "RUNS", self.root / "runs"))
        self.repo = self.root / "source"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "value.py").write_text("bad\n")
        (self.repo / "secrets.py").write_text("danger\n")
        (self.repo / "AGENTS.md").write_text("Preserve checks.")
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "base",
        )
        self.cfg = {"timeout": 5, "repairs": 1, "model": "test"}
        self.mirror = self.root / "mirror"
        git(self.repo, "init", "--bare", "-q", str(self.mirror))

    def job(self, key, value, deps=None):
        return {
            "id": key,
            "goal": "set " + value,
            "files": ["value.py"],
            "deps": deps or [],
            "checks": [
                [
                    sys.executable,
                    "-c",
                    f'assert open("value.py").read().strip()=={value!r}',
                ]
            ],
        }

    def start(self, *jobs):
        return build.start(
            self.repo,
            "build",
            self.cfg,
            queue=list(jobs),
            trusted=True,
            mirror=self.mirror,
        )

    def test_dependency_retry_push(self):
        key = self.start(self.job("B", "second", ["A"]), self.job("A", "first"))
        with patch(
            "localai.workers.ask",
            side_effect=[answer("wrong"), answer("first"), answer("second")],
        ):
            s = build.execute(key)
        self.assertEqual([e["task"] for e in s["history"]], ["A", "B"])
        self.assertEqual(
            [Path(a["reply"]).read_text() for a in s["attempts"]],
            [answer("wrong"), answer("first"), answer("second")],
        )
        self.assertEqual(git(self.mirror, "show", s["branch"] + ":value.py"), "second")
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        self.assertEqual(build.execute(key)["head"], s["head"])

    def test_block_and_continue(self):
        key = self.start(
            self.job("A", "first"), self.job("B", "second", ["A"]), self.job("C", "ok")
        )
        with patch(
            "localai.workers.ask", side_effect=[answer("wrong")] * 2 + [answer("ok")]
        ) as ask:
            s = build.execute(key)
        self.assertIn("Return the complete change", ask.call_args_list[1].args[0])
        self.assertEqual([t["state"] for t in s["jobs"]], ["blocked", "todo", "done"])
        self.assertEqual(len(s["history"]), 1)

    def test_interrupted_push(self):
        key = self.start(self.job("A", "ok"))

        def fail(path, *argv):
            if argv[0] == "push":
                raise OSError("mirror offline")
            return git(path, *argv)

        with (
            patch("localai.workers.ask", return_value=answer("ok")),
            patch("localai.build.git", side_effect=fail),
            self.assertRaises(OSError),
        ):
            build.execute(key)
        pending = runner.load(key)["pending"]
        with patch("localai.workers.ask", side_effect=AssertionError):
            s = build.execute(key)
        self.assertEqual(s["head"], pending["commit"])
        self.assertEqual(len(s["history"]), 1)

    def test_conflict(self):
        key = self.start(self.job("A", "ok"))
        s = runner.load(key)
        git(self.repo, "push", "-q", str(self.mirror), "HEAD:refs/heads/" + s["branch"])
        with (
            patch("localai.workers.ask", return_value=answer("ok")),
            self.assertRaisesRegex(ValueError, "Mirror"),
        ):
            build.execute(key)
        self.assertEqual(runner.load(key)["history"], [])

    def test_changed_gate(self):
        row = self.job("A", "ok")
        row["checks"] = [
            [sys.executable, "-c", 'open("value.py","w").write("mutated")']
        ]
        key = self.start(row)
        with patch("localai.workers.ask", return_value=answer("ok")):
            self.assertEqual(build.execute(key)["history"], [])

    def test_pause(self):
        key = self.start(self.job("A", "ok"), self.job("B", "two"))

        def pause(*args):
            (runner.RUNS / key / "pause").touch()
            return answer("ok")

        with patch("localai.workers.ask", side_effect=pause):
            self.assertEqual(build.execute(key)["status"], "paused")
        with patch("localai.workers.ask", return_value=answer("two")):
            self.assertEqual(len(build.execute(key)["history"]), 2)

    def test_nested_index_and_hash(self):
        mapping = context.index(self.repo, self.root)
        self.assertNotIn("secrets.py", mapping)
        e = context.evidence(self.repo, mapping, "value", ["value.py"], [])
        self.assertIn("AGENTS.md", e["instructions"])
        e["files"][0]["last"] = 1
        (self.repo / "value.py").write_text("changed")
        with self.assertRaises(ValueError):
            editor.apply(self.repo, e["files"], json.loads(answer("good"))["edits"], [])

    def test_pause_for_decision(self):
        key = self.start(self.job("A", "ok"))
        with (
            patch("localai.workers.ask", return_value='{"decision":"choose API"}'),
            self.assertRaises(PermissionError),
        ):
            build.execute(key)
        self.assertIn("choose API", runner.load(key)["reason"])

    def test_missing_dep(self):
        with self.assertRaises(ValueError):
            self.start(self.job("A", "ok", ["X"]))

    def test_multiple_steps(self):
        row = self.job("A", "ok")
        row.update(
            steps=["one", "two"],
            checks=[
                [
                    sys.executable,
                    "-c",
                    'assert open("value.py").read().strip() in ("one","two")',
                ]
            ],
        )
        key = self.start(row)
        with patch("localai.workers.ask", side_effect=[answer("one"), answer("two")]):
            s = build.execute(key)
        self.assertEqual([e["action"] for e in s["history"]], ["step", "done"])

    def verse_board(self, code="value.py"):
        docs = self.repo / "docs"
        docs.mkdir(exist_ok=True)
        (self.repo / "tools").mkdir()
        (self.repo / "tools/handoff.py").write_text("print('fixture')")
        row = {
            "id": "PB-1",
            "state": "todo",
            "agent": "",
            "code": [code],
            "deps": [],
            "name": "Fix value",
        }
        (docs / "build.html").write_text(
            '<section id="section-agent-rules">read first</section>'
            '<div id="handoff-log"><article class="handoff">Agreed PB-1</article></div>'
            '<details class="spec" id="PB-1"><dt>Notes</dt><dd>fix value</dd></details>'
            '<script id="tasks">' + json.dumps([row]) + "</script>"
        )
        (docs / "done.html").write_text(
            '<section id="section-done-specs" class="arch-section section-panel" hidden></section>'
            '<div id="handoff-archive"></div><script id="tasks-done">[]</script>'
        )
        (docs / "generated-data.js").write_text("data")
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "board",
        )
        original = boards.verse

        def schedule(repo, retry=None):
            return original(repo, {"approved": ["PB-1"], "held": []}, retry=retry)

        self.enterContext(patch.object(boards, "verse", side_effect=schedule))

    def test_verse_end_to_end(self):
        self.verse_board()
        key = build.start(
            self.repo, "continue", self.cfg, profile="verse", trusted=True
        )
        with (
            patch.object(build, "check", return_value=(0, "")) as gate,
            patch("localai.workers.ask", return_value=answer("ok")),
        ):
            s = build.execute(key)
        self.assertEqual(
            [x.args[1] for x in gate.call_args_list],
            boards.VERSE_GATES * 2 + [["just", "e2e"]],
        )
        self.assertNotIn(["just", "e2e"], s["history"][0]["gates"])
        self.assertIn(["just", "e2e"], s["history"][1]["gates"])
        self.assertEqual([h["action"] for h in s["history"]], ["claim", "done"])
        self.assertEqual(
            git(runner.RUNS / key / "repo", "show", s["head"] + ":value.py"), "ok"
        )
        self.assertIn(
            '"state": "done"',
            git(runner.RUNS / key / "repo", "show", s["head"] + ":docs/done.html"),
        )

        key = build.start(
            self.repo, "continue", self.cfg, profile="verse", trusted=True
        )
        with (
            patch.object(build, "check", return_value=(0, "")),
        ):
            with patch("localai.workers.ask", return_value=answer("bad")):
                self.assertEqual(build.execute(key)["status"], "blocked")
            with self.assertRaises(ValueError):
                build.execute(key, retry_blocked="other")
            with patch("localai.workers.ask", return_value=answer("ok")) as worker:
                saved = build.execute(key, retry_blocked="PB-1")
            self.assertEqual(
                [e["action"] for e in saved["history"]],
                ["claim", "blocked", "reclaim", "done"],
            )
            self.assertIn("committed the claim", worker.call_args.args[0])

    def test_escalate_once(self):
        self.cfg.update(escalate="other")
        key = self.start(self.job("A", "ok"))
        with patch(
            "localai.workers.ask",
            side_effect=[answer("wrong"), "diagnosis", answer("ok")],
        ):
            s = build.execute(key)
        self.assertEqual([t["model"] for t in s["attempts"]], ["test", "other", "test"])

    def test_no_budget_no_call(self):
        key = self.start(self.job("A", "ok"))
        with patch("localai.build.time.monotonic", side_effect=[0, 9999]):
            self.assertEqual(build.execute(key)["status"], "paused")

    def test_unreachable(self):
        with self.assertRaisesRegex(ValueError, "unreachable"):
            editor.validate_python(
                "def f(): return 1", "def f():\n    return 1\n    return 1"
            )
        with self.assertRaisesRegex(ValueError, "syntax"):
            editor.validate_python("x=1", "def x")

    def test_cycle(self):
        with self.assertRaisesRegex(ValueError, "cycle"):
            self.start(self.job("A", "ok", ["B"]), self.job("B", "ok", ["A"]))

    def hybrid_run(self, profile=None):
        import tomllib

        from localai.projects import ROOT

        policy = tomllib.loads((ROOT / "settings.toml").read_text())["hybrid"]
        self.cfg.update(use_hybrid=True, hybrid=policy)
        if profile:
            key = build.start(
                self.repo, "continue", self.cfg, profile=profile, trusted=True
            )
        else:
            key = self.start(self.job("A", "ok"))
        windows = {k: {"used": 10, "reset": 4102444800} for k in ["5h", "weekly"]}
        snapshot = self.enterContext(
            patch("localai.quotas.snapshots", return_value={"codex": windows})
        )
        invoke = self.enterContext(patch("localai.hybrid.invoke"))
        ask = self.enterContext(patch("localai.workers.ask", return_value=answer("ok")))
        return key, snapshot, invoke, ask

    def test_review_resume(self):
        key, meter, invoke, ask = self.hybrid_run()
        fresh = meter.return_value
        meter.return_value = {}
        s = build.execute(key)
        self.assertEqual(s["status"], "paused")
        self.assertFalse(s["history"])
        invoke.assert_not_called()
        meter.return_value = fresh
        invoke.return_value = '{"pass":true,"findings":[]}'
        s = build.execute(key)
        self.assertEqual(s["status"], "finished")
        self.assertIn("Reviewed by", Path(build.status(s)["uat"]).read_text())
        ask.assert_called_once()
        self.assertEqual(meter.call_count, 3)

    def test_review_repair(self):
        key, meter, invoke, ask = self.hybrid_run()
        invoke.side_effect = [
            "tip",
            '{"pass":false,"findings":["fix this"]}',
            answer("ok") + " ",
            '{"pass":true,"findings":[]}',
        ]
        s = build.execute(key)
        self.assertEqual(s["status"], "finished")
        self.assertEqual(
            [e["role"] for e in s["frontier"]], ["plan", "review", "repair", "review"]
        )
        self.assertNotEqual(s["author"], s["history"][0]["reviewer"])
        self.assertIn("tip", ask.call_args.args[0])
        self.assertIn("fix this", invoke.call_args_list[2].args[1])

    def test_invalid_review(self):
        key, meter, invoke, ask = self.hybrid_run()
        invoke.side_effect = ["plan", '{"pass":"true","findings":[]}']
        s = build.execute(key)
        self.assertEqual(s["status"], "paused")
        self.assertFalse(s["history"])
        (runner.RUNS / key / "pending.patch").write_text("tampered")
        self.assertIn("changed", build.execute(key)["reason"])

    def test_review_failover(self):
        key, meter, invoke, ask = self.hybrid_run()
        invoke.side_effect = [
            "plan",
            ValueError("unavailable"),
            '{"pass":true,"findings":[]}',
        ]
        s = build.execute(key)
        self.assertEqual(s["status"], "finished")
        self.assertEqual(meter.call_count, 3)
        self.assertNotEqual(s["frontier"][1]["route"], s["frontier"][2]["route"])

    def test_review_wait(self):
        import time

        key, meter, invoke, ask = self.hybrid_run()
        s = runner.load(key)
        s["cfg"]["hybrid"]["poll_seconds"] = 0.01
        runner.save(runner.RUNS / key, s)
        full = {
            "codex": {
                k: {"used": 80, "reset": time.time() + 60} for k in ["5h", "weekly"]
            }
        }
        meter.side_effect = [full, full, meter.return_value]
        invoke.return_value = '{"pass":true,"findings":[]}'
        self.assertEqual(build.execute(key)["status"], "finished")
        ask.assert_called_once()

    def test_opus_cannot_review_across_subscriptions(self):
        import time

        from localai import hybrid

        key, meter, invoke, _ = self.hybrid_run()
        state = runner.load(key)
        windows = meter.return_value["codex"]
        for author, pool in [("opus", "claude"), ("opus-pro", "agy-opus")]:
            meter.return_value = {pool: windows}
            with self.assertRaises(hybrid.Deferred):
                hybrid.dispatch(
                    state,
                    state["jobs"][0],
                    "review",
                    "diff",
                    time.monotonic() + 30,
                    author,
                )
        invoke.assert_not_called()

    def test_retry_verse_gate_and_store_full_logs(self):
        import time

        key = self.start(self.job("A", "ok"))
        state = runner.load(key)
        state["profile"] = "verse"
        tree = git(self.repo, "write-tree")

        original = build.check

        def gate(work, argv, limit, trusted, log):
            return original(
                work,
                [
                    sys.executable,
                    "-c",
                    "print('EARLY');print('x'*120000);raise SystemExit(1)",
                ]
                if len(state["checks"]) == 1
                else [sys.executable, "-c", "print('pass')"],
                limit,
                trusted,
                log,
            )

        with (
            patch.object(build, "check", side_effect=gate),
            patch("localai.build.time.sleep"),
        ):
            build.run_check(
                state,
                self.repo,
                {"id": "A"},
                "claim",
                ["just", "test"],
                tree,
                time.monotonic() + 10,
            )
        self.assertEqual([e["result"] for e in state["checks"]], ["failed", "passed"])
        self.assertTrue(Path(state["checks"][0]["log"]).read_text().startswith("EARLY"))
        with (
            patch.object(build, "check", return_value=(1, "FAIL test-case")) as failed,
            patch("localai.build.time.sleep"),
            self.assertRaisesRegex(ValueError, "FAIL test-case"),
        ):
            build.run_check(
                state,
                self.repo,
                {"id": "A"},
                "claim",
                ["just", "test"],
                tree,
                time.monotonic() + 10,
            )
        self.assertEqual(failed.call_count, 2)

    def test_read_first_is_local_and_read_only(self):
        docs = self.repo / "docs"
        docs.mkdir()
        (docs / "build.html").write_text(
            '<details class="spec" id="A"><dt>Read first</dt><dd>'
            '<a href="guide.html#rules">Rules</a>'
            '<a href="../private.html#secret">Other</a></dd></details>'
        )
        (docs / "guide.html").write_text(
            '<section id="rules">Do <strong>this</strong></section><section>unrelated</section>'
        )
        self.assertEqual(
            boards.references(self.repo, "A"), {"docs/guide.html#rules": "Do this"}
        )

    def test_mutated_worktree_prevents_retry(self):
        import time

        key = self.start(self.job("A", "ok"))
        state = runner.load(key)
        state["profile"] = "verse"
        tree = git(self.repo, "write-tree")
        (self.repo / "value.py").write_text("mutated")
        with (
            patch.object(build, "check", return_value=(1, "failure")) as gate,
            self.assertRaisesRegex(RuntimeError, "changed candidate"),
        ):
            build.run_check(
                state,
                self.repo,
                {"id": "A"},
                "claim",
                ["just", "test"],
                tree,
                time.monotonic() + 10,
            )
        gate.assert_called_once()

    def test_lint_repair_limits(self):
        task = {"files": ["src"]}
        output = "/tmp/work/src/View.tsx\n  2:5  error  Unused assignment  no-useless-assignment\n"
        target = editor.lint_target(task, output)
        self.assertEqual(target[:2], ("src/View.tsx", 2))
        self.assertIsNone(editor.lint_target(task, output + output))
        self.assertIsNone(editor.lint_target(task, output.replace("src/", "tools/")))
        (self.repo / "src").mkdir()
        view = self.repo / "src/View.tsx"
        view.write_text(
            "function preview() {\n  let host = '';\n  host = 'example'; return host;\n}\n"
        )

        def edit(line, text):
            return lambda prompt: json.dumps(
                {"edits": [dict(path="src/View.tsx", start=line, end=line, text=text)]}
            )

        with self.assertRaises(ValueError):
            editor.repair_lint(self.repo, target, edit(3, ""))
        with self.assertRaises(ValueError):
            editor.repair_lint(
                self.repo, target, edit(2, "// eslint-disable-next-line")
            )
        self.assertEqual(
            editor.repair_lint(self.repo, target, edit(2, "  let host: string;")),
            ["src/View.tsx"],
        )
        self.assertIn("let host: string;", view.read_text())

    def test_failed_lint_fix_keeps_subscription_repair(self):
        (self.repo / "view.ts").write_text("bad\n")
        self.verse_board("view.ts")
        key, _, invoke, ask = self.hybrid_run(profile="verse")

        def edit(value):
            return answer(value).replace("value.py", "view.ts")

        def gate(work, argv, limit, trusted, log=None):
            if argv[1] == "check" and "lint" in (work / "view.ts").read_text():
                return 1, f"{work}/view.ts\n  1:1  error  Unused value  no-unused-vars\n"
            return 0, ""

        ask.side_effect = [edit("lint"), "{}"]
        invoke.side_effect = ["plan", edit("good"), '{"pass":true,"findings":[]}']
        with patch.object(build, "check", side_effect=gate):
            s = build.execute(key)
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(
            [e["role"] for e in s["frontier"]], ["plan", "repair", "review"]
        )
        self.assertEqual([h["action"] for h in s["history"]], ["claim", "done"])

    def test_failed_browser_gate_blocks_step(self):
        self.verse_board()
        key = build.start(
            self.repo, "continue", self.cfg, profile="verse", trusted=True
        )

        def gate(work, argv, limit, trusted, log=None):
            return (1, "Error: page broken") if argv[1] == "e2e" else (0, "")

        with (
            patch.object(build, "check", side_effect=gate),
            patch("localai.workers.ask", side_effect=[answer("a"), answer("b")]) as ask,
        ):
            s = build.execute(key)
        self.assertEqual([h["action"] for h in s["history"]], ["claim", "blocked"])
        self.assertIn("page broken", ask.call_args.args[0])

    def test_fenced_review(self):
        key, _, invoke, _ = self.hybrid_run()
        invoke.side_effect = ["plan", '```json\n{"pass":true,"findings":[]}\n```']
        self.assertEqual(build.execute(key)["status"], "finished")

    def test_secret_filter(self):
        fake = "sk-" + "a1" * 12
        for text in (
            fake,
            json.dumps("first\n" + fake),
            f'key = "{fake}"',
            'token = "' + "b2" * 8 + '"',
            'password = "four words with spaces"',
            "ghp_" + "c3" * 12,
        ):
            self.assertTrue(context.KEY.search(text), text)
        for text in (
            "risk-assessment-summary-page",
            "task-management-panel-wide",
            "no_token: 'Ether is not connected to Plasma.'",
        ):
            self.assertIsNone(context.KEY.search(text), text)

    def test_withheld_prompt_only_stops_review(self):
        import time

        from localai import hybrid

        key, _, invoke, _ = self.hybrid_run()
        state = runner.load(key)
        for prompt in ("sk-" + "a1" * 12, "x" * 220001):
            for role in ("plan", "repair"):
                self.assertEqual(
                    hybrid.dispatch(
                        state, {"id": "A"}, role, prompt, time.monotonic() + 5
                    ),
                    (None, None),
                )
            with self.assertRaises(hybrid.Deferred):
                hybrid.dispatch(
                    state, {"id": "A"}, "review", prompt, time.monotonic() + 5
                )
        invoke.assert_not_called()

    def test_waits_for_other_build(self):
        import fcntl
        import time

        from localai import hybrid

        key, _, invoke, _ = self.hybrid_run()
        state = runner.load(key)
        invoke.return_value = "tip"

        def ask(seconds=30):
            return hybrid.dispatch(
                state, {"id": "A"}, "plan", "hi", time.monotonic() + seconds
            )

        with (runner.RUNS / "subscription.lock").open("a") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            with self.assertRaises(TimeoutError):
                ask(0.05)
            (runner.RUNS / key / "pause").touch()
            with self.assertRaises(hybrid.Deferred):
                ask()
            (runner.RUNS / key / "pause").unlink()
            invoke.assert_not_called()
            with patch(
                "localai.hybrid.time.sleep",
                side_effect=lambda _: fcntl.flock(other, fcntl.LOCK_UN),
            ) as wait:
                self.assertEqual(ask()[1], "tip")
            wait.assert_called_once()

    def test_append_without_final_newline(self):
        path = self.repo / "value.py"
        for old, expected in (("one\ntwo", "one\ntwo\nthree\n"), ("", "three\n")):
            path.write_text(old)
            f = context.read(self.repo, "value.py")
            f["last"] = last = len(old.splitlines())
            edit = dict(path="value.py", start=last + 1, end=last, text="three")
            editor.apply(self.repo, [f], [edit], [])
            self.assertEqual(path.read_text(), expected)

    def test_repeated_import_is_dropped(self):
        path = self.repo / "View.tsx"
        path.write_text("import { A } from './a';\n\nexport const a = A;\n")
        f = context.read(self.repo, "View.tsx")
        f["last"] = 3
        text = "import { A } from './a';\nimport { B } from './b';\n"
        edit = dict(path="View.tsx", start=1, end=0, text=text)
        editor.apply(self.repo, [f], [edit], [])
        self.assertEqual(path.read_text(), text + "\nexport const a = A;\n")

    def test_web_change_is_linted_before_slow_checks(self):
        path = self.repo / "apps/web/view.ts"
        path.parent.mkdir(parents=True)
        path.write_text("bad\n")
        self.verse_board("apps/web/view.ts")
        key = build.start(
            self.repo, "continue", self.cfg, profile="verse", trusted=True
        )
        edit = answer("ok").replace("value.py", "apps/web/view.ts")
        with (
            patch.object(build, "check", return_value=(0, "")) as gate,
            patch("localai.workers.ask", return_value=edit),
        ):
            s = build.execute(key)
        self.assertEqual(s["status"], "finished")
        ran = [x.args[1] for x in gate.call_args_list]
        self.assertEqual(ran[:3], boards.VERSE_GATES)
        self.assertEqual(
            ran[3:],
            boards.VERSE_GATES[:1]
            + [
                ["just", "apps-web-deps"],
                ["npm", "run", "lint", "--prefix", "apps/web"],
            ]
            + boards.VERSE_GATES[1:]
            + [boards.VERSE_E2E],
        )

    def test_blank_line_change_is_not_a_step(self):
        self.verse_board()
        key = build.start(
            self.repo, "continue", self.cfg, profile="verse", trusted=True
        )
        with patch.object(build, "check", return_value=(0, "")):
            blank = json.dumps(
                {
                    "summary": "tidy",
                    "edits": [dict(path="value.py", start=1, end=0, text="\n")],
                }
            )
            with patch(
                "localai.workers.ask", side_effect=[blank, answer("ok")]
            ) as ask:
                s = build.execute(key)
        self.assertIn("Only blank lines changed", ask.call_args.args[0])
        self.assertEqual([h["action"] for h in s["history"]], ["claim", "done"])

    def test_model_is_told_when_reads_run_out(self):
        (self.repo / "long.py").write_text("x = 1\n" * 900)
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "long",
        )
        row = self.job("A", "ok")
        row["files"].append("long.py")
        key = self.start(row)
        reads = [
            json.dumps({"read": [{"path": "long.py", "start": n}]})
            for n in (10, 200, 400, 600)
        ]
        with patch("localai.workers.ask", side_effect=[*reads, answer("ok")]) as ask:
            s = build.execute(key)
        self.assertEqual(s["status"], "finished")
        prompts = [c.args[0] for c in ask.call_args_list]
        self.assertIn("4 more time(s)", prompts[0])
        self.assertIn("1 more time(s)", prompts[3])
        self.assertTrue(prompts[4].endswith("from the supplied source."))

    def test_reads_keep_edited_files_visible(self):
        names = ["main.ts", "a.ts", "b.ts", "c.ts"]
        for name in names:
            (self.repo / name).write_text(f"// {name}\n" + ("x" * 99 + "\n") * 140)
        mapping = {n: {} for n in names}
        wanted = [("main.ts", 1), ("c.ts", 1), ("b.ts", 1), ("a.ts", 1)]
        e = context.evidence(self.repo, mapping, "x", names, wanted)
        self.assertEqual([f["path"] for f in e["files"]], ["main.ts", "c.ts", "b.ts"])

    def test_dropped_file_can_be_requested_again(self):
        names = ["a.py", "b.py", "c.py", "d.py"]
        for name in names:
            (self.repo / name).write_text(("x" * 99 + "\n") * 140)
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "large",
        )
        row = self.job("A", "ok")
        row["files"].extend(names)
        key = self.start(row)

        def read(*names):
            return json.dumps({"read": [{"path": n, "start": 1} for n in names]})

        replies = [read("a.py"), read("b.py", "c.py", "d.py"), read("a.py")]
        with patch(
            "localai.workers.ask", side_effect=[*replies, read("value.py"), answer("ok")]
        ):
            s = build.execute(key)
        self.assertEqual(s["status"], "finished")
        self.assertEqual(s["failures"], 0)
        self.assertFalse([a for a in s["attempts"] if a.get("failure")])

    def test_repeated_read_is_answered_not_failed(self):
        key = self.start(self.job("A", "ok"))
        read = json.dumps({"read": [{"path": "value.py", "start": 1}]})
        with patch(
            "localai.workers.ask", side_effect=[read, read, read, answer("ok")]
        ) as ask:
            s = build.execute(key)
        self.assertEqual(s["status"], "finished")
        self.assertFalse([a for a in s["attempts"] if a.get("failure")])
        self.assertIn("already in files above", ask.call_args.args[0])

    def test_subscription_models_see_more_source(self):
        names = [f"big{i}.py" for i in range(6)]
        for name in names:
            (self.repo / name).write_text(f"# {name}\n" + ("x" * 99 + "\n") * 140)
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "big",
        )
        cache = self.root / "cache"
        cache.mkdir()
        task = self.job("A", "ok") | {"steps": [], "create": [], "cursor": 0}
        task["files"] = names + ["value.py"]
        state = {
            "protected": [],
            "history": [],
            "feedback": "",
            "objective": "build",
        }

        def shown(sizes):
            read = [{"path": n, "start": 1} for n in names]
            replies = [{"read": read[:4]}, {"read": read[2:]}, {"read": read[:2]}]
            prompts = []

            def call(prompt):
                prompts.append(prompt)
                if replies:
                    return json.dumps(replies.pop(0))
                return answer("ok").replace("value.py", names[0])

            editor.propose(self.repo, cache, task, state, call, sizes)
            git(self.repo, "checkout", "-q", "--", names[0])
            state["last_answer"] = None
            return sum(f"1|# {n}" in prompts[-1] for n in names)

        self.assertLess(shown(editor.LOCAL), 6)
        self.assertEqual(shown(editor.FRONTIER), 6)

    def test_failed_repair_tries_another_subscription(self):
        key, _, invoke, ask = self.hybrid_run()
        ask.return_value = answer("wrong")
        invoke.side_effect = [
            "plan",
            ValueError("timed out"),
            answer("ok"),
            '{"pass":true,"findings":[]}',
        ]
        s = build.execute(key)
        self.assertEqual(s["status"], "finished")
        ask.assert_called_once()
        repairs = [e for e in s["frontier"] if e["role"] == "repair"]
        self.assertEqual([e["result"] for e in repairs], ["failed", "received"])
        self.assertNotEqual(repairs[0]["route"], repairs[1]["route"])
        self.assertTrue(all("seconds" in e for e in s["frontier"]))
        self.assertGreater(invoke.call_args_list[1].args[2], 180)
        self.assertLessEqual(invoke.call_args_list[3].args[2], 180)

    def test_done_task_links_move_and_patch_is_reused(self):
        import hashlib

        (self.repo / "docs").mkdir()
        page = self.repo / "docs/guide.html"
        page.write_text('<a href="build.html#PB-1">task</a> <a href="build.html#PB-10">x</a>')
        self.verse_board()
        key, _, invoke, ask = self.hybrid_run(profile="verse")
        ask.side_effect = [answer("ok"), answer("ok") + " ", answer("ok")]
        invoke.side_effect = ["plan", answer("good")]
        with patch.object(build, "check", side_effect=lambda w, argv, *a, **k: (
            int(argv[1] == "check" and "good" in (w / "value.py").read_text()
                or "ok" in (w / "value.py").read_text()), "failed"
        )):
            self.assertEqual(build.execute(key)["status"], "blocked")
        folder = runner.RUNS / key
        digest = hashlib.sha256((folder / "pending.patch").read_bytes()).hexdigest()
        with self.assertRaises(ValueError):
            build.execute(key, retry_blocked="PB-1", reuse_sha="0" * 64)
        with self.assertRaises(ValueError):
            build.execute(key, reuse_sha=digest)
        asked = ask.call_count
        author = runner.load(key)["author"]
        invoke.side_effect = ['{"pass":true,"findings":[]}']
        with patch.object(build, "check", return_value=(0, "")):
            s = build.execute(key, retry_blocked="PB-1", reuse_sha=digest)
        self.assertEqual(s["status"], "finished")
        self.assertEqual(ask.call_count, asked)
        self.assertNotEqual(s["history"][-1]["reviewer"], author)
        self.assertNotIn("guide.html", invoke.call_args.args[1])
        self.assertEqual(
            git(folder / "repo", "show", s["head"] + ":docs/guide.html"),
            '<a href="done.html#PB-1">task</a> <a href="build.html#PB-10">x</a>',
        )
        self.assertEqual(
            git(folder / "repo", "show", s["head"] + ":value.py"), "good"
        )

    def test_good_patch_is_corrected_not_rewritten(self):
        (self.repo / "value.py").write_text("bad\n" + "# keep\n" * 20)
        self.verse_board()
        key, meter, invoke, ask = self.hybrid_run(profile="verse")
        meter.return_value["claude"] = meter.return_value["codex"]
        big = json.dumps(
            {
                "summary": "big",
                "edits": [
                    dict(path="value.py", start=1, end=1, text="good"),
                    dict(path="value.py", start=22, end=21, text="typo"),
                ],
            }
        )
        fix = json.dumps(
            {
                "summary": "fix",
                "edits": [dict(path="value.py", start=22, end=22, text="fixed")],
            }
        )
        # Local model fails twice, the subscription patch fails its browser test.
        ask.side_effect = [answer("a"), answer("b"), fix]
        approve = '{"pass":true,"findings":[]}'
        invoke.side_effect = ["plan", big]

        def gate(work, argv, limit, trusted, log=None):
            text = (work / "value.py").read_text()
            broken = argv[1] == "e2e" and "typo" in text
            return int(text[0] in "ab" and text[:3] != "bad" or broken), (
                "noise\n  1) e2e/a.e2e.ts:85:1 › preview\n    Error: wrong locator\n"
            )

        s = runner.load(key)
        s["cfg"]["repairs"] = 2
        runner.save(runner.RUNS / key, s)
        with patch.object(build, "check", side_effect=gate):
            s = build.execute(key)
            self.assertEqual(s["status"], "blocked")
            author = s["kept"]["authors"][0]
            invoke.side_effect = [approve]
            s = build.execute(key, retry_blocked="PB-1")
        self.assertEqual(s["status"], "finished")
        prompt = ask.call_args.args[0]
        self.assertIn("already applied in the supplied files", prompt)
        self.assertIn("wrong locator", prompt)
        self.assertNotIn("noise", prompt)
        self.assertIn("22|typo", prompt)
        text = git(runner.RUNS / key / "repo", "show", s["head"] + ":value.py")
        self.assertTrue(text.startswith("good") and text.endswith("fixed"))
        # The fix came from the local model, but the first author still cannot review.
        group = lambda r: s["cfg"]["hybrid"]["routes"][r]["model"]
        self.assertNotEqual(group(author), group(s["history"][-1]["reviewer"]))
        self.assertNotIn("kept", s)
