# Changelog

## 0.1.1

A safety release. It adds no features. Do not use 0.1.0.

### Upgrade

1. Delete old `.harness-audit/` folders. They can contain secrets and sessions of other projects. Keep your own `config.json`, `labels.csv`, `pricing.json`, `changes.jsonl` and `suppressions.json` if you have them.
2. Collect history again. Token counts, costs, loop rates and scores from 0.1.0 are not comparable with the new ones.
3. Review fixes that you applied because 0.1.0 called them safe, above all merged or deleted duplicate rules and changed endpoints.

### Security

- A link committed in `.harness-audit/` could make 0.1.0 overwrite or delete files outside the project, through a normal clone. The output folder is now refused when it is, contains, or sits below a link inside the repo.
- Git commands could start programs named in the audited repo's `.git/config` (file system monitor, filters, hooks, signature checks). A normal clone does not carry that file, but an archive or a shared folder does. All git calls now go through one function that turns these off.
- The deep audit gave the model a full clone: secret files stayed in the git data, several secret file types were not removed, files with accents in their path were missed, and links could point outside. It is now a plain copy without any of these, and known secret formats inside files are redacted.
- The static checks could copy text from outside the repo into reports through linked files. Such links are ignored.
- The OpenCode engine can load and run plugins, config and instructions of the audited project. OpenCode has no setting that reliably prevents this, so the engine needs `--allow-project-opencode-config`.
- Text from the repo and its logs is escaped in reports, quoted in prompts, and declared as data.

### Privacy

- Sessions of a folder whose name starts the same way (`app` and `app-ios`) were mixed in, and exports were not filtered. All sources now use the same path check. Sessions of unknown origin are left out and counted.
- Many more secret formats are redacted, in every stored copy and before text is shortened. In 0.1.0 a key could survive in the `error` field or in a shortened command.

### Fixed numbers

- Token usage came from the first piece of a streamed reply instead of the last, and replayed messages of resumed sessions were counted again.
- Missing costs looked like savings, subagent costs were lost, and loops that nobody measured were shown as zero. Incomplete data is now shown as unavailable, with its coverage.
- A repeated command counts as a loop only when nothing changed in between or the same error came back. Failing OpenCode commands and failures hidden by a pipe are recognized.
- Failures of commands with long arguments were missed.

### Fixed advice

- Changes of endpoint, model or credentials, removal of duplicate rules, and other edits that need judgment are no longer called safe. Opposite rules are not duplicates, and a linked `CLAUDE.md` is not a copy.
- The weekly report shows every high finding, says how many others it leaves out, and shows what `suppressions.json` hides. Labels and prices are read again on every run.
- "Ask the user before..." and git-ignored paths are no longer reported as problems. Broken submodule entries are found in fresh clones.

### Fixed deep audit

- Parallel sessions could each spend the whole remaining budget, and sessions ran past the time limit. Money is reserved before a session starts, and running sessions are stopped at the limit.
- Results from before a commit could be reported as confirmed after it. A changed commit now starts the audit again.
- A session that skipped its checklist counted as a full review. It is now retried, and unresolved checks are listed.
- The money kept for verification could block a resumed run for ever and was reported as a pilot limit.
- Auditing a subfolder of a repo works, and covers only that folder.

### Changed behavior

- Damaged history records are skipped and counted instead of ending the run.
- `--max-usd` includes sessions that ended without reporting a cost, as their whole share.

## 0.1.0

First public version. Withdrawn, see above.
