#!/usr/bin/env python3
"""Export feedback about this skill that is safe to share outside the audited project.

Usage:
  feedback_export.py --dir <repo>/.harness-audit/reports/<ISO-week> [--verdicts verdicts.csv] [--out feedback.json]

The export is built from an allowlist: check ids, counts, numeric profiles and fixed codes. It never
copies file names, paths, commands, rule text, evidence, session ids, repo names or raw model ids.
Values outside the allowlist are dropped and counted, so free text cannot slip through. The file holds: check ids
with severity counts, numeric profiles of unnamed commands, session counts per tool and model family, verdict
codes, and the OS name and Python version.

verdicts.csv (written by whoever reviewed the findings) has the columns check_id,verdict,reason:
  verdict: correct | false_positive | unclear | missed   (missed = a real problem no check reported)
  reason:  see REASONS below; use check_id NONE for missed problems
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import platform
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hx_common import as_dict, as_list, check_output, keep, model_family, number as finite, read_jsonl, read_text, write_json  # noqa: E402

VERDICTS = {"correct", "false_positive", "unclear", "missed"}
REASONS = {
    "useful_fix", "obvious", "wrong_context", "intentional_rule", "generated_file", "path_in_other_repo",
    "language_not_supported", "threshold_too_low", "threshold_too_high", "duplicate_finding", "fix_not_applicable",
    "missed_build", "missed_test", "missed_evidence", "missed_output_noise", "missed_contradiction",
    "missed_stale_rule", "missed_ambiguity", "missed_workspace", "missed_loop", "other",
}
SEVERITIES = {"high", "medium", "low", "info"}
KINDS = {"build", "test", "evidence", "other"}
SOURCES = {"claude-code", "opencode"}
CHECK_ID_RE = re.compile(r"[A-Z]\d{2}")
FILES = ("static", "reasoning", "output", "workspace")


def load(path: Path):
    try:
        data = json.loads(read_text(path, None))
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def number(v):
    return v if not isinstance(v, str) and finite(v) == v else None


def build(d: Path, verdicts: Path | None) -> dict:
    dropped = 0
    checks: dict[str, Counter] = {}
    present = {}
    for name in FILES:
        data = load(d / f"{name}-findings.json")
        present[name] = data is not None
        for f in map(as_dict, as_list((data or {}).get("findings"))):
            if CHECK_ID_RE.fullmatch(str(f.get("id"))) and str(f.get("severity")) in SEVERITIES:
                checks.setdefault(f["id"], Counter())[f["severity"]] += 1
            else:
                dropped += 1

    families = []
    for i, p in enumerate(map(as_dict, as_list((load(d / "command-families.json") or {}).get("families"))[:30]), 1):
        families.append({"command": f"cmd{i}", "kind": p["kind"] if str(p.get("kind")) in KINDS else "other",
                         **{k: number(p.get(k)) for k in ("calls", "tokens_mean", "tokens_p95", "context_share", "noise_mean",
                                                          "duration_p50", "duration_p95", "fail_rate", "truncated_calls")}})

    sources, models, roles = Counter(), Counter(), Counter()
    with_reasoning = 0
    for s in read_jsonl(d / "sessions.jsonl"):
        sources[s["source"] if str(s.get("source")) in SOURCES else "other"] += 1
        models[model_family(s.get("primary_model")) or "other"] += 1
        turns = [as_dict(t) for t in as_list(s.get("turns"))]
        with_reasoning += any(t.get("reasoning") for t in turns)
        roles["turns_with_tool_calls"] += sum(1 for t in turns if t.get("tool_calls"))

    reviews: Counter = Counter()
    for r in csv.DictReader(io.StringIO(read_text(verdicts, None).lstrip("\ufeff"))) if verdicts else ():
        cid, v, why = ((r.get(k) or "").strip() for k in ("check_id", "verdict", "reason"))
        if (CHECK_ID_RE.fullmatch(cid) or cid == "NONE") and v in VERDICTS and why in REASONS:
            reviews[(cid, v, why)] += 1
        else:
            dropped += 1
    return {
        "format": 1, "python": platform.python_version(), "os": platform.system(), "outputs_present": present,
        "sessions": {"by_source": dict(sources), "by_model_family": dict(models), "with_reasoning_text": with_reasoning, **roles},
        "findings_by_check": {k: dict(v) for k, v in sorted(checks.items())},
        "command_profiles": families,
        "reviews": [{"check_id": c, "verdict": v, "reason": w, "count": n} for (c, v, w), n in sorted(reviews.items())],
        "dropped_values": dropped,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", required=True, help="Folder with the audit outputs")
    ap.add_argument("--verdicts")
    ap.add_argument("--out", help="Defaults to <dir>/feedback.json")
    a = ap.parse_args(argv)
    d = Path(a.dir)
    if not d.is_dir():
        ap.error("--dir does not exist")
    if a.verdicts and not Path(a.verdicts).is_file():
        ap.error(f"--verdicts: no such file: {a.verdicts}")
    out = Path(a.out) if a.out else d / "feedback.json"
    if a.out and out.exists() and "findings_by_check" not in (load(out) or {}):
        ap.error(f"--out: {out} exists and is not an earlier export, so it is not replaced")
    keep(a.verdicts)
    full = Path(os.path.abspath(d))
    check_output(d, next((p.parent for p in full.parents if p.name == ".harness-audit"), full))
    res = build(d, Path(a.verdicts) if a.verdicts else None)
    write_json(out, res)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
