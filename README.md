<p align="center">
  <img src="assets/logo.svg" width="132" alt="Mobile Harness Auditor logo">
</p>

<h1 align="center">Mobile Harness Auditor</h1>

<p align="center">
  <b>Find out why your coding agents struggle in your mobile codebase, and what to fix first.</b><br>
  An agent skill for Android, Kotlin Multiplatform and iOS projects.<br>
  Works with Claude Code, OpenCode and Codex.
</p>

<p align="center">
  <a href="https://github.com/lomartins/mobile-harness-auditor/actions/workflows/tests.yml"><img src="https://github.com/lomartins/mobile-harness-auditor/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
  <img src="https://img.shields.io/badge/python-3.9%2B-3DDC97" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/dependencies-none-3DDC97" alt="No dependencies">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-3DDC97" alt="MIT license"></a>
</p>

<p align="center">
  <a href="#install">Install</a> ·
  <a href="#what-it-finds">What it finds</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#deep-audit">Deep audit</a> ·
  <a href="#privacy">Privacy</a>
</p>

> [!IMPORTANT]
> **Do not use version 0.1.0.** On a malicious repository it could write or delete files outside the project and run commands from that repository's git configuration. Its reports could hold secrets or sessions of another project, and some of its numbers and "safe" fixes were wrong. Update. Then save the files you wrote yourself (`config.json`, `labels.csv`, `pricing.json`, `changes.jsonl`, `suppressions.json`) from old `.harness-audit/` folders, delete those folders, and collect history again. See the [changelog](CHANGELOG.md).

---

Your agent reruns the same broken build. It ignores a rule you wrote last month. It says a class has no usages when it has forty. You try a bigger model, and the bill grows faster than the results.

Often the model is not the problem. The problem is what surrounds it: rules that contradict each other, a build command that prints thousands of lines and hides the error, a repo the search tool cannot see.

**Mobile Harness Auditor reads your rules, your configuration and your real agent sessions, then gives you a list of problems ranked by severity, each with its evidence and a suggested fix.**

## Install

**Claude Code, Codex, OpenCode and other agents**, with one command (needs Node.js 22.20 or newer):

```bash
npx skills add lomartins/mobile-harness-auditor -g
```

The [skills CLI](https://github.com/vercel-labs/skills) asks which agents to install for. To choose them up front, add `-a claude-code -a codex -a opencode`. To update later, run `npx skills update mobile-harness-auditor -g`.

**Claude Code plugin**, with no Node.js needed:

```
/plugin marketplace add lomartins/mobile-harness-auditor
/plugin install mobile-harness-auditor@mobile-harness
```

Pick one method, so the skill is not loaded twice. Then open the project you want to audit and ask:

> Run the weekly harness audit.

The scripts need Python 3.9 or newer and git.

| | Claude Code | OpenCode | Codex |
|---|---|---|---|
| Run the skill | Yes | Yes | Yes |
| Learn from past sessions | Yes | Yes | Not yet |
| Power the deep audit | Yes | Experimental | Not yet |

<details>
<summary>Install by hand</summary>

```bash
git clone https://github.com/lomartins/mobile-harness-auditor
mkdir -p ~/.claude/skills
cp -r mobile-harness-auditor/plugins/mobile-harness-auditor/skills/mobile-harness-auditor ~/.claude/skills/
```

</details>

## What it finds

105 checks across the places where mobile agent setups break:

| Area | Examples |
|---|---|
| **Rules** | Contradictions, vague wording, dead paths, commands that no longer exist, missing completion criteria |
| **Agent behavior** | Loops, failing commands retried, edits that undo each other, reasoning that mentions conflicting rules |
| **Command output** | Progress bars and task lists that fill the context, failures without a cause, failures that exit 0 |
| **Builds and tests** | Caches turned off, project-wide builds for a one-module change, every KMP target built for an Android edit |
| **Device evidence** | Unbounded `logcat`, raw UI dumps, screenshots that fail silently on secure screens |
| **Workspace** | Nested repos hidden from search, rules that never load, toolchain versions that drift between repos |
| **Model settings** | Rejected parameters, lost reasoning, low output limits and unpinned subagents for Claude, DeepSeek, Kimi and GLM |

The [check catalog](plugins/mobile-harness-auditor/skills/mobile-harness-auditor/references/rule-catalog.md) lists every check and says which ones are heuristics.

### What a finding looks like

This one comes from a deep audit of a small sample project:

> **High: Opposite rules for where new screens go**
>
> Line 4 requires new screens in the `feature` module. Line 5 forbids adding code there and sends new screens to `app`. An agent cannot obey both, so screen placement depends on which line it follows.
>
> `AGENTS.md:4`
>
> **Fix:** Delete line 4 and keep the `app` rule, since `settings.gradle.kts` includes only `:app`.

## How it works

```mermaid
flowchart LR
    A[Rules, skills<br>and configs] --> D[Local checks]
    B[Agent session<br>history] --> D
    C[Repos and<br>build files] --> D
    D --> E[Agent confirms<br>each finding]
    E --> F[Ranked report<br>with fixes]
    F --> G[You approve<br>changes]
    G -.-> D
```

1. **Scripts look for candidates.** They run on your machine and call no model.
2. **Your agent checks them.** It opens the cited file or session and drops false alarms.
3. **You decide.** Nothing is edited without your request. Your agent checks every edit first, and proposes changes that affect behavior one at a time.

The weekly report also shows cost, loops and success of two periods side by side, each with the number of sessions behind it. These numbers do not prove that a change helped.

Run it weekly to catch rules that go out of date.

### Ask for what you need

| Say | You get |
|---|---|
| "Run the weekly harness audit" | Ranked findings and a cleanup plan |
| "Why does the agent keep looping on builds?" | The sessions, commands and rules behind the loop |
| "Run a deep audit of this project" | A long, resumable audit with a cost estimate first |
| "Show this week beside last week" | The values of both weeks and how complete their data is, without a verdict |

## Deep audit

For large projects, an orchestrator can work for hours without relying on one very long session:

- It splits the project into small units and gives each one a **fresh, read-only session**.
- It works on a **disposable copy** of the committed files, without git data, links that leave the repo, or files that usually hold secrets.
- It **checks every quote** against the code and discards findings whose evidence does not exist.
- A second model **tries to refute** the critical and high findings.
- It reserves money before each session starts and **stops at your time and cost limits**. One session can still overspend its share if the engine does not keep to it: Claude Code has a limit for that, OpenCode does not.
- It includes recorded command output only when you name a weekly report in the plan (`--samples`), and only from sessions that worked in this project alone. A new plan without it sends none.
- It **resumes** where it left off. After a new commit it starts again, because any result may depend on a changed file.

Start with a three-unit pilot to see the real cost on your project. The skill asks for your approval before a full run.

## Privacy

- The weekly checks run locally, and the scripts send nothing over the network. They do not run programs named in the audited repo's git configuration, and do not read or write through links that leave it.
- Only sessions that stayed inside the audited folder are kept; the others are counted. To find them, the scripts read the whole local history. Common key formats and passwords are redacted, but no filter recognizes every secret.
- The optional `npx skills` installer is a separate tool with its own anonymous telemetry. Set `DISABLE_TELEMETRY=1` to turn it off.
- When your agent reviews the findings, it reads them through the model provider you already use. A deep audit sends project files and samples of recorded command output to that provider too.
- Reports can contain excerpts from your sessions. They go to `.harness-audit/`. The scripts ask git whether that folder is really ignored, and refuse to write if it is not. Treat it as confidential. Your own files there, such as `labels.csv`, are read but never copied, changed or deleted; only `metrics.py tag` adds a line to `changes.jsonl`.
- To report a problem with the skill, use its feedback export. It contains only check ids, counts, numeric profiles of unnamed commands, model families, fixed codes, and your OS and Python version.

## Status

This is an early release. What to expect:

- The self-tests use synthetic projects and make no model calls.
- The deep audit has completed small live pilots with Claude on a sample project, not a full run on a large one. The OpenCode engine has not been tested live, and OpenCode can load and run plugins of the audited project, so it needs an explicit flag: use it only on projects you trust.
- **Planned for 0.2:** a before/after comparison that says whether a change helped, after it has been validated with real data. This version makes no such claim.
- Costs, tokens and loop rates are shown as unavailable when part of the data is missing, so incomplete history gives fewer numbers.
- Text checks, such as contradictions, duplicates and vague wording, produce false positives. That is why an agent reviews them before you see the result.
- The estimates in `gain-estimate.md` are rough priors for choosing what to fix first. They are not results.

### Known issues in 0.1.1

A fix for both is ready and will ship in 0.1.2.

- **OpenCode output from another folder.** If an OpenCode session that started in the audited folder ran a command in another folder (the shell tool's `workdir`), or was continued or forked in another folder, a deep audit with `--samples` can send that command's output to the model. Until 0.1.2, do not use `--samples` with OpenCode history that touches projects you must keep apart. Without `--samples`, no command output is sent.
- **Cost too low.** If a background subagent was still replying when Claude Code last recorded the cost of a session, that cost can miss part of the reply and still be shown as complete. A cost you enter in `labels.csv` is not affected.

## Contributing

The most useful report is a wrong or missed finding. [Open an issue](https://github.com/lomartins/mobile-harness-auditor/issues) with the check id and a minimal example, and leave out private code.

To run the tests:

```bash
cd plugins/mobile-harness-auditor/skills/mobile-harness-auditor/scripts
for t in selftest*.py; do python3 "$t"; done
```

## License

[MIT](LICENSE). This is an independent project, not affiliated with Anthropic, Google, JetBrains or Apple.
