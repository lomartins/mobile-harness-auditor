#!/usr/bin/env python3
"""Self-test for output_audit.py: noisy project CLI, slow builds, logcat misuse, and a clean control."""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import output_audit  # noqa: E402
from hx_common import command_family, noise_ratio, output_stats  # noqa: E402

GRADLE = "\n".join([f"> Task :feature:m{i}:compileKotlin UP-TO-DATE" for i in range(600)]
                   + ["\x1b[31me: Cart.kt:10 unresolved reference\x1b[0m", "BUILD FAILED in 3s"])
CLEAN = "Tests: 12 passed, 1 failed\nCartTest.addsBadge: expected 1 got 0 (CartTest.kt:42)\nlog: build/agent/test.log"


def session(sid: str, calls: list[tuple]) -> dict:
    turns = []
    for i, (cmd, out, err, dur) in enumerate(calls):
        turns.append({"role": "assistant", "tool_calls": [{"id": f"{sid}{i}", "name": "Bash", "input": json.dumps({"command": cmd})}]})
        turns.append({"role": "tool", "tool_results": [{"tool_use_id": f"{sid}{i}", "is_error": err, "content": out[-500:],
                                                        "stats": output_stats(out), "duration_s": dur}]})
    return {"session_id": sid, "turns": turns}


def run(tmp: Path, name: str, calls: list[tuple]) -> set[str]:
    repo = tmp / name
    (repo / ".harness-audit").mkdir(parents=True)
    (repo / ".harness-audit" / "sessions.jsonl").write_text(json.dumps(session(name, calls)) + "\n")
    output_audit.main(["--repo", str(repo), "--cli", "mytool"])
    return {f["id"] for f in json.loads((repo / ".harness-audit" / "output-findings.json").read_text())["findings"]}


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="output-audit-selftest-"))
    noisy = run(tmp, "noisy", [("mytool build android --flavor dev", GRADLE, True, 900)] * 6
                + [("./gradlew clean assembleDebug", GRADLE, False, 700), ("adb logcat", "line", False, 5),
                   ("./gradlew :shared:assembleXCFramework", "ok", False, 60)])
    clean = run(tmp, "clean", [("mytool test :feature:cart", CLEAN, True, 20)] * 2)
    expected = {"N01", "N02", "N03", "N04", "N08", "B01", "B02", "B03", "B04", "B05"}
    fam = lambda c: command_family(c, ["mytool"])  # noqa: E731
    checks = {
        f"noisy session findings (missing: {sorted(expected - noisy)})": expected <= noisy,
        f"clean output has no findings (got: {sorted(clean)})": not clean,
        f"noise ratio separates noisy ({noise_ratio(output_stats(GRADLE)):.2f}) from clean ({noise_ratio(output_stats(CLEAN)):.2f})":
            noise_ratio(output_stats(GRADLE)) > 0.9 and noise_ratio(output_stats(CLEAN)) < 0.1,
        "CLI grouped by subcommand": fam("cd x && mytool build android --flavor dev") == "mytool build android",
        "adb -s serial skipped when grouping": fam("adb -s emulator-5554 logcat -d") == "adb logcat",
    }
    for name, ok in checks.items():
        print(("PASS " if ok else "FAIL ") + name)
    shutil.rmtree(tmp, ignore_errors=True)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
