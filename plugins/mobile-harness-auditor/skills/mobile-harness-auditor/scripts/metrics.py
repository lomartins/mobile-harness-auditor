#!/usr/bin/env python3
"""Measure harness performance from normalized history, and compare before/after a harness change.

Subcommands:
  summary  --repo . [--group-by model|source|week|harness] [--labels labels.csv]
  compare  --repo . (--change ID | --split 2026-12-15 | --baseline FILE --candidate FILE) [--labels labels.csv]
  tag      --repo . --id ID --description "..."   (records a harness change point in changes.jsonl)

Cost comes from recorded cost when the tool stores it (OpenCode, Claude Code cost-state), else from
--pricing (USD per million tokens, see assets/pricing.example.json). Prefer your gateway's billing
export when you have it: pass it as --labels with a cost_usd column.

Success: labels.csv (session_id,success[,cost_usd,notes]) is the ground truth. Without labels the
script reports proxy signals only and says so; proxies are not success.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import random
import statistics
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hx_common import SKILL_DIR, iso_week, out_dir, parse_date, read_jsonl, write_json  # noqa: E402


def load_pricing(path: str | None) -> dict:
    for p in [Path(path)] if path else []:
        if p.exists():
            return json.loads(p.read_text())
    return {}


def price_for(model: str | None, pricing: dict) -> dict | None:
    if not model:
        return None
    m = model.lower()
    best = None
    for key, v in pricing.get("models", {}).items():
        if key.lower() in m and (best is None or len(key) > len(best[0])):
            best = (key, v)
    return best[1] if best else None


def session_cost(s: dict, pricing: dict, labels: dict) -> tuple[float | None, str]:
    lab = labels.get(s["session_id"]) or {}
    if lab.get("cost_usd") not in (None, ""):
        return float(lab["cost_usd"]), "label"
    if s.get("cost_recorded") is not None:
        return float(s["cost_recorded"]), "recorded"
    total, any_price = 0.0, False
    for t in s["turns"]:
        if t["role"] != "assistant":
            continue
        p = price_for(t.get("model"), pricing)
        if not p:
            continue
        any_price = True
        u = t.get("usage") or {}
        total += (u.get("input", 0) * p.get("input", 0) + u.get("output", 0) * p.get("output", 0)
                  + u.get("cache_read", 0) * p.get("cache_read", p.get("input", 0) * 0.1)
                  + u.get("cache_write", 0) * p.get("cache_write", p.get("input", 0) * 1.25)) / 1e6
    return (round(total, 6), "priced") if any_price else (None, "none")


def load_labels(path: str | None) -> dict:
    if not path or not Path(path).exists():
        return {}
    with open(path, newline="", encoding="utf-8") as fh:
        return {r["session_id"]: r for r in csv.DictReader(fh) if r.get("session_id")}


def git_harness_rev(repo: Path, when: str | None) -> str | None:
    """Hash of the last commit touching harness files before `when` (cheap, best effort)."""
    if not when:
        return None
    try:
        out = subprocess.run(["git", "-C", str(repo), "log", "-1", f"--before={when}", "--format=%h", "--",
                              "AGENTS.md", "CLAUDE.md", ".claude", ".opencode", "opencode.json", "opencode.jsonc", "**/AGENTS.md"],
                             capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def enrich(sessions: list[dict], scores: dict, pricing: dict, labels: dict, repo: Path, with_git: bool) -> list[dict]:
    rows = []
    for s in sessions:
        u = s.get("usage") or {}
        cost, cost_src = session_cost(s, pricing, labels)
        sc = scores.get(s["session_id"], {})
        lab = labels.get(s["session_id"]) or {}
        success = None
        if lab.get("success") not in (None, ""):
            success = str(lab["success"]).strip().lower() in ("1", "true", "yes", "y", "ok", "pass")
        denom = u.get("input", 0) + u.get("cache_read", 0) + u.get("cache_write", 0)
        st = parse_date(s.get("started"))
        rows.append({
            "session_id": s["session_id"], "source": s["source"], "model": s.get("primary_model") or "?",
            "started": s.get("started"), "week": iso_week(st) if st else "?",
            "harness": git_harness_rev(repo, s.get("started")) if with_git else None,
            "assistant_turns": s.get("assistant_turns", 0), "user_turns": s.get("user_turns", 0),
            "input": u.get("input", 0), "output": u.get("output", 0), "reasoning": u.get("reasoning", 0),
            "cache_read": u.get("cache_read", 0), "cache_write": u.get("cache_write", 0),
            "cache_hit": (u.get("cache_read", 0) / denom) if denom else None,
            "cost": cost, "cost_source": cost_src, "success": success,
            "loop_score": sc.get("loop_score", 0), "truncations": sc.get("truncations", 0),
            "errors": sc.get("errors", 0), "user_corrections": sc.get("user_corrections", 0),
            "is_subagent": bool(s.get("is_subagent_file")),
        })
    return rows


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return statistics.fmean(xs) if xs else None


def aggregate(rows: list[dict]) -> dict:
    n = len(rows)
    costs = [r["cost"] for r in rows if r["cost"] is not None]
    labeled = [r for r in rows if r["success"] is not None]
    succ = sum(1 for r in labeled if r["success"])
    agg = {
        "sessions": n,
        "assistant_turns_mean": _mean([r["assistant_turns"] for r in rows]),
        "output_tokens_mean": _mean([r["output"] for r in rows]),
        "reasoning_tokens_mean": _mean([r["reasoning"] for r in rows]),
        "cache_hit_mean": _mean([r["cache_hit"] for r in rows]),
        "cost_total": round(sum(costs), 4) if costs else None,
        "cost_per_session": _mean(costs),
        "cost_coverage": f"{len(costs)}/{n}",
        "loop_sessions_rate": (sum(1 for r in rows if r["loop_score"] >= 3) / n) if n else None,
        "truncation_rate": (sum(1 for r in rows if r["truncations"]) / n) if n else None,
        "error_rate": (sum(1 for r in rows if r["errors"]) / n) if n else None,
        "user_correction_rate": (sum(1 for r in rows if r["user_corrections"]) / n) if n else None,
        "labeled_sessions": len(labeled),
        "success_rate": (succ / len(labeled)) if labeled else None,
    }
    if labeled and succ:
        lab_costs = [r["cost"] for r in labeled if r["cost"] is not None]
        agg["cost_per_success"] = (sum(lab_costs) / succ) if lab_costs else None
    else:
        agg["cost_per_success"] = None
    return agg


def bootstrap_diff(a: list[float], b: list[float], iters: int = 2000, seed: int = 7):
    """95% CI for mean(b) - mean(a)."""
    a, b = [x for x in a if x is not None], [x for x in b if x is not None]
    if len(a) < 5 or len(b) < 5:
        return None
    rnd = random.Random(seed)
    diffs = sorted(statistics.fmean(rnd.choices(b, k=len(b))) - statistics.fmean(rnd.choices(a, k=len(a))) for _ in range(iters))
    return [diffs[int(0.025 * iters)], diffs[int(0.975 * iters)]]


def compare(base: list[dict], cand: list[dict]) -> dict:
    A, B = aggregate(base), aggregate(cand)
    delta = {}
    for k, va in A.items():
        vb = B.get(k)
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)) and k != "sessions":
            delta[k] = {"baseline": va, "candidate": vb, "abs": vb - va, "rel": ((vb - va) / va) if va else None}
    ci = {
        "cost_per_session": bootstrap_diff([r["cost"] for r in base], [r["cost"] for r in cand]),
        "output_tokens": bootstrap_diff([r["output"] for r in base], [r["output"] for r in cand]),
        "assistant_turns": bootstrap_diff([r["assistant_turns"] for r in base], [r["assistant_turns"] for r in cand]),
        "loop_score": bootstrap_diff([r["loop_score"] for r in base], [r["loop_score"] for r in cand]),
    }
    warnings = []
    if min(len(base), len(cand)) < 20:
        warnings.append("Fewer than 20 sessions on one side: treat differences as anecdotal.")
    if not (A["labeled_sessions"] and B["labeled_sessions"]):
        warnings.append("No success labels on both sides: a cheaper harness that fails more would look like a gain. Label sessions or run the fixed eval set.")
    mix_a = defaultdict(int)
    mix_b = defaultdict(int)
    for r in base:
        mix_a[r["model"]] += 1
    for r in cand:
        mix_b[r["model"]] += 1
    if set(mix_a) != set(mix_b):
        warnings.append(f"Model mix differs between windows ({dict(mix_a)} vs {dict(mix_b)}); compare per model with --model.")
    return {"baseline": A, "candidate": B, "delta": delta, "ci95_candidate_minus_baseline": ci, "warnings": warnings}


def fmt_md_compare(res: dict) -> str:
    lines = ["# Harness change: before vs after", ""]
    for w in res["warnings"]:
        lines.append(f"> Warning: {w}")
    lines += ["", "| Metric | Baseline | Candidate | Change |", "|---|---|---|---|"]
    for k, d in res["delta"].items():
        rel = f"{d['rel'] * 100:+.1f}%" if d["rel"] is not None else "-"
        lines.append(f"| {k} | {d['baseline']:.4g} | {d['candidate']:.4g} | {rel} |")
    lines += ["", "95% bootstrap CI of (candidate − baseline); an interval containing 0 means no detectable change:", ""]
    for k, v in res["ci95_candidate_minus_baseline"].items():
        lines.append(f"- {k}: {('[%.4g, %.4g]' % tuple(v)) if v else 'n/a (too few sessions)'}")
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
        sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip() or None
        rec = {"id": a.id, "at": dt.datetime.now(dt.timezone.utc).isoformat(), "git": sha, "description": a.description}
        with (od / "changes.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
        print(json.dumps(rec, indent=2))
        return 0

    pricing = load_pricing(a.pricing or str(od / "pricing.json"))
    labels = load_labels(a.labels or (str(od / "labels.csv") if (od / "labels.csv").exists() else None))
    scores_path = od / "session-scores.json"
    scores = {x["session_id"]: x for x in json.loads(scores_path.read_text())} if scores_path.exists() else {}

    def rows_from(path: Path) -> list[dict]:
        sess = list(read_jsonl(path))
        rows = enrich(sess, scores, pricing, labels, repo, with_git=a.group_by == "harness")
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
        res["_note"] = "success_rate is null without labels; loop/truncation/error/correction rates are proxies, not success."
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
            ch = [c for c in read_jsonl(od / "changes.jsonl") if c["id"] == a.change]
            if not ch:
                ap.error(f"change {a.change} not found in changes.jsonl")
            split = ch[-1]["at"]
        if not split:
            ap.error("compare needs --change, --split or --baseline/--candidate")
        sp = parse_date(split)
        base = [r for r in rows if parse_date(r["started"]) and parse_date(r["started"]) < sp]
        cand = [r for r in rows if parse_date(r["started"]) and parse_date(r["started"]) >= sp]
    res = compare(base, cand)
    write_json(od / "metrics-compare.json", res)
    (od / "metrics-compare.md").write_text(fmt_md_compare(res), encoding="utf-8")
    print(fmt_md_compare(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
