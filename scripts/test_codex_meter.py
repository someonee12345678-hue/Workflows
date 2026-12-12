"""Tests for the Codex usage meter. Run: python3 -B -m unittest scripts/test_codex_meter.py

Fakes only, no network, made-up sign-ins. The token must never appear in any output,
ledger entry or issue text.
"""

import datetime
import io
import json
import pathlib
import sys
import tempfile
import unittest
import urllib.error

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import codex_meter as meter  # noqa: E402
import lane_budget as budget  # noqa: E402

LIMITS = json.loads((pathlib.Path(__file__).resolve().parent.parent / "factory/limits.json").read_text())
NOON = datetime.datetime(2026, 12, 12, 12, 0, tzinfo=datetime.timezone.utc)
TOKEN = "made-up-token-never-print-this"
AUTH = json.dumps({"tokens": {"access_token": TOKEN, "account_id": "made-up-account"}})


def opener_for(payload, seen=None):
    def opener(request, timeout=30):
        if seen is not None:
            seen.append(request)
        return io.BytesIO(json.dumps(payload).encode())
    return opener


def opener_raising(error):
    def opener(request, timeout=30):
        raise error
    return opener


def http_error(code):
    return urllib.error.HTTPError(meter.USAGE_URL, code, "no", {}, None)


PAGE_SHAPE = {"rate_limit": {
    "primary_window": {"used_percent": 42, "limit_window_seconds": 18000,
                       "reset_at": int((NOON + datetime.timedelta(hours=2)).timestamp())},
    "secondary_window": {"used_percent": 96, "limit_window_seconds": 604800,
                         "reset_after_seconds": 5 * 24 * 3600},
    "limit_reached": False, "allowed": True}}

EVENT_SHAPE = {"rate_limits": {
    "primary": {"used_percent": 100, "window_minutes": 300,
                "resets_at": (NOON + datetime.timedelta(hours=1)).isoformat()},
    "secondary": {"used_percent": 55, "window_minutes": 10080,
                  "resets_at": (NOON + datetime.timedelta(days=3)).isoformat()}}}


class CodexMeterTests(unittest.TestCase):
    def test_page_shape_windows_and_headers(self):
        seen = []
        ledger = {}
        result = meter.read(LIMITS, ledger, AUTH, NOON, opener=opener_for(PAGE_SHAPE, seen))
        self.assertEqual(ledger["codex"]["primary"]["used_percent"], 42.0)
        self.assertEqual(ledger["codex"]["primary"]["window_minutes"], 300)
        self.assertEqual(ledger["codex"]["secondary"]["used_percent"], 96.0)
        self.assertEqual(ledger["codex"]["secondary"]["window_minutes"], 10080)
        # Weekly 96% is past the 90% stop line: low, skipped, back at the weekly reset.
        self.assertEqual(result["state"], "low")
        self.assertIn("weekly window 96.0% used", result["line"])
        headers = {k.lower(): v for k, v in seen[0].header_items()}
        self.assertEqual(headers["authorization"], "Bearer " + TOKEN)
        self.assertEqual(headers["chatgpt-account-id"], "made-up-account")
        self.assertEqual(headers["user-agent"], "codex-cli")
        self.assertEqual(headers["oai-product-sku"], "codex")

    def test_event_shape_and_limit_reached_counts_as_out(self):
        ledger = {}
        result = meter.read(LIMITS, ledger, AUTH, NOON, opener=opener_for(EVENT_SHAPE))
        self.assertEqual(result["state"], "out")
        self.assertEqual(result["transition"], "became_out")
        payload = {"rate_limit": {"primary_window": {"used_percent": 30,
                                                     "limit_window_seconds": 18000},
                                  "secondary_window": {"used_percent": 40,
                                                       "limit_window_seconds": 604800},
                                  "limit_reached": True, "allowed": False}}
        ledger = {}
        result = meter.read(LIMITS, ledger, AUTH, NOON, opener=opener_for(payload))
        self.assertEqual(result["state"], "out")
        self.assertEqual(ledger["codex"]["secondary"]["used_percent"], 100.0)

    def test_stop_lines_come_from_limits(self):
        for primary, secondary, state in ((79, 89, "room"), (80, 10, "low"),
                                          (10, 90, "low"), (100, 10, "out")):
            payload = {"rate_limit": {
                "primary_window": {"used_percent": primary, "limit_window_seconds": 18000,
                                   "reset_after_seconds": 3600},
                "secondary_window": {"used_percent": secondary, "limit_window_seconds": 604800,
                                     "reset_after_seconds": 86400}}}
            result = meter.read(LIMITS, {}, AUTH, NOON, opener=opener_for(payload))
            self.assertEqual(result["state"], state, (primary, secondary))

    def test_meter_reading_makes_lane_budget_skip_codex(self):
        ledger = {}
        meter.read(LIMITS, ledger, AUTH, NOON, opener=opener_for(PAGE_SHAPE))
        plan = budget.plan(LIMITS, ledger, ["codex"], NOON)
        self.assertEqual(plan["ok"], [])
        self.assertIn("weekly window 96.0% used", plan["skipped"]["codex"])

    def test_401_and_other_failures_fall_back_without_clearing(self):
        ledger = {"codex": {"primary": {"used_percent": 10.0, "window_minutes": 300,
                                        "resets_at": None}}}
        result = meter.read(LIMITS, ledger, AUTH, NOON, opener=opener_raising(http_error(401)))
        self.assertEqual(result["state"], "unknown")
        self.assertIn("401", result["error"])
        self.assertEqual(ledger["codex"]["primary"]["used_percent"], 10.0)
        for code in (403, 429, 500):
            result = meter.read(LIMITS, {}, AUTH, NOON, opener=opener_raising(http_error(code)))
            self.assertEqual(result["state"], "unknown")
            self.assertIn(str(code), result["error"])
        result = meter.read(LIMITS, {}, AUTH, NOON,
                            opener=opener_raising(urllib.error.URLError("down")))
        self.assertEqual(result["state"], "unknown")
        result = meter.read(LIMITS, {}, AUTH, NOON, opener=opener_for({"surprise": True}))
        self.assertEqual(result["state"], "unknown")

    def test_broken_or_api_key_sign_in(self):
        for raw in ("", "not json", "{}", json.dumps({"OPENAI_API_KEY": "made-up"}),
                    json.dumps({"tokens": {"access_token": ""}})):
            self.assertIsNone(meter.read_auth(raw))
            result = meter.read(LIMITS, {}, raw, NOON, opener=opener_for(PAGE_SHAPE))
            self.assertEqual(result["state"], "unknown")
            self.assertIn("sign-in", result["error"])

    def test_token_never_in_output_ledger_or_issue(self):
        ledger = {}
        result = meter.read(LIMITS, ledger, AUTH, NOON, opener=opener_for(PAGE_SHAPE))
        body = meter.issue_body(result, NOON, queue_count=2)
        for text in (result["line"], body, meter.title_for(result["state"], result["back_at"]),
                     json.dumps(ledger), json.dumps(result)):
            self.assertNotIn(TOKEN, text)
            self.assertNotIn("made-up-account", text)
        ledger = {}
        result = meter.read(LIMITS, ledger, AUTH, NOON, opener=opener_raising(http_error(401)))
        self.assertNotIn(TOKEN, json.dumps(ledger) + json.dumps(result))

    def test_transitions_only_on_out_and_back(self):
        ledger = {}
        room = {"rate_limit": {"primary_window": {"used_percent": 1,
                                                  "limit_window_seconds": 18000}}}
        self.assertEqual(meter.read(LIMITS, ledger, AUTH, NOON,
                                    opener=opener_for(EVENT_SHAPE))["transition"], "became_out")
        self.assertEqual(meter.read(LIMITS, ledger, AUTH, NOON,
                                    opener=opener_for(EVENT_SHAPE))["transition"], "")
        self.assertEqual(meter.read(LIMITS, ledger, AUTH, NOON,
                                    opener=opener_raising(http_error(401)))["transition"], "")
        self.assertEqual(meter.read(LIMITS, ledger, AUTH, NOON,
                                    opener=opener_for(room))["transition"], "came_back")
        self.assertEqual(meter.read(LIMITS, ledger, AUTH, NOON,
                                    opener=opener_for(room))["transition"], "")

    def test_unreadable_for_six_hours_is_flagged(self):
        ledger = {}
        first = meter.read(LIMITS, ledger, AUTH, NOON, opener=opener_raising(http_error(403)))
        self.assertFalse(first["unreadable_over_6h"])
        later = NOON + datetime.timedelta(hours=6, minutes=1)
        result = meter.read(LIMITS, ledger, AUTH, later, opener=opener_raising(http_error(403)))
        self.assertTrue(result["unreadable_over_6h"])
        self.assertIn("over 6 hours", meter.issue_body(result, later))
        good = meter.read(LIMITS, ledger, AUTH, later, opener=opener_for(PAGE_SHAPE))
        self.assertFalse(good["unreadable_over_6h"])
        self.assertIsNone(ledger["codex_meter"]["unreadable_since"])

    def test_title_and_body_chain(self):
        ledger = {}
        result = meter.read(LIMITS, ledger, AUTH, NOON, opener=opener_for(EVENT_SHAPE))
        self.assertTrue(meter.title_for(result["state"], result["back_at"])
                        .startswith("Codex meter: Codex OUT, back "))
        body = meter.issue_body(result, NOON, queue_count=3)
        self.assertIn("label muse-lane", body)
        self.assertIn("ChatGPT, which Micah runs by hand", body)
        self.assertIn("Codex CI jobs waiting: 3.", body)
        for banned in ("Copilot", "Gemini", "OpenCode"):
            self.assertNotIn(banned, body)

    def test_command_line_writes_ledger_and_out(self):
        with tempfile.TemporaryDirectory() as folder:
            limits = str(pathlib.Path(__file__).resolve().parent.parent / "factory/limits.json")
            ledger = str(pathlib.Path(folder, "ledger.json"))
            out = str(pathlib.Path(folder, "meter.json"))
            # No sign-in in the environment: a clean "can't read", exit 0, files written.
            import os
            old = os.environ.pop("CODEX_AUTH_JSON", None)
            try:
                self.assertEqual(meter.main(["read", "--limits", limits, "--ledger", ledger,
                                             "--out", out, "--queue-count", "1"]), 0)
            finally:
                if old is not None:
                    os.environ["CODEX_AUTH_JSON"] = old
            saved = json.loads(pathlib.Path(out).read_text())
            self.assertEqual(saved["state"], "unknown")
            self.assertIn("title", saved)
            self.assertIn("body", saved)
            self.assertIn("codex_meter", json.loads(pathlib.Path(ledger).read_text()))


if __name__ == "__main__":
    unittest.main()
