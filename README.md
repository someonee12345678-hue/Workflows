# workflows

Micah's private home for the GitHub runs that the builder system needs. It is private because these runs use his own sign-ins.

## What lives here
- **Phone IP check** (TASK.md, job 1): proves a GitHub run can borrow the phone's internet address through Tailscale.
- **Codex CI runner** (TASK.md, job 2): runs Codex on Micah's ChatGPT plan, with no API key, for APCCS issues labelled `codex-ci`.
- **Later:** the W19 fetcher (Camoufox) when a site blocks GitHub's addresses.

## Secrets
Names only. Micah saves the values himself; no bot ever handles them.
- TS_AUTHKEY: Tailscale key, made 2026-12-01, expires about 2027-03-01. Renew at https://console.tailscale.com/admin/settings/keys
- BUILDER_TOKEN: fine-grained GitHub token for workflows, apccs and uclrcde, made 2026-12-01, expires about 2027-03-01. Renew at https://github.com/settings/personal-access-tokens
- CODEX_AUTH_JSON: Codex sign-in, made by the "Codex sign-in" run.

## Phone IP check

These files are staged in apccs only. Copy the three YAML files unchanged into
`.github/workflows/` in the private `someonee12345678-hue/workflows` repository,
and add these README sections there. They do not run from apccs.

[Phone IP check](https://github.com/someonee12345678-hue/workflows/actions/workflows/phone-ip-check.yml)
checks whether a GitHub runner's public internet address changes when it uses your
phone as a Tailscale exit node. It runs by hand and in the phone's overnight window
(every two hours from 23:15 to 05:15 Pacific, while the phone is plugged in on Wi-Fi).
It first reads `tailscale status`: when the phone is offline, the check job is skipped,
not failed, with "Phone is offline on Tailscale; the check will run again when it is
online." A changed address prints `Phone IP in use: yes`; an unchanged address or
failed second request prints `Phone IP in use: no` and fails. Neither address is
printed. The runner installs and checks its tools before switching to the phone,
and always attempts to switch the exit node off at the end.

On your phone, open Tailscale and turn on **Run as exit node**. Approve it once in
[the Tailscale admin console](https://login.tailscale.com/admin/machines), under
**Edit route settings**. Turn off Android battery optimization for Tailscale.
Use Wi-Fi so this check does not use mobile data. Exactly one peer must offer an
exit node; if several do, the check lists their host names so you can choose
which devices should stop offering one.

The reusable, ephemeral Tailscale key lasts 90 days, approximately until
**2027-03-01** for the key described in this task. Check its actual expiry in
[Tailscale keys](https://login.tailscale.com/admin/settings/keys), make a new key
before it expires, and replace `TS_AUTHKEY` in
[workflows Actions secrets](https://github.com/someonee12345678-hue/workflows/settings/secrets/actions).
Never put the key in a file, issue, or log. Pull requests from forks cannot use
repository secrets and will fail the missing-key check.

## Codex sign-in and CI

[Codex sign-in](https://github.com/someonee12345678-hue/workflows/actions/workflows/codex-sign-in.yml)
sets up Codex with your ChatGPT plan, without an API key. It stores the private
sign-in file as the `CODEX_AUTH_JSON` Actions secret.
[Codex CI](https://github.com/someonee12345678-hue/workflows/actions/workflows/codex-ci.yml)
checks every three hours, or when run by hand. It picks the oldest open apccs
issue labelled `codex-ci` without `codex-taken`. Its task is the text above the
first line containing exactly `---`. Put exactly one line like
`Repository: someonee12345678-hue/apccs` above that separator. The other
allowed targets are `someonee12345678-hue/uclrcde` and the private
`someonee12345678-hue/deepseek-phone-bridge` (Folder Agent app and bridge) and
`someonee12345678-hue/Opencode-` (the case-law engine and research prototypes).
The token must include each of them, see below.

The runner claims the issue, creates `codex-ci/<issue number>`, runs Codex without
interactive approvals inside a workspace-write sandbox, then commits and pushes
changes and opens a **draft** PR. It comments the PR link on the original apccs
issue. It never marks a PR ready, merges it, or closes it. Completed issues keep
`codex-taken` so they are not rebuilt. Unsupported targets receive an explanation
and keep the label until their wording is fixed. Failed jobs release the label
for retry; an already pushed branch may need review before a retry, because the
runner does not overwrite existing branches. A successful job with no changes
posts that result instead of opening an empty PR.

Both workflows share the `codex-auth` concurrency group and do not cancel an
active job. Only one can use the sign-in file at a time. GitHub concurrency can
replace an older pending run; issues stay queued and the next run finds them.
After an attempted Codex run, valid refreshed auth is saved even if the job fails.
With no issue, only the scheduled Monday 00:00 UTC run makes a small keepalive
request and saves auth. The guide cited by the task describes sessions becoming
stale after about eight days; keepalive is not a guarantee against expiry.

When something is refused (apccs #428), Codex CI shows GitHub's own reason: the first
300 characters of what `git push`, `gh pr create` or `gh secret set` printed, with
anything that looks like a token or an address removed, in the issue comment and the
run summary. `gh pr create` and `gh secret set` try again up to 3 times when GitHub
answers 5xx. If GitHub keeps refusing the PR, one comment gives the one-tap link to
open it. A job that changes `.github/workflows/` and whose push is refused is kept as a
patch artifact on the run, labelled `needs-claude`, and the run stays green. When
`CODEX_AUTH_JSON` is missing or expired, the Codex lane rests in the lane budget, the
job goes to Muse (label `muse-lane`), and one line a day goes on the Factory usage
issue with the link to
[Codex sign-in (browser, via phone)](https://github.com/someonee12345678-hue/Workflows/actions/workflows/codex-browser-sign-in.yml).
Codex sub-agents are off on every Codex command (apccs #429); see factory/LIMITS.md.

### Make and renew BUILDER_TOKEN

Open [GitHub fine-grained tokens](https://github.com/settings/personal-access-tokens/new).
Choose the repository owner, a **90-day** expiry, and only **workflows**, **apccs**,
**uclrcde**, **deepseek-phone-bridge** and **Opencode-**. To add a repository to the existing
token, edit it on the tokens page and add it under repository access; the token
value doesn't change, so the secret stays as it is. Give repository permissions **Contents**, **Issues**,
**Pull requests**, and **Secrets** read and write (Metadata read is automatic).
Save it as `BUILDER_TOKEN` in
[workflows Actions secrets](https://github.com/someonee12345678-hue/workflows/settings/secrets/actions).
Replace it every 90 days before it expires; never paste its value into chat or logs.
No separate API subscription is used. GitHub Actions minutes and ChatGPT plan
limits still apply. To let Codex CI push jobs that change `.github/workflows/`, also
give the token **Workflows** read and write; without it those jobs are kept as patches
for a Claude session (see above).

### Sign in once on your phone

Open [Codex sign-in](https://github.com/someonee12345678-hue/workflows/actions/workflows/codex-sign-in.yml),
tap **Run workflow**, open its job log, and use the sign-in link and single-use
code within 15 minutes. Only that short-lived sign-in link/code is shown; the
resulting auth file is sent privately to the secret. Enable device-code login in
your ChatGPT security settings if your account requires it. Keep this repository
private because its sign-in log contains that temporary code.

### Sign in through the phone (when device-code sign-in isn't offered)

On 9 Dec 2026 the device-code switch the "Codex sign-in" run needs wasn't offered on Micah's ChatGPT account, so that run could never finish. [Codex sign-in (browser, via phone)](https://github.com/someonee12345678-hue/workflows/actions/workflows/codex-browser-sign-in.yml) uses the normal browser sign-in instead:

1. A background phone `shell` job runs `scripts/phone_oauth_listener.py` on the phone's own loopback address (port 1455). Shell must be switched on in the Folder Agent app.
2. The run starts `codex login` and posts its sign-in link on a new issue, "ChatGPT sign-in link (tap on the phone)".
3. Micah taps the link on the phone and signs in. ChatGPT sends the browser to `http://localhost:1455/auth/callback?…`, which the listener catches and posts back on that issue as a `CALLBACK` comment.
4. The run takes the comment, deletes it at once, hands it to its waiting `codex login` (which finishes the sign-in itself), checks the sign-in file, and saves it to `CODEX_AUTH_JSON`. The returned data is single use and only works for that run's own request; neither side prints it.

### Termux fallback

If the CLI no longer offers device-code sign-in, use a trusted local phone
terminal. In Termux install Node.js, Git, and GitHub CLI, then:

```sh
pkg install nodejs-lts git gh
npm i -g @openai/codex
export CODEX_HOME="$HOME/.codex"
mkdir -p "$CODEX_HOME"
chmod 700 "$CODEX_HOME"
umask 077
# Add this line to config.toml, preserving any other settings:
# cli_auth_credentials_store = "file"
nano "$CODEX_HOME/config.toml"
codex login --help
codex login
# Finish the browser sign-in; return to Termux when it completes.
chmod 600 "$CODEX_HOME/auth.json"
gh auth login
# Select an account with repository-secret write access; never print auth.json.
gh secret set CODEX_AUTH_JSON --repo someonee12345678-hue/workflows < "$CODEX_HOME/auth.json"
```

Native Android CLI support is not guaranteed. If the package cannot run in
Termux, run the same npm/login/secret commands on a trusted supported Linux
computer (or Linux environment controlled from your phone). Browser sign-in may
require opening the printed link on that same machine to complete its localhost
callback. This fallback is not validated by the staging PR.

`Codex sign-in expired: the Owner reruns Codex sign-in` means the runner received
an authentication error that it could not refresh. Run **Codex sign-in** again;
do not add an API key. A usage-limit failure instead posts
`USAGE: Codex OUT · resets <time or unknown>` and releases the issue for retry.

### First checks after deployment

Run **Codex CI** manually with **dry_run** checked. Pull request runs are always
dry runs. They only pick an issue and print what would happen: no labels,
comments, secret updates, or Codex execution. The token is needed for the
read-only private-repository checks; fork PRs without secrets fail clearly.
Then run **Phone IP check** and record its result line. Finally run CI with
dry_run unchecked on a made-up, harmless issue and inspect its draft PR.

YAML parsing, script checks, and mocked behavior can be tested in the apccs
staging copy. Live Tailscale routing, sign-in, secret persistence, plan access,
and the workflows repository's own PR/dry-run results are **UNTESTED** until
these files are deployed there. Do not describe a staging check as a live run.

## Codex usage meter

`scripts/codex_meter.py` checks how much of Codex's allowance is left before any job, using the usage page Codex's own `/status` reads; the check costs no Codex usage and never prints or saves the sign-in token. When Codex is low (5-hour window 80% used, weekly 90%) or out, Codex CI skips installing and running Codex and hands the job to Muse (label `muse-lane`) at once; after Muse, ChatGPT, which Micah runs by hand. No Gemini, no OpenCode, no Copilot lane. An hourly run keeps one "Codex meter: …" issue here with the state in the title (for example "Codex meter: Codex OUT, back Dec 17, 9:05 AM"), edits it each hour, and comments only when Codex runs out or comes back. If the meter cannot read for 6 hours it says so in that issue and posts one line a day on the Factory usage issue, while Codex CI falls back to its older signals. Tests: `python3 -B -m unittest scripts/test_codex_meter.py`. The workflow changes are in `patches/codex-meter.patch` for Micah or Claude to apply to `.github/workflows/`; until then the meter script and tests are in place but the hourly run is not live.
