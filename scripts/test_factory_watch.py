"""Tests for the factory watch decisions. Run: python3 -m unittest scripts/test_factory_watch.py"""

import contextlib
import io
import pathlib
import sys
import subprocess
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import factory_watch as watch  # noqa: E402

RED = {"state": "failure", "target_url": "https://github.com/o/r/actions/runs/5"}
CODE = {"result": "red", "kind": "code", "step": "APK build", "signature": "9fa64980fa2a"}


def job(number, state, signature="9fa64980fa2a"):
    return {"number": number, "state": state, "title": "Codex: factory repair r [factory " + signature + "]"}


class FactoryWatchTests(unittest.TestCase):
    def test_green_running_or_missing_needs_nothing(self):
        for status in (None, {"state": "success"}, {"state": "pending"}):
            self.assertEqual(watch.decide("r", status, CODE, 1, [])["action"], "none")

    def test_network_trouble_is_rerun_once_without_a_model(self):
        infra = {**CODE, "kind": "infra"}
        self.assertEqual(watch.decide("r", RED, infra, 1, [])["action"], "rerun")
        self.assertEqual(watch.decide("r", RED, infra, 2, [])["action"], "none")
        self.assertEqual(watch.decide("r", {"state": "error"}, None, 1, [])["action"], "rerun")

    def test_code_failure_files_one_job_and_never_duplicates(self):
        first = watch.decide("r", RED, CODE, 1, [])
        self.assertEqual((first["action"], first["signature"]), ("file", "9fa64980fa2a"))
        self.assertEqual(watch.decide("r", RED, CODE, 1, [job(1, "open")])["action"], "none")
        other = watch.decide("r", RED, CODE, 1, [job(1, "open", "aaaaaaaaaaaa")])
        self.assertEqual(other["action"], "file")

    def test_same_failure_three_times_goes_to_the_owner(self):
        tried = [job(1, "closed"), job(2, "closed"), job(3, "closed")]
        decision = watch.decide("r", RED, CODE, 1, tried)
        self.assertEqual(decision["action"], "escalate")
        self.assertEqual(decision["issues"], [1, 2, 3])
        self.assertEqual(watch.decide("r", RED, CODE, 1, tried[:2])["action"], "file")

    def test_job_body_targets_the_repo_and_keeps_private_error_text_out(self):
        decision = watch.decide("r", RED, {**CODE, "digest": "secret private line"}, 1, [])
        body = watch.job_body("deepseek-phone-bridge", "c" * 40, decision, RED["target_url"])
        self.assertTrue(body.startswith("Repository: someonee12345678-hue/deepseek-phone-bridge\n"))
        self.assertNotIn("secret private line", body)
        self.assertIn("9fa64980fa2a", body)
        self.assertIn("Do not weaken", body)
        image = watch.job_body("r", "c" * 40, {**decision, "kind": "environment"}, "")
        self.assertIn("factory/Dockerfile", image)

    def test_a_run_stands_in_for_an_unreadable_commit_status(self):
        done = watch.status_from_run({"status": "completed", "conclusion": "failure",
                                              "html_url": "https://github.com/o/r/actions/runs/7"})
        self.assertEqual(done, {"state": "failure", "target_url": "https://github.com/o/r/actions/runs/7"})
        self.assertEqual(watch.status_from_run({"status": "in_progress"})["state"], "pending")
        self.assertEqual(watch.status_from_run({"status": "completed", "conclusion": "cancelled"})["state"],
                         "error")

    def test_skip_reason_names_the_endpoint_but_no_response_text(self):
        error = subprocess.CalledProcessError(1, ["gh", "api", "repos/o/r/commits/abc/status"],
                                              stderr="gh: Resource not accessible (HTTP 403) secret-ish body")
        self.assertEqual(watch.why(error), "HTTP 403 on repos/o/r/commits/abc/status")

    def test_opencode_task_is_one_safe_line(self):
        decision = watch.decide("Opencode-", RED, {**CODE, "step": "harvest tests; rm -rf /"}, 1, [])
        task = watch.opencode_task(decision)
        self.assertNotIn(";", task)
        self.assertNotIn("\n", task)
        self.assertIn("9fa64980fa2a", task)
        self.assertIn("Opencode-", watch.OPENCODE_LANE)
        self.assertNotIn("deepseek-phone-bridge", watch.OPENCODE_LANE)


class FakeGh:
    """Answers the watch's gh calls; any run read or rerun is refused with HTTP 403."""

    def __init__(self, state):
        self.state, self.calls = state, []

    def __call__(self, *args):
        self.calls.append(args)
        path = next((a for a in args if isinstance(a, str) and a.startswith("repos/")), "")
        if "/actions/runs/" in path:
            raise subprocess.CalledProcessError(1, ["gh", *args], stderr="HTTP 403")
        if path.endswith("/commits/main"):
            return "c" * 40
        if path.endswith("/status"):
            return ('{"statuses": [{"context": "Factory", "state": "' + self.state
                    + '", "target_url": "https://github.com/o/r/actions/runs/5"}]}')
        if path.endswith("/issues") and "-f" in args:
            return "7"
        return ""


class WatchMainTests(unittest.TestCase):
    def run_main(self, state):
        fake, real = FakeGh(state), watch.gh
        watch.gh = fake
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                watch.main()
        finally:
            watch.gh = real
        return fake.calls, out.getvalue()

    def test_green_main_is_read_from_the_status_alone(self):
        calls, out = self.run_main("success")
        self.assertFalse([c for c in calls if any("/actions/runs/" in str(a) for a in c)])
        self.assertIn("deepseek-phone-bridge: none", out)

    def test_red_main_with_an_unreadable_run_still_gets_a_repair_job(self):
        calls, out = self.run_main("failure")
        self.assertIn("deepseek-phone-bridge: file", out)
        self.assertNotIn("skipped", out)
        filed = [c for c in calls if "title=Codex: factory repair deepseek-phone-bridge" in " ".join(map(str, c))]
        self.assertEqual(len(filed), 1)


if __name__ == "__main__":
    unittest.main()
