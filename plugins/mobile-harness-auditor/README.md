# Mobile Harness Auditor

Finds out why coding agents struggle in an Android, Kotlin Multiplatform or iOS project, and what to fix first. It reads agent rules, skills, model settings, build files and local session history, then reports problems ranked by severity, each with evidence and a fix.

> [!IMPORTANT]
> **Do not use version 0.1.0.** On a malicious repository it could write or delete files outside the project and run commands from that repository's git configuration. Its reports could hold secrets or sessions of another project, and some of its numbers and "safe" fixes were wrong. Update. Then save the files you wrote yourself (`config.json`, `labels.csv`, `pricing.json`, `changes.jsonl`, `suppressions.json`) from old `.harness-audit/` folders, delete those folders, and collect history again. See the [changelog](https://github.com/lomartins/mobile-harness-auditor/blob/main/CHANGELOG.md).

## Install

```
/plugin install mobile-harness-auditor --marketplace lomartins/mobile-harness-auditor
```

## Use

Open your project in Claude Code and ask: "Run the weekly harness audit." For a longer run, ask for a deep audit; the skill shows a cost estimate before it starts.

## Requirements

Python 3.9 or newer and git. The weekly checks run locally. Reviewing findings and running a deep audit use your configured model provider.

See the [project page](https://github.com/lomartins/mobile-harness-auditor) for the full documentation.
