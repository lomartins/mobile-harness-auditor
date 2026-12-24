# Changelog

## 0.1.1

A trust and safety release. The only new options are `--samples` and `--no-samples` of the deep audit. Do not use 0.1.0.

Two known issues remain: see [Status](README.md#known-issues-in-011) in the README.

### Upgrade

1. Save the files you wrote yourself from old `.harness-audit/` folders: `config.json`, `labels.csv`, `pricing.json`, `changes.jsonl` and `suppressions.json`, also from the `reports/` folders below.
2. Delete the old folders. They can contain secrets and sessions of other projects.
3. Collect history again. Token counts, costs, loop rates and scores from 0.1.0 are not comparable with the new ones.
4. Review fixes that you applied because 0.1.0 called them safe, above all merged or deleted duplicate rules and changed endpoints.

### Removed: claims of improvement

- Comparisons show the values of two periods side by side, each with its coverage. Percentages, changes and confidence intervals are gone, because they were never validated with real data. A before/after comparison is planned for 0.2.
- `gain-estimate.md` has no total any more and says that it is a prior, not a result.

### Security

- A link committed in `.harness-audit/` could make 0.1.0 overwrite or delete files outside the project, through a normal clone. The output folder is now refused when it is, contains, or sits below a link inside the repo.
- An existing `.gitignore` in the output folder is never changed. Git is asked whether every output, the chosen `--outfile` and the real folder of the deep audit's copy are ignored and untracked, and the scripts refuse to write if not.
- Git commands could start programs named in the audited repo's `.git/config` (file system monitor, filters, hooks, signature checks). A normal clone does not carry that file, but an archive or a shared folder does. All git calls now go through one function that turns these off.
- The deep audit gave the model a full clone: secret files stayed in the git data, several secret file types were not removed, files with accents in their path were missed, and links could point outside. It is now a plain copy without any of these, and known secret formats are redacted in source, text and UTF-16 files. Binary files are only named.
- A project from an archive could lead the deep audit to the git data of another repo. File contents now come only from an object folder that was checked first: that of an ordinary clone, a worktree or a submodule whose data names the project back. Any link in `.git` (except hooks), borrowed objects and unknown layouts are refused, also clones made with `--shared`, `--reference` or `--separate-git-dir`. Make a fresh clone.
- The deep audit could send command output of another project. It now takes samples only from the folder given with `--samples`, chosen anew with every plan, and leaves out every session that also worked outside the audited folder.
- The static checks could copy text from outside the repo into reports through linked files. Such links are ignored.
- The OpenCode engine can load and run plugins, config and instructions of the audited project. OpenCode has no setting that reliably prevents this, so the engine needs `--allow-project-opencode-config`.
- Text from the repo and its logs is escaped in reports, quoted in prompts, and declared as data.

### Privacy

- Sessions of a folder whose name starts the same way (`app` and `app-ios`) were mixed in, and exports were not filtered. All sources now use the same path check. Sessions of unknown origin are left out and counted.
- Many more secret formats are redacted, in every stored copy and before text is shortened. In 0.1.0 a key could survive in the `error` field or in a shortened command. Suppression reasons are redacted. The weekly report no longer makes copies of labels and prices.

### Your files

- `config.json`, `labels.csv`, `pricing.json` and `suppressions.json` are only read, and `changes.jsonl` only grows. A file that you name as input is never deleted or replaced, whatever it is called. `--outfile`, the feedback export's `--out` and the deep audit's copy refuse to replace something that they did not make.

### Fixed numbers

- Token usage came from the first piece of a streamed reply instead of the last, and replayed messages of resumed sessions were counted again.
- Missing costs looked like savings, subagent costs were lost, and loops that nobody measured were shown as zero. Incomplete data is now shown as unavailable, with its coverage. One reply without usage, one missing price, a recorded total older than the last reply of the session or of a subagent, missing counts of a paid cache, an unknown stop reason, a damaged record, a subagent that was left out, or scores of other data are enough.
- The recorded total of a session is not used when the session starts with a copy of another one, or is spread over several files of which none holds everything.
- Replies of gateways that give every reply the same id were merged into one.
- Success rate and cost per success are shown with the number of labeled sessions.
- Observed spend uses the bills in `labels.csv`, and is unknown when a cost is missing.
- A repeated command counts as a loop only when nothing changed in between or the same error came back. Failing OpenCode commands and failures hidden by a pipe are recognized.
- Failures of commands with long arguments were missed.

### Fixed advice

- Changes of endpoint, model or credentials, removal of duplicate rules, and other edits that need judgment are no longer called safe. A linked `CLAUDE.md` is not a copy, and most opposite rules are no longer reported as duplicates. The duplicate checks remain heuristics.
- Gradle settings are reported with the file and line that sets them. A setting from the user's own Gradle folder is never a safe fix.
- The weekly report shows every high finding, says how many others it leaves out, and shows what `suppressions.json` hides. Labels and prices are read again on every run.
- "Ask the user before..." and git-ignored paths are no longer reported as problems. Broken submodule entries are found in fresh clones.

### Fixed deep audit

- Parallel sessions could each spend the whole remaining budget, and sessions ran past the time limit. Money is reserved before a session starts, and running sessions are stopped at the limit.
- Results from before a commit could be reported as confirmed after it. A changed commit now starts the audit again.
- A session that skipped its checklist counted as a full review. It is now retried, and unresolved checks are listed.
- The money kept for verification could block a resumed run for ever. Verification now runs before the cross-repo check, and the report names the limit that really stopped the run.
- Units recovered by a later run get their cross-repo check. Instruction files reached through a link are audited. A run with nothing to audit says so.
- After a stop signal the audit could wait up to 20 minutes for an engine that ignores it.
- A relative `--out` gave the engine a folder that did not exist.
- A state file that came with the project or from another folder is not used.
- Auditing a subfolder of a repo works, and covers only that folder.

### Changed behavior

- Damaged history records are skipped and counted instead of ending the run.
- `--max-usd` includes sessions that ended without reporting a cost, as their whole share.
- Only one weekly audit at a time can use an output folder. A lock left by a killed run is reported with what to do.
- One rule gives at most three contradiction findings, with the number of the others.

### Known limits, planned for 0.2

- A before/after comparison that is validated with real data.
- Redaction is slow on large repos with many secret names: about 2 s per MB of such code on every plan and run. It misses unquoted Gradle values (`storePassword x`), secrets in comments and in plain function arguments.
- Costs of a session whose files each hold a part of it.
- U09 and U10 on valid names, and B16, B17, B24 and E01 on commands that are only forbidden or commented out, or on a version catalog, still give false positives.
- Clones that share objects or keep their git data elsewhere.
- When the deep audit itself is killed with SIGKILL, its running sessions go on until they end.

## 0.1.0

First public version. Withdrawn, see above.
