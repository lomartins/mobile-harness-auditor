#!/usr/bin/env python3
"""Audit what commands return to the agent: context noise, oversized outputs, slow or repeated
builds and test runs. Works on any CLI; give your project CLI name(s) in
.harness-audit/config.json ("cli_names") or with --cli to group it by subcommand.

Usage:
  output_audit.py --repo . [--sessions FILE] [--cli mytool] [--out DIR]

Writes <out>/output-findings.json/.md and <out>/command-families.json (per-command profile:
calls, tokens, noise, duration, failure rate). Check IDs N* (noise) and B* (build/test) are in
references/rule-catalog.md.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hx_common import (clip, command_family, finding, findings_markdown, load_config, load_sessions, md as inert, noise_ratio,  # noqa: E402
                       keep, out_dir, redact, sort_findings, write_json, write_text)

SHELL_TOOLS = {"Bash", "bash", "shell", "terminal", "run_shell_command", "exec"}
BUILD_RE = re.compile(r"(gradlew?\b|xcodebuild|fastlane|tuist|bazel|swift build|\bpod install|assemble|bundle\w*|linkDebug|linkRelease|XCFramework)", re.I)
TEST_RE = re.compile(r"(\btest\w*\b|connectedAndroidTest|allTests|-only-testing|maestro test|paparazzi|roborazzi|verify\w*Screenshot)", re.I)
EVIDENCE_RE = re.compile(r"(\badb\b|screencap|screenrecord|uiautomator|logcat|dumpsys|bugreport|simctl|perfetto|maestro|screenshot)", re.I)
CLEAN_RE = re.compile(r"(\bclean\b|--rerun-tasks|--no-build-cache|--no-daemon|--refresh-dependencies|rm -rf \S*(build|\.gradle|DerivedData))")
ROOT_GRADLE_RE = re.compile(r"gradlew?\s+(?:[^\s:;&|]\S*\s+)*(build|assemble\w*|test\w*|check|allTests|lint)(?!\S)")
KMP_ALL_TARGETS_RE = re.compile(r"(allTests|linkReleaseFramework\w*|assembleXCFramework|assemble\w*XCFramework|link\w*Ios\w*|iosX64|podPublish)", re.I)
LOGCAT_UNFILTERED_RE = re.compile(r"adb(\s+-s\s+\S+)?\s+(shell\s+)?logcat(?!.*(--pid|-s\s|\*:|-t\s|-T\s|grep|--regex|-e\s))")
LOGCAT_STREAM_RE = re.compile(r"adb(\s+-s\s+\S+)?\s+(shell\s+)?logcat(?!.*(-d\b|-t\s|-T\s|timeout|head))")
UNREADABLE = "(command not readable)"
UIDUMP_RE = re.compile(r"uiautomator\s+dump")


def _input(tc) -> dict:
    try:
        v = json.loads(tc.get("input") or "{}")
        return v if isinstance(v, dict) else {}
    except (ValueError, TypeError):
        return {}


def p95(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    return xs[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--sessions")
    ap.add_argument("--cli", action="append", default=[], help="Project CLI binary name (repeatable)")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    repo = Path(a.repo).resolve()
    od = out_dir(repo, a.out)
    keep(a.sessions)
    cfg = load_config(repo)
    th = cfg["thresholds"]
    clis = set(cfg.get("cli_names") or []) | set(a.cli)
    sessions = load_sessions(Path(a.sessions)) if a.sessions else load_sessions(od / "sessions.jsonl", repo)

    fam = defaultdict(lambda: {"calls": 0, "tokens": [], "noise": [], "duration": [], "results": 0, "fails": 0, "says_failed": 0, "sessions": set(),
                               "examples": [], "truncated": 0, "no_error_line_on_fail": 0, "ansi": 0, "kind": "other",
                               "raw_commands": defaultdict(int)})
    total_tool_tokens = unreadable = 0
    findings = []
    per_session_builds = defaultdict(lambda: defaultdict(int))

    for s in sessions:
        sid = s["session_id"]
        results = {}
        for t in s["turns"]:
            for r in t.get("tool_results") or []:
                results[r.get("tool_use_id")] = r
        for t in s["turns"]:
            if t["role"] != "assistant":
                continue
            for tc in t.get("tool_calls") or []:
                res = results.get(tc.get("id"))
                st = (res or {}).get("stats") or {}
                total_tool_tokens += st.get("tokens", 0)
                if tc.get("name") not in SHELL_TOOLS:
                    continue
                raw = _input(tc).get("command") or _input(tc).get("cmd")
                cmd = re.sub(r"\s+", " ", redact(" ".join(map(str, raw)) if isinstance(raw, list) else raw)).strip()
                if not cmd:  # the result still says whether it failed
                    cmd = UNREADABLE
                    unreadable += 1
                f = UNREADABLE if cmd == UNREADABLE else command_family(cmd, clis)
                d = fam[f]
                d["calls"] += 1
                d["raw_commands"][clip(cmd, 160)] += 1
                d["sessions"].add(sid)
                if st:
                    d["tokens"].append(st.get("tokens", 0))
                    d["noise"].append(noise_ratio(st))
                    d["ansi"] += 1 if st.get("ansi") or st.get("cr_redraws", 0) > 0 else 0
                    d["truncated"] += 1 if st.get("truncated_by_harness") else 0
                if res and res.get("duration_s") is not None:
                    d["duration"].append(res["duration_s"])
                d["results"] += res is not None
                d["says_failed"] += bool(res and not res.get("is_error") and st.get("fail_marker"))
                if res and res.get("is_error"):
                    d["fails"] += 1
                    if st and not st.get("error_lines"):
                        d["no_error_line_on_fail"] += 1
                # Project CLI subcommands ("mytool build ...") do not match the generic tool patterns.
                sub = f.split(" ", 1)[1] if " " in f and f.split(" ")[0] in clis else ""
                if BUILD_RE.search(cmd) or re.search(r"\b(build|compile|assemble|install)\b", sub):
                    d["kind"] = "build"
                    per_session_builds[sid][f] += 1
                elif TEST_RE.search(cmd):
                    d["kind"] = "test"
                    per_session_builds[sid][f] += 1
                elif EVIDENCE_RE.search(cmd):
                    d["kind"] = "evidence"
                if len(d["examples"]) < 3 and res:
                    d["examples"].append({"session": sid, "command": clip(cmd, 200), "tokens": st.get("tokens"),
                                          "noise": round(noise_ratio(st), 2) if st else None, "tail": clip((res.get("content") or "")[-300:], 300)})
                # command-level anti-patterns
                if res and res.get("is_error") and st.get("chars", 0) > 10000:
                    findings.append(finding("N07", "high", "Failed command returns more than the harness keeps", evidence=f"[{sid[:12]}] `{f}`: {st['chars']} chars",
                                            fix="Claude Code keeps about 10,000 characters of a failed command and gives no file path. Print errors first, stay well below that, and end with the path to the full log.",
                                            scope="cli-output", data={"session": sid, "family": f}))
                if res and not res.get("is_error") and st.get("fail_marker"):
                    findings.append(finding("N11", "high", "Command reports failure but exits successfully", evidence=f"[{sid[:12]}] {clip(cmd, 160)}",
                                            fix="Propagate the exit code; use `set -o pipefail` when piping build output through a formatter.",
                                            scope="cli-output", data={"session": sid, "family": f}))
                if res and res.get("is_error") and st.get("tokens", 0) > 1000 and not st.get("log_path"):
                    findings.append(finding("N12", "medium", "Long failure output without a log path", evidence=f"[{sid[:12]}] `{f}`",
                                            fix="Save the full log and print its path, so the agent can search it instead of rerunning the command.",
                                            scope="cli-output", data={"session": sid, "family": f}))
                if CLEAN_RE.search(cmd) and d["kind"] in ("build", "test"):
                    findings.append(finding("B02", "medium", "Cache-defeating build flag or clean build", evidence=f"[{sid[:12]}] {clip(cmd, 160)}",
                                            fix="Clean builds and --rerun-tasks/--no-build-cache/--no-daemon throw away incremental and cached work. Allow them only when a cache bug is proven; say so in AGENTS.md.",
                                            scope="android/kmp", data={"session": sid, "family": f}))
                if ROOT_GRADLE_RE.search(cmd) and not re.search(r"\s:\S+:", cmd):
                    findings.append(finding("B03", "medium", "Root-level Gradle build/test instead of a module task", evidence=f"[{sid[:12]}] {clip(cmd, 160)}",
                                            fix="Give the agent the module-scoped command (`./gradlew :feature:x:testDebugUnitTest --tests '…'`) or a CLI subcommand that maps changed files to modules.",
                                            scope="android/kmp", data={"session": sid, "family": f}))
                if KMP_ALL_TARGETS_RE.search(cmd):
                    findings.append(finding("B04", "medium", "All-target KMP / framework build inside an agent loop", evidence=f"[{sid[:12]}] {clip(cmd, 160)}",
                                            fix="For Android-only changes run the Android/JVM target only; build the iOS framework once per change set, for the simulator arch only.",
                                            scope="kmp", data={"session": sid, "family": f}))
                if LOGCAT_STREAM_RE.search(cmd):
                    findings.append(finding("N08", "high", "Streaming logcat without -d / -t (never returns or floods context)", evidence=f"[{sid[:12]}] {clip(cmd, 160)}",
                                            fix="Use `adb logcat -d -t 500 --pid=$(adb shell pidof -s <pkg>) '*:W'` or a CLI evidence command that writes the log to a file and prints a summary.",
                                            scope="evidence", data={"session": sid}))
                elif LOGCAT_UNFILTERED_RE.search(cmd):
                    findings.append(finding("N09", "medium", "Logcat without pid/tag/level filter", evidence=f"[{sid[:12]}] {clip(cmd, 160)}",
                                            fix="Filter by --pid and level; dump to a file and grep it instead of returning the whole buffer.",
                                            scope="evidence", data={"session": sid}))
                if UIDUMP_RE.search(cmd) and st.get("tokens", 0) > 3000:
                    findings.append(finding("N10", "medium", "Raw UI hierarchy dump returned to context", evidence=f"[{sid[:12]}] ~{st.get('tokens')} tokens",
                                            fix="Summarize the hierarchy (visible text, resource ids, bounds of clickable nodes) in the evidence command; keep the raw XML on disk.",
                                            scope="evidence", data={"session": sid}))

    profiles = []
    for f, d in fam.items():
        tok = d["tokens"]
        prof = {
            "family": f, "kind": d["kind"], "calls": d["calls"], "sessions": len(d["sessions"]),
            "tokens_total": sum(tok), "tokens_mean": round(statistics.fmean(tok)) if tok else None, "tokens_p95": p95(tok),
            "context_share": round(sum(tok) / total_tool_tokens, 3) if total_tool_tokens else None,
            "noise_mean": round(statistics.fmean(d["noise"]), 3) if d["noise"] else None,
            "duration_p50": statistics.median(d["duration"]) if d["duration"] else None, "duration_p95": p95(d["duration"]),
            "duration_total_s": round(sum(d["duration"]), 1) if d["duration"] else None,
            # fail_rate counts failures the harness saw (exit code). A pipe can hide one: see says_failed_rate and N11.
            "fail_rate": round(d["fails"] / d["results"], 3) if d["results"] else None,
            "says_failed_rate": round(d["says_failed"] / d["results"], 3) if d["results"] else None,
            "ansi_calls": d["ansi"], "truncated_calls": d["truncated"], "fails_without_error_line": d["no_error_line_on_fail"],
            "is_project_cli": f.split(" ")[0] in clis, "examples": d["examples"],
            "top_commands": sorted(d["raw_commands"].items(), key=lambda x: -x[1])[:5],
        }
        profiles.append(prof)
        where = f"`{f}`" + (" (project CLI)" if prof["is_project_cli"] else "")
        sev_up = "high" if prof["is_project_cli"] else "medium"
        if prof["tokens_p95"] and prof["tokens_p95"] > th["output_tokens_per_call"]:
            findings.append(finding("N01", sev_up, "Command output too large for the context", evidence=f"{where}: p95 ~{prof['tokens_p95']} tokens/call over {d['calls']} calls",
                                    fix="Print a short summary (status, counts, first errors, path to the full log) by default; keep full output behind --verbose or in a file.",
                                    scope="cli-output", data={"family": f}))
        if prof["noise_mean"] is not None and prof["noise_mean"] > th["noise_ratio"] and d["calls"] >= 2:
            findings.append(finding("N02", sev_up, "Command output is mostly noise", evidence=f"{where}: ~{prof['noise_mean']:.0%} of lines are progress, task lists, duplicates or warnings",
                                    fix="Suppress progress and task lists when not a TTY (or when CI/AGENT env is set); collapse repeated lines; move warnings to a summary count.",
                                    scope="cli-output", data={"family": f}))
        if (prof["context_share"] or 0) > th["family_context_share"] and prof["tokens_total"] > 20000:
            findings.append(finding("N03", "high", "One command family dominates tool-output tokens", evidence=f"{where}: {prof['context_share']:.0%} of all tool output tokens",
                                    fix="Highest-leverage output to shrink first; also check whether the agent calls it more often than needed (see B01).",
                                    scope="cli-output", data={"family": f}))
        if d["ansi"] and d["ansi"] / d["calls"] > 0.3:
            findings.append(finding("N04", "medium", "ANSI colors or carriage-return redraws in agent output", evidence=f"{where}: {d['ansi']}/{d['calls']} calls",
                                    fix="Disable color and redraws when stdout is not a TTY and honor NO_COLOR; for Gradle use --console=plain.",
                                    scope="cli-output", data={"family": f}))
        if d["no_error_line_on_fail"] >= 2:
            findings.append(finding("N05", sev_up, "Failures without a recognizable error line", evidence=f"{where}: {d['no_error_line_on_fail']} failed calls had no error/FAILED line",
                                    fix="On failure print one line per error with file:line and a hint, plus the log path; agents retry blindly when the cause is not visible (see R02).",
                                    scope="cli-output", data={"family": f}))
        if d["truncated"]:
            findings.append(finding("N06", "medium", "Output truncated by the harness", evidence=f"{where}: {d['truncated']} calls",
                                    fix="The harness cut the output, often removing the error at the end. Make the command put the summary last and short.",
                                    scope="cli-output", data={"family": f}))
        if prof["kind"] in ("build", "test") and prof["duration_p95"] and prof["duration_p95"] > th["build_p95_seconds"]:
            findings.append(finding("B05", "high" if prof["duration_p95"] > 2 * th["build_p95_seconds"] else "medium", "Slow build/test command in the agent loop",
                                    evidence=f"{where}: p95 {prof['duration_p95']:.0f}s, p50 {prof['duration_p50']:.0f}s, {d['calls']} calls, {prof['duration_total_s']:.0f}s total",
                                    fix="Check gradle.properties (configuration cache, build cache, parallel), task scope (module vs root), KMP targets built, and whether a faster inner-loop command exists.",
                                    scope="android/kmp", data={"family": f}))
    for sid, fams in per_session_builds.items():
        for f, n in fams.items():
            if n >= 6:
                findings.append(finding("B01", "medium", "Build/test command run many times in one session", evidence=f"[{sid[:12]}] `{f}` x{n}",
                                        fix="Usually a slow edit-verify loop or blind retries; offer a faster targeted command and make failures explicit.",
                                        scope="android/kmp", data={"session": sid, "family": f, "count": n}))
    seen, items = set(), []
    for f in findings:
        k = (f["id"], f["data"].get("family"), f["data"].get("session") if f["id"] not in ("B02", "B03", "B04", "N08", "N09", "N10") else f["data"].get("family"))
        if k in seen:
            continue
        seen.add(k)
        items.append(f)
    items = sort_findings(items)
    profiles.sort(key=lambda p: -p["tokens_total"])
    write_json(od / "command-families.json", {"total_tool_output_tokens": total_tool_tokens, "families": profiles})
    write_json(od / "output-findings.json", {"findings": items, "unreadable_inputs": unreadable})
    md = findings_markdown("Command output and build/test audit", items)
    if unreadable:
        md += f"\n{unreadable} shell calls had no readable command; only their results were checked.\n"
    md += "\n## Command families by context cost\n\n| Family | Kind | Calls | Tokens total | p95/call | Share | Noise | p95 s | Exit fails | Says failed, exits 0 |\n|---|---|---|---|---|---|---|---|---|---|\n"
    for p in profiles[:25]:
        dur = "" if p["duration_p95"] is None else round(p["duration_p95"])
        share, noise, fails, says = ("" if p[k] is None else f"{p[k]:.0%}" for k in ("context_share", "noise_mean", "fail_rate", "says_failed_rate"))
        md += f"| {inert(p['family'])} | {p['kind']} | {p['calls']} | {p['tokens_total']} | {'' if p['tokens_p95'] is None else p['tokens_p95']} | {share} | {noise} | {dur} | {fails} | {says} |\n"
    write_text(od / "output-findings.md", md)
    print(json.dumps({"families": len(profiles), "tool_output_tokens": total_tool_tokens, "findings": len(items), "out": str(od)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
