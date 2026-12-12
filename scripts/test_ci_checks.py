"""Tests for apccs #428 and #429 (Codex CI errors, workflow-file jobs, sign-in notice,
phone check, Codex sub-agents). Fakes only, no network.

Run: python3 -B -m unittest scripts/test_ci_checks.py  (or python3 scripts/test_ci_checks.py)
"""

import datetime
import json
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
import zoneinfo

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import ci_checks as checks  # noqa: E402
import lane_budget as budget  # noqa: E402

LIMITS = json.loads((ROOT / "factory/limits.json").read_text())
WORKFLOWS = ROOT / ".github/workflows"
NOON = datetime.datetime(2026, 12, 12, 20, 0, tzinfo=datetime.timezone.utc)


def done(args, code=0, out="", err=""):
    return subprocess.CompletedProcess(args, code, out, err)


class FakeGit:
    """Answers git and gh calls the way GitHub did on 10-11 Dec 2026, from a script."""

    def __init__(self, changed, push_error="", pr_answers=()):
        self.changed, self.push_error = changed, push_error
        self.pr_answers = list(pr_answers) or [(0, "https://github.com/o/r/pull/9", "")]
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        if args[:2] == ["git", "diff"]:
            return done(args, out="\n".join(self.changed) + "\n")
        if args[:2] == ["git", "push"]:
            return done(args, 1 if self.push_error else 0, err=self.push_error)
        if args[:2] == ["git", "format-patch"]:
            return done(args, out="From abc Mon Sep 17 00:00:00 2001\nSubject: [PATCH] job\n")
        if args[:3] == ["gh", "pr", "create"]:
            code, out, err = self.pr_answers.pop(0) if len(self.pr_answers) > 1 else self.pr_answers[0]
            return done(args, code, out, err)
        raise AssertionError("unexpected call " + " ".join(args))


REFUSED_WORKFLOW_PUSH = (
    "To https://x-access-token:ghs_abcdefghijklmnopqrstuvwxyz0123@github.com/o/r.git\n"
    " ! [remote rejected] HEAD -> codex-ci/396 (refusing to allow a Personal Access Token to create or "
    "update workflow `.github/workflows/factory.yml` without `workflow` scope)\n"
    "error: failed to push some refs")


class ScrubTests(unittest.TestCase):
    def test_tokens_credentials_and_addresses_are_removed(self):
        # Documentation-only address ranges (RFC 5737, RFC 3849), built here so none is stored.
        four, six = ".".join(["192", "0", "2", "7"]), ":".join(["2001", "db8", "", "7"])
        text = ("token=ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 github_pat_11AAAAAAA0abcdefghijklmnop_qrstuv "
                "Authorization: Bearer abc.def.ghi https://user:pa55@github.com/o/r " + four + " "
                + six + " sk-proj-abcdefghijklmnop eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.sig")
        clean = checks.scrub(text)
        for leaked in ("ghp_", "github_pat_", "abc.def.ghi", "pa55", four, "db8", "sk-proj", "eyJ"):
            self.assertNotIn(leaked, clean)

    def test_github_words_stay_readable_and_are_cut_to_300(self):
        clean = checks.scrub(REFUSED_WORKFLOW_PUSH)
        self.assertIn("refusing to allow a Personal Access Token to create or update workflow", clean)
        self.assertNotIn("ghs_", clean)
        self.assertEqual(len(checks.scrub("x " * 400)), 300)
        self.assertNotIn("```", checks.scrub("```\n@someone"))
        self.assertNotIn("@someone", checks.scrub("ping @someone"))

    def test_times_and_rust_paths_are_not_taken_for_addresses(self):
        self.assertEqual(checks.scrub("at 21:04:05 in std::io::Error"), "at 21:04:05 in std::io::Error")


class RetryTests(unittest.TestCase):
    def test_http_500_is_retried_with_backoff_then_succeeds(self):
        answers = [done([], 1, err='failed to set secret "CODEX_AUTH_JSON": HTTP 500'),
                   done([], 1, err="HTTP 502: Bad Gateway"), done([], 0)]
        waits = []
        proc, tries = checks.run_with_retry(["gh", "secret", "set", "X"], lambda a, **k: answers.pop(0), waits.append)
        self.assertEqual((proc.returncode, tries), (0, 3))
        self.assertEqual(waits, [10, 20])

    def test_retries_stop_after_three_and_other_refusals_are_not_retried(self):
        waits = []
        proc, tries = checks.run_with_retry(["gh"], lambda a, **k: done(a, 1, err="HTTP 503"), waits.append)
        self.assertEqual((proc.returncode, tries, waits), (1, 4, [10, 20, 40]))
        proc, tries = checks.run_with_retry(["gh"], lambda a, **k: done(a, 1, err="HTTP 403: Forbidden"), waits.append)
        self.assertEqual(tries, 1)

    def test_bytes_input_for_secret_set_is_passed_through(self):
        seen = {}

        def runner(args, **kwargs):
            seen.update(kwargs)
            return done(args, 0, b"", b"")
        checks.run_with_retry(["gh", "secret", "set", "X"], runner, input=b"{}")
        self.assertEqual(seen["input"], b"{}")
        self.assertNotIn("text", seen)


class PublishTests(unittest.TestCase):
    def publish(self, fake):
        with tempfile.TemporaryDirectory() as folder:
            result = checks.publish(folder, "o/r", "396", "main", "codex-ci/396",
                                    pathlib.Path(folder, "patch"), fake, lambda s: None)
            patch = pathlib.Path(result["patch"]).read_text() if result.get("patch") else ""
        return result, patch

    def test_refused_push_with_a_workflow_diff_is_kept_as_a_patch_and_labelled(self):
        fake = FakeGit([".github/workflows/factory.yml", "code/a.py"], push_error=REFUSED_WORKFLOW_PUSH)
        result, patch = self.publish(fake)
        self.assertEqual(result["action"], "patch")
        self.assertEqual(result["labels"], ["needs-claude"])
        self.assertTrue(result["comment"].startswith(
            "This job changes workflow files. It is ready as a patch; a Claude session moves it into place."))
        self.assertIn("without `workflow` scope", result["error"])
        self.assertNotIn("ghs_", result["comment"])
        self.assertIn("Subject: [PATCH] job", patch)
        self.assertFalse(any(call[:3] == ["gh", "pr", "create"] for call in fake.calls))

    def test_refused_push_without_workflow_files_is_held_with_the_real_reason(self):
        fake = FakeGit(["code/a.py"], push_error="remote: Permission to o/r.git denied to bot.\nfatal: 403")
        result, patch = self.publish(fake)
        self.assertEqual(result["action"], "push-refused")
        self.assertIn("Permission to o/r.git denied", result["comment"])
        self.assertEqual(patch, "")

    def test_pr_create_http_500_is_retried_then_opens_the_pr(self):
        fake = FakeGit(["code/a.py"], pr_answers=[(1, "", "HTTP 500: Internal Server Error"),
                                                  (0, "https://github.com/o/r/pull/9\n", "")])
        result, _ = self.publish(fake)
        self.assertEqual((result["action"], result["url"], result["tries"]), ("pr", "https://github.com/o/r/pull/9", 2))

    def test_lasting_pr_refusal_gives_the_owner_one_tap_link(self):
        fake = FakeGit(["code/a.py"], pr_answers=[(1, "", "GraphQL: Resource not accessible by personal access token")])
        result, _ = self.publish(fake)
        self.assertEqual(result["action"], "pr-refused")
        self.assertIn("https://github.com/o/r/compare/main...codex-ci/396?expand=1", result["comment"])
        self.assertIn("Resource not accessible", result["comment"])

    def test_only_workflow_paths_count(self):
        self.assertTrue(checks.touches_workflows(["./.github/workflows/x.yml"]))
        self.assertFalse(checks.touches_workflows([".github/CODEOWNERS", "docs/workflows.md"]))


class SignedOutTests(unittest.TestCase):
    def test_missing_auth_rests_codex_so_jobs_go_to_the_next_lane(self):
        ledger = {}
        budget.rest(ledger, "codex", NOON, 180, "sign-in missing")
        result = budget.plan(LIMITS, ledger, ["codex", "gemini"], NOON + datetime.timedelta(minutes=5))
        self.assertEqual(result["ok"], ["gemini"])
        self.assertIn("sign-in missing", result["skipped"]["codex"])

    def test_the_rest_ends_only_after_the_sign_in_is_saved_again(self):
        ledger = {}
        budget.rest(ledger, "codex", NOON, 180, "sign-in missing")
        self.assertFalse(budget.clear(ledger, "codex", "sign-in missing", budget.iso(NOON - datetime.timedelta(days=1))))
        self.assertFalse(budget.clear(ledger, "codex", "daily limit"))
        self.assertTrue(budget.clear(ledger, "codex", "sign-in missing", budget.iso(NOON + datetime.timedelta(minutes=9))))
        self.assertIn("codex", budget.plan(LIMITS, ledger, ["codex"], NOON)["ok"])

    def test_rest_and_clear_work_from_the_command_line(self):
        with tempfile.TemporaryDirectory() as folder:
            files = ["--limits", str(ROOT / "factory/limits.json"), "--ledger", str(pathlib.Path(folder, "l.json"))]
            budget.main(["rest", *files, "--lane", "codex", "--minutes", "180", "--reason", "sign-in missing"])
            self.assertEqual(json.loads(pathlib.Path(folder, "l.json").read_text())["lanes"]["codex"]["last_down"],
                             "sign-in missing")
            budget.main(["clear", *files, "--lane", "codex", "--reason", "sign-in missing"])
            self.assertNotIn("codex", json.loads(pathlib.Path(folder, "l.json").read_text()).get("lanes", {}))

    def test_one_sign_in_line_a_day_on_the_factory_usage_issue(self):
        posted = []

        def gh(*args):
            if args[1].endswith("/issues?state=open&per_page=100"):
                return json.dumps([{"number": 5, "title": "Other"}, {"number": 102, "title": "Factory usage"}])
            if "/comments?" in args[1]:
                return json.dumps([{"body": body} for body in posted])
            self.assertEqual(args[1], "repos/o/Workflows/issues/102/comments")
            posted.append(args[3][len("body="):])
            return "{}"
        first = checks.post_signin_notice(gh, "o/Workflows", "2026-12-12")
        self.assertIsNotNone(first)
        self.assertIsNone(checks.post_signin_notice(gh, "o/Workflows", "2026-12-12"))
        self.assertIsNotNone(checks.post_signin_notice(gh, "o/Workflows", "2026-12-13"))
        self.assertEqual(len(posted), 2)
        self.assertNotIn("\n", first)
        self.assertIn("https://github.com/someonee12345678-hue/Workflows/actions/workflows/codex-browser-sign-in.yml",
                      first)
        self.assertIn("Muse", first)

    def test_owner_day_is_vancouver_time(self):
        late = datetime.datetime(2026, 12, 13, 6, 30, tzinfo=datetime.timezone.utc)  # 22:30 on the 12th there
        self.assertEqual(checks.owner_day(late), "2026-12-12")

    def test_codex_ci_reuses_the_muse_hand_off_and_rests_the_lane(self):
        text = (WORKFLOWS / "codex-ci.yml").read_text()
        self.assertIn("def signed_out(why):", text)
        self.assertIn("budget('rest', '--lane', 'codex'", text)
        self.assertIn("checks.post_signin_notice(", text)
        self.assertRegex(text, r"def signed_out\(why\):(?:.|\n)*?hand_to_muse\(")
        self.assertIn("issues: write", text)


class SignInWorkflowTests(unittest.TestCase):
    def test_both_sign_ins_end_with_the_plain_line_and_the_link(self):
        for name in ("codex-sign-in.yml", "codex-browser-sign-in.yml"):
            text = (WORKFLOWS / name).read_text()
            self.assertIn(checks.SIGNIN_EXPIRED, text, name)
            self.assertIn(checks.SIGNIN_URL, text, name)
        self.assertIn('"$status" -eq 124', (WORKFLOWS / "codex-sign-in.yml").read_text())


def peer(name, exit_node=True, online=True):
    return {"HostName": name, "ExitNodeOption": exit_node, "Online": online}


class PhoneCheckTests(unittest.TestCase):
    def test_offline_exit_node_is_skipped_not_failed(self):
        state, _ = checks.exit_node_state({"Peer": {"a": peer("phone", online=False), "b": peer("pc", False)}})
        self.assertEqual(state, "offline")
        self.assertEqual(checks.PHONE_OFFLINE,
                         "Phone is offline on Tailscale; the check will run again when it is online.")

    def test_online_missing_and_several(self):
        self.assertEqual(checks.exit_node_state({"Peer": {"a": peer("phone")}})[0], "online")
        self.assertEqual(checks.exit_node_state({"Peer": {"a": peer("pc", False)}})[0], "none")
        self.assertEqual(checks.exit_node_state({})[0], "none")
        self.assertEqual(checks.exit_node_state({"Peer": {"a": peer("p1"), "b": peer("p2")}})[0], "many")
        state, peers = checks.exit_node_state({"Peer": {"a": peer("p1"), "b": peer("old", online=False)}})
        self.assertEqual((state, peers[0]["HostName"]), ("online", "p1"))

    def test_workflow_skips_the_check_job_and_runs_overnight(self):
        flow = yaml_load(WORKFLOWS / "phone-ip-check.yml")
        triggers = flow.get("on") or flow.get(True)
        self.assertNotIn("push", triggers)
        self.assertNotIn("pull_request", triggers)
        self.assertEqual(flow["jobs"]["check"]["if"], "needs.online.outputs.online == 'true'")
        text = (WORKFLOWS / "phone-ip-check.yml").read_text()
        self.assertIn("checks.PHONE_OFFLINE", text)
        zone = zoneinfo.ZoneInfo("America/Vancouver")
        crons = [entry["cron"] for entry in triggers["schedule"]]
        self.assertTrue(crons)
        for cron in crons:
            minute, hours = cron.split()[:2]
            for hour in expand_hours(hours):
                for day in (datetime.date(2026, 1, 15), datetime.date(2026, 7, 15)):  # PST and PDT
                    moment = datetime.datetime(day.year, day.month, day.day, hour, int(minute),
                                               tzinfo=datetime.timezone.utc).astimezone(zone)
                    self.assertTrue(moment.hour >= 23 or moment.hour < 7, cron + " runs at " + str(moment))


def expand_hours(field):
    hours = []
    for part in field.split(","):
        step = 1
        if "/" in part:
            part, step = part.split("/")
            step = int(step)
        start, _, end = part.partition("-")
        hours += list(range(int(start), int(end or start) + 1, step))
    return hours


def yaml_load(path):
    try:
        import yaml
    except ImportError:  # the runner image normally has PyYAML; never fail a run for its absence
        raise unittest.SkipTest("PyYAML is not installed")
    return yaml.safe_load(path.read_text())


CODEX_CALL = re.compile(r"""(?:\[|\brun\()\s*['"]codex['"]\s*,|['"]codex\s+-|(?:^|[;&|]\s*)codex\s""")


def codex_lines_without_off_setting(text):
    """Inputs: workflow text. Outputs: (codex command lines found, those lacking the off setting)."""
    found, missing = [], []
    for number, line in enumerate(text.splitlines(), 1):
        code = line.strip()
        if code.startswith("#") or not CODEX_CALL.search(code):
            continue
        found.append(number)
        explicit = "features.multi_agent=false" in code and "features.multi_agent_v2=false" in code
        if not (explicit or "*SUBAGENT_FLAGS" in code):
            missing.append(str(number) + ": " + code)
    return found, missing


class SubagentTests(unittest.TestCase):
    def test_every_codex_command_in_codex_ci_passes_sub_agents_off(self):
        found, missing = codex_lines_without_off_setting((WORKFLOWS / "codex-ci.yml").read_text())
        self.assertGreaterEqual(len(found), 6, "the main run, the repair command, two help calls, version, features")
        self.assertEqual(missing, [], "Codex commands without the explicit sub-agent setting")

    def test_the_check_catches_a_command_without_the_setting(self):
        sample = ("          command = ['codex', '--ask-for-approval', 'never', 'exec']\n"
                  "          lanes = ['--repair-cmd', 'codex --ask-for-approval never exec --json']\n"
                  "          codex exec --json -\n"
                  "          budget('codex', '--codex-home', home)\n")
        found, missing = codex_lines_without_off_setting(sample)
        self.assertEqual((len(found), len(missing)), (3, 3))

    def test_repair_command_gets_the_same_setting(self):
        text = (WORKFLOWS / "codex-ci.yml").read_text()
        self.assertRegex(text, r"--repair-cmd', ' '\.join\(\['codex', \*SUBAGENT_FLAGS")
        self.assertIn("SUBAGENT_FLAGS = checks.subagent_args(labels, limits)", text)

    def test_sub_agents_stay_off_unless_label_and_trial_both_say_on(self):
        off, on = checks.SUBAGENTS_OFF, checks.SUBAGENTS_ON
        self.assertEqual(checks.subagent_args({"codex-ci"}, LIMITS), off)
        self.assertEqual(checks.subagent_args({"codex-subagents"}, LIMITS), off)  # limits.json says false today
        trial = {"job_kinds": {"factory-repair": {"subagents": True}}}
        self.assertEqual(checks.subagent_args({"factory-repair"}, trial), off)  # no label
        self.assertEqual(checks.subagent_args({"codex-subagents"}, trial), off)  # build kind, not tried
        self.assertEqual(checks.subagent_args({"codex-subagents", "factory-repair"}, trial), on)
        self.assertEqual(checks.subagent_args({"codex-subagents"}, {"job_kinds": "odd"}), off)
        self.assertEqual(off, ["-c", "features.multi_agent=false", "-c", "features.multi_agent_v2=false"])
        for kind, entry in LIMITS["job_kinds"].items():
            if isinstance(entry, dict):
                self.assertIs(entry["subagents"], False, kind)

    def test_features_list_is_read_and_a_renamed_feature_is_flagged(self):
        listed = ("apps                    stable        true\nmulti_agent             deprecated    false\n"
                  "multi_agent_v2          stable        false\n")
        state = checks.features_state(listed)
        self.assertEqual(state, {"multi_agent": False, "multi_agent_v2": False})
        self.assertEqual(checks.features_line(state, "codex-cli 0.177.3"),
                         "Codex codex-cli 0.177.3: sub-agents off (multi_agent false, multi_agent_v2 false)")
        self.assertIn("not found", checks.features_line(checks.features_state("apps stable true"), "x"))

    def test_trial_spends_only_under_half_of_both_windows_and_gain_is_measured(self):
        self.assertTrue(checks.trial_room({"primary": {"used_percent": 20}, "secondary": {"used_percent": 49.9}}))
        self.assertFalse(checks.trial_room({"primary": {"used_percent": 50}, "secondary": {"used_percent": 1}}))
        self.assertFalse(checks.trial_room({"primary": {"used_percent": 10}}))
        off = [{"passed": True, "tokens_in": 100, "tokens_out": 10}, {"passed": False, "tokens_in": 100, "tokens_out": 10}]
        cheaper = [{"passed": True, "tokens_in": 50, "tokens_out": 10}, {"passed": False, "tokens_in": 90, "tokens_out": 10}]
        dearer = [{"passed": True, "tokens_in": 300, "tokens_out": 10}, {"passed": False, "tokens_in": 300, "tokens_out": 10}]
        better = [{"passed": True, "tokens_in": 900, "tokens_out": 10}, {"passed": True, "tokens_in": 900, "tokens_out": 10}]
        self.assertTrue(checks.trial_gain(cheaper, off))
        self.assertFalse(checks.trial_gain(dearer, off))
        self.assertTrue(checks.trial_gain(better, off))
        self.assertFalse(checks.trial_gain([], []))


class WorkflowFileTests(unittest.TestCase):
    def test_every_workflow_parses_and_codex_ci_keeps_the_patch(self):
        for path in sorted(WORKFLOWS.glob("*.yml")):
            yaml_load(path)
        flow = yaml_load(WORKFLOWS / "codex-ci.yml")
        steps = {step.get("name"): step for step in flow["jobs"]["run"]["steps"]}
        upload = steps["Keep a workflow-file job as a patch"]
        self.assertEqual(upload["uses"], "actions/upload-artifact@v4")
        self.assertEqual(upload["if"], "always() && steps.codex.outputs.patch == 'true'")
        self.assertIn("scripts/ci_checks.py", steps["Get the lane budget and the Codex CI checks"]["with"]["sparse-checkout"])
        names = list(steps)
        self.assertLess(names.index("Restore what each lane used"), names.index("Restore private auth"))


if __name__ == "__main__":
    unittest.main()
