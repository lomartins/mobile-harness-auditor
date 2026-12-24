#!/usr/bin/env python3
"""Estimate the gain of fixing audit findings before you change anything.

Usage:
  estimate_gain.py --repo . [--pricing .harness-audit/pricing.json] [--labels .harness-audit/labels.csv]

Reads static-findings.json, reasoning-findings.json, sessions.jsonl and session-scores.json from the
output dir. Produces <out>/gain-estimate.json and .md with a low/high weekly USD range per finding
group and the method behind each number. Costs follow the same rules as in metrics.py: bills in labels.csv come
first, and a group whose costs are not all known gets no estimate.

These are estimates for prioritizing, not results. Measure the real effect with
`metrics.py tag` before the change and `metrics.py compare` after it.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hx_common import known, load_profiles, load_sessions, out_dir, parse_date, read_json, write_json, write_text  # noqa: E402
from metrics import fresh_score, load_labels, load_pricing, load_scores, price_for, roll_up  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--out")
    ap.add_argument("--pricing")
    ap.add_argument("--labels")
    ap.add_argument("--target-root-tokens", type=int, default=2500, help="Token size you expect the root file to reach after trimming")
    a = ap.parse_args(argv)
    repo = Path(a.repo).resolve()
    od = out_dir(repo, a.out)
    pricing = load_pricing(a.pricing or str(od / "pricing.json"))
    priors = load_profiles()["priors"]

    static = {"findings": [], **read_json(od / "static-findings.json", {})}
    if static.get("repo") not in (None, str(repo)):
        print(f"[warn] ignoring static-findings.json: it is about {static['repo']}. Run static_audit.py again.", file=sys.stderr)
        static = {"findings": []}
    reasoning = {"findings": [], **read_json(od / "reasoning-findings.json", {})}
    sessions = load_sessions(od / "sessions.jsonl", repo)
    labels = load_labels(a.labels or str(od / "labels.csv"))
    scores = load_scores(od / "session-scores.json")

    times = [t for t in (parse_date(s.get("started")) for s in sessions) if t]
    weeks = max(1.0, ((max(times) - min(times)).days + 1) / 7) if times else 1.0
    totals, _, orphans = roll_up(sessions, pricing, labels)
    tasks = [(s, totals[s["session_id"]]["cost"], fresh_score(s, scores)) for s in sessions if s["session_id"] in totals]  # subagents are part of their parent
    priced = sum(1 for _, cost, _ in tasks if cost is not None)
    coverage = f"{priced}/{len(tasks)}" + (f", and {len(orphans)} subagent sessions without their parent" if orphans else "")

    def spend(test=lambda s: True, share=lambda sc: 1.0) -> float | None:
        """Weekly cost of the sessions that pass the test, or None when one of them is unknown."""
        costs = [None if cost is None else cost * share(sc) for s, cost, sc in tasks if test(s)]
        return None if None in costs or orphans else sum(costs) / weeks
    weekly_spend = spend() if tasks else None
    turns_week = sum(known(s.get("assistant_turns")) or 0 for s in sessions) / weeks
    sessions_week = len(sessions) / weeks

    # Average cache-read price across the observed model mix (USD per token). None when a model has no such price.
    mix = defaultdict(int)
    for s in sessions:
        mix[s.get("primary_model")] += known(s.get("assistant_turns")) or 0
    cr_prices = [(known((price_for(m, pricing) or {}).get("cache_read")), n) for m, n in mix.items() if n]
    cache_read_price = sum(p * n for p, n in cr_prices) / sum(n for _, n in cr_prices) / 1e6 if cr_prices and all(p is not None for p, _ in cr_prices) else None

    missing = []  # groups with findings but without the numbers for an estimate
    groups = []
    sf = static["findings"]
    rf = reasoning["findings"]

    def add(name, low, high, method, ids, confidence):
        groups.append({"group": name, "weekly_usd_low": round(low, 2), "weekly_usd_high": round(high, 2),
                       "method": method, "finding_ids": sorted(set(ids)), "confidence": confidence})

    # 1. Always-loaded instruction tokens (exact arithmetic, given pricing).
    big = [f for f in sf if f["id"] == "U01" and f["data"].get("tokens")]
    name = "Trim always-loaded instruction files"
    if big and cache_read_price is None:
        missing.append(f"{name}: needs a cache_read price for every model used")
    elif big:
        saved = sum(max(0, f["data"]["tokens"] - a.target_root_tokens) for f in big)
        v = saved * turns_week * cache_read_price
        add(name, v * 0.8, v * 1.2,
            f"{saved} tokens x {turns_week:.0f} assistant turns/week x cache-read price; ignores cache writes on cold starts (adds a little).",
            ["U01"], "high")

    # 2. Prompt anti-patterns: priors from Anthropic (Claude only) applied to Claude spend share.
    def is_claude(s) -> bool:
        return "claude" in (s.get("primary_model") or "").lower()
    claude_spend, other_spend = spend(is_claude), spend(lambda s: not is_claude(s))
    for fid, key, label in (("U03", "verification_ritual", "Verification rituals"), ("U06", "reviewer_every_step", "Reviewer on every step"),
                            ("U05", "mandatory_delegation", "Mandatory delegation"), ("U02", "booster_words", "Booster words")):
        if any(f["id"] == fid for f in sf):
            if weekly_spend is None:
                missing.append(f"{label}: needs the cost of every session")
                continue
            p = priors[key]
            # The prior is the extra cost the pattern adds: removing it saves p/(1+p) of affected spend.
            share = p / (1 + p)
            add(label, claude_spend * share * 0.25, claude_spend * share + other_spend * share * 0.25,
                f"Anthropic prior +{p:.0%} cost (Claude Opus 5.5, toy benchmark). Low = 25% of prior on Claude spend; high = full prior on Claude + 25% on other models.",
                [fid], "low")

    # 3. Loops: cost of sessions with loop score >= 3 (upper bound = those sessions' excess turns).
    looping = {s["session_id"] for s, _, sc in tasks if (known(sc.get("loop_score")) or 0) >= 3 and sc.get("assistant_turns")}
    if looping:
        name, v = "Loops and retried failing commands", spend(lambda s: s["session_id"] in looping, lambda sc: min(0.6, sc["loop_score"] / sc["assistant_turns"]))
        if v is None:
            missing.append(f"{name}: needs the cost of every looping session")
        else:
            add(name, v * 0.3, v, "Per looping session: cost x (loop turns / turns), capped at 60%. Low assumes fixes remove 30% of it.",
                [f["id"] for f in rf if f["id"] in ("R01", "R02", "R03", "R05")], "medium")

    # 4. Truncated turns: work thrown away.
    cut_off = {s["session_id"] for s, _, sc in tasks if sc.get("truncations")}
    if cut_off:
        name, v = "Output truncation (thrown-away turns)", spend(lambda s: s["session_id"] in cut_off)
        if v is None:
            missing.append(f"{name}: needs the cost of every truncated session")
        else:
            add(name, v * 0.1, v * 0.5, "Spend of sessions with truncated turns; 10–50% of it is assumed wasted.", ["R11", "O04"], "low")

    # 5. Tool surface (Kimi measurement) when many MCP servers are enabled.
    if any(f["id"] == "U15" for f in sf):
        if weekly_spend is None:
            missing.append("Smaller tool surface: needs the cost of every session")
        else:
            base = spend(lambda s: "kimi" in (s.get("primary_model") or "").lower()) + other_spend * 0.3
            add("Smaller tool surface", base * 0.05, base * priors["tool_trim_kimi_output"],
                "One Claude Code + Kimi test: 28->11 tools cut output 20% and thinking 42%. Applied to Kimi spend plus 30% of other non-Claude spend.",
                ["U15"], "low")

    # Quality-side findings without a dollar estimate.
    quality = sorted({f["id"] for f in sf + rf if f["id"] in ("O02", "R13", "R12", "M02", "M03", "U13", "R06", "R07", "C02", "S01")})
    total = [round(sum(g[k] for g in groups), 2) for k in ("weekly_usd_low", "weekly_usd_high")] if groups else None
    res = {"weeks_of_history": round(weeks, 2), "sessions_per_week": round(sessions_week, 1), "weekly_spend_observed": None if weekly_spend is None else round(weekly_spend, 2),
           "cost_coverage": coverage, "pricing_loaded": bool(pricing), "groups": groups, "not_estimated": missing, "total_weekly_usd": total,
           "quality_findings_unpriced": quality,
           "notes": ["Ranges overlap: do not add groups that act on the same spend as if they were independent (the total is an upper bound).",
                     "All findings count, also those hidden by suppressions.json.",
                     "Quality findings (reasoning passthrough, wrong model, contradictions) usually matter more than token savings; they change success rate, which only labels or an eval set can measure."]}
    if not pricing:
        res["notes"].insert(0, "No pricing file: copy assets/pricing.example.json to .harness-audit/pricing.json and fill your gateway prices, or give bills as cost_usd in labels.csv.")
    write_json(od / "gain-estimate.json", res)
    md = ["# Estimated gain (prioritization only)", "", ("Observed spend: unknown" if weekly_spend is None else f"Observed spend: ${res['weekly_spend_observed']}/week") + f" over {res['weeks_of_history']} weeks, {res['sessions_per_week']} sessions/week. Costs are known for {coverage} sessions.", "",
          "| Group | USD/week (low–high) | Confidence | Method |", "|---|---|---|---|"]
    for g in sorted(groups, key=lambda g: -g["weekly_usd_high"]):
        md.append(f"| {g['group']} | {g['weekly_usd_low']}–{g['weekly_usd_high']} | {g['confidence']} | {g['method']} |")
    md += [f"- Not estimated: {m}" for m in missing]
    md += ["", f"Unpriced quality findings: {', '.join(quality) or 'none'}", ""] + [f"- {n}" for n in res["notes"]]
    write_text(od / "gain-estimate.md", "\n".join(md) + "\n")
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
