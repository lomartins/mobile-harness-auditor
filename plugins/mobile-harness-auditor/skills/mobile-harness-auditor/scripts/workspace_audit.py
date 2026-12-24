#!/usr/bin/env python3
"""Audit the workspace layout, build setup and device-evidence commands. No model calls, no builds.

Usage:
  workspace_audit.py --repo . [--out DIR]

--repo is the folder where agents are launched. Repos cloned below it are discovered automatically.
Writes <out>/workspace-findings.json/.md and <out>/workspace-map.json.
Check IDs W* (workspace), B1x-B2x (build setup) and E* (evidence) are in references/rule-catalog.md.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hx_common import (all_rules, clip, finding, findings_markdown, git, git_changes, git_paths, inside, nested_repos,  # noqa: E402
                       out_dir, read_jsonc, read_repo, read_text, short_lines, sort_findings, write_json, write_text)

MANIFESTS = (".gitmodules", "west.yml", "default.xml", ".meta", ".meta.yaml", "mani.yaml", "workspace.yaml", "workspace.lock", "workspace.json")
UNSCOPED_RE = re.compile(r"\b(run (the |all )?tests|build the (app|project)|the (repo|repository|app|project)|rode os testes|o projeto)\b", re.I)
SHARED_VERSIONS = re.compile(r"^(kotlin|agp|android-?gradle-?plugin|androidGradlePlugin|ksp|compose\w*|skie|gradle|coroutines\w*|ktor\w*|serialization\w*)$", re.I)
SCRIPT_SUFFIXES = {".sh", ".bash", ".zsh", ".py", ".rb", ".md", ".yml", ".yaml", ".mk"}
SCRIPT_NAMES = {"Makefile", "Fastfile", "Justfile", "Taskfile"}


class Audit:
    def __init__(self, root: Path):
        self.root = root
        self.items: list[dict] = []

    def add(self, *a, **k):
        self.items.append(finding(*a, **k))

    def read(self, p: Path) -> str:
        return short_lines(read_repo(p, self.root))

    def rel(self, p: Path) -> str:
        return "." if p == self.root else str(p.relative_to(self.root))


def files_of(repo: Path) -> list[str]:
    """Tracked files when git is available; it is fast on large repos and skips build output."""
    return git_paths(repo, "ls-files", "-z")


def submodule_problems(a: Audit, repo: Path) -> list[str]:
    """W03 for the entries of one index. Works without the module's files, so also in a fresh clone.
    Returns the declared submodule paths, relative to `repo`."""
    up, prefix = git(repo, "rev-parse", "--show-cdup"), git(repo, "rev-parse", "--show-prefix") or ""
    if up is None:
        return []
    modules = repo / up / ".gitmodules"
    values = git_paths(repo, "config", "-z", "-f", str(modules), "--get-regexp", r"^submodule\..*\.path$") if os.path.isfile(modules) and inside(modules, repo / up) else []
    declared = {v.split("\n", 1)[-1].rstrip("/") for v in values}
    for entry in git_paths(repo, "ls-files", "-s", "-z"):
        if entry.startswith("160000 "):
            path = entry.split("\t", 1)[1]
            if prefix + path not in declared:
                a.add("W03", "high", "Submodule entry without .gitmodules", file=str(Path(a.rel(repo)) / path),
                      fix="A fresh clone gets an empty folder. Remove the entry with `git rm --cached`, then ignore the repo or declare it as a submodule.", scope="workspace", confidence="high")
    return [d[len(prefix):] for d in declared if d.startswith(prefix)]


# ------------------------------------------------------------------ workspace
def check_workspace(a: Audit, repos: list[Path], submodules: list[str]):
    if not repos:
        return
    root = a.root
    negations = a.read(root / ".ignore") + "\n" + a.read(root / ".rgignore")
    root_is_repo = git(root, "rev-parse", "--git-dir") is not None
    for r in repos:
        name = a.rel(r)
        ignored = git(root, "check-ignore", "-v", "--", name) if root_is_repo else None
        negated = re.search(rf"^!/?{re.escape(name)}(/|\s*$)", negations, re.M)
        if ignored:
            src = ignored.split(":", 1)[0]
            local = src.endswith("info/exclude")
            if not (local and negated):
                a.add("W01", "medium" if negated else "high", "Nested repo is hidden from agent search", file=name,
                      evidence=f"ignored by {ignored.split(chr(9))[0]}" + ("; .ignore negation helps ripgrep only" if negated else ""),
                      fix="Searches from the workspace root skip ignored folders, so the agent can conclude that code does not exist. Ignore the folder in .git/info/exclude instead of .gitignore, and add a `!/<repo>/` line to .ignore.",
                      scope="workspace", confidence="high")
        elif root_is_repo and name not in submodules:
            a.add("W02", "medium", "Nested repo is neither ignored nor declared", file=name,
                  fix="`git add -A` at the root records it as a broken submodule entry. Exclude it in .git/info/exclude (plus an .ignore negation) or declare it as a submodule.", scope="workspace")
        has_agents, has_claude = os.path.exists(r / "AGENTS.md"), os.path.exists(r / "CLAUDE.md")
        if not has_agents and not has_claude:
            a.add("W04", "medium", "Nested repo has no agent instructions", file=name, fix="Add a short AGENTS.md: purpose, build and test commands, no-edit paths, who consumes it.", scope="workspace")
        elif has_agents and not has_claude and os.path.exists(root / "CLAUDE.md"):
            a.add("W05", "high", "Repo rules are skipped by Claude Code", file=f"{name}/AGENTS.md",
                  evidence="the root has CLAUDE.md and this repo only has AGENTS.md",
                  fix="By default Claude Code reads AGENTS.md only when no CLAUDE.md applies. Add a CLAUDE.md containing `@AGENTS.md` to this repo.", scope="claude-code", confidence="high")
        changed = git_changes(r)
        branch = git(r, "symbolic-ref", "-q", "--short", "HEAD")
        unpushed = git(r, "rev-list", "--branches", "--not", "--remotes", "-n", "1") if git(r, "remote") else None
        state = [s for s, on in ((f"{changed} uncommitted files", changed), ("detached HEAD", branch is None), ("unpushed commits", unpushed)) if on]
        if state:
            a.add("W07", "info", "Nested repo has local state to protect", file=name, evidence=", ".join(state),
                  fix="Record commit and dirty state with every build and evidence bundle; `git clean -ffdx` at the root would delete this work.", scope="workspace")
        settings = read_jsonc(r / ".claude" / "settings.json", root)
        if (settings and (settings.get("hooks") or settings.get("permissions"))) or any(os.path.exists(r / n) for n in ("opencode.json", "opencode.jsonc")):
            a.add("W08", "high", "Repo guards do not apply when agents start at the root", file=name,
                  evidence="hooks, permissions or OpenCode config defined inside the nested repo",
                  fix="Shared settings load from the launch folder only. Move guards that must always hold to the root config, or start single-repo work inside the repo.", scope="workspace")
    if len(repos) >= 2 and not any(os.path.exists(root / m) for m in MANIFESTS):
        a.add("W06", "high", "Nested repos are not pinned to known-compatible revisions", evidence=", ".join(a.rel(r) for r in repos),
              fix="Keep a manifest with one commit per repo and have the build tool check it; otherwise evidence can come from a mix of versions nobody shipped.", scope="workspace")
    skills = defaultdict(list)
    for r in [root, *repos]:
        for base in (".claude/skills", ".opencode/skills", ".agents/skills"):
            for s in (r / base).glob("*/SKILL.md") if inside(r / base, root) else ():
                skills[s.parent.name].append(a.rel(s))
    for n, paths in skills.items():
        if len(paths) > 1:
            a.add("W09", "medium", "Same skill name in more than one place", file=paths[0], evidence=", ".join(paths), fix="Keep one source and distribute it (plugin or shared skills path); copies drift.", scope="workspace")
    names = {p for r in repos for p in Path(a.rel(r)).parts}
    for rule in all_rules(root):
        if "/" not in rule["file"] and UNSCOPED_RE.search(rule["text"]) and not any(n.lower() in rule["text"].lower() for n in names):
            a.add("W10", "medium", "Root rule does not say which repo it applies to", file=rule["file"], line=rule["line"], evidence=rule["text"],
                  fix="Name the repo or path. With several repos in view, \"run the tests\" has more than one meaning.", scope="workspace", confidence="low")


def check_version_skew(a: Audit, repos: list[Path]):
    versions = defaultdict(dict)
    for r in repos:
        text = a.read(r / "gradle" / "libs.versions.toml")
        m = re.search(r"^\[versions\](.*?)(?=^\[|\Z)", text, re.S | re.M)
        for k, v in re.findall(r'^[ \t]*([\w.-]+)[ \t]*=[ \t]*"([^"\n]+)"', m.group(1) if m else "", re.M):
            if SHARED_VERSIONS.match(k):
                versions[k.lower()][a.rel(r)] = v
    for k, by in versions.items():
        if len(set(by.values())) > 1:
            a.add("W11", "high", f"Toolchain version differs between repos: {k}", evidence=", ".join(f"{r}={v}" for r, v in by.items()),
                  fix="Share one version catalog. Mismatched compiler or plugin versions break composite builds and native libraries.", scope="kmp", confidence="high")


# ---------------------------------------------------------------- build setup
PROPERTY_RE = re.compile(r"[ \t]*([^#!\s=:][^\s=:]*)[ \t]*[=: \t][ \t]*(\S.*?)[ \t]*")


def gradle_properties(a: Audit, repo: Path, project_file: str) -> dict[str, list[tuple[str, str, int]]]:
    """Every definition of a Gradle property as (value, file, line). The last one wins, as in Gradle: the user's own
    file overrides the project's."""
    home = Path(os.environ.get("GRADLE_USER_HOME") or Path.home() / ".gradle") / "gradle.properties"
    shown = f"~/{home.relative_to(Path.home())}" if home.is_relative_to(Path.home()) else str(home)
    props: dict = {}
    for text, file in ((a.read(repo / "gradle.properties"), project_file), (read_text(home), shown)):
        for i, line in enumerate(text.split("\n"), 1):
            m = PROPERTY_RE.fullmatch(line)
            if m:
                props.setdefault(m[1], []).append((m[2], file, i))
    return props


def check_gradle(a: Audit, repo: Path, tracked: list[str]):
    if not any(os.path.exists(repo / n) for n in ("settings.gradle", "settings.gradle.kts")):
        return
    where = a.rel(repo)
    pf = str(Path(where) / "gradle.properties")
    props = gradle_properties(a, repo, pf)

    def on(k):
        return props[k][-1][0].lower() == "true" if k in props else False

    def at(k):
        """File and line of the definition that wins; the project file when there is none."""
        return dict(zip(("file", "line"), props[k][-1][1:])) if k in props else {"file": pf}
    if not on("org.gradle.configuration-cache"):
        a.add("B10", "high", "Gradle configuration cache is not enabled", **at("org.gradle.configuration-cache"), fix="Trial `--configuration-cache`, fix reported problems, then set org.gradle.configuration-cache=true.", scope="android/kmp", confidence="high")
    if not on("org.gradle.caching"):
        a.add("B11", "high", "Gradle build cache is not enabled", **at("org.gradle.caching"), fix="Set org.gradle.caching=true; consider a remote cache shared with CI.", scope="android/kmp", confidence="high")
    no_daemon = "org.gradle.daemon" if "org.gradle.daemon" in props and props["org.gradle.daemon"][-1][0].lower() == "false" else "kotlin.native.disableCompilerDaemon"
    if no_daemon == "org.gradle.daemon" or on(no_daemon):
        a.add("B12", "high", "Gradle or Kotlin/Native daemon disabled", **at(no_daemon), fix="Remove the setting for local and agent runs; every command pays a cold start.", scope="android/kmp", confidence="high")
    if "org.gradle.jvmargs" not in props:
        a.add("B13", "medium", "Gradle heap not configured", file=pf, fix="The default is 512 MB. Set org.gradle.jvmargs and tune until garbage collection stays under 5% of build time.", scope="android/kmp")
    gradle_files = [f for f in tracked if f.endswith((".gradle", ".gradle.kts"))]
    texts = {f: a.read(repo / f) for f in gradle_files}
    blob = "\n".join(texts.values())
    kmp = re.search(r'kotlin\("multiplatform"\)|org\.jetbrains\.kotlin\.multiplatform|iosSimulatorArm64\s*\(', blob) is not None

    def hits(rx):
        return [(f, t[: m.start()].count("\n") + 1, m.group(0)) for f, t in texts.items() if (m := re.search(rx, t))]
    if kmp and on("org.gradle.configureondemand"):
        found = props["org.gradle.configureondemand"]
        ours = len(found) == 1 and found[0][1] == pf  # one definition, in the project: removing it has the effect we promise
        a.add("B14", "medium", "Configure on demand is on in a KMP build", **at("org.gradle.configureondemand"), scope="kmp", confidence="high", kind="safe-fix" if ours else "eval-required",
              fix="Remove it; Kotlin Multiplatform does not support it." + ("" if ours else " It is set in more than one place, or in the user's own Gradle folder: check every definition, and ask the user before changing a file outside the project."))
    cache = next((k for k in props if k.startswith("kotlin.native.cacheKind")), None)
    call = hits(r"disableNativeCache")
    if cache or call:
        a.add("B15", "high", "Kotlin/Native compiler cache overridden", **(at(cache) if cache else {"file": str(Path(where) / call[0][0]), "line": call[0][1]}),
              fix="Remove the override and retest; without the cache every debug framework link is slow.", scope="kmp")
    for rx, fid, sev, title, fix, scope in (
        (r"mavenLocal\(\)", "B16", "high", "mavenLocal() repository in use", "Local artifacts go stale silently. Prefer a composite build (includeBuild) for local work, or restrict it with a content filter.", "android/kmp"),
        (r'["\':][\w.\-]*-SNAPSHOT["\']|:\d+(\.\d+)*\.\+["\']|latest\.release', "B17", "medium", "Changing or dynamic dependency version", "Pin the version; changing versions cause network checks and results that differ between runs.", "android/kmp"),
        (r"transitiveExport\s*=\s*true", "B19", "medium", "Transitive export in an Apple framework", "Export only the modules Swift calls; wide exports slow every link.", "kmp"),
        (r"iosX64\s*\(", "B21", "info", "Intel simulator target declared", "Remove iosX64 if no one builds on Intel Macs.", "kmp"),
    ):
        found = hits(rx)
        if found:
            f, line, ev = found[0]
            a.add(fid, sev, title, file=str(Path(where) / f), line=line, evidence=f"{ev} ({len(found)} files)", fix=fix, scope=scope)
    if os.path.isdir(repo / "buildSrc"):
        a.add("B18", "medium", "Build logic lives in buildSrc", file=str(Path(where) / "buildSrc"), fix="Any change there invalidates the whole build. Move it to an included build (build-logic).", scope="android/kmp")
    for n in ("settings.gradle", "settings.gradle.kts"):
        settings = a.read(repo / n)
        m = re.search(r"includeBuild\(?\s*[\"']\.\./", settings)
        if m and "substitute(" not in settings:
            a.add("B20", "low", "Composite build without explicit substitutions", file=str(Path(where) / n), line=settings[: m.start()].count("\n") + 1,
                  fix="Declare dependencySubstitution rules; without them Gradle always configures the whole included build.", scope="android/kmp")


def piped_xcodebuild(text: str) -> tuple[int, str] | None:
    """First xcodebuild command, continued lines included, whose output goes through a pipe."""
    start, command = 0, ""
    for i, line in enumerate(text.split("\n"), 1):
        start, command = (start, command) if command else (i, "")
        at = 0 if command else line.find("xcodebuild")
        if at < 0:
            continue
        command += line[at:]
        if re.search(r"(?<!\|)\|(?!\|)", line[at:]):
            return start, command
        if not line.endswith("\\"):
            command = ""
    return None


def check_scripts(a: Audit, repo: Path, tracked: list[str]):
    """Scripts, CI files and docs that agents run or copy from."""
    checks = (
        ("E01", "high", r"adb([ \t]+-s[ \t]+\S+)?[ \t]+(shell[ \t]+)?logcat\b(?!.*(\s-d\b|\s-t\b|\s-c\b|\s-m\b|timeout))", "Unbounded logcat command", "Use -d or -t, filter by --pid or --uid and level, and write to a file."),
        ("E02", "medium", r"dumpsys[ \t]*(?=$|[|>&;`\"'])", "dumpsys without a service name", "Name the service, for example `dumpsys gfxinfo <package>`; the bare command dumps every system service."),
        ("E03", "high", r"adb([ \t]+-s[ \t]+\S+)?[ \t]+shell[ \t]+screencap\b[^\n]*>", "Screenshot redirected through adb shell", "Use `adb exec-out screencap -p > file.png`, then check that the file is not empty."),
        ("E04", "medium", r"\bandroid[ \t]+layout\b.*--diff", "Deprecated Android CLI option", "`layout --diff` no longer does anything. Compare saved layout files instead."),
        ("B24", "medium", r"gradlew?[ \t]+(?:-\S+[ \t]+)*(build|assemble|allTests)(?=\s|$|`)", "Project-wide Gradle task in a script or doc", "Point agents to the module task; keep the project-wide one for CI."),
    )
    for f in tracked:
        p = Path(f)
        if p.suffix not in SCRIPT_SUFFIXES and p.name not in SCRIPT_NAMES:
            continue
        full = repo / f
        if full.is_symlink() or not os.path.isfile(full) or full.stat().st_size > 500_000:
            continue
        text = a.read(full)
        file = str(Path(a.rel(repo)) / f)
        for fid, sev, rx, title, fix in checks:
            m = re.search(rx, text, re.M)
            if m and not (fid == "B24" and (".github" in p.parts or p.suffix in (".yml", ".yaml"))):
                a.add(fid, sev, title, file=file, line=text[: m.start()].count("\n") + 1, evidence=m.group(0), fix=fix, scope="evidence" if fid[0] == "E" else "android/kmp")
        line = piped_xcodebuild(text) if "pipefail" not in text and p.suffix != ".md" else None
        if line:
            a.add("B23", "high", "xcodebuild piped without pipefail", file=file, line=line[0], evidence=clip(line[1], 120),
                  fix="Add `set -o pipefail`; without it a failed build can exit 0.", scope="ios", confidence="high")


def check_app_code(a: Audit, repo: Path):
    if git(repo, "grep", "-lE", r"testTag\(", "--", "*.kt") and not git(repo, "grep", "-l", "testTagsAsResourceId", "--", "*.kt"):
        a.add("E05", "medium", "Compose test tags are invisible to device tools", file=a.rel(repo), fix="Set testTagsAsResourceId = true near the Compose root (debug builds are enough) so layout dumps expose stable ids.", scope="evidence")
    secure = git_paths(repo, "grep", "-l", "-z", "FLAG_SECURE", "--", "*.kt", "*.java")
    if secure:
        a.add("E06", "medium", "Secure screens block screenshots", file=str(Path(a.rel(repo)) / secure[0]), evidence=f"FLAG_SECURE in {len(secure)} files",
              fix="Make the evidence command report an explicit `secure_screen` status and fall back to the UI tree; an empty image otherwise looks like a broken app.", scope="evidence")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    root = Path(args.repo).resolve()
    od = out_dir(root, args.out)
    a = Audit(root)
    repos = nested_repos(root)
    everything = [root, *repos]
    declared = [submodule_problems(a, r) for r in everything][0]
    check_workspace(a, repos, declared)
    check_version_skew(a, everything)
    ws = []
    for r in everything:
        tracked = files_of(r)
        check_gradle(a, r, tracked)
        check_scripts(a, r, tracked)
        check_app_code(a, r)
        ws.append({"path": a.rel(r), "commit": git(r, "rev-parse", "HEAD"), "uncommitted_files": git_changes(r), "tracked_files": len(tracked)})
    items = sort_findings(a.items)
    write_json(od / "workspace-findings.json", {"findings": items})
    write_json(od / "workspace-map.json", {"root": str(root), "repos": ws})
    write_text(od / "workspace-findings.md", findings_markdown("Workspace, build and evidence audit", items))
    print(json.dumps({"repos": len(ws), "findings": len(items), "out": str(od)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
