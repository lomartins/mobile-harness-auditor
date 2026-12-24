# Workspace layouts

Checked 2026-12-23 with Claude Code 2.1.357 and OpenCode 1.19.6. Both change often, so test again on the versions in use.

## Repos cloned inside another repo

What goes wrong, most severe first:

1. **Search misses code.** Searches from the root skip ignored folders, and the agent concludes there are no usages.
2. **Rules are skipped.** By default Claude Code reads AGENTS.md only when no CLAUDE.md exists in the launch folder or above. A root CLAUDE.md therefore hides nested repos that only have AGENTS.md.
3. **Versions drift.** Without pinned commits, evidence can come from a mix of revisions.
4. **Guards do not load.** Shared settings and hooks come from the launch folder.
5. **Edits and commits land in the wrong repo.**
6. **Worktrees of the outer repo contain no clones,** so parallel agents share one checkout.

Fixes that keep the layout:

- Ignore clones in `.git/info/exclude` instead of `.gitignore`, and add `!/<repo>/` to `.ignore`. In tests this kept them visible to both ripgrep and Claude Code's search. `.gitignore` plus `.ignore` helped only ripgrep.
- Give each repo an AGENTS.md, plus a CLAUDE.md containing `@AGENTS.md`.
- Keep the root file a short map: each repo's path, purpose, consumers and commands, and "name the target repo before editing".
- Pin one commit per repo in a manifest. Print commits and dirty state in every build and evidence result.
- Block `git add -A` and `git clean -ff` at the root.

## Alternatives

| Layout | Good for | Cost |
|---|---|---|
| Neutral workspace repo with a manifest, tools and apps side by side | Work across repos | One more repo |
| Launch inside the app repo, with tools installed | Work in one repo; its rules and guards load | Weak across repos |
| Submodules | Native commit pins | Detached HEADs confuse agents |
| Shared skills as a versioned plugin | Several repos using one harness | Packaging differs between Claude Code and OpenCode |
| Tool exposed through MCP | Typed results for every agent | A server to maintain; does not fix search or rules |
| Monorepo | Frequent changes across repos | CI, ownership and migration work |

## Studying a monorepo

1. Measure how many changes touch two or more repos, time from shared change to app, version incidents and CI time.
2. Pin versions now. This helps whatever is decided.
3. Try composite builds between the repos. They give much of the local benefit without a merge.
4. Rehearse the merge on fresh clones. `git filter-repo --to-subdirectory-filter` gives clean history but changes every hash; a move commit plus a merge keeps hashes. Check whether audit records cite commits.
5. Prove selective CI: shared code triggers its consumers, and a change in one app does not build the other.
6. Settle ownership, release tags and access.
7. Run the same 10 to 20 tasks with agents in both layouts.

Merge if changes across repos are common and steps 5 and 6 work. Stay if repos release independently or need separate access. Published experience goes both ways: some teams report much faster loops after merging, and others moved shared code out because building it cost more than it was worth. A monorepo still needs instructions per module.

## Sources

- https://code.claude.com/docs/en/memory
- https://code.claude.com/docs/en/settings
- https://code.claude.com/docs/en/large-codebases
- https://opencode.ai/docs/rules/
- https://docs.gradle.org/current/userguide/composite_builds.html
- https://kotlinlang.org/docs/multiplatform/multiplatform-project-configuration.html
- https://dohyeon.com/posts/monorepo-11x-faster-development-turnaround (merged)
- https://kotlinlang.org/case-studies/cash-app/ (moved shared code out)
