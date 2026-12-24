#!/usr/bin/env python3
"""Self-test: builds a throwaway repo with planted anti-patterns plus fake Claude Code and OpenCode
history, runs the full weekly pipeline, and checks that the expected findings appear.

Usage: selftest.py [--keep]   (prints the temp dir when --keep is given)
"""
from __future__ import annotations

import datetime as dt
import json
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reasoning_audit  # noqa: E402
import weekly_cleanup  # noqa: E402
from collect_history import _clip_ends, _oc_message_to_turn  # noqa: E402
from hx_common import output_stats  # noqa: E402

NOW = dt.datetime.now(dt.timezone.utc)


def ts(days_ago: float, sec: int = 0) -> str:
    return (NOW - dt.timedelta(days=days_ago) + dt.timedelta(seconds=sec)).isoformat().replace("+00:00", "Z")


def build_repo(root: Path) -> None:
    (root / "app" / "src").mkdir(parents=True)
    (root / "app" / "build.gradle.kts").write_text("plugins {}\n")
    (root / "feature" / "cart").mkdir(parents=True)
    (root / "package.json").write_text(json.dumps({"scripts": {"lint": "eslint ."}}))
    (root / "AGENTS.md").write_text(
        "# Sample app\n\nSprint 42 notes are below.\n\n"
        "- ALWAYS run `npm run verify` before you finish.\n"
        "- IMPORTANT: Always double-check your work after every edit and review it again.\n"
        "- You MUST delegate all searches to the explorer subagent.\n"
        "- Think step by step before writing Kotlin code.\n"
        "- Always use the legacy HttpClient for network calls in feature modules.\n"
        "- Never use the legacy HttpClient for network calls in feature modules.\n"
        "- Module docs live in `docs/modules/network.md` for details.\n"
        "- CRITICAL: NEVER commit secrets. NEVER skip tests. NEVER edit CI.\n"
    )
    (root / "CLAUDE.md").write_text("# Claude rules\n\n- Think step by step before writing Kotlin code.\n- You MUST delegate all searches to the explorer subagent.\n")
    (root / ".claude" / "agents").mkdir(parents=True)
    (root / ".claude" / "agents" / "explorer.md").write_text("---\nname: explorer\ndescription: searches\n---\nSearch the repo.\n")
    (root / ".claude" / "settings.json").write_text(json.dumps({"env": {
        "ANTHROPIC_BASE_URL": "https://api.deepseek.com", "ANTHROPIC_AUTH_TOKEN": "x",
        "ANTHROPIC_MODEL": "deepseek-flash[1m]", "ANTHROPIC_SMALL_FAST_MODEL": "deepseek-flash"}}))
    (root / "opencode.jsonc").write_text("""{
  // gateway config
  "model": "gw/deepseek-chat",
  "provider": {
    "gw": {
      "npm": "@ai-sdk/openai-compatible",
      "options": {"baseURL": "https://gateway.example.com/v1"},
      "models": {
        "deepseek-chat": {},
        "kimi-k3.1-pro": {"limit": {"context": 1000000, "output": 8000}, "options": {"temperature": 0.6, "thinking": {"type": "enabled"}}},
        "glm-5.3": {"options": {"thinking": {"type": "disabled"}}, "interleaved": {"field": "reasoning_content"}, "limit": {"context": 200000, "output": 64000}},
      },
    },
  },
  "agent": {
    "review": {"mode": "subagent", "prompt": "Double-check your work."},
    "build": {"model": "gw/kimi-k3.1-pro", "temperature": 0.2},
  },
}
""")


def claude_session(path: Path, sid: str, days_ago: float, looping: bool) -> None:
    lines = [{"type": "user", "sessionId": sid, "cwd": str(path.parents[3] / "REPO"), "version": "2.1.355",
              "timestamp": ts(days_ago), "message": {"role": "user", "content": "Add the cart badge"}}]
    n = 6 if looping else 2
    for i in range(n):
        mid = f"msg_{sid}_{i}"
        cmd = "./gradlew :feature:cart:testDebugUnitTest" if looping else f"ls step{i}"
        lines.append({"type": "assistant", "sessionId": sid, "requestId": f"req{i}", "timestamp": ts(days_ago, i * 10 + 1),
                      "requestedModel": "claude-sonnet-5-6", "effort": "medium",
                      "message": {"id": mid, "model": "claude-sonnet-5-6", "stop_reason": "tool_use",
                                  "usage": {"input_tokens": 10, "output_tokens": 800, "cache_read_input_tokens": 20000, "cache_creation_input_tokens": 3000},
                                  "content": [{"type": "text", "text": "The instructions say to always use the legacy HttpClient for network calls, but another rule says never use the legacy HttpClient. This is a conflict."},
                                              {"type": "tool_use", "id": f"tu{i}", "name": "Bash", "input": {"command": cmd}}]}})
        lines.append({"type": "user", "sessionId": sid, "timestamp": ts(days_ago, i * 10 + 5),
                      "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"tu{i}", "is_error": looping, "content": "BUILD FAILED"}]}})
    lines.append({"type": "assistant", "sessionId": sid, "requestId": "reqZ", "timestamp": ts(days_ago, 200),
                  "message": {"id": f"msg_{sid}_z", "model": "claude-sonnet-5-6", "stop_reason": "end_turn",
                              "usage": {"input_tokens": 5, "output_tokens": 100, "cache_read_input_tokens": 20000, "cache_creation_input_tokens": 0},
                              "content": [{"type": "text", "text": "Next, I will run the full suite and fix the remaining failures."}]}})
    lines.append({"type": "cost-state", "sessionId": sid, "totalCostUSD": 0.42 if looping else 0.08})
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n")


def opencode_db(db: Path, repo: Path) -> None:
    con = sqlite3.connect(db)
    con.executescript("""
      CREATE TABLE project(id TEXT, worktree TEXT);
      CREATE TABLE session(id TEXT, project_id TEXT, title TEXT, directory TEXT, time_created INTEGER, parent_id TEXT, version TEXT);
      CREATE TABLE message(id TEXT, session_id TEXT, data TEXT);
      CREATE TABLE part(id TEXT, message_id TEXT, session_id TEXT, data TEXT);
    """)
    for k, days in enumerate([1, 2, 3, 9, 10]):
        sid = f"ses_{k}"
        created = int((NOW - dt.timedelta(days=days)).timestamp() * 1000)
        con.execute("INSERT INTO session VALUES (?,?,?,?,?,?,?)", (sid, "p", "t", str(repo), created, None, "1.19.4"))
        con.execute("INSERT INTO message VALUES (?,?,?)", (f"m{k}u", sid, json.dumps({"role": "user", "time": {"created": created}})))
        con.execute("INSERT INTO part VALUES (?,?,?,?)", (f"p{k}u", f"m{k}u", sid, json.dumps({"type": "text", "text": "Fix the login screen"})))
        for j in range(4):
            mid = f"m{k}a{j}"
            info = {"role": "assistant", "modelID": "glm-5.3" if k % 2 else "deepseek-flash", "providerID": "gw",
                    "time": {"created": created + j * 1000}, "finish": "length" if (k == 0 and j == 3) else "tool-calls", "cost": 0.01,
                    "tokens": {"input": 500, "output": 900, "reasoning": 600, "cache": {"read": 8000, "write": 1000}}}
            if k == 4 and j == 3:
                info["error"] = {"data": {"message": "400 The reasoning_content in the thinking mode must be passed back to the API."}}
            con.execute("INSERT INTO message VALUES (?,?,?)", (mid, sid, json.dumps(info)))
            con.execute("INSERT INTO part VALUES (?,?,?,?)", (f"{mid}r", mid, sid, json.dumps({"type": "reasoning",
                        "text": "The file docs/modules/network.md does not exist. The module docs live in docs/modules/network.md for details, but it is not found. Let me read the login view model again to understand it."})))
            con.execute("INSERT INTO part VALUES (?,?,?,?)", (f"{mid}t", mid, sid, json.dumps({"type": "tool", "tool": "read", "callID": f"c{mid}",
                        "state": {"status": "completed", "input": {"filePath": "app/src/LoginViewModel.kt"}, "output": "class LoginViewModel"}})))
    con.commit()
    con.close()


def loop_result(errors: list, edit_between: bool, exit_codes: bool = True) -> tuple[set, int]:
    """Audit a session that runs one test command per entry of `errors` (None = the run passes).
    Without exit_codes every run looks successful, as with `gradlew ... | tail`."""
    footer = "\nFAILURE: Build failed with an exception.\n" + "> Run with --stacktrace option to get the stack trace.\n" * 15
    turns = []
    for i, err in enumerate(errors):
        out = f"{'> Task :shared:x UP-TO-DATE' * 20}\n{err}\n{footer}BUILD FAILED in {i + 3}s" if err else "BUILD SUCCESSFUL"
        calls = [{"id": f"t{i}", "name": "Bash", "input": json.dumps({"command": "./gradlew :shared:jvmTest"})}]
        results = [{"tool_use_id": f"t{i}", "is_error": bool(err) and exit_codes, "content": _clip_ends(out), "stats": output_stats(out)}]
        if edit_between:
            calls.insert(0, {"id": f"e{i}", "name": "Edit", "input": json.dumps({"file_path": "Cart.kt", "old_string": f"v{i}", "new_string": f"v{i + 1}"})})
            results.insert(0, {"tool_use_id": f"e{i}", "is_error": False, "content": "updated"})
        turns += [{"role": "assistant", "tool_calls": calls}, {"role": "tool", "tool_results": results}]
    findings: list = []
    score = reasoning_audit.audit_session({"session_id": "s", "turns": turns}, [], findings, Counter(), Counter())["loop_score"]
    return {(f["id"], f["severity"]) for f in findings}, score


def main() -> int:
    keep = "--keep" in sys.argv
    tmp = Path(tempfile.mkdtemp(prefix="harness-audit-selftest-"))
    repo = tmp / "REPO"
    repo.mkdir()
    build_repo(repo)
    cdir = tmp / "claude" / "projects" / "-REPO"
    cdir.mkdir(parents=True)
    claude_session(cdir / "a.jsonl", "sessA", 2, looping=True)
    claude_session(cdir / "b.jsonl", "sessB", 10, looping=False)
    db = tmp / "opencode.db"
    opencode_db(db, repo)
    (repo / ".harness-audit").mkdir()
    shutil.copy(Path(__file__).resolve().parent.parent / "assets" / "pricing.example.json", repo / ".harness-audit" / "pricing.json")

    rc = weekly_cleanup.run(["--repo", str(repo), "--claude-dir", str(tmp / "claude" / "projects"), "--opencode-db", str(db)])
    week_dirs = sorted((repo / ".harness-audit" / "reports").iterdir())
    rd = week_dirs[-1]
    static_ids = {f["id"] for f in json.loads((rd / "static-findings.json").read_text())["findings"]}
    reason_ids = {f["id"] for f in json.loads((rd / "reasoning-findings.json").read_text())["findings"]}
    sessions = [json.loads(l) for l in (rd / "sessions.jsonl").read_text().splitlines()]

    expect_static = {"U02", "U03", "U04", "U05", "U06", "U07", "U09", "U10", "U11", "U13", "C01", "C02", "C03", "D05",
                     "C06", "O02", "O03", "O04", "O05", "M01", "M02", "M03", "U19", "U20"}
    expect_reason = {"R01", "R02", "R04", "R06", "R08", "R10", "R11", "R13"}
    missing_s = expect_static - static_ids
    missing_r = expect_reason - reason_ids
    loop = {("R01", "medium"), ("R02", "high")}
    progress = loop_result(["e: Cart.kt:12:5 Unresolved reference: badge", "CartTest > empty FAILED", "CartTest > two FAILED", None], edit_between=True)
    blind = loop_result(["e: Cart.kt:12:5 Unresolved reference: badge"] * 3, edit_between=False)
    stuck = loop_result([f"e: Cart.kt:{n}:5 Unresolved reference: badge" for n in (12, 14, 15)], edit_between=True)
    # The error text changes on every run, so only the rule "no edit in between" can find this loop.
    unknown = loop_result([f"error: no device named {w}" for w in ("maple", "cedar", "birch")], edit_between=False)
    times = ("10:01:44.871", "10:07:09.004", "10:15:30.550")
    volatile = {
        "XCTest times": [f"Test Case '-[ShopTests.CartTests testTotal]' failed (0.0{i + 12} seconds).\nTest Suite 'CartTests' failed at 2026-12-20 {t}." for i, t in enumerate(times)],
        "temp folder": [f"error: cannot write /tmp/kotlin-daemon-{r}/classes.jar: read-only file system" for r in ("a8Fk2", "Qz71x", "m0PpL")],
        "process id, port and object hash": [f"ERROR: daemon pid {p} on port {p + 11} gave up: Server@{p:07x}" for p in (48213, 50117, 51902)],
        "minutes and seconds": [f"error: no answer after {t}" for t in ("57s", "1m 3s", "1m 12s")],
        "order of two failures": ["CartTest > a FAILED\nCartTest > b FAILED", "CartTest > b FAILED\nCartTest > a FAILED", "CartTest > a FAILED\nCartTest > b FAILED"],
    }
    volatile = {k: loop_result(v, edit_between=True) for k, v in volatile.items()}
    missed = {k: v for k, v in volatile.items() if v[0] != loop or v[1] < 3}
    piped = loop_result(["e: Cart.kt:12:5 Unresolved reference: badge"] * 3, edit_between=True, exit_codes=False)
    hidden = loop_result(["> There were failing tests"] * 3, edit_between=True, exit_codes=False)
    again = loop_result(["e: Cart.kt:12:5 Unresolved reference: badge", None] * 3, edit_between=True)
    shell = {"type": "tool", "tool": "bash", "callID": "c", "state": {"status": "completed", "input": {}, "output": "x", "metadata": {"exit": 1}}}
    checks = {
        f"retry without a change is a loop even when the error text moves (got: {unknown})": unknown[0] == loop and unknown[1] >= 3,
        f"details that change between runs do not hide a loop (missed: {missed})": not missed,
        f"failure hidden by a pipe is a failure (got: {piped})": piped[0] == loop,
        f"only generic error lines visible: cause unknown, not a loop (got: {hidden})": hidden == (set(), 0),
        f"failure after a passing run starts a new count (got: {again})": again == (set(), 0),
        "OpenCode exit code marks the command as failed": _oc_message_to_turn({"role": "assistant"}, [shell])[1]["tool_results"][0]["is_error"],
        f"edit-test cycle with new results is not a loop (got: {progress})": progress == (set(), 0),
        f"retry without a change is a loop (got: {blind})": blind[0] == loop and blind[1] >= 3,
        f"edits that never change the error are a loop (got: {stuck})": stuck[0] == loop and stuck[1] >= 3,
        "pipeline exit code 0": rc == 0,
        "7 sessions collected (2 Claude + 5 OpenCode)": len(sessions) == 7,
        "Claude usage deduplicated per message id": next(s for s in sessions if s["session_id"] == "sessA")["usage"]["output"] == 6 * 800 + 100,
        f"static findings present (missing: {sorted(missing_s)})": not missing_s,
        f"reasoning findings present (missing: {sorted(missing_r)})": not missing_r,
        "report written": (rd / "report.md").exists(),
        "cleanup plan written": (rd / "cleanup-plan.json").exists(),
        "gain estimate written": (rd / "gain-estimate.md").exists(),
    }
    for name, ok in checks.items():
        print(("PASS " if ok else "FAIL ") + name)
    if keep:
        print(f"kept: {tmp}")
    else:
        shutil.rmtree(tmp, ignore_errors=True)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
