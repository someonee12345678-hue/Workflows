"""Tests for the lane budget. Run: python3 -B -m unittest scripts/test_lane_budget.py"""

import datetime
import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import lane_budget as budget  # noqa: E402

LIMITS = json.loads((pathlib.Path(__file__).resolve().parent.parent / "factory/limits.json").read_text())
NOON = datetime.datetime(2026, 12, 11, 12, 0, tzinfo=datetime.timezone.utc)


class LaneBudgetTests(unittest.TestCase):
    def test_lane_names_come_from_commands_and_models(self):
        self.assertEqual(budget.lane_name("codex --ask-for-approval never exec --json"), "codex")
        self.assertEqual(budget.lane_name("opencode run -m groq/openai/gpt-oss-120b"), "groq")
        self.assertEqual(budget.lane_name("opencode run -m nvidia/minimaxai/minimax-m3.1-flash"), "nvidia")
        self.assertEqual(budget.lane_name("opencode run -m google/gemini-2.5-flash"), "gemini")
        self.assertEqual(budget.lane_name("opencode run -m opencode/deepseek-v4.1-flash-free"), "zen")
        self.assertEqual(budget.lane_name("google"), "")
        self.assertEqual(budget.lane_name("opencode"), "")
        self.assertEqual(budget.lane_name("groq"), "groq")
        self.assertEqual(budget.lane_name("jules"), "")

    def test_groq_is_skipped_before_its_daily_token_limit(self):
        ledger = {}
        self.assertIn("groq", budget.plan(LIMITS, ledger, ["groq"], NOON)["ok"])
        for _ in range(2):
            budget.record(LIMITS, ledger, "groq", NOON)
        # 2 jobs x 60,000 estimated tokens = 120,000; a third would pass 80% of 200,000.
        result = budget.plan(LIMITS, ledger, ["groq", "nvidia"], NOON)
        self.assertEqual(result["ok"], ["nvidia"])
        self.assertIn("200000 tokens a day", result["skipped"]["groq"])
        tomorrow = NOON + datetime.timedelta(days=1)
        self.assertIn("groq", budget.plan(LIMITS, ledger, ["groq"], tomorrow)["ok"])

    def test_a_reported_limit_rests_the_lane_for_the_wait_it_gave(self):
        ledger = {}
        budget.record(LIMITS, ledger, "groq", NOON, down_text="Rate limit reached ... Please try again in 7m12.5s.")
        self.assertNotIn("groq", budget.plan(LIMITS, ledger, ["groq"], NOON + datetime.timedelta(minutes=5))["ok"])
        self.assertIn("groq", budget.plan(LIMITS, ledger, ["groq"], NOON + datetime.timedelta(minutes=8))["ok"])

    def test_a_daily_gemini_limit_rests_until_midnight_pacific(self):
        ledger = {}
        budget.record(LIMITS, ledger, "gemini", NOON, down_text="429 Quota exceeded for metric ... PerDay")
        until = budget.parse_time(ledger["lanes"]["gemini"]["cooldown_until"])
        self.assertEqual(until, datetime.datetime(2026, 12, 12, 8, 0, tzinfo=datetime.timezone.utc))

    def test_codex_is_skipped_while_its_own_window_is_nearly_used(self):
        later = budget.iso(NOON + datetime.timedelta(hours=2))
        ledger = {"codex": {"primary": {"used_percent": 85.0, "resets_at": later},
                            "secondary": {"used_percent": 20.0, "resets_at": later}}}
        result = budget.plan(LIMITS, ledger, ["codex", "nvidia"], NOON)
        self.assertEqual(result["ok"], ["nvidia"])
        self.assertIn("5-hour window 85.0% used", result["skipped"]["codex"])
        self.assertIn("codex", budget.plan(LIMITS, ledger, ["codex"], NOON + datetime.timedelta(hours=3))["ok"])

    def test_codex_windows_are_read_from_its_session_file(self):
        with tempfile.TemporaryDirectory() as home:
            folder = pathlib.Path(home, "sessions/2026/12/11")
            folder.mkdir(parents=True)
            event = {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
                "primary": {"used_percent": 42, "window_minutes": 300, "resets_at": 1797040000},
                "secondary": {"used_percent": 18.5, "window_minutes": 10080, "resets_in_seconds": 3600}}}}
            (folder / "rollout-1.jsonl").write_text('{"type":"session_meta"}\n' + json.dumps(event) + "\n")
            windows = budget.codex_windows(home)
        self.assertEqual(windows["primary"]["used_percent"], 42.0)
        self.assertEqual(windows["primary"]["window_minutes"], 300)
        self.assertTrue(windows["primary"]["resets_at"].startswith("2026-"))
        self.assertEqual(windows["secondary"]["used_percent"], 18.5)
        self.assertIsNotNone(windows["secondary"]["resets_at"])

    def test_codex_hitting_its_limit_rests_until_its_window_resets(self):
        reset = budget.iso(NOON + datetime.timedelta(hours=3))
        ledger = {"codex": {"primary": {"used_percent": 100, "resets_at": reset}}}
        budget.record(LIMITS, ledger, "codex", NOON, down_text="usage limit reached")
        self.assertEqual(ledger["lanes"]["codex"]["cooldown_until"], reset)

    def test_report_is_one_line_with_estimates_marked(self):
        ledger = {}
        budget.record(LIMITS, ledger, "groq", NOON)
        budget.record(LIMITS, ledger, "codex", NOON, tokens=12000)
        ledger["codex"] = {"primary": {"used_percent": 42.0, "resets_at": budget.iso(NOON)}}
        line = budget.report(LIMITS, ledger, "2026-12-11")
        self.assertNotIn("\n", line)
        self.assertIn("Groq: 1 job, ~60,000 of 200,000 tokens (estimated)", line)
        self.assertIn("Codex: 1 job, now 5-hour 42.0% used", line)

    def test_command_line_keeps_the_ledger_between_runs(self):
        with tempfile.TemporaryDirectory() as folder:
            limits = str(pathlib.Path(__file__).resolve().parent.parent / "factory/limits.json")
            ledger = str(pathlib.Path(folder, "ledger.json"))
            down = pathlib.Path(folder, "down.txt")
            down.write_text("429 tokens per day (TPD): Limit 200000")
            budget.main(["record", "--limits", limits, "--ledger", ledger,
                         "--lane", "opencode run -m groq/openai/gpt-oss-120b", "--down-file", str(down)])
            saved = json.loads(pathlib.Path(ledger).read_text())
            self.assertEqual(saved["lanes"]["groq"]["last_down"], "daily limit")
            pathlib.Path(ledger).write_text("not json")
            budget.main(["record", "--limits", limits, "--ledger", ledger, "--lane", "nvidia"])
            self.assertIn("days", json.loads(pathlib.Path(ledger).read_text()))


if __name__ == "__main__":
    unittest.main()
