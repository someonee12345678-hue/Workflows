"""Factory watch: turn a red Factory status on main into a repair job, with no person in the loop.

Inputs: the repositories that run the software factory (factory.json plus the Factory
    workflow), read through the GitHub CLI with the builder token.
Outputs: at most one action per repository per run: rerun a run that hit network or
    registry trouble, file one Codex CI repair job for a code or image failure, or
    escalate when the same failure has already been tried ESCALATE_AFTER times.
Errors: a repository that cannot be read is skipped and named in the summary.

Owner, 11 Dec 2026: "It needs to be automatic the software factory ... any failure
running into the system it needs to correct it on its own ... using the least amount
of tokens as possible." Nothing here calls a model: the factory already sorted the
failure. Repair jobs are deduplicated by failure signature, so the same failure is
never paid for twice at once, and never more than ESCALATE_AFTER times in total.
Private repositories' error text never goes into the public apccs issue; Codex CI's
factory step reproduces the error in the private checkout instead.
"""

import json
import re
import subprocess
import sys

OWNER = "someonee12345678-hue"
QUEUE = OWNER + "/apccs"
REPOS = ("deepseek-phone-bridge", "Opencode-")
ESCALATE_AFTER = 3
REPAIR_LABEL = "factory-repair"
OWNER_LABEL = "factory-needs-owner"
RERUN_KINDS = ("infra", "timeout")
# Opencode- is public and has its own free builder lanes (NVIDIA, Groq, Gemini, started by a
# "/oc" comment from the Owner's account), so its repairs go there and never wait on Codex.
# Private repositories can only go to Codex CI, which clones them with the builder token.
OPENCODE_LANE = ("Opencode-",)
SIGNATURE = re.compile(r"\[factory ([0-9a-f]{12})\]")


def gh(*args):
    """Run the GitHub CLI. Inputs: arguments. Outputs: stdout text. Errors: CalledProcessError."""
    return subprocess.run(["gh", *args], check=True, text=True, capture_output=True).stdout


def decide(repo, status, verdict, run_attempt, issues):
    """Choose what to do about one repository's main branch.

    Inputs: repo name; Factory status dict (state, target_url) or None; verdict dict
        from the run's verdict.json or None; the run's attempt number; apccs issues
        (open and closed) that carry the factory-repair label.
    Outputs: dict with action "none", "rerun", "file" or "escalate" and a reason.
    Errors: none.
    """
    if not status or status.get("state") not in ("failure", "error"):
        return {"action": "none", "reason": "main is green or still running"}
    if status.get("state") == "error" or not verdict:
        if run_attempt < 2:
            return {"action": "rerun", "reason": "the factory run did not finish"}
        return {"action": "none", "reason": "the factory run did not finish twice; next push retries"}
    kind = str(verdict.get("kind", ""))
    signature = str(verdict.get("signature", ""))
    if kind in RERUN_KINDS:
        if run_attempt < 2:
            return {"action": "rerun", "reason": kind + " trouble; rerun once"}
        return {"action": "none", "reason": kind + " trouble twice; next push retries"}
    if not re.fullmatch(r"[0-9a-f]{12}", signature):
        return {"action": "none", "reason": "no failure signature"}
    same = [i for i in issues if SIGNATURE.search(i.get("title", "")) and
            SIGNATURE.search(i["title"]).group(1) == signature]
    if any(i.get("state") == "open" for i in same):
        return {"action": "none", "reason": "a repair job for this failure is already queued"}
    if len(same) >= ESCALATE_AFTER:
        return {"action": "escalate", "reason": "same failure tried " + str(len(same)) + " times",
                "signature": signature, "issues": [i["number"] for i in same]}
    return {"action": "file", "reason": kind + " failure in " + str(verdict.get("step", "")),
            "signature": signature, "kind": kind, "step": str(verdict.get("step", ""))}


def job_body(repo, sha, decision, run_url):
    """Write the Codex CI task for one repair. Outputs: issue body text. Errors: none."""
    step = re.sub(r"[^A-Za-z0-9 ._-]", "", decision["step"])[:80]
    image_note = ("The failure is in the factory image itself, so fix factory/Dockerfile or "
                  "factory/build-apk.sh, keeping every base pinned by digest."
                  if decision["kind"] == "environment" else
                  "Fix the code. Do not weaken, skip, delete or rename any test, and do not change "
                  "factory.json or the factory image to make it pass.")
    return (
        "Repository: " + OWNER + "/" + repo + "\n\n"
        "The software factory found main red at " + sha[:10] + ": step \"" + step + "\" ("
        + decision["kind"] + " failure, signature " + decision["signature"] + "). Run: " + run_url + "\n\n"
        "Why now: Micah, 11 Dec 2026: \"any failure running into the system it needs to correct it on its own.\"\n\n"
        "Begin from current main. Reproduce the failing step first (its command is in factory.json). "
        + image_note + " Open one pull request titled \"Factory repair: " + step + "\". "
        "Codex CI checks the change in the factory before the pull request opens.\n\n"
        "If newest main is already green, change nothing and comment: \"Already green.\"\n"
    )


def opencode_task(decision):
    """Short "/oc" task for the OpenCode lane. Outputs: one line of text. Errors: none."""
    step = re.sub(r"[^A-Za-z0-9 ._-]", "", decision["step"])[:80]
    return ("Fix the factory failure described in this issue (step \"" + step + "\", signature "
            + decision["signature"] + "): reproduce it with the command in factory.json, fix it without "
            "weakening, skipping or deleting any test, and open one pull request.")


def factory_status(repo):
    """Read main's head commit and its Factory status. Outputs: (sha, status or None)."""
    sha = gh("api", "repos/" + OWNER + "/" + repo + "/commits/main", "--jq", ".sha").strip()
    combined = json.loads(gh("api", "repos/" + OWNER + "/" + repo + "/commits/" + sha + "/status"))
    for status in combined.get("statuses", []):
        if status.get("context") == "Factory":
            return sha, status
    return sha, None


def run_details(repo, status):
    """Find the run behind a status and read its verdict.json artifact.

    Outputs: (run id or None, run attempt, verdict dict or None). Errors: none raised.
    """
    match = re.search(r"/actions/runs/(\d+)", (status or {}).get("target_url") or "")
    if not match:
        return None, 1, None
    run_id = match.group(1)
    attempt = int(gh("api", "repos/" + OWNER + "/" + repo + "/actions/runs/" + run_id, "--jq", ".run_attempt") or 1)
    verdict = None
    try:
        workdir = "factory-watch-" + repo + "-" + run_id
        gh("run", "download", run_id, "--repo", OWNER + "/" + repo, "--dir", workdir)
        for line in subprocess.run(["find", workdir, "-name", "verdict.json"], text=True,
                                   capture_output=True).stdout.splitlines()[:1]:
            with open(line, encoding="utf-8") as handle:
                verdict = json.load(handle)
    except (subprocess.CalledProcessError, OSError, ValueError):
        verdict = None
    return run_id, attempt, verdict


def main():
    """Check every factory repository once. Outputs: summary lines on stdout. Errors: exit 0."""
    rows = gh("api", "--paginate", "repos/" + QUEUE + "/issues?state=all&labels=" + REPAIR_LABEL
              + "&per_page=100", "--jq", ".[] | {number, title, state} | @json")
    issues = [json.loads(line) for line in rows.splitlines() if line.strip()]
    for repo in REPOS:
        try:
            sha, status = factory_status(repo)
            run_id, attempt, verdict = run_details(repo, status)
            decision = decide(repo, status, verdict, attempt, issues)
            if decision["action"] == "rerun" and run_id:
                gh("api", "-X", "POST", "repos/" + OWNER + "/" + repo + "/actions/runs/" + run_id + "/rerun-failed-jobs")
            elif decision["action"] == "file":
                url = (status or {}).get("target_url", "")
                title = "factory repair " + repo + " [factory " + decision["signature"] + "]"
                body = job_body(repo, sha, decision, url)
                if repo in OPENCODE_LANE:
                    # Track it in the queue too, so the signature dedupe and escalation still work.
                    number = gh("api", "repos/" + OWNER + "/" + repo + "/issues", "-f", "title=" + title,
                                "-f", "body=" + body, "--jq", ".number").strip()
                    gh("api", "repos/" + OWNER + "/" + repo + "/issues/" + number + "/comments",
                       "-f", "body=/oc " + opencode_task(decision))
                    gh("api", "repos/" + QUEUE + "/issues", "-f", "title=OpenCode: " + title,
                       "-f", "body=Handed to the OpenCode lane as " + OWNER + "/" + repo + "#" + number + ".",
                       "-f", "labels[]=" + REPAIR_LABEL)
                else:
                    gh("api", "repos/" + QUEUE + "/issues", "-f", "title=Codex: " + title, "-f", "body=" + body,
                       "-f", "labels[]=codex-ci", "-f", "labels[]=" + REPAIR_LABEL)
            elif decision["action"] == "escalate":
                latest = max(decision["issues"])
                gh("api", "repos/" + QUEUE + "/issues/" + str(latest) + "/labels", "-f", "labels[]=" + OWNER_LABEL)
            print(repo + ": " + decision["action"] + " (" + decision["reason"] + ")")
        except (subprocess.CalledProcessError, ValueError, KeyError) as error:
            print(repo + ": skipped, could not read it (" + type(error).__name__ + ")")
    return 0


if __name__ == "__main__":
    sys.exit(main())
