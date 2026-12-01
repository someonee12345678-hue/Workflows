# TASK: build jobs 1 and 2 in one draft pull request

Written by Claude (architect) for Codex. Copied from apccs issues #297 and #298. If anything here and those issues differ, the issues win.

README.md already exists. Where a job below says to write README.md, add a section to it and keep every existing line. Everything else is a new file.

Finish with one draft pull request covering both jobs. Its own runs are the test.

# Job 1: phone IP check

## About: W19-T, first test: a GitHub runner borrows the Owner's phone internet address through Tailscale. 

Repository: someonee12345678-hue/workflows (this one, private). The repository secret TS_AUTHKEY holds a reusable, ephemeral Tailscale auth key that the Owner saved himself. Never print it, echo it or write it to a file or log.

Build two NEW files and change nothing else.

1. .github/workflows/phone-ip-check.yml
   - Triggers: workflow_dispatch, pull_request, and push to main.
   - Job settings: runs-on ubuntu-latest; timeout-minutes 10; permissions contents: read.
   - Steps:
     a. If secrets.TS_AUTHKEY is empty, fail with "TS_AUTHKEY is not set".
     b. Install anything else the job needs now, before the exit node is switched on, so that no downloads go through the phone's data.
     c. Read the runner's own public address from one well-known address-echo service over https, and keep it in a variable. Never print it.
     d. Run tailscale/github-action@v4 with authkey set to the TS_AUTHKEY secret.
     e. Find the phone in `tailscale status --json`: the one peer with ExitNodeOption set to true.
        - If there is none, fail with: "Phone exit node not offered: in the Tailscale app turn on Run as exit node, then approve it in the admin console under Edit route settings."
        - If there is more than one, fail and list their host names only.
     f. Run `sudo tailscale set --exit-node=<that peer's Tailscale IP>`, then read the public address again.
     g. Pass if the new address differs from the runner's own. Print only "Phone IP in use: yes" or "Phone IP in use: no", and add the same line to $GITHUB_STEP_SUMMARY. Never print either address.
     h. As the last step, with `if: always()`, run `sudo tailscale set --exit-node=` to switch the exit node off.
2. README.md, in plain words:
   - what the check does;
   - what the Owner does on the phone: in the Tailscale app turn on "Run as exit node", approve it once in the admin console, and turn off battery optimization for Tailscale; Wi-Fi is better, so mobile data isn't used;
   - the key expires after 90 days (about 2027-03-01): make a new one and replace the TS_AUTHKEY secret.

Open a draft pull request. Its own pull_request run is the test, so put that run's result line in the PR body. Never mark the PR ready, merge it or close it. End with "WHAT YOU NEED TO DO NEXT".


# Job 2: Codex CI runner

## About: a Codex CI runner on the Owner's ChatGPT plan (no API key). 

Repository: someonee12345678-hue/workflows (this one, private)

Why: to run Codex jobs from GitHub on the Owner's ChatGPT Plus plan. This follows OpenAI's guide "Maintain Codex account auth in CI/CD (advanced)" (learn.chatgpt.com/docs/auth/ci-cd-auth):
- restore auth.json from a secret;
- run `codex exec`;
- write the refreshed auth.json back;
- only one job at a time ever uses it.

Secrets: the Owner saves them himself. Never print, echo or log them.
- BUILDER_TOKEN: a fine-grained token for Workflows, apccs and uclrcde, with read and write on contents, issues, pull requests and secrets.
- CODEX_AUTH_JSON: made by workflow 1 below.

Build these NEW files and change nothing else.

1. .github/workflows/codex-sign-in.yml (workflow_dispatch only)
   - Install the Codex CLI (`npm i -g @openai/codex`). Set `cli_auth_credentials_store = "file"` in $CODEX_HOME/config.toml.
   - Read `codex login --help`.
     - If it offers a device-code sign-in, run it. Print the sign-in link and the one-time code in the log so the Owner can finish on his phone (the repo is private and the code is single-use). Wait up to 15 minutes.
     - If it doesn't offer one, fail and point to the README's Termux steps.
   - Save $CODEX_HOME/auth.json into the secret CODEX_AUTH_JSON with `gh secret set`, using BUILDER_TOKEN. Never print the file.
2. .github/workflows/codex-ci.yml
   - Triggers: schedule "0 */3 * * *", workflow_dispatch with an input dry_run, and pull_request (always a dry run).
   - Settings:
     - concurrency group `codex-auth` with cancel-in-progress false, so only one job ever uses auth.json; codex-sign-in.yml uses the same group;
     - timeout-minutes 60;
     - permissions contents: read.
   - Pick the oldest open someonee12345678-hue/apccs issue that has the label `codex-ci` and not `codex-taken`.
   - If there is none: on the Monday 00:00 UTC run only, restore auth.json, run `codex exec --json "Reply with the single word OK."` to keep the sign-in fresh (OpenAI treats sessions as stale after about 8 days), and write it back. Then stop.
   - Take the issue: add the label `codex-taken` and comment "Taken by Codex CI: <run link>".
   - Read the target from the issue's "Repository:" line. Allow only someonee12345678-hue/apccs and someonee12345678-hue/uclrcde; for anything else, comment why and stop.
   - Restore auth.json from CODEX_AUTH_JSON: directory mode 700, file mode 600.
   - Check out the target with BUILDER_TOKEN, on a new branch `codex-ci/<issue number>`.
   - Run `codex exec` in the checkout. The task is the issue's text above its first line that is exactly "---". Let Codex edit files in the checkout without asking; check `codex exec --help` for the right flags.
   - If files changed: commit, push, and open a draft PR in the target that names the issue. Comment the PR link on the issue. Never mark the PR ready, merge it or close it.
   - Always (`if: always()`): if $CODEX_HOME/auth.json exists and is valid JSON, write it back to CODEX_AUTH_JSON with `gh secret set`.
   - Usage limit: comment "USAGE: Codex OUT · resets <the time Codex states, or unknown>" on the issue (RULEBOOK rule 37). Remove `codex-taken` so a later run retries.
   - A 401 that can't be refreshed: comment "Codex sign-in expired: the Owner reruns Codex sign-in". Remove `codex-taken` and fail.
   - Dry run: do everything up to picking the issue, and print what would happen. No labels, comments, secret writes or Codex run.
3. README.md, in plain words for the Owner:
   - what the two workflows do;
   - how to make BUILDER_TOKEN (fine-grained, 90 days, the three repositories, those four permissions);
   - how to run "Codex sign-in" once and finish on the phone, with Termux steps as the fallback;
   - renewing the token every 90 days;
   - what "Codex sign-in expired" means.

Open a draft pull request and put its dry-run result in the PR body. Never mark it ready, merge it or close it. End with "WHAT YOU NEED TO DO NEXT".

