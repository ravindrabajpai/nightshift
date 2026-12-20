import argparse
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from localai import operations, runner


class Supervisor(unittest.TestCase):
    def test_switch_and_stop(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(runner, "RUNS", Path(tmp)),
        ):
            observed = []

            def serve(cfg, addr, control, then):
                observed.append(cfg["model"])
                mode = "switch" if len(observed) == 1 else "stop"
                cmd = argparse.Namespace(
                    mode=mode,
                    settings=operations.ROOT / "settings.toml",
                    model="deep",
                    endpoint=None,
                    then=None,
                )
                operations.server(cmd)
                self.assertTrue(control.exists())
                import json

                request = json.loads(control.read_text())
                control.unlink()
                return request["model"] if mode == "switch" else 0

            args = argparse.Namespace(
                mode="serve",
                settings=operations.ROOT / "settings.toml",
                model="fast",
                endpoint=None,
                then=None,
            )
            with patch.object(operations, "serve_one", side_effect=serve):
                self.assertEqual(operations.server(args), 0)
            self.assertIn("Qwen", observed[0])
            self.assertIn("Laguna", observed[1])
            args.mode = "stop"
            with self.assertRaisesRegex(ValueError, "No managed"):
                operations.server(args)

    def test_owns_process(self):
        proc = Mock()
        proc.poll.return_value = None
        with (
            patch.object(operations.socket, "socket"),
            patch.object(operations.subprocess, "Popen", return_value=proc),
            patch.object(operations, "probe", side_effect=TimeoutError),
        ):
            with self.assertRaises(TimeoutError):
                operations.serve_one(
                    {"model": "test", "server": {"command": ["fake"]}},
                    Mock(port=8000),
                    None,
                    None,
                )
            proc.terminate.assert_called_once()
