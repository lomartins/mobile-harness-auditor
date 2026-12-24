# Mobile Harness Auditor

Finds out why coding agents struggle in an Android, Kotlin Multiplatform or iOS project, and what to fix first. It reads agent rules, skills, model settings, build files and local session history, then reports problems ranked by severity, each with evidence and a fix.

> [!WARNING]
> **Do not use version 0.1.0 on repositories you do not trust, or on projects with sensitive data.** A review found that:
> - a malicious repository can make it write or delete files outside the project, or run commands set in that repository's git configuration;
> - reports can contain secrets, or sessions from another project whose folder name starts the same way;
> - cost comparisons can be wrong, and some fixes labeled safe are not.
>
> If you already ran it, do not share the `.harness-audit/` folder, and review every suggested fix before applying it. Version 0.1.1 will fix these problems.

## Install

```
/plugin install mobile-harness-auditor --marketplace lomartins/mobile-harness-auditor
```

## Use

Open your project in Claude Code and ask: "Run the weekly harness audit." For a longer run, ask for a deep audit; the skill shows a cost estimate before it starts.

## Requirements

Python 3.9 or newer and git. The weekly checks run locally. Reviewing findings and running a deep audit use your configured model provider.

See the [project page](https://github.com/lomartins/mobile-harness-auditor) for the full documentation.
