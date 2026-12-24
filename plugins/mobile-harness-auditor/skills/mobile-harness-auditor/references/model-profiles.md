# Model profiles

Checked 2026-12-23. `assets/model-profiles.json` holds the data the scripts use; update both together. The weekly report warns when they are more than 60 days old. Confirm in the vendor docs before acting on a model-specific finding.

## Should rules be split by model?

Split settings, not project knowledge.

- **Shared by every model:** architecture, commands, no-edit paths, completion criteria, security. Keep one AGENTS.md and import it from CLAUDE.md. Two copies drift.
- **Separate per model:** effort, output limit, context limit, sampling parameters, reasoning passthrough and role. These belong in the harness config.
- **Small overlay, only with evidence:** extra structure for one model (a short plan, a checklist) goes in that agent's prompt. Add it when the same task set shows a gain on that model.

Reason: Anthropic reports removing over 80% of Claude Code's system prompt for its Claude 5 models without a measured loss. That result says nothing about other model families. One study also found that the best rule wording varied by model.

## Settings

| | Claude 5.5 / 5.6 | DeepSeek V4.x | Kimi K3 / K3.1 | GLM 5.3 / 5.4 |
|---|---|---|---|---|
| Do not send | temperature, top_p, top_k (5.6 rejects them) | temperature and penalties (ignored while thinking) | temperature, top_p, K2-style `thinking` | `thinking.type: disabled` |
| Reasoning between turns | Keep thinking blocks unchanged | Return `reasoning_content` | Return `reasoning_content` | Return it unmodified, with `clear_thinking: false` |
| Output room | 64k or more; thinking counts | 32k or more (our floor) | 16k or more | 32k or more (our floor) |
| Watch for | Sonnet 5.6 defaults to medium effort, 5.5 to high | Retired ids `deepseek-chat`, `deepseek-reasoner` | Large tool lists; schema errors through OpenRouter | Long turns need a long timeout |

## Practices

| Practice | Claude 5.x | DeepSeek, Kimi, GLM |
|---|---|---|
| State the goal, limits and completion check | Yes | Yes |
| "Double-check your work" | Remove | Replace with an exact command |
| Emphasis words | Remove, except hard limits | Test |
| Reviewer on every step | Remove | Prefer tests and one final review |
| Mandatory delegation | Remove | Remove; pin the model of each subagent |
| Explicit plan for long tasks | Usually not needed | Try it and measure |
| Short sessions with a handoff file | Useful for long work | Recommended |
| Few tools enabled | Yes | Yes |

Costs Anthropic measured on its own support-ticket benchmark: "review your work" +23%, reviewer on every tool call +89%, mandatory specialist +55%, emphasis words +11%. They are priors for Claude. The right-hand column is a starting point, not a measurement.

## Using several models

- Compare harness and model together, on 10 to 20 real tasks. Public rankings contradict each other.
- Subagents save money only when the work would be delegated anyway and the cheaper model is pinned.
- Changing model mid-session pays for the context again. Write a handoff file and start a new session.
- Behind a gateway, first check that it keeps reasoning fields, does not inject parameters, does not lower output limits, and reports which model answered.

## Sources

- https://claude.com/blog/the-new-rules-of-context-engineering-for-claude-5-generation-models
- https://claude.dev/blog/unhobbling-agent-harnesses
- https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-sonnet-5-6
- https://arxiv.org/html/2611.04367 (rule wording by model)
- https://arxiv.org/html/2602.11988 (value and cost of context files)

The DeepSeek, Kimi and GLM rows come from search excerpts of vendor documentation, not full pages. Check them first when a finding depends on them.
