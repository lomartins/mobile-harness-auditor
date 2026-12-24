# Session history

`collect_history.py` reads local history and writes one session per line to `sessions.jsonl`.

| Source | Location | Override |
|---|---|---|
| Claude Code | `~/.claude/projects/**/*.jsonl` | `--claude-dir` |
| OpenCode | `~/.local/share/opencode/opencode.db` | `--opencode-db` or `OPENCODE_DB` |
| OpenCode exports | JSON files from the export command | `--opencode-export 'dir/*.json'` |

Only sessions started inside `--repo` are kept, unless `--all-projects` is passed.

## Limits

- **Claude Code reasoning is usually empty** in saved history. For Claude sessions the audit relies on visible text and tool calls. OpenCode sessions normally keep reasoning text.
- **Outputs may already be shortened** by the harness, so N01 and N07 can underestimate. Compare with the log written by the command.
- **OpenCode's database format is not a public contract.** If collection warns or finds nothing, use exports.
- **Cost** is the value the harness recorded, or prices from `pricing.json`. With a gateway, prefer billing data through the `cost_usd` column of `labels.csv`.
- **Duration** includes time spent waiting for permission.
- **Secrets:** common key formats are redacted, but personal data and internal names are not. Treat the output folder as confidential.

## Session fields

`source`, `session_id`, `project`, `started`, `primary_model`, `usage`, `cost_recorded` and `turns`. Assistant turns have `text`, `reasoning`, `tool_calls`, `stop_reason` and `error`. Tool turns have `tool_results` with `is_error`, `duration_s`, the start and end of the output, and `stats` computed on the full stored text.
