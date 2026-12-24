# Mobile Harness Auditor

Finds out why coding agents struggle in an Android, Kotlin Multiplatform or iOS project, and what to fix first. It reads agent rules, skills, model settings, build files and local session history, then reports problems ranked by severity, each with evidence and a fix.

## Install

```
/plugin install mobile-harness-auditor --marketplace lomartins/mobile-harness-auditor
```

## Use

Open your project in Claude Code and ask: "Run the weekly harness audit." For a longer run, ask for a deep audit; the skill shows a cost estimate before it starts.

## Requirements

Python 3.9 or newer and git. The weekly checks run locally. Reviewing findings and running a deep audit use your configured model provider.

See the [project page](https://github.com/lomartins/mobile-harness-auditor) for the full documentation.
