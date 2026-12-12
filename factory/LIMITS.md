# Factory lane limits

**12 Dec 2026, Owner: "Stop using open code it's constantly failing."** Codex CI no longer runs any OpenCode lane (rows 2, 3 and 5 below are off; row 4 ran through OpenCode too). The chain for every job is now: **Codex, then Muse, then the Gemini harness.** When Codex is out of usage or its sign-in expires, Codex CI takes the job out of its queue (`codex-ci` off, `muse-lane` on) and the Muse feeder (apccs #430) puts it in Muse's queue, moving it to the Gemini harness if Muse stalls. The rows below stay as a record of the limits.

Micah, 11 Dec 2026: "Running software factory [through a] free service without knowing the limits is stupid."

Codex CI reads `factory/limits.json` before every job (`scripts/lane_budget.py`). It skips a lane before the next job would pass 80% of a daily limit. It also skips Codex while Codex's own 5-hour window is 80% used or its weekly window is 90% used. A lane that reports a limit rests for the wait it gives, or until its daily reset. What each lane used is kept between runs in the Actions cache. The factory watch posts one line a day on the **Factory usage** issue in this repository.

| Lane (order tried) | Limits | Where the number comes from (checked 11 Dec 2026) | How the budget counts it |
|---|---|---|---|
| 1. Codex, ChatGPT Plus sign-in | 5-hour window and weekly window, shared with ChatGPT's Codex use. OpenAI gives no fixed numbers: "These estimates are not fixed message limits." Code review on GitHub (`@codex review`) has its own separate Code Review allowance. | OpenAI Codex pricing page. Usage and reset times: https://chatgpt.com/codex/settings/usage (or `/status` in the Codex CLI). | Exact. After each run, Codex's own session file gives the percent used and the reset time for both windows, as OpenAI reports them. Skip at 80% (5-hour) or 90% (weekly) until the reset. |
| 2. NVIDIA build.nvidia.com, minimax-m3.1-flash | About 40 requests a minute. No published daily cap. Forum posts mention a 1,000-credit pool; NVIDIA's docs don't confirm it. | NVIDIA developer forum posts by users, not official docs. | Rests after a 429, for the wait it gives or 1 hour. Job count shown daily. |
| 3. Groq, openai/gpt-oss-120b | 30 requests a minute, 1,000 a day, 8,000 tokens a minute, 200,000 tokens a day. 8,000 tokens a minute means only small fixes fit; a big job is refused and the lane rests 2 minutes. | console.groq.com/docs/rate-limits (Developer plan table; your own numbers are on Groq's Limits page). Groq sends `x-ratelimit-remaining-*` headers. | Estimated at 40 requests and 60,000 tokens a job, so about 2 jobs a day before the 80% line. Rests after a 429 for the wait Groq gives. |
| 4. Gemini API free, gemini-2.5-flash (public repos only) | Per-project limits shown only in Google AI Studio (aistudio.google.com/rate-limit). Daily limits reset at midnight Pacific. | ai.google.dev/gemini-api/docs/rate-limits. | Rests until midnight Pacific after a daily 429, 2 minutes after a per-minute one. |
| 5. OpenCode Zen, deepseek-v4.1-flash-free (public repos only) | No published caps; "free for a limited time". Zero data retention. | opencode.ai/docs/zen. | Rests after a 429 for the wait it gives or 1 hour. |

Not a lane: Jules (read-only, shuts down 31 Dec 2026).

To change a number, edit `factory/limits.json`. The budget never stops a job by itself: if it can't run, every lane stays open as before.

## Codex sub-agents: off unless a trial shows a gain (apccs #429)

Owner, 12 Dec 2026 ("Hand them to Builder"), from HarnessTax (arXiv 2612.05657): sub-agents barely change success but multiply tokens, because each one re-sends its own system prompt, tool definitions and context. Codex shares the Owner's ChatGPT allowance, so Codex CI keeps them off.

**The setting, read from the source (not guessed).** Codex CI installs `@openai/codex` from npm without a pinned version; on 12 Dec 2026 that is **0.177.3** (`npm view @openai/codex version`). Its features list is `codex-rs/features/src/lib.rs` at tag `rust-v0.177.3`: https://github.com/openai/codex/blob/rust-v0.177.3/codex-rs/features/src/lib.rs

| Feature key (`codex features list`) | What the source says | Stage | Default |
|---|---|---|---|
| `multi_agent` (old name `collab`, in `codex-rs/features/src/legacy.rs`) | "Enable collab tools." (the sub-agent tools) | deprecated | **on** |
| `multi_agent_v2` | "Enable task-path-based multi-agent routing." | stable | off |

So sub-agents are **on by default** in this version, through `multi_agent`.

**How Codex CI turns them off.** Every Codex command in `.github/workflows/codex-ci.yml`, including the repair command handed to `apccs2_factory.py repair`, carries `-c features.multi_agent=false -c features.multi_agent_v2=false` (the `-c` config override works on `codex` and `codex exec`; `--disable <feature>` does the same but stops the run on a name a later version drops, so `-c` is used). The install step runs `codex features list` with the same setting each run and writes the result to the run summary, for example `Codex codex-cli 0.177.3: sub-agents off (multi_agent false, multi_agent_v2 false)`. If a new Codex version renames the feature, the summary says "not found" and this table needs the new name. `scripts/test_ci_checks.py` fails if any Codex command line in codex-ci.yml lacks the setting.

**Turning them on for a job.** Only when both are true: the apccs issue has the label `codex-subagents`, and `factory/limits.json` has `job_kinds.<kind>.subagents: true` for that job's kind (`factory-repair` for jobs labelled factory-repair, `build` for every other job). Then the job runs with `multi_agent` on (Codex's own default) and `multi_agent_v2` still off. Both kinds are `false` today. A kind is set `true` only from a trial that shows a gain: see `factory/SUBAGENT_TRIAL.md`.
