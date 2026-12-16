"""Small, tested rules that Codex CI, the sign-in runs and the phone IP check share.

Owner, 12 Dec 2026 (apccs #428 and #429): show GitHub's real error instead of only an exit
status, never end red because a job changes workflow files, retry what is temporary, tell
the Owner the same hour when Codex is signed out, skip (not fail) the phone check while
the phone is offline, and keep Codex sub-agents off unless a measured trial shows a gain.

Inputs: command results, file lists, label sets, the limits file and `tailscale status
    --json` output, handed in by the workflows. Commands run through an injected runner,
    so the tests use fakes and nothing here needs the network.
Outputs: plain values and dicts the workflows act on (comment text, labels, a patch path).
Errors: none raised on odd input; a missing field gives the safe answer.
Nothing here prints a secret, a token or an address: every error text passes scrub().
"""

import datetime
import json
import pathlib
import re
import subprocess
import time

OWNER = "someonee12345678-hue"
SIGNIN_URL = "https://github.com/" + OWNER + "/Workflows/actions/workflows/codex-browser-sign-in.yml"
SIGNIN_EXPIRED = ("The sign-in code expired before it was entered. "
                  "Start sign-in again and enter the new code within 15 minutes.")
SIGNIN_NOTICE_PREFIX = "Codex sign-in needed"
WORKFLOW_HOLD = ("This job changes workflow files. It is ready as a patch; "
                 "a Claude session moves it into place.")
PHONE_OFFLINE = "Phone is offline on Tailscale; the check will run again when it is online."
NEEDS_CLAUDE = "needs-claude"
FACTORY_USAGE_TITLE = "Factory usage"
FACTORY_USAGE_ISSUE = 102
OWNER_ZONE = "America/Vancouver"
ERROR_LIMIT = 300
RETRIES = 3
FIRST_WAIT_SECONDS = 10

# Codex sub-agents (apccs #429). Feature names read from the features list of the Codex
# version Codex CI installs (factory/LIMITS.md has the source): "multi_agent" (collab
# tools, on by default) and "multi_agent_v2" (off by default). Both are passed off
# explicitly on every Codex command; see subagent_args().
SUBAGENT_FEATURES = ("multi_agent", "multi_agent_v2")
SUBAGENTS_OFF = ["-c", "features.multi_agent=false", "-c", "features.multi_agent_v2=false"]
SUBAGENTS_ON = ["-c", "features.multi_agent=true", "-c", "features.multi_agent_v2=false"]
SUBAGENT_LABEL = "codex-subagents"
TRIAL_STOP_PERCENT = 50

_SECRETS = (
    re.compile(r"https?://[^\s/@]+@"),                                     # credentials in a URL
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,})"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}(?:\.[A-Za-z0-9_-]+)?"),  # JWT
    re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/=_-]{32,}(?![A-Za-z0-9+/=_-])"),  # long opaque runs
)
_KEYED = (
    re.compile(r"(?i)\b(authorization\s*[:=]\s*)[^\r\n]+"),
    re.compile(r"(?i)\b((?:bearer|basic)\s+)(?!\[hidden\])[^\s'\",;]+"),
    re.compile(r"(?i)\b((?:token|password|passwd|secret|api[_-]?key|access[_-]?key)\s*[:=]\s*)"
               r"(?!\[hidden\])[^\s'\",;]+"),
)
_ADDRESSES = (
    re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])"),
    re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{1,4}:){4,7}[0-9A-Fa-f]{1,4}(?![\w:])"),
    re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{1,4}:){1,6}:(?:[0-9A-Fa-f]{1,4}:?){0,6}(?![\w:])"),
)
_SERVER_ERROR = re.compile(r"\bHTTP 5\d\d\b|\b5\d\d (?:Internal Server Error|Bad Gateway|Service Unavailable"
                           r"|Gateway Time-?out)|\b(?:returned error|status code):? 5\d\d\b", re.I)


def _text(value):
    """Inputs: text, bytes or None. Outputs: text. Errors: none."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def scrub(text, limit=ERROR_LIMIT):
    """Make a command's error text safe to post, then cut it to `limit` characters.

    Inputs: stderr text or bytes. Outputs: one short text with anything that looks like a
        token, a credential in a URL, or an IP address replaced, and @mentions and code
        fences made harmless. Errors: none.
    """
    text = _text(text)
    text = _SECRETS[0].sub("https://[hidden]@", text)
    for pattern in _SECRETS[1:]:
        text = pattern.sub("[hidden]", text)
    for pattern in _KEYED:
        text = pattern.sub(lambda m: m.group(1) + "[hidden]", text)
    for pattern in _ADDRESSES:
        text = pattern.sub("[address]", text)
    text = text.replace("```", "'''")
    text = re.sub(r"(?<![\w`])@(?=\w)", "@\u200b", text)
    text = re.sub(r"[ \t]+", " ", text).strip()
    return text[:limit]


def is_server_error(text):
    """Inputs: error text. Outputs: True when it names an HTTP 5xx answer. Errors: none."""
    return bool(_SERVER_ERROR.search(_text(text)))


def run_with_retry(args, runner=subprocess.run, sleeper=time.sleep, retries=RETRIES,
                   first_wait=FIRST_WAIT_SECONDS, **kwargs):
    """Run a command, and run it again up to `retries` times while GitHub answers 5xx.

    Inputs: the command list; a runner like subprocess.run; a sleep function; the number
        of retries; the first wait in seconds (doubled each time); extra runner arguments.
    Outputs: (the last CompletedProcess, the number of tries). A refusal that is not a
        5xx is not retried: it would only fail the same way again.
    Errors: none raised for a failed command; OSError from a missing program passes up.
    """
    kwargs.setdefault("capture_output", True)
    if "input" not in kwargs or isinstance(kwargs.get("input"), str):
        kwargs.setdefault("text", True)
    tries = 0
    while True:
        tries += 1
        proc = runner(list(args), **kwargs)
        if proc.returncode == 0 or tries > retries or not is_server_error(_text(proc.stderr) + _text(proc.stdout)):
            return proc, tries
        sleeper(first_wait * 2 ** (tries - 1))


def touches_workflows(paths):
    """Inputs: changed file paths. Outputs: True when any is under .github/workflows/.
    Errors: none."""
    def clean(path):
        path = str(path).strip()
        while path.startswith("./"):
            path = path[2:]
        return path
    return any(clean(path).startswith(".github/workflows/") for path in paths)


def compare_link(target, base, branch):
    """Inputs: owner/repo, base branch, head branch. Outputs: the one-tap "open a PR" link.
    Errors: none."""
    return "https://github.com/" + target + "/compare/" + base + "..." + branch + "?expand=1"


def publish(work, target, number, base, branch, patch_dir, runner=subprocess.run, sleeper=time.sleep):
    """Push the committed work and open a pull request, keeping GitHub's real reason when refused.

    Inputs: the clone folder, owner/repo, the apccs issue number, the base and head branch,
        a folder for a patch, a runner and a sleep function (fakes in tests).
    Outputs: dict with "action":
        "pr"           pull request opened; "url" holds its link.
        "patch"        push refused and the change touches .github/workflows/: the work is
                       saved as a patch at "patch"; post "comment", add "labels"; not a failure.
        "push-refused" push refused for any other change: post "comment" and hold the job.
        "pr-refused"   pushed, but GitHub kept refusing the PR: "comment" holds the one-tap link.
        Every refusal carries "error": GitHub's own first 300 characters, scrubbed, and "tries".
    Errors: none raised for refusals.
    """
    def call(*args):
        return runner(list(args), cwd=str(work), capture_output=True, text=True)

    changed = call("git", "diff", "--name-only", "origin/" + base, "HEAD").stdout.split()
    pushed = call("git", "push", "origin", "HEAD:refs/heads/" + branch)
    if pushed.returncode:
        error = scrub(_text(pushed.stderr) or _text(pushed.stdout)) or "no message"
        if touches_workflows(changed):
            patch = call("git", "format-patch", "--stdout", "origin/" + base + "..HEAD")
            folder = pathlib.Path(patch_dir)
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / ("codex-ci-" + str(number) + ".patch")
            path.write_text(_text(patch.stdout), encoding="utf-8")
            return {"action": "patch", "patch": str(path), "error": error, "tries": 1,
                    "labels": [NEEDS_CLAUDE],
                    "comment": WORKFLOW_HOLD + "\n\nGitHub refused the push: `" + error + "`"}
        return {"action": "push-refused", "error": error, "tries": 1,
                "comment": "GitHub refused the push of branch " + branch + ": `" + error + "`"}
    proc, tries = run_with_retry(
        ["gh", "pr", "create", "--repo", target, "--base", base, "--head", branch,
         "--title", "Codex CI: apccs issue #" + str(number),
         "--body", "Implements https://github.com/" + OWNER + "/apccs/issues/" + str(number)
         + "\n\nOpened for review. The repository's own checks and the auto-merge gate decide whether it merges."],
        runner, sleeper, cwd=str(work))
    if proc.returncode:
        error = scrub(_text(proc.stderr) or _text(proc.stdout)) or "no message"
        link = compare_link(target, base, branch)
        return {"action": "pr-refused", "error": error, "tries": tries, "link": link,
                "comment": ("The work is pushed to branch " + branch + ", but GitHub refused to open the PR after "
                            + str(tries) + " tr" + ("y" if tries == 1 else "ies") + ": `" + error + "`\n"
                            "Open the pull request with one tap: " + link)}
    return {"action": "pr", "url": _text(proc.stdout).strip(), "tries": tries}


def owner_day(moment=None):
    """Inputs: an aware time or None for now. Outputs: the Owner's local day, YYYY-MM-DD.
    Errors: none; an unknown zone falls back to UTC."""
    moment = moment or datetime.datetime.now(datetime.timezone.utc)
    try:
        import zoneinfo
        return moment.astimezone(zoneinfo.ZoneInfo(OWNER_ZONE)).strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001 - any zone problem means UTC
        return moment.astimezone(datetime.timezone.utc).strftime("%Y-%m-%d")


def signin_notice(day):
    """Inputs: the Owner's day. Outputs: the one line posted on the Factory usage issue.
    Errors: none."""
    return (SIGNIN_NOTICE_PREFIX + " (" + day + "): Codex is signed out (CODEX_AUTH_JSON is missing or "
            "invalid), so the Codex lane is resting and jobs go to Muse, then the Gemini harness. "
            "Tap Run workflow on Codex sign-in (browser, via phone): " + SIGNIN_URL)


def post_signin_notice(gh, repo, day):
    """Post the sign-in line on the Factory usage issue once per day, never every run.

    Inputs: gh(*args) -> stdout text (a fake in tests); owner/repo of this repository; the
        Owner's day. Outputs: the line when it was posted now, or None when today's line
        is already there. Errors: CalledProcessError from gh passes up; callers catch it so
        a notice problem never stops a job.
    """
    issues = json.loads(gh("api", "repos/" + repo + "/issues?state=open&per_page=100") or "[]")
    found = [i for i in issues if i.get("title") == FACTORY_USAGE_TITLE and "pull_request" not in i]
    number = str(found[0]["number"] if found else FACTORY_USAGE_ISSUE)
    since = (datetime.datetime.strptime(day, "%Y-%m-%d") - datetime.timedelta(days=2)).strftime("%Y-%m-%dT00:00:00Z")
    comments = json.loads(gh("api", "repos/" + repo + "/issues/" + number + "/comments?per_page=100&since=" + since)
                          or "[]")
    tag = SIGNIN_NOTICE_PREFIX + " (" + day + ")"
    if any(str(c.get("body", "")).startswith(tag) for c in comments):
        return None
    line = signin_notice(day)
    gh("api", "repos/" + repo + "/issues/" + number + "/comments", "-f", "body=" + line)
    return line


def job_kind(labels):
    """Inputs: the job's label names. Outputs: "factory-repair" or "build". Errors: none."""
    return "factory-repair" if "factory-repair" in set(labels) else "build"


def subagent_args(labels, limits):
    """The Codex arguments that set sub-agents for one job.

    Inputs: the job's label names; the parsed factory/limits.json.
    Outputs: SUBAGENTS_ON only when the job has the codex-subagents label AND limits.json
        has job_kinds.<kind>.subagents set to true (set only from a trial, see
        factory/SUBAGENT_TRIAL.md); otherwise SUBAGENTS_OFF. Always a new list.
    Errors: none; an odd limits file means off.
    """
    kinds = (limits or {}).get("job_kinds") if isinstance(limits, dict) else None
    entry = (kinds or {}).get(job_kind(labels)) if isinstance(kinds, dict) else None
    if SUBAGENT_LABEL in set(labels) and isinstance(entry, dict) and entry.get("subagents") is True:
        return list(SUBAGENTS_ON)
    return list(SUBAGENTS_OFF)


def features_state(text):
    """Read `codex features list` rows for the sub-agent features.

    Inputs: its output (rows of name, stage, true/false). Outputs: {name: True/False} for
        each sub-agent feature found; a name that is missing is left out. Errors: none.
    """
    found = {}
    for line in _text(text).splitlines():
        words = line.split()
        if len(words) >= 2 and words[0] in SUBAGENT_FEATURES and words[-1] in ("true", "false"):
            found[words[0]] = words[-1] == "true"
    return found


def features_line(state, version):
    """Inputs: features_state() result and the Codex version text. Outputs: one summary line.
    Errors: none."""
    version = re.sub(r"[^0-9A-Za-z .()_-]", "", _text(version))[:60].strip() or "unknown version"
    missing = [name for name in SUBAGENT_FEATURES if name not in state]
    if missing:
        return ("Codex " + version + ": feature " + ", ".join(missing) + " not found; the sub-agent setting "
                "may have a new name. Check factory/LIMITS.md.")
    return ("Codex " + version + ": sub-agents " + ("on" if any(state.values()) else "off") + " ("
            + ", ".join(name + " " + str(state[name]).lower() for name in SUBAGENT_FEATURES) + ")")


def trial_room(codex_windows, stop=TRIAL_STOP_PERCENT):
    """Whether the sub-agent trial may spend Codex allowance now.

    Inputs: the lane budget's codex entry ({"primary": {...}, "secondary": {...}}).
    Outputs: True only while both the 5-hour and the weekly window are known and under
        `stop` percent used. Errors: none.
    """
    windows = codex_windows if isinstance(codex_windows, dict) else {}
    for key in ("primary", "secondary"):
        used = (windows.get(key) or {}).get("used_percent")
        if not isinstance(used, (int, float)) or used >= stop:
            return False
    return True


def trial_gain(with_subagents, without_subagents):
    """Whether a trial shows a gain for sub-agents.

    Inputs: two lists of results for the same jobs, each {"passed": bool, "tokens_in": int,
        "tokens_out": int}. Outputs: True when the pass rate goes up, or stays the same
        while total tokens go down. Errors: none; empty or uneven lists give False.
    """
    if not with_subagents or len(with_subagents) != len(without_subagents):
        return False

    def passed(rows):
        return sum(1 for row in rows if row.get("passed") is True)

    def tokens(rows):
        return sum(int(row.get("tokens_in") or 0) + int(row.get("tokens_out") or 0) for row in rows)

    if passed(with_subagents) != passed(without_subagents):
        return passed(with_subagents) > passed(without_subagents)
    return tokens(with_subagents) < tokens(without_subagents)


def exit_node_state(status):
    """Find the phone in `tailscale status --json` before anything fails.

    Inputs: the parsed status. Outputs: (state, peers) where state is "none" (no peer
        offers an exit node), "offline" (the exit node is listed but not online), "many"
        (more than one online exit node) or "online" (exactly one; peers holds it).
    Errors: none.
    """
    peers = [peer for peer in ((status or {}).get("Peer") or {}).values()
             if isinstance(peer, dict) and peer.get("ExitNodeOption") is True]
    if not peers:
        return "none", []
    online = [peer for peer in peers if peer.get("Online") is True]
    if not online:
        return "offline", peers
    if len(online) > 1:
        return "many", online
    return "online", online
