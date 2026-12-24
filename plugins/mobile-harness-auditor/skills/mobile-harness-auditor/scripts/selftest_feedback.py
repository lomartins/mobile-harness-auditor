#!/usr/bin/env python3
"""Leak test for feedback_export.py: plants a marker in every free-text field and checks none is exported."""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import feedback_export  # noqa: E402

M = "SENSITIVE"


def main() -> int:
    d = Path(tempfile.mkdtemp(prefix="feedback-selftest-")) / M
    d.mkdir()
    good = {"id": "U09", "severity": "medium", "title": M, "file": f"{M}/a.md", "line": 3, "evidence": M, "fix": M, "scope": M, "data": {"command": M}}
    bad = {**good, "id": M, "severity": M}
    for name in ("static", "reasoning", "output"):
        (d / f"{name}-findings.json").write_text(json.dumps({"repo": M, "findings": [good, bad, {**good, "id": M}]}))
    (d / "command-families.json").write_text(json.dumps({"families": [
        {"family": M, "kind": M, "calls": 4, "tokens_p95": 9000, "noise_mean": M, "examples": [{"tail": M}], "top_commands": [[M, 4]]}]}))
    (d / "sessions.jsonl").write_text(json.dumps({"session_id": M, "source": M, "project": M, "title": M, "primary_model": f"{M}/deepseek-x",
                                                  "turns": [{"text": M, "reasoning": M, "tool_calls": [{"name": M, "input": M}]}]}) + "\n")
    (d / "verdicts.csv").write_text(f"check_id,verdict,reason\nU09,false_positive,path_in_other_repo\nNONE,missed,missed_build\nU09,correct,{M}\n{M},correct,obvious\n")
    rc = feedback_export.main(["--dir", str(d), "--verdicts", str(d / "verdicts.csv")])
    text = (d / "feedback.json").read_text()
    res = json.loads(text)
    checks = {
        "exit code 0": rc == 0,
        "no planted text exported": M.lower() not in text.lower(),
        "valid findings counted": res["findings_by_check"] == {"U09": {"medium": 3}},
        "model reduced to family": res["sessions"]["by_model_family"] == {"deepseek": 1},
        "valid verdicts kept": len(res["reviews"]) == 2,
        "invalid values dropped and counted": res["dropped_values"] == 8,
    }
    for name, ok in checks.items():
        print(("PASS " if ok else "FAIL ") + name)
    shutil.rmtree(d.parent, ignore_errors=True)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
