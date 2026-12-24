---
name: mobile-harness-auditor
description: Audits and maintains the setup that coding agents use on Android, Kotlin Multiplatform and iOS projects - AGENTS.md/CLAUDE.md rules, skills, subagents, model settings for Claude, DeepSeek, Kimi and GLM, nested repos, build and test loops, device evidence, and noisy command output. Use when agents loop, ignore rules, cost too much or got worse, when asked to audit, clean up or measure an agent harness, for the weekly harness cleanup, or to run an hours-long deep audit.
---

# Mobile harness auditor

Scripts find candidates; you check them against the repo before changing anything. The scripts use only the Python 3.9+ standard library and read local files. Only `deep_audit.py run` calls a model.

Run commands from the folder where agents are normally launched. `S` is this skill's `scripts` folder. Results go to `.harness-audit/`, which ignores itself in git because it contains real session excerpts.

## Choose the job

| Request | Do |
|---|---|
| Audit, "why are agents worse", weekly cleanup | Weekly audit |
| Map the whole project, find the worst problems, run for hours | Deep audit |
| "Did the change help?" | Measure |
| Share feedback about this skill | Feedback |

## Weekly audit

1. If the project has its own CLI, put its name in `.harness-audit/config.json`, for example `{"cli_names": ["mytool"]}`. Output is then grouped by subcommand.
2. Run `python3 S/weekly_cleanup.py --repo .`. It compares the last 7 days with the 7 before, and writes `report.md` and `cleanup-plan.json` to `.harness-audit/reports/<week>/`.
3. Check each high and medium finding by opening the file or session it cites. Drop the false ones. Contradiction (U13), ambiguity (A*) and unused-rule (R09) findings are heuristics and are often wrong.
4. Report to the user, most severe first: problem, evidence, fix. Say which findings you confirmed and which you did not.
5. Apply fixes only if the user asked for cleanup:
   - `safe_fixes`: apply on a new branch, in one commit.
   - `needs_eval`: these change agent behavior. Propose one at a time and measure it.
   - Leave security, permission and compliance rules alone unless the user approves that specific change.
6. For a finding that is intentional, add an entry with a reason and an `until` date to `.harness-audit/suppressions.json`.

The job is done when every high finding is confirmed, rejected or suppressed, and the branch passes the project's own checks.

To schedule it, use the team's scheduler (cron, launchd or CI) for step 2 and have an agent do steps 3 and 4. Keep fixes behind human review.

## Deep audit

An orchestrator opens many short read-only sessions, checks every quote against a snapshot of the code, and has a second model try to refute the severe findings.

1. Run the weekly audit first, so real command output is included, then copy its `sessions.jsonl` to `.harness-audit/`.
2. `python3 S/deep_audit.py plan --repo .` lists the units without calling a model.
3. Pilot with `python3 S/deep_audit.py run --repo . --max-units 3`. Read the report and the cost in `deep/sessions.jsonl`, and estimate the full run from them.
4. Tell the user the estimate and get approval for `--max-usd` and `--max-hours`.
5. Run it in the background: `nohup python3 S/deep_audit.py run --repo . --max-hours 6 --max-usd 40 > .harness-audit/deep.log 2>&1 &`. On macOS put `caffeinate -i` before `python3`.
6. `status` shows progress. The same `run` command resumes after a stop. A file named `STOP` in `.harness-audit/deep/` stops it.
7. Read `.harness-audit/deep/REPORT.md`, confirm the critical findings yourself, and turn them into actions.

Claude defaults to Sonnet 5.6 for units and Opus 5.6 for verification. For other models, copy `assets/opencode-auditor.md` to `~/.config/opencode/agents/harness-auditor.md` (sessions run in a snapshot, so a project-level agent may not load) and pass `--engine opencode --model provider/model`. Pilot this first: the OpenCode path has not been tested against a live install.

## Measure

1. Before a change: `python3 S/metrics.py tag --repo . --id <name> --description "<change>"`.
2. Collect at least 20 sessions on each side with a similar model mix, and record outcomes in `labels.csv` (`session_id,success`).
3. `python3 S/metrics.py compare --repo . --change <name>`, with `sessions.jsonl` covering both periods.

Judge by cost per successful task. Without labels, a harness that fails sooner looks cheaper. `gain-estimate.md` is for choosing what to fix first and is not a result. For prices, copy `assets/pricing.example.json` to `.harness-audit/pricing.json` and enter the real ones.

## Feedback

Write `verdicts.csv` (`check_id,verdict,reason`) with the codes listed in `scripts/feedback_export.py`, then run `python3 S/feedback_export.py --dir <report folder> --verdicts verdicts.csv`. The result contains only check ids, counts and fixed codes. Share only that file, after the user has read it.

## References

- `references/rule-catalog.md`: every check id, its meaning and known false positives. Read when interpreting findings.
- `references/model-profiles.md`: what differs between Claude, DeepSeek, Kimi and GLM, and when to split rules by model.
- `references/mobile-practices.md`: build, test, evidence and CLI output practices. Read when proposing fixes.
- `references/workspace-layouts.md`: nested repos, alternatives and how to study a monorepo.
- `references/history-sources.md`: where session history lives and what is missing from it.
