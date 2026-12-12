# Codex sub-agent trial (apccs #429)

**Status: not run yet.** Both job kinds stay off in `factory/limits.json` (`job_kinds.build.subagents` and `job_kinds.factory-repair.subagents` are `false`). The trial spends Codex allowance, so it is described here and runs only when the gate below allows.

## The question

Do Codex sub-agents (feature `multi_agent`, on by default in Codex 0.177.3; see `factory/LIMITS.md`) help Codex CI enough to pay for the extra tokens? HarnessTax (arXiv 2612.05657) found they barely change success but multiply tokens.

## Gain, defined before the trial

For the same jobs, sub-agents show a **gain** when the pass rate goes up, or stays the same while total tokens (in + out) go down. Anything else is no gain, and the kind stays off. `scripts/ci_checks.py` `trial_gain()` applies this rule, so the decision is the same every time.

## How it runs

1. **Pick the jobs.** For one job kind (`build` or `factory-repair`), take the same **6 past jobs** of that kind that Codex CI already finished (closed apccs issues with `codex-ci`, newest first). Write their issue numbers in the table below before any run.
2. **Two runs per job, dry.** Each job runs once with sub-agents off (`-c features.multi_agent=false -c features.multi_agent_v2=false`) and once with them on (`-c features.multi_agent=true -c features.multi_agent_v2=false`), on the same commit of the target repository, with no push and no PR.
3. **Record per run:** pass or fail (the factory check is green, or the job's own checks pass), tokens in and out and minutes, from the Codex `Tokens:` line in the run summary.
4. **Gate: spend only while there is plenty left.** A trial run starts only while the lane budget shows Codex under **50%** of both its 5-hour and its weekly window (`trial_room()` in `scripts/ci_checks.py`, reading the budget's Codex entry). Runs go **two at a time** (one job, off and on), never all 12 at once. When the gate closes, the trial waits for the earlier reset and goes on from where it stopped. Real jobs always come first.
5. **Decide.** After all 12 runs, apply the gain rule. If there is a gain, set `job_kinds.<kind>.subagents` to `true` and `trial` to the date and result in `factory/limits.json`, in a draft PR the Owner merges. Even then, only jobs that also carry the `codex-subagents` label use sub-agents.

## Results

| Kind | Issue | Sub-agents | Passed | Tokens in | Tokens out | Minutes |
|---|---|---|---|---|---|---|
| (none yet) | | | | | | |

**Totals and decision:** not run yet.
