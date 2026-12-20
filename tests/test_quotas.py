import tomllib
import unittest

from localai import hybrid, quotas
from localai.projects import ROOT


class Limits(unittest.TestCase):
    def setUp(self):
        self.policy = tomllib.loads((ROOT / "settings.toml").read_text())["hybrid"]
        quotas.validate(self.policy)
        self.windows = {
            "5h": quotas.window(25, 4102444800),
            "weekly": quotas.window(76, 4102444800),
        }

    def test_limits(self):
        p = self.policy
        self.assertEqual(quotas.margin(self.windows, p, "codex"), 1)
        p["limits"]["codex"] = 79
        self.assertIsNone(hybrid.choose(p, "review", {"codex": self.windows}, [], None))
        self.assertEqual(
            hybrid.choose(p, "review", {"agy": self.windows}, [], "neon"), "carbon"
        )
        self.windows["5h"]["used"] = 80
        self.assertIsNone(hybrid.choose(p, "plan", {"agy": self.windows}, [], None))
        self.assertIsNone(quotas.margin({}, p, "agy"))

    def test_codex(self):
        bucket = {
            "primary": dict(
                windowDurationMins=300, usedPercent=25, resetsAt=4102444800
            ),
            "secondary": dict(
                windowDurationMins=10080, usedPercent=76, resetsAt=4102444800
            ),
        }
        data = {"rateLimitsByLimitId": {"codex": bucket, "other": {}}}
        self.assertEqual(quotas.parse("codex", data), self.windows)
        bucket["primary"]["resetsAt"] = 1
        self.assertIn("unavailable", quotas.available("codex", data))

    def test_agy(self):
        buckets = [
            {"id": "gemini-5h", "remaining_fraction": 1},
            {
                "id": "gemini-weekly",
                "remaining_fraction": 0.2,
                "reset_time": "2100-01-01T00:00:00Z",
            },
        ]
        data = {
            "status": "SUCCESS",
            "command": {"data": {"groups": [{"buckets": buckets}]}},
        }
        self.assertEqual(quotas.parse("agy", data)["weekly"]["used"], 80)
        self.assertIn("unavailable", quotas.available("agy-opus", data))
        buckets[0]["disabled"] = True
        self.assertIn("unavailable", quotas.available("agy", data))

    def test_claude(self):
        data = dict(
            subscription_type="pro",
            rate_limits_available=True,
            rate_limits={
                k: dict(used_percentage=v, resets_at=4102444800)
                for k, v in [("five_hour", 25), ("seven_day", 76)]
            },
        )
        self.assertEqual(quotas.parse("claude", data), self.windows)

    def test_cli_envelopes(self):
        import json
        from pathlib import Path
        from unittest.mock import patch

        def run(argv, cwd, timeout, prompt, env, separate):
            self.assertNotIn("OPENAI_API_KEY", env)
            self.assertNotIn("data", argv)
            if argv[0] == "codex":
                self.assertIn("read-only", argv)
                Path(argv[argv.index("-o") + 1]).write_text("ok")
                return 0, ""
            self.assertEqual(
                json.loads(prompt)["message"]["content"][0]["text"], "data"
            )
            return 0, json.dumps(
                {"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}
            )

        with patch("localai.workers.command", side_effect=run):
            for route in self.policy["routes"].values():
                self.assertEqual(hybrid.invoke(route, "data", 1), "ok")
