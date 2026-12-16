"""Tests for the run-until-refused window (Micah, 16 Dec 2026: "Keep running it until you can't.")."""

import datetime
import json
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import codex_meter as meter  # noqa: E402
import lane_budget as budget  # noqa: E402

LIMITS = json.loads((pathlib.Path(__file__).resolve().parent.parent / "factory/limits.json").read_text())
UTC = datetime.timezone.utc
WINDOW = {"from": "2026-12-16T22:00:00Z", "until": "2026-12-20T15:00:30Z", "why": "test"}
INSIDE = datetime.datetime(2026, 12, 17, 3, 0, tzinfo=UTC)
BEFORE = datetime.datetime(2026, 12, 16, 21, 0, tzinfo=UTC)
AFTER = datetime.datetime(2026, 12, 20, 16, 0, tzinfo=UTC)


def limits_with(window):
    codex = dict(LIMITS["lanes"]["codex"], five_hour_stop_percent=80, weekly_stop_percent=90)
    codex.pop("run_until_refused", None)
    if window is not None:
        codex["run_until_refused"] = window
    return dict(LIMITS, lanes=dict(LIMITS["lanes"], codex=codex))


def ledger_at(weekly, reset):
    return {"codex": {"primary": {"used_percent": 12.0, "resets_at": budget.iso(reset)},
                      "secondary": {"used_percent": weekly, "resets_at": budget.iso(reset)}}}


class UntilRefusedTests(unittest.TestCase):
    def test_codex_keeps_jobs_past_the_weekly_stop_inside_the_window(self):
        reset = datetime.datetime(2026, 12, 20, 15, 0, tzinfo=UTC)
        plan = budget.plan(limits_with(WINDOW), ledger_at(91.0, reset), ["codex"], INSIDE)
        self.assertEqual(plan["ok"], ["codex"])

    def test_a_used_up_window_still_stops_codex_inside_the_window(self):
        reset = datetime.datetime(2026, 12, 20, 15, 0, tzinfo=UTC)
        plan = budget.plan(limits_with(WINDOW), ledger_at(100.0, reset), ["codex"], INSIDE)
        self.assertEqual(plan["ok"], [])
        self.assertIn("weekly window 100.0% used", plan["skipped"]["codex"])

    def test_stop_lines_apply_before_and_after_the_window(self):
        reset = datetime.datetime(2026, 12, 27, 15, 0, tzinfo=UTC)
        for moment in (BEFORE, AFTER):
            plan = budget.plan(limits_with(WINDOW), ledger_at(91.0, reset), ["codex"], moment)
            self.assertEqual(plan["ok"], [], moment)

    def test_no_entry_or_unreadable_times_change_nothing(self):
        reset = datetime.datetime(2026, 12, 20, 15, 0, tzinfo=UTC)
        for window in (None, {"from": "soon", "until": "later"}, "yes"):
            plan = budget.plan(limits_with(window), ledger_at(91.0, reset), ["codex"], INSIDE)
            self.assertEqual(plan["ok"], [], window)

    def test_helper_leaves_the_given_limits_unchanged(self):
        limits = limits_with(WINDOW)
        lifted = budget.until_refused_limits(limits, INSIDE)
        self.assertEqual(lifted["lanes"]["codex"]["weekly_stop_percent"], 100)
        self.assertEqual(limits["lanes"]["codex"]["weekly_stop_percent"], 90)
        self.assertIs(budget.until_refused_limits(limits, AFTER), limits)

    def test_meter_says_room_inside_the_window_and_out_at_100(self):
        reset = budget.iso(datetime.datetime(2026, 12, 20, 15, 0, tzinfo=UTC))
        windows = {"primary": {"used_percent": 12.0, "resets_at": reset},
                   "secondary": {"used_percent": 91.0, "resets_at": reset}}
        self.assertEqual(meter.state_of(windows, limits_with(WINDOW), INSIDE)[0], "room")
        self.assertEqual(meter.state_of(windows, limits_with(WINDOW), BEFORE)[0], "low")
        windows["secondary"]["used_percent"] = 100.0
        self.assertEqual(meter.state_of(windows, limits_with(WINDOW), INSIDE)[0], "out")

    def test_the_real_limits_file_opens_the_window_until_the_weekly_reset(self):
        window = LIMITS["lanes"]["codex"]["run_until_refused"]
        self.assertEqual(budget.parse_time(window["until"]),
                         datetime.datetime(2026, 12, 20, 15, 0, 30, tzinfo=UTC))
        self.assertEqual(LIMITS["lanes"]["codex"]["weekly_stop_percent"], 90)


if __name__ == "__main__":
    unittest.main()
