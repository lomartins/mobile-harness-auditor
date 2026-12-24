#!/usr/bin/env python3
"""Measure harness performance from normalized history, and compare before/after a harness change.

Subcommands:
  summary  --repo . [--group-by model|source|week|harness] [--labels labels.csv]
  compare  --repo . (--change ID | --split 2026-12-15 | --baseline FILE --candidate FILE) [--labels labels.csv]
  tag      --repo . --id ID --description "..."   (records a harness change point in changes.jsonl)

Cost comes from recorded cost when the tool stores it (OpenCode, Claude Code cost-state), else from
--pricing (USD per million tokens, see assets/pricing.example.json). Prefer your gateway's billing
export when you have it: pass it as --labels with a cost_usd column.

The cost of subagents is counted once, in their parent session. A change is shown only when every cost
it depends on is known.

Success: labels.csv (session_id,success[,cost_usd,notes]) is the ground truth. Without labels the
script reports proxy signals only and says so; proxies are not success.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import random
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hx_common import (VERSION, append_jsonl, as_dict, git, iso_week, load_sessions, md, number, out_dir, parse_date, read_json, read_jsonl,  # noqa: E402
                       read_text, redact, write_json, write_text)


def load_pricing(path: str | None) -> dict:
    return read_json(Path(path), {}) if path else {}


def price_for(model: str | None, pricing: dict) -> dict | None:
    if not isinstance(model, str) or not model:
        return None
    m = model.lower()
    best = None
    for key, v in as_dict(pricing.get("models")).items():
        if isinstance(v, dict) and key.lower() in m and (best is None or len(key) > len(best[0])):
            best = (key, v)
    return best[1] if best else None


def session_cost(s: dict, pricing: dict, labels: dict) -> tuple[float | None, str]:
    """Cost of one session, or None when any part of it is unknown: a partial sum would look like a saving."""
    try:
        cost = float((labels.get(s["session_id"]) or {}).get("cost_usd") or "nan")
    except ValueError:
        cost = -1.0
    if number(cost) == cost:
        return cost, "label"
    if number(s.get("cost_recorded")) == s.get("cost_recorded"):
        return float(s["cost_recorded"]), "recorded"
    if s["turns"] and not any(t["role"] == "assistant" and t.get("model") != "<synthetic>" for t in s["turns"]):
        return 0.0, "no replies"
    total, used = 0.0, False
    for t in s["turns"]:
        u = {k: number(v) for k, v in as_dict(t.get("usage")).items()}
        if t["role"] != "assistant" or not any(u.values()):
            continue
        p = price_for(t.get("model"), pricing)
        if not p:
            return None, "unpriced"
        used = True
        price = {k: number(v) for k, v in p.items()}
        inp = price.get("input", 0)
        total += (u.get("input", 0) * inp + u.get("output", 0) * price.get("output", 0) + u.get("cache_read", 0) * price.get("cache_read", inp * 0.1)
                  + u.get("cache_write", 0) * price.get("cache_write", inp * 1.25)) / 1e6
    return (round(total, 6), "priced") if used else (None, "none")


def costs_with_subagents(sessions: list[dict], pricing: dict, labels: dict) -> tuple[dict, set, int]:
    """Cost per top-level session with its subagents added once, the subagent sessions already paid for by
    their parent's recorded cost, and the number of subagent sessions whose parent is not in the data. The total Claude Code records already includes its subagents, and a cost_usd
    label is taken as the cost of the whole task; in both cases nothing is added."""
    by_id = {s["session_id"]: s for s in sessions}
    own = {i: session_cost(s, pricing, labels) for i, s in by_id.items()}
    total = {i: c for i, (c, _) in own.items() if not by_id[i].get("is_subagent_file")}
    orphans, included = 0, set()
    for i, s in by_id.items():
        if not s.get("is_subagent_file"):
            continue
        parent, seen, covered = s, {i}, False
        while parent is not None and parent.get("is_subagent_file") and parent.get("parent_id") not in seen:
            seen.add(parent.get("parent_id"))
            parent = by_id.get(parent.get("parent_id"))
            covered = covered or (parent is not None and (own[parent["session_id"]][1] == "label" or (parent["source"] == "claude-code" and own[parent["session_id"]][1] == "recorded")))
        if parent is None or parent.get("is_subagent_file"):
            orphans += 1
        elif covered:
            included.add(i)
        else:
            top = parent["session_id"]
            total[top] = None if total[top] is None or own[i][0] is None else total[top] + own[i][0]
    return total, included, orphans


def load_labels(path: str | None) -> dict:
    if not path:
        return {}
    try:
        rows = list(csv.DictReader(io.StringIO(read_text(Path(path)).replace("\0", ""))))
    except csv.Error as e:
        print(f"[warn] cannot read {path}: {e}", file=sys.stderr)
        return {}
    return {r["session_id"].strip(): r for r in rows if isinstance(r.get("session_id"), str) and r["session_id"].strip()}


def git_harness_rev(repo: Path, when: str | None) -> str | None:
    """Hash of the last commit touching harness files before `when` (cheap, best effort)."""
    if not when:
        return None
    return git(repo, "log", "-1", f"--before={when}", "--format=%h", "--",
               "AGENTS.md", "CLAUDE.md", ".claude", ".opencode", "opencode.json", "opencode.jsonc", "**/AGENTS.md") or None


SCORES = ("loop_score", "truncations", "errors", "user_corrections")


def enrich(sessions: list[dict], scores: dict, pricing: dict, labels: dict, repo: Path, with_git: bool, separate_subagents: bool = False) -> tuple[list[dict], int]:
    rows = []
    totals, included, orphans = costs_with_subagents(sessions, pricing, labels)
    for s in sessions:
        u = {k: number(v) for k, v in as_dict(s.get("usage")).items()}
        cost, cost_src = session_cost(s, pricing, labels)
        if not separate_subagents:
            cost = totals.get(s["session_id"])
        elif s["session_id"] in included:
            cost, cost_src = 0.0, "in parent"
        sc = scores.get(s["session_id"]) or {}
        if sc.get("assistant_turns") != s.get("assistant_turns", 0):
            sc = {}  # scored before the session grew, or from other data
        success = str((labels.get(s["session_id"]) or {}).get("success") or "").strip().lower()
        denom = u.get("input", 0) + u.get("cache_read", 0) + u.get("cache_write", 0)
        st = parse_date(s.get("started"))
        rows.append({
            "session_id": s["session_id"], "source": s.get("source"), "model": s.get("primary_model") or "?",
            "started": s.get("started"), "week": iso_week(st) if st else "?",
            "harness": git_harness_rev(repo, s.get("started")) if with_git else None,
            "assistant_turns": s.get("assistant_turns", 0), "user_turns": s.get("user_turns", 0),
            "input": u.get("input", 0), "output": u.get("output", 0), "reasoning": u.get("reasoning", 0),
            "cache_read": u.get("cache_read", 0), "cache_write": u.get("cache_write", 0),
            "cache_hit": (u.get("cache_read", 0) / denom) if denom else None,
            "cost": cost, "cost_source": cost_src, "success": success in ("1", "true", "yes", "y", "ok", "pass") if success else None,
            **{k: sc.get(k) for k in SCORES},
            "versions": {s.get("tool_version") or "unknown"}, "score_version": sc.get("tool_version") or "unknown" if sc else None,
            "is_subagent": bool(s.get("is_subagent_file")),
        })
    return rows, orphans


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return statistics.fmean(xs) if xs else None


def aggregate(rows: list[dict]) -> dict:
    """Means and rates of one group. A value is None when part of the data it needs is missing."""
    n = len(rows)
    costs = [r["cost"] for r in rows if r["cost"] is not None]
    labeled = [r for r in rows if r["success"] is not None]
    lab_costs = [r["cost"] for r in labeled if r["cost"] is not None]
    succ = sum(1 for r in labeled if r["success"])
    scored = [r for r in rows if r["loop_score"] is not None]

    def rate(test):
        return sum(1 for r in rows if test(r)) / n if n and len(scored) == n else None
    return {
        "sessions": n,
        "assistant_turns_mean": _mean([r["assistant_turns"] for r in rows]),
        "output_tokens_mean": _mean([r["output"] for r in rows]),
        "reasoning_tokens_mean": _mean([r["reasoning"] for r in rows]),
        "cache_hit_mean": _mean([r["cache_hit"] for r in rows]),
        "cost_total": round(sum(costs), 4) if costs else None,
        "cost_per_session": _mean(costs),
        "cost_coverage": f"{len(costs)}/{n}",
        "loop_sessions_rate": rate(lambda r: r["loop_score"] >= 3),
        "truncation_rate": rate(lambda r: r["truncations"]),
        "error_rate": rate(lambda r: r["errors"]),
        "user_correction_rate": rate(lambda r: r["user_corrections"]),
        "score_coverage": f"{len(scored)}/{n}",
        "labeled_sessions": len(labeled),
        "success_rate": (succ / len(labeled)) if labeled else None,
        "cost_per_success": (sum(lab_costs) / succ) if succ and len(lab_costs) == len(labeled) else None,
        "labeled_cost_coverage": f"{len(lab_costs)}/{len(labeled)}",
    }


def _complete(coverage: str) -> bool:
    have, _, want = coverage.partition("/")
    return have == want


def bootstrap_diff(a: list[float], b: list[float], iters: int = 2000, seed: int = 7):
    """95% CI for mean(b) - mean(a)."""
    a, b = [x for x in a if x is not None], [x for x in b if x is not None]
    if len(a) < 5 or len(b) < 5:
        return None
    rnd = random.Random(seed)
    diffs = sorted(statistics.fmean(rnd.choices(b, k=len(b))) - statistics.fmean(rnd.choices(a, k=len(a))) for _ in range(iters))
    return [diffs[int(0.025 * iters)], diffs[int(0.975 * iters)]]


COST_KEYS = ("cost_total", "cost_per_session")
SCORE_KEYS = ("loop_sessions_rate", "truncation_rate", "error_rate", "user_correction_rate")


def compare(base: list[dict], cand: list[dict], orphans: int = 0) -> dict:
    warnings = []
    versions = set().union(*(r["versions"] for r in base + cand)) if base or cand else set()
    if versions - {VERSION}:
        warnings.append(f"Sessions were collected by version {', '.join(sorted(map(str, versions)))} of this skill, not only {VERSION}: token counts are not comparable. Collect the history again.")
    if {r["score_version"] for r in base + cand if r["score_version"]} - {VERSION}:
        warnings.append(f"Loop, error and correction scores come from another version and are left out. Run reasoning_audit.py {VERSION} on history collected with the same version.")
        base, cand = ([{**r, **dict.fromkeys(SCORES)} for r in rows] for rows in (base, cand))
    A, B = aggregate(base), aggregate(cand)
    both = lambda k: _complete(A[k]) and _complete(B[k])  # noqa: E731
    withheld = {*(() if both("cost_coverage") else COST_KEYS)}
    delta = {}
    for k, va in A.items():
        vb = B[k]
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)) and k != "sessions" and k not in withheld:
            delta[k] = {"baseline": va, "candidate": vb, "abs": vb - va, "rel": ((vb - va) / va) if va else None}

    def ci(key, ok=True):
        return bootstrap_diff([r[key] for r in base], [r[key] for r in cand]) if ok else None
    intervals = {"cost_per_session": ci("cost", both("cost_coverage")), "output_tokens": ci("output"), "assistant_turns": ci("assistant_turns"),
                 "loop_score": ci("loop_score", both("score_coverage"))}
    if min(len(base), len(cand)) < 20:
        warnings.append("Fewer than 20 sessions on one side: treat differences as anecdotal.")
    if not (A["labeled_sessions"] and B["labeled_sessions"]):
        warnings.append("No success labels on both sides: a cheaper harness that fails more would look like a gain. Label sessions or run the fixed eval set.")
    for key, what in (("cost_coverage", "sessions"), ("labeled_cost_coverage", "labeled sessions")):
        if not both(key) and (key == "cost_coverage" or A[key] != A["cost_coverage"] or B[key] != B["cost_coverage"]):
            warnings.append(f"Costs are known for {A[key]} {what} before and {B[key]} after: no cost change is shown for them, because the missing ones would bias it.")
    if not both("score_coverage"):
        warnings.append(f"Scores exist for {A['score_coverage']} sessions before and {B['score_coverage']} after: loop, truncation, error and correction rates are unavailable, not zero. Run reasoning_audit.py on the same sessions.jsonl first.")
    if orphans:
        warnings.append(f"{orphans} subagent sessions have no parent in this data; their cost is left out.")
    mix_a, mix_b = Counter(r["model"] for r in base), Counter(r["model"] for r in cand)
    if set(mix_a) != set(mix_b):
        warnings.append(f"Model mix differs between windows ({dict(mix_a)} vs {dict(mix_b)}); compare per model with --model.")
    return {"tool_version": VERSION, "baseline": A, "candidate": B, "delta": delta, "ci95_candidate_minus_baseline": intervals, "warnings": warnings}


def change_line(res: dict, k: str) -> tuple[str, str, str]:
    """Baseline, candidate and change of one metric as text."""
    d = res["delta"].get(k)
    if not d:
        return ("unavailable",) * 3
    return f"{d['baseline']:.4g}", f"{d['candidate']:.4g}", f"{d['rel'] * 100:+.1f}%" if d["rel"] is not None else "-"


def fmt_md_compare(res: dict) -> str:
    A, B = res["baseline"], res["candidate"]
    lines = ["# Harness change: before vs after", ""]
    for w in res["warnings"]:
        lines.append(f"> Warning: {md(w)}")
    lines += ["", f"Sessions: {A['sessions']} before, {B['sessions']} after. Known costs: {A['cost_coverage']} and {B['cost_coverage']} sessions, "
              f"{A['labeled_cost_coverage']} and {B['labeled_cost_coverage']} labeled ones. Subagent costs are part of their parent session.",
              "", "| Metric | Baseline | Candidate | Change |", "|---|---|---|---|"]
    for k, v in A.items():
        if k != "sessions" and not k.endswith("coverage"):
            lines.append(f"| {k} | {' | '.join(change_line(res, k))} |")
    lines += ["", "95% bootstrap CI of (candidate − baseline); an interval containing 0 means no detectable change:", ""]
    for k, v in res["ci95_candidate_minus_baseline"].items():
        lines.append(f"- {k}: {('[%.4g, %.4g]' % tuple(v)) if v else 'n/a (too few sessions, or incomplete data)'}")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["summary", "compare", "tag"])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--out")
    ap.add_argument("--sessions")
    ap.add_argument("--pricing", default=None, help="Defaults to <out>/pricing.json")
    ap.add_argument("--labels")
    ap.add_argument("--group-by", default="model", choices=["model", "source", "week", "harness", "none"])
    ap.add_argument("--model", help="Filter to sessions whose primary model contains this string")
    ap.add_argument("--include-subagents", action="store_true")
    ap.add_argument("--change")
    ap.add_argument("--split")
    ap.add_argument("--baseline")
    ap.add_argument("--candidate")
    ap.add_argument("--id")
    ap.add_argument("--description", default="")
    a = ap.parse_args(argv)
    repo = Path(a.repo).resolve()
    od = out_dir(repo, a.out)

    if a.cmd == "tag":
        if not a.id:
            ap.error("tag needs --id")
        rec = {"id": a.id, "at": dt.datetime.now(dt.timezone.utc).isoformat(), "git": git(repo, "rev-parse", "--short", "HEAD"), "description": redact(a.description)}
        append_jsonl(od / "changes.jsonl", rec)
        print(json.dumps(rec, indent=2))
        return 0

    pricing = load_pricing(a.pricing or str(od / "pricing.json"))
    labels = load_labels(a.labels or str(od / "labels.csv"))
    scores = {x["session_id"]: x for x in read_json(od / "session-scores.json", []) if isinstance(x, dict) and isinstance(x.get("session_id"), str)}
    orphans = 0

    def rows_from(path: Path) -> list[dict]:
        nonlocal orphans
        rows, n = enrich(load_sessions(path), scores, pricing, labels, repo, with_git=a.group_by == "harness", separate_subagents=a.include_subagents)
        orphans += 0 if a.include_subagents else n
        if not a.include_subagents:
            rows = [r for r in rows if not r["is_subagent"]]
        if a.model:
            rows = [r for r in rows if a.model.lower() in r["model"].lower()]
        return rows

    if a.cmd == "summary":
        rows = rows_from(Path(a.sessions) if a.sessions else od / "sessions.jsonl")
        groups = defaultdict(list)
        for r in rows:
            groups["all" if a.group_by == "none" else str(r.get(a.group_by))].append(r)
        res = {k: aggregate(v) for k, v in sorted(groups.items())}
        res["_note"] = "success_rate is null without labels. Loop, truncation, error and correction rates are proxies, not success, and null when a session has no score. Subagent costs are part of their parent session unless --include-subagents is given."
        if orphans:
            res["_warning"] = f"{orphans} subagent sessions have no parent in this data; their cost is left out."
        write_json(od / "metrics-summary.json", res)
        print(json.dumps(res, indent=2, default=str))
        return 0

    # compare
    if a.baseline and a.candidate:
        base, cand = rows_from(Path(a.baseline)), rows_from(Path(a.candidate))
    else:
        rows = rows_from(Path(a.sessions) if a.sessions else od / "sessions.jsonl")
        split = a.split
        if a.change:
            ch = [c for c in read_jsonl(od / "changes.jsonl") if c.get("id") == a.change]
            if not ch:
                ap.error(f"change {a.change} not found in changes.jsonl")
            split = ch[-1]["at"]
        if not split:
            ap.error("compare needs --change, --split or --baseline/--candidate")
        sp = parse_date(split)
        if not sp:
            ap.error(f"not a date: {split}")
        base = [r for r in rows if parse_date(r["started"]) and parse_date(r["started"]) < sp]
        cand = [r for r in rows if parse_date(r["started"]) and parse_date(r["started"]) >= sp]
    res = compare(base, cand, orphans)
    write_json(od / "metrics-compare.json", res)
    write_text(od / "metrics-compare.md", fmt_md_compare(res))
    print(fmt_md_compare(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
