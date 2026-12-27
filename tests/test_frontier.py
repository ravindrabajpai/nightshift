"""Offline unit tests for the refactored single-worker frontier lifecycle manager."""

import argparse
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nightshift import cli, engine, evidence, frontier, git_ops, process, prompt, splash, storage, usage


def make_repo(path):
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "test@local"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=path, check=True)
    (path / "app.py").write_text("VALUE = 1\n")
    subprocess.run(["git", "add", "app.py"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-qm", "initial"], cwd=path, check=True)
    return git_ops.git(path, "rev-parse", "HEAD")


def opencode_events(text, *, session="ses_test123", input_tok=100, output_tok=40):
    return "\n".join([
        json.dumps({"type": "text", "sessionID": session, "part": {"text": text}}),
        json.dumps({
            "type": "step_finish",
            "sessionID": session,
            "part": {
                "id": "step_1",
                "tokens": {"input": input_tok, "output": output_tok, "reasoning": 5, "cache": {"read": 10, "write": 0}},
            },
        }),
    ])


def claude_qa_output(text):
    return json.dumps({
        "is_error": False,
        "subtype": "success",
        "result": text,
        "usage": {
            "input_tokens": 500,
            "output_tokens": 120,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 200,
        },
    })


class PlanAndPromptTests(unittest.TestCase):
    def test_parse_orders_ignores_fences_and_validates_sequence(self):
        md = (
            "Shared acceptance rules.\n\n"
            "```md\n## T99 · Inside fence\n```\n\n"
            "## T01 · First step\nDo part one.\n\n"
            "## T02 · Second step\nDo part two.\n"
        )
        shared, orders = frontier.parse_orders(md)
        self.assertIn("Shared acceptance rules.", shared)
        self.assertEqual(len(orders), 2)
        self.assertTrue(orders[0].startswith("## T01"))
        self.assertTrue(orders[1].startswith("## T02"))

        with self.assertRaises(ValueError):
            frontier.parse_orders("## T01 · One\nBody\n## T03 · Gap\nBody\n")
        with self.assertRaises(ValueError):
            frontier.parse_orders("## T01 · Empty\n")

    def test_routine_confirmation_filter(self):
        self.assertTrue(prompt.routine_confirmation("Edited app.py.\nShall I proceed with running the tests?"))
        self.assertFalse(prompt.routine_confirmation("Done.\nREADY"))
        self.assertFalse(prompt.routine_confirmation("Should I delete the database or reset git?"))

    def test_parse_report_and_missing_verdict(self):
        report, verdict = prompt.parse_report("All checks passed.\nREADY", {"READY", "BLOCKED"})
        self.assertEqual((report, verdict), ("All checks passed.", "READY"))
        with self.assertRaises(prompt.MissingVerdict):
            prompt.parse_report("All checks passed without verdict.", {"READY", "BLOCKED"})
        with self.assertRaises(ValueError):
            prompt.parse_report("READY\nREADY", {"READY", "BLOCKED"})


class SplashProbeTests(unittest.TestCase):
    def test_probe_supports_frontend_preparation_capacity(self):
        model_id = splash.default_model()
        models_resp = {
            "data": [{
                "id": model_id,
                "max_model_len": 1048576,
                "vision": True,
                "reasoning": {"efforts": ["low", "high", "max"]},
            }]
        }
        status_resp = {"ready": True, "memory_pressure": "normal", "frontend": {"preparation_capacity": 4}}
        with patch.object(splash, "request", side_effect=[models_resp, status_resp]):
            info = splash.probe()
        self.assertEqual(info["model"], model_id)
        self.assertEqual(info["context"], 1048576)
        self.assertEqual(info["capacity"], 4)
        self.assertTrue(info["ready"])

    def test_probe_rejects_missing_model(self):
        with patch.object(splash, "request", return_value={"data": [{"id": "other"}]}):
            with self.assertRaises(ValueError):
                splash.probe("mistralai/NemoChonk-Nano-95B-A7B-Preview")

    def test_serve_command_uses_default_mistral_nano(self):
        name, cmd = splash.serve_command()
        self.assertEqual(name, "mistralai/NemoChonk-Nano-95B-A7B-Preview")
        self.assertIn("--model", cmd)
        self.assertIn(name, cmd)

    def test_switch_profiles_and_list_models(self):
        with tempfile.TemporaryDirectory() as tmp:
            active_file = Path(tmp) / "active-profile"
            with patch.object(splash, "ACTIVE_FILE", active_file), patch.object(
                splash, "live_instance", return_value=None
            ):
                self.assertEqual(splash.active_name(), "mistral-nano")
                res = splash.switch("glimmer", restart=False)
                self.assertEqual(res["active"], "glimmer")
                self.assertEqual(res["model"], "meta-models/Muse-Glimmer-1.5-30B-GGUF:INT4-Q4_K")
                self.assertEqual(splash.active_name(), "glimmer")

                res2 = splash.switch("qwen4-35b", restart=False)
                self.assertEqual(res2["model"], "unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_M")
                listing = splash.list_profiles()
                self.assertEqual(listing["active"], "qwen4-35b")
                self.assertEqual([p["name"] for p in listing["profiles"]], ["mistral-nano", "glimmer", "qwen4-35b"])

                with self.assertRaises(ValueError):
                    splash.switch("unknown-model")


class LifecycleEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "project"
        self.rev = make_repo(self.repo)
        self.runs = self.root / "runs"
        self.plan_file = self.root / "plan.md"
        self.contract_file = self.root / "acceptance.md"
        self.plan_file.write_text(
            "Shared context.\n\n## T01 · Update value\nSet VALUE = 2.\n\n## T02 · Add helper\nAdd helper().\n"
        )
        self.contract_file.write_text("VALUE must be 2 and helper() must return 2.\n")
        self.args = argparse.Namespace(
            repo=self.repo,
            revision=self.rev,
            plan=self.plan_file,
            contract=self.contract_file,
            author="Antigravity",
            planner_seconds=12.5,
            check=["python3 -B -c 'import app; assert app.VALUE == 2'"],
            timeout=600,
            profile=splash.DEFAULT_PROFILE,
            qa_model="claude-opus-5-5",
            mistral_nano=True,
            continue_order=None,
            human=False,
            decision=None,
            renew=False,
            run=False,
            prepare=False,
            resume=None,
            status=None,
            watch=None,
            pause=None,
            resolve=None,
            attach=None,
        )
        self.patch_runs = patch.object(engine, "RUNS", self.runs)
        self.patch_runs.start()

    def tearDown(self):
        self.patch_runs.stop()
        self.tmp.cleanup()

    def _commit(self, work, filename, content, message):
        (work / filename).write_text(content)
        subprocess.run(["git", "add", filename], cwd=work, check=True)
        subprocess.run(["git", "commit", "-qm", message], cwd=work, check=True)

    def test_prepare_writes_mistral_nano_opencode_config(self):
        self.args.prepare = True
        self.assertEqual(frontier.run(self.args), 0)
        folder = next(self.runs.iterdir())
        cfg = json.loads((folder / "opencode.json").read_text())
        self.assertEqual(cfg["model"], "splash/mistralai/NemoChonk-Nano-95B-A7B-Preview#high")
        self.assertTrue((folder / "index.html").is_file())
        self.assertTrue((folder / "timing.json").is_file())

    def test_full_lifecycle_qa_fail_repair_and_pass(self):
        plan = frontier.load_plan(self.args)
        folder = engine.start(self.repo, plan)
        calls = []

        def fake_invoke(command, work, timeout, output):
            calls.append(command[0])
            if command[:2] == ["opencode", "run"]:
                n = sum(1 for c in calls if c == "opencode")
                if n == 1:
                    self._commit(work, "app.py", "VALUE = 2\n", "T01")
                    output.write_text(opencode_events("Implemented T01.\nREADY"))
                elif n == 2:
                    self._commit(work, "app.py", "VALUE = 2\ndef helper(): return 1\n", "T02")
                    output.write_text(opencode_events("Implemented T02.\nREADY"))
                else:
                    self._commit(work, "app.py", "VALUE = 2\ndef helper(): return 2\n", "repair")
                    output.write_text(opencode_events("Fixed helper().\nREADY"))
                return {"exit_code": 0, "status": "exited"}
            if command[0] == "claude":
                n = sum(1 for c in calls if c == "claude")
                verdict = "FAIL" if n == 1 else "PASS"
                msg = "BUG-1: helper returns 1 instead of 2." if n == 1 else "All acceptance checks pass."
                output.write_text(claude_qa_output(f"{msg}\n{verdict}"))
                return {"exit_code": 0, "signal": None}
            # Real check gate execution
            subprocess.run(command, cwd=work, check=True)
            output.write_text("ok\n")
            return {"exit_code": 0, "signal": None}

        with patch.object(process, "invoke", side_effect=fake_invoke):
            state = engine.execute(folder)
        self.assertEqual(state["status"], "finished")
        self.assertEqual(state["phase"], "UAT")
        self.assertEqual(state["round"], 2)
        summary = usage.summary(folder, state)
        self.assertEqual(summary["orders_completed"], 2)
        self.assertEqual(summary["claude_usage"]["total_tokens"], 1640)
        self.assertIn("finished", usage.human(summary))
        # Disposable QA copies must be deleted immediately after QA finishes.
        self.assertEqual(list(folder.glob("*-copy")), [])

    def test_storage_clean_removes_qa_copies_build_artifacts_and_old_finished_runs(self):
        # Create an older finished run with a leftover QA copy and build cache, plus an escalated run.
        old_run = self.runs / "batch-000000000001"
        (old_run / "01-1-001-qa-copy").mkdir(parents=True)
        (old_run / "01-1-001-qa-copy" / "blob").write_bytes(b"x" * 4096)
        (old_run / "batch.json").write_text(json.dumps({"status": "finished"}))

        esc_run = self.runs / "batch-000000000002"
        esc_run.mkdir(parents=True)
        (esc_run / "batch.json").write_text(json.dumps({"status": "escalated"}))
        (esc_run / "blob").write_bytes(b"y" * 4096)

        dry = storage.clean(self.runs, max_gb=0.0, keep=0, dry_run=True)
        self.assertEqual(dry["removed_qa_copies"], ["batch-000000000001/01-1-001-qa-copy"])
        self.assertEqual([r["run"] for r in dry["pruned_runs"]], ["batch-000000000001"])
        self.assertTrue(old_run.exists())

        real = storage.clean(self.runs, max_gb=0.0, keep=0, dry_run=False)
        self.assertEqual([r["run"] for r in real["pruned_runs"]], ["batch-000000000001"])
        self.assertFalse(old_run.exists())
        # Escalated runs are never auto-pruned.
        self.assertTrue(esc_run.exists())

    def test_enforce_budget_fails_fast_on_low_disk_space(self):
        with patch.object(storage.shutil, "disk_usage", return_value=type("U", (), {"free": 1024})()):
            with self.assertRaises(RuntimeError):
                storage.enforce_budget(self.runs, min_free_gb=10.0)

    def test_confirmation_auto_continues_and_escalation_resolves(self):
        plan = frontier.load_plan(self.args)
        folder = engine.start(self.repo, plan)
        turn = {"n": 0}

        def fake_invoke(command, work, timeout, output):
            turn["n"] += 1
            if turn["n"] == 1:
                output.write_text(opencode_events("Drafted changes.\nShall I proceed with the tests?"))
            elif turn["n"] == 2:
                self.assertIn("--session", command)
                output.write_text(opencode_events("Missing API spec.\nBLOCKED"))
            return {"exit_code": 0, "status": "exited"}

        with patch.object(process, "invoke", side_effect=fake_invoke):
            state = engine.execute(folder)
        self.assertEqual(turn["n"], 2)
        self.assertEqual(state["status"], "escalated")

        resolved = engine.resolve(folder, decision="Use default schema.", renew=False)
        self.assertEqual(resolved["status"], "paused")
        self.assertEqual(resolved["decisions"], ["Use default schema."])

    def test_cli_probe_and_pause(self):
        plan = frontier.load_plan(self.args)
        folder = engine.start(self.repo, plan)
        self.assertEqual(cli.run(["pause", folder.name]), 0)
        self.assertTrue((folder / "pause").exists())
        with patch.object(splash, "probe", return_value={"ready": True, "model": "test"}):
            self.assertEqual(cli.run(["probe"]), 0)


if __name__ == "__main__":
    unittest.main()
