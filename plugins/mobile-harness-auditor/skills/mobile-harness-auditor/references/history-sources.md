# Session history

`collect_history.py` reads local history and writes one session per line to `sessions.jsonl`.

| Source | Location | Override |
|---|---|---|
| Claude Code | `~/.claude/projects/**/*.jsonl` | `--claude-dir` |
| OpenCode | `~/.local/share/opencode/opencode.db` | `--opencode-db` or `OPENCODE_DB` |
| OpenCode exports | JSON files from the export command | `--opencode-export 'dir/*.json'` |

All local history is read, but only sessions started inside `--repo` are kept, unless `--all-projects` is passed. The folder is compared by path component after resolving links, the same way for the three sources. Sessions with no recorded folder are left out, and so is a session that also worked in a folder outside `--repo`. `collect-summary.json` counts what was left out and skipped. Skipped records are counted over all projects.

A resumed or forked session starts with a copy of the earlier one. Each message is counted once, in the session that started first. The cost recorded for a resumed session can include the earlier spend, so it is not used. The same goes for a session spread over several files, unless one of them holds every message.

## Limits

- **Claude Code reasoning is usually empty** in saved history. For Claude sessions the audit relies on visible text and tool calls. OpenCode sessions normally keep reasoning text.
- **Outputs may already be shortened** by the harness, so N01 and N07 can underestimate. Compare with the log written by the command.
- **OpenCode's database format is not a public contract.** If collection warns or finds nothing, use exports.
- **Cost** is the value the harness recorded, or prices from `pricing.json`. OpenCode counts reasoning apart from output, and it is priced like output. A cost is unknown when one reply has no usage or price, when the recorded total is older than the last reply of the session or of one of its subagents, or when a record of the session is damaged. When `pricing.json` has cache prices for a model, a reply without cache counts is also unknown. Leave the cache prices out only for a model whose cache is not billed. A recorded zero for used tokens means that the harness knows no price. With a gateway, prefer billing data through the `cost_usd` column of `labels.csv`, which is taken as the cost of the whole task.
- **Subagents** are separate sessions with a `parent_id`. `metrics.py` adds their cost and tokens to the parent once. If one was left out, the totals of the task are unknown. The total that Claude Code records includes those that had finished; it is used only when it was written after their last reply.
- **Loops:** a repeated failure is recognized by its error lines without times, line numbers, temp paths, ids and numbers of four or more digits. Other values that change on every run, such as random words, can hide a loop. A failure such as "expected 1500, got 1400" looks the same after 1400 becomes 1450.
- **Duration** includes time spent waiting for permission.
- **Secrets:** common key formats, private key blocks, bearer tokens, passwords in URLs and values stored under names such as `password`, `secret` or `token` are redacted before anything is shortened or stored. This cannot recognize every secret, and personal data and internal names are not redacted. Treat the output folder as confidential.
- **Damaged records** are skipped and counted, and make the totals of their session unknown. Rates count what the rest shows, but not what it does not show.
- **Reused ids:** some gateways give every reply the same id. A user message, or a tool result after a finished reply, then starts a new reply. When nothing says that the reply had finished, the usage of the session is unknown.
- **Truncation** is unknown when one reply has no recorded stop reason and no other one was cut off.

## Session fields

`tool_version`, `source`, `session_id`, `parent_id`, `project` (where it started), `projects` (every folder it worked in, Claude Code only), `started`, `primary_model`, `usage`, `cost_recorded` and `turns`. Assistant turns have `text`, `reasoning`, `tool_calls`, `stop_reason`, `error` and the final `usage` of the reply. The `input` of a tool call is valid JSON whose long values are shortened one by one. Tool turns have `tool_results` with `is_error`, `duration_s`, the start and end of the output, and `stats` computed on the full output, with lines over 2,000 characters shortened.
