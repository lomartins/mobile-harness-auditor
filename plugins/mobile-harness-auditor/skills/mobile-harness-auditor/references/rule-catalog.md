# Check catalog

Severity is the default; the report shows the actual one. "Heuristic" means expect false positives and read the source first.

`safe-fix` is used only for an edit that cannot change what an agent, a model or an endpoint does. In this version that is B14, and only when the project's own `gradle.properties` sets it, once. Everything else needs review, also when its severity is low.

## Instructions (static_audit.py)

| ID | Finds | Notes |
|---|---|---|
| U01 | Large instruction file | Costs tokens every turn. Size alone is not proof that rules are ignored |
| U02 | Emphasis words (MUST, CRITICAL) | Measured as a cost on Claude only; test on other models |
| U03 | Generic "check your work" ritual | Replace with the command that proves the work |
| U04 | "Think step by step" | Use the effort setting |
| U05 | Mandatory delegation | Say when delegation pays off |
| U06 | Review after every step | Use one final check |
| U07 | Dates, tickets, sprint notes | Text that changes often breaks the cached prefix. A fixed date that explains a rule is fine |
| U08 | No instruction file | |
| U09 | Missing path | Heuristic: may be created later, or be a bare file name or a git branch. Git-ignored paths are not reported |
| U10 | Missing script, target or module | |
| U11 | AGENTS.md and CLAUDE.md repeat the same rules | Heuristic: most rules match, but some may exist in one file only. A linked or importing CLAUDE.md is not reported. Keep the Claude-only rules when you import |
| U12 | Duplicate rule across files | Heuristic: word overlap. Read both files: each may load for a different agent. Rules that differ only in a "not", a condition or a number are usually skipped, but not always |
| U13 | Possible contradiction | Heuristic: word overlap plus opposite polarity. At most three per rule |
| U14 | Many fixed subagent roles | |
| U15 | Many MCP servers | |
| U16 | Thin skill description | |
| U17 | Large SKILL.md | |
| U18 | Example dialogues in rules | |
| U19 | No no-edit paths in a mobile repo | |
| U20 | No build or test command | |
| U21 | Modules without local instructions | Add only to modules agents edit often |
| A01 | Vague wording | Heuristic |
| A02 | Depends on people or private sources | Heuristic. "Ask the user before..." is an approval gate and is not reported |
| A03 | Prohibition without alternative or reason | Heuristic |
| A04 | No completion criteria anywhere | |
| S01 | Secret in a committed config | Rotate the key |

## Harness and model configuration (static_audit.py)

| ID | Finds | Notes |
|---|---|---|
| C01 | Deprecated Claude Code variable | |
| C02 | Unmapped model slot on a third-party endpoint | |
| C03 | Context window not declared | |
| C04 | Base URL ends in /v1 | |
| C05 | Two credentials set | |
| C06 | Subagent without a pinned model | Inherits the session model |
| O01 | OpenCode config does not parse | |
| O02 | Reasoning not sent back | Needs `interleaved`, and a gateway that keeps the field |
| O03 | Context or output limit missing | |
| O04 | Output limit too low for reasoning | |
| O05 | OpenCode subagent without a model | |
| M01 | Retired model id | |
| M02 | Sampling parameter ignored or rejected | |
| M03 | Parameter the model does not accept | |
| D05 | DeepSeek base URL without /anthropic | Only for DeepSeek's own host. An endpoint change needs approval |
| G02 | GLM preserved thinking off | |
| G04 | Low timeout for GLM | |
| K05 | Kimi through OpenRouter | |

## Reasoning and history (reasoning_audit.py)

| ID | Finds | Notes |
|---|---|---|
| R01 | Same tool call repeated without progress | Counts repeats with no edit in between, or with the same failure after an edit. Polling is a valid reason. Two errors that take turns, and errors with random text, can hide a loop |
| R02 | Failing command retried without progress | Same counting as R01, and a passing run starts a new count. Edits made through shell commands or subagents are not seen, so check for them |
| R03 | Edit undone by a later edit | |
| R04 | Same file read many times | |
| R05 | Reasoning repeats | |
| R06 | Agent mentions conflicting instructions | Strong signal when linked to a rule |
| R07 | Rule appears next to hesitation | Heuristic |
| R08 | Agent hit a stale rule | |
| R09 | Rule never mentioned | Weak: rules can work silently |
| R10 | Session ended announcing work | |
| R11 | Turns cut by the output limit | |
| R12 | Different model answered | Check gateway fallback |
| R13 | Reasoning passthrough error | |

## Command output, build and test use (output_audit.py)

| ID | Finds | Notes |
|---|---|---|
| N01 | Large output | |
| N02 | Mostly progress, task lines or duplicates | |
| N03 | One command dominates tool tokens | |
| N04 | Color codes or redraws | |
| N05 | Failure without an error line | |
| N06 | Output cut by the harness | |
| N07 | Failure output over 10,000 characters | |
| N08 | Streaming logcat | |
| N09 | Unfiltered logcat | |
| N10 | Raw UI dump in context | |
| N11 | Failure text with exit code 0 | The command table lists these apart from failures by exit code |
| N12 | Long failure without a log path | |
| B01 | Same build many times in a session | |
| B02 | Clean build or cache disabled | |
| B03 | Project-wide Gradle task | |
| B04 | All KMP targets built | |
| B05 | Slow command | Threshold in config.json |

## Workspace, build setup and evidence (workspace_audit.py)

| ID | Finds | Notes |
|---|---|---|
| W01 | Nested repo hidden from search | |
| W02 | Nested repo not ignored or declared | |
| W03 | Broken submodule entry | Read from the index, so it also works in a fresh clone |
| W04 | Nested repo without instructions | |
| W05 | Repo rules skipped by Claude Code | |
| W06 | Repos not pinned to revisions | A pin kept inside a tool is not detected |
| W07 | Uncommitted or unpushed work | Information |
| W08 | Guards inactive from the root | |
| W09 | Duplicate skill name | |
| W10 | Rule does not name its repo | Heuristic |
| W11 | Toolchain versions differ | Reads gradle/libs.versions.toml |
| B10 | Configuration cache off | |
| B11 | Build cache off | |
| B12 | Daemon disabled | |
| B13 | Heap not set | |
| B14 | Configure on demand with KMP | Names the file that sets it, which can be in the user's Gradle folder |
| B15 | Kotlin/Native cache overridden | |
| B16 | mavenLocal() | |
| B17 | Dynamic or snapshot version | |
| B18 | buildSrc | |
| B19 | Transitive export | |
| B20 | Composite build without substitutions | |
| B21 | iosX64 target | |
| B23 | xcodebuild piped without pipefail | |
| B24 | Project-wide task in scripts or docs | |
| E01 | Unbounded logcat in scripts or docs | |
| E02 | dumpsys without a service | |
| E03 | Screenshot through adb shell | |
| E04 | Deprecated Android CLI option | |
| E05 | Compose tags not exposed | |
| E06 | Secure screens | |

`fix` text in each finding gives the recommended action.
