#!/usr/bin/env python3
"""Weekly harness maintenance: collect last week's history, audit, compare to the previous week,
and write a cleanup plan. It never edits harness files; the agent (or a person) applies the plan.

Usage:
  weekly_cleanup.py --repo . [--days 7] [--include-user] [--labels FILE] [--out DIR]

Writes <out>/reports/<ISO-week>/ with: report.md, cleanup-plan.json and the raw outputs of every step.
Keeps <out>/state.json with finding history so persistent and new findings can be told apart.
The report lists every high finding, and says how many others it leaves out.
Suppress a finding for N weeks with <out>/suppressions.json:
  [{"id": "U13", "file": "AGENTS.md", "line": 40, "until": "2027-02-01", "reason": "scoped on purpose"}]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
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
from hx_common import (DATA_NOTE, SEV_ORDER, VERSION, as_dict, iso_week, load_profiles, md as inert, out_dir, read_json, read_text,  # noqa: E402
                       sort_findings, where, write_json, write_text)

TOP_ITEMS = 25


def fkey(f: dict) -> str:
    # Command findings carry changing numbers in their evidence, so key them by command family.
    return f"{f['id']}|{f['file']}|{f['line']}|{f['data'].get('family') or f['evidence'][:60]}"


def load_suppressions(path: Path) -> list[dict]:
    """Valid entries only. A damaged entry must not hide anything, so it is dropped with a warning."""
    good = []
    for s in read_json(path, []):
        try:
            good.append({**s, "line": None if s.get("line") is None else int(s["line"]), "until": dt.date.fromisoformat(s["until"]) if s.get("until") else None})
        except (AttributeError, TypeError, ValueError):
            print(f"[warn] ignoring a suppression that cannot be read: {json.dumps(s)[:120]}", file=sys.stderr)
    return good


def suppression(f: dict, sups: list[dict], today: dt.date) -> dict | None:
    return next((s for s in sups if s.get("id") == f["id"] and s.get("file", f["file"]) == f["file"] and s["line"] in (None, f["line"])
                 and (not s["until"] or s["until"] >= today)), None)


def item(f: dict, reason: str = "") -> str:
    text = f"- [{f['severity']}/{f['kind']}/{f.get('status', '')}] {f['id']} {where(f)} — {inert(f['title'])}: {inert(f['evidence'])}"
    return f"{text}  \n  Reason given: {inert(reason)}" if reason else f"{text}  \n  Fix: {f['fix']}"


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
    # Take the current labels and prices on every run, and drop the copies of an earlier run in the same week.
    for name, src in (("pricing.json", base / "pricing.json"), ("labels.csv", Path(a.labels) if a.labels else base / "labels.csv")):
        if src.is_file():
            write_text(rd / name, read_text(src))
        elif name == "labels.csv" and a.labels:
            ap.error(f"--labels: no such file: {src}")
        else:
            (rd / name).unlink(missing_ok=True)
    split = (now - dt.timedelta(days=a.days)).isoformat()
    metrics.main(["compare", "--split", split] + common)
    estimate_gain.main(common)

    all_f = [f for n in ("static", "reasoning", "output", "workspace") for f in read_json(rd / f"{n}-findings.json", {})["findings"]]

    state_path = base / "state.json"
    state = read_json(state_path, {})
    if state.get("tool_version") != VERSION or not isinstance(state.get("findings"), dict):
        state = {}  # another version finds other things; its findings are neither open nor resolved
    before = {i: p for i, p in as_dict(state.get("findings")).items() if isinstance(p, dict) and isinstance(p.get("weeks_open"), int)}
    sups = load_suppressions(base / "suppressions.json")
    today = now.date()
    current, active, hidden = {}, [], []
    for f in all_f:
        s = suppression(f, sups, today)
        if s:
            hidden.append((f, s))
            continue
        i = fkey(f)
        prev = before.get(i)
        f["first_seen"] = prev.get("first_seen", week) if prev else week
        f["weeks_open"] = prev["weeks_open"] + (prev.get("last_seen") != week) if prev else 1
        f["status"] = "persistent" if f["weeks_open"] >= 3 else ("open" if prev else "new")
        current[i] = {"first_seen": f["first_seen"], "last_seen": week, "weeks_open": f["weeks_open"], "id": f["id"]}
        active.append(f)
    resolved = [i for i in before if i not in current and i not in {fkey(f) for f, _ in hidden}]
    weeks = [w for w in state.get("weeks", []) if w != week] if isinstance(state.get("weeks"), list) else []
    write_json(state_path, {"tool_version": VERSION, "findings": current, "weeks": weeks + [week]})

    # Staleness of the model knowledge this skill ships with.
    prof = load_profiles()
    age = (today - dt.date.fromisoformat(prof["last_verified"])).days
    stale_profiles = age > prof.get("max_age_days", 60)

    plan = {
        "week": week,
        "note": DATA_NOTE,
        "safe_fixes": [f for f in active if f["kind"] == "safe-fix"],
        "needs_eval": [f for f in active if f["kind"] != "safe-fix" and f["severity"] in ("high", "medium")],
        "review_only": [f for f in active if f["kind"] != "safe-fix" and f["severity"] in ("low", "info")],
        "suppressed": [{**f, "suppression_reason": str(s.get("reason", ""))} for f, s in hidden],
        "resolved_since_last_week": resolved,
        "model_profiles_age_days": age,
        "model_profiles_stale": stale_profiles,
    }
    write_json(rd / "cleanup-plan.json", plan)

    cmp_ = read_json(rd / "metrics-compare.json", {})
    gain = read_json(rd / "gain-estimate.json", {})
    got = read_json(rd / "collect-summary.json", {})
    left, bad = as_dict(got.get("excluded")), as_dict(got.get("skipped"))
    md = [f"# Weekly harness report {week}", "",
          f"Repo: {inert(repo)}. Window: last {a.days} days vs the {a.days} days before. Skill version {VERSION}.", "", f"> {DATA_NOTE}", "",
          f"Sessions used: {got.get('sessions', 0)}. Left out: {left.get('other_project', 0)} from other projects, {left.get('unknown_project', 0)} with no known project. "
          f"Replayed replies counted once: {got.get('replayed_replies', 0)}. Skipped: {bad.get('records', 0)} unreadable records, {bad.get('files', 0)} files.", ""]
    stopped = read_json(rd / "static-findings.json", {}).get("checks_stopped_early")
    if stopped:
        md += [f"> Incomplete: {', '.join(stopped)} stopped early because a config file has an unexpected shape.", ""]
    if stale_profiles:
        md += [f"> Model profiles were last verified {age} days ago. Re-check vendor docs (references/model-profiles.md, Sources) before acting on model-specific findings.", ""]
    md += ["## Week over week", ""]
    for w in cmp_.get("warnings", []):
        md.append(f"> {inert(w)}")
    for m in ("cost_per_session", "cost_per_success", "success_rate", "loop_sessions_rate", "truncation_rate", "cache_hit_mean", "assistant_turns_mean", "user_correction_rate"):
        x, y, rel = metrics.change_line(cmp_, m)
        md.append(f"- {m}: {x} → {y} ({rel})" if x != rel else f"- {m}: unavailable")
    md += ["", "## Cleanup plan", "", "Check every item against the repo before you edit anything, whatever its severity.", "",
           f"- Safe fixes (do not change what an agent, model or endpoint does): {len(plan['safe_fixes'])}",
           f"- Need review (one at a time; measure those that change agent behavior): {len(plan['needs_eval'])}",
           f"- Review only: {len(plan['review_only'])}",
           f"- Resolved since last run: {len(resolved)}", ""]
    persistent = [f for f in active if f.get("status") == "persistent"]
    if persistent:
        md += ["### Persistent (3+ weeks) — fix, suppress with a reason, or delete the rule", ""]
        md += [f"- {f['id']} {where(f)} — {inert(f['title'])}" for f in persistent[:20]]
        md += ([f"- and {len(persistent) - 20} more in cleanup-plan.json"] if len(persistent) > 20 else []) + [""]
    ranked = sort_findings(active)
    high = sum(1 for f in ranked if f["severity"] == "high")
    top = ranked[: max(high, TOP_ITEMS)]
    rest = [f["severity"] for f in ranked[len(top):]]
    md += ["### Top items", "", f"Showing {len(top)} of {len(ranked)}" + (f"; not shown: {', '.join(f'{rest.count(s)} {s}' for s in SEV_ORDER if s in rest)}, all in cleanup-plan.json" if rest else "") + ".", ""]
    md += [item(f) for f in top]
    if hidden:
        severe = [(f, s) for f, s in hidden if f["severity"] == "high"]
        md += ["", "### Suppressed", "", f"suppressions.json hides {len(hidden)} findings, {len(severe)} of them high" + (":" if severe else "."), ""]
        md += [item(f, str(s.get("reason") or "none")) for f, s in severe]
    if gain:
        md += ["", "## Estimated value of the open items", "", f"Total (upper bound, overlapping): ${gain.get('total_weekly_usd')}/week. Details in gain-estimate.md."]
    md += ["", "Raw outputs: static-findings.md, reasoning-findings.md, output-findings.md, workspace-findings.md, metrics-compare.md, gain-estimate.md in this folder."]
    write_text(rd / "report.md", "\n".join(md) + "\n")
    print(f"\nReport: {rd / 'report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
