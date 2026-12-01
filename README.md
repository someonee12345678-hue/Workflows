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
