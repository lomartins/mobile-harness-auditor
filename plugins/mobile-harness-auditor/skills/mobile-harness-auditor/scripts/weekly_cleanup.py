#!/usr/bin/env python3
"""Weekly harness maintenance: collect last week's history, audit, compare to the previous week,
and write a cleanup plan. It never edits harness files; the agent (or a person) applies the plan.

Usage:
  weekly_cleanup.py --repo . [--days 7] [--include-user] [--labels FILE] [--out DIR]

Writes <out>/reports/<ISO-week>/ with: report.md, cleanup-plan.json and the raw outputs of every step.
Keeps <out>/state.json with finding history so persistent and new findings can be told apart.
Suppress a finding for N weeks with <out>/suppressions.json:
  [{"id": "U13", "file": "AGENTS.md", "line": 40, "until": "2027-02-01", "reason": "scoped on purpose"}]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collect_history  # noqa: E402
import estimate_gain  # noqa: E402
import metrics  # noqa: E402
import output_audit  # noqa: E402
import reasoning_audit  # noqa: E402
import static_audit  # noqa: E402
import workspace_audit  # noqa: E402
from hx_common import iso_week, load_profiles, out_dir, parse_date, write_json  # noqa: E402


def fkey(f: dict) -> str:
    # Command findings carry changing numbers in their evidence, so key them by command family.
    return f"{f['id']}|{f['file']}|{f['line']}|{f['data'].get('family') or f['evidence'][:60]}"


def suppressed(f: dict, sups: list[dict], today: dt.date) -> bool:
    for s in sups:
        if s.get("id") == f["id"] and s.get("file", f["file"]) == f["file"] and int(s.get("line", f["line"])) == f["line"]:
            until = s.get("until")
            if not until or dt.date.fromisoformat(until) >= today:
                return True
    return False


def run(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--include-user", action="store_true")
    ap.add_argument("--labels")
    ap.add_argument("--claude-dir")
    ap.add_argument("--opencode-db")
    ap.add_argument("--opencode-export")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    repo = Path(a.repo).resolve()
    base = out_dir(repo, a.out)
    now = dt.datetime.now(dt.timezone.utc)
    week = iso_week(now)
    rd = base / "reports" / week
    rd.mkdir(parents=True, exist_ok=True)
    common = ["--repo", str(repo), "--out", str(rd)]

    hist = ["--days", str(a.days * 2)]  # two weeks: this week + previous for the comparison
    for flag, val in (("--claude-dir", a.claude_dir), ("--opencode-db", a.opencode_db), ("--opencode-export", a.opencode_export)):
        if val:
            hist += [flag, val]
    collect_history.main(common + hist)
    static_audit.main(common + (["--include-user"] if a.include_user else []))
    reasoning_audit.main(common)
    output_audit.main(common)
    workspace_audit.main(common)
    for f in ("pricing.json", "labels.csv"):
        if (base / f).exists() and not (rd / f).exists():
            shutil.copy(base / f, rd / f)
    if a.labels:
        shutil.copy(a.labels, rd / "labels.csv")
    split = (now - dt.timedelta(days=a.days)).isoformat()
    metrics.main(["compare", "--split", split] + common)
    estimate_gain.main(common)

    static = json.loads((rd / "static-findings.json").read_text())["findings"]
    reasoning = json.loads((rd / "reasoning-findings.json").read_text())["findings"]
    output = json.loads((rd / "output-findings.json").read_text())["findings"]
    workspace = json.loads((rd / "workspace-findings.json").read_text())["findings"]
    all_f = static + reasoning + output + workspace

    state_path = base / "state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {"findings": {}, "weeks": []}
    sups = json.loads((base / "suppressions.json").read_text()) if (base / "suppressions.json").exists() else []
    today = now.date()
    current = {}
    for f in all_f:
        if suppressed(f, sups, today):
            continue
        k = fkey(f)
        prev = state["findings"].get(k)
        f["first_seen"] = prev["first_seen"] if prev else week
        f["weeks_open"] = (prev["weeks_open"] + 1) if prev and prev.get("last_seen") != week else (prev["weeks_open"] if prev else 1)
        f["status"] = "persistent" if f["weeks_open"] >= 3 else ("new" if not prev else "open")
        current[k] = {"first_seen": f["first_seen"], "last_seen": week, "weeks_open": f["weeks_open"], "id": f["id"]}
    resolved = [k for k in state["findings"] if k not in current]
    state["findings"] = current
    if week not in state["weeks"]:
        state["weeks"].append(week)
    write_json(state_path, state)

    # Staleness of the model knowledge this skill ships with.
    prof = load_profiles()
    age = (today - dt.date.fromisoformat(prof["last_verified"])).days
    stale_profiles = age > prof.get("max_age_days", 60)

    active = [f for f in all_f if not suppressed(f, sups, today)]
    plan = {
        "week": week,
        "safe_fixes": [f for f in active if f["kind"] == "safe-fix"],
        "needs_eval": [f for f in active if f["kind"] != "safe-fix" and f["severity"] in ("high", "medium")],
        "review_only": [f for f in active if f["kind"] != "safe-fix" and f["severity"] in ("low", "info")],
        "resolved_since_last_week": resolved,
        "model_profiles_age_days": age,
        "model_profiles_stale": stale_profiles,
    }
    write_json(rd / "cleanup-plan.json", plan)

    cmp_ = json.loads((rd / "metrics-compare.json").read_text()) if (rd / "metrics-compare.json").exists() else {}
    gain = json.loads((rd / "gain-estimate.json").read_text()) if (rd / "gain-estimate.json").exists() else {}
    md = [f"# Weekly harness report {week}", "",
          f"Repo: `{repo}`. Window: last {a.days} days vs the {a.days} days before.", ""]
    if stale_profiles:
        md += [f"> Model profiles were last verified {age} days ago. Re-check vendor docs (references/model-profiles.md, Sources) before acting on model-specific findings.", ""]
    md += ["## Week over week", ""]
    for w in cmp_.get("warnings", []):
        md.append(f"> {w}")
    for k in ("cost_per_session", "cost_per_success", "success_rate", "loop_sessions_rate", "truncation_rate", "cache_hit_mean", "assistant_turns_mean", "user_correction_rate"):
        d = cmp_.get("delta", {}).get(k)
        if d:
            rel = f"{d['rel'] * 100:+.1f}%" if d["rel"] is not None else "-"
            md.append(f"- {k}: {d['baseline']:.4g} → {d['candidate']:.4g} ({rel})")
    md += ["", "## Cleanup plan", "",
           f"- Safe fixes (deterministic, apply on a branch): {len(plan['safe_fixes'])}",
           f"- Behavior changes (one at a time, tag + measure): {len(plan['needs_eval'])}",
           f"- Review only: {len(plan['review_only'])}",
           f"- Resolved since last run: {len(resolved)}", ""]
    persistent = [f for f in active if f.get("status") == "persistent"]
    if persistent:
        md += ["### Persistent (3+ weeks) — fix, suppress with a reason, or delete the rule", ""]
        md += [f"- {f['id']} {f['file']}:{f['line']} — {f['title']}" for f in persistent[:20]]
        md.append("")
    md += ["### Top items", ""]
    for f in (plan["needs_eval"] + plan["safe_fixes"])[:25]:
        md.append(f"- [{f['severity']}/{f['kind']}/{f.get('status', '')}] {f['id']} {f['file'] or ''}{':' + str(f['line']) if f['line'] else ''} — {f['title']}: {f['evidence']}  \n  Fix: {f['fix']}")
    if gain:
        md += ["", "## Estimated value of the open items", "", f"Total (upper bound, overlapping): ${gain.get('total_weekly_usd')}/week. Details in gain-estimate.md."]
    md += ["", "Raw outputs: static-findings.md, reasoning-findings.md, output-findings.md, workspace-findings.md, metrics-compare.md, gain-estimate.md in this folder."]
    (rd / "report.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"\nReport: {rd / 'report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
