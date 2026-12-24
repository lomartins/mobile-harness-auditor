#!/usr/bin/env python3
"""Estimate the gain of fixing audit findings before you change anything.

Usage:
  estimate_gain.py --repo . [--pricing .harness-audit/pricing.json] [--weeks-of-history N]

Reads static-findings.json, reasoning-findings.json, sessions.jsonl and session-scores.json from the
output dir. Produces <out>/gain-estimate.json and .md with a low/high weekly USD range per finding
group and the method behind each number.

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
from hx_common import load_profiles, out_dir, parse_date, read_jsonl, write_json  # noqa: E402
from metrics import load_pricing, price_for, session_cost  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--out")
    ap.add_argument("--pricing")
    ap.add_argument("--target-root-tokens", type=int, default=2500, help="Token size you expect the root file to reach after trimming")
    a = ap.parse_args(argv)
    repo = Path(a.repo).resolve()
    od = out_dir(repo, a.out)
    pricing = load_pricing(a.pricing or str(od / "pricing.json"))
    priors = load_profiles()["priors"]

    static = json.loads((od / "static-findings.json").read_text()) if (od / "static-findings.json").exists() else {"findings": []}
    reasoning = json.loads((od / "reasoning-findings.json").read_text()) if (od / "reasoning-findings.json").exists() else {"findings": []}
    sessions = list(read_jsonl(od / "sessions.jsonl"))
    scores = {x["session_id"]: x for x in json.loads((od / "session-scores.json").read_text())} if (od / "session-scores.json").exists() else {}

    times = [parse_date(s.get("started")) for s in sessions if s.get("started")]
    times = [t for t in times if t]
    weeks = max(1.0, ((max(times) - min(times)).days + 1) / 7) if times else 1.0
    costs = {s["session_id"]: session_cost(s, pricing, {})[0] for s in sessions}
    weekly_spend = sum(c for c in costs.values() if c) / weeks
    turns_week = sum(s.get("assistant_turns", 0) for s in sessions) / weeks
    sessions_week = len(sessions) / weeks

    # Average cache-read price across the observed model mix (USD per token).
    mix = defaultdict(int)
    for s in sessions:
        mix[s.get("primary_model")] += s.get("assistant_turns", 0)
    cr_prices = []
    for m, n in mix.items():
        p = price_for(m, pricing)
        if p:
            cr_prices += [p.get("cache_read", p.get("input", 0) * 0.1) / 1e6] * max(n, 1)
    cache_read_price = sum(cr_prices) / len(cr_prices) if cr_prices else None

    groups = []
    sf = static["findings"]
    rf = reasoning["findings"]

    def add(name, low, high, method, ids, confidence):
        groups.append({"group": name, "weekly_usd_low": round(low, 2), "weekly_usd_high": round(high, 2),
                       "method": method, "finding_ids": sorted(set(ids)), "confidence": confidence})

    # 1. Always-loaded instruction tokens (exact arithmetic, given pricing).
    big = [f for f in sf if f["id"] == "U01" and f["data"].get("tokens")]
    if big and cache_read_price:
        saved = sum(max(0, f["data"]["tokens"] - a.target_root_tokens) for f in big)
        v = saved * turns_week * cache_read_price
        add("Trim always-loaded instruction files", v * 0.8, v * 1.2,
            f"{saved} tokens x {turns_week:.0f} assistant turns/week x cache-read price; ignores cache writes on cold starts (adds a little).",
            ["U01"], "high")

    # 2. Prompt anti-patterns: priors from Anthropic (Claude only) applied to Claude spend share.
    claude_spend = sum(costs.get(s["session_id"]) or 0 for s in sessions if "claude" in (s.get("primary_model") or "").lower()) / weeks
    other_spend = weekly_spend - claude_spend
    for fid, key, label in (("U03", "verification_ritual", "Verification rituals"), ("U06", "reviewer_every_step", "Reviewer on every step"),
                            ("U05", "mandatory_delegation", "Mandatory delegation"), ("U02", "booster_words", "Booster words")):
        if any(f["id"] == fid for f in sf):
            p = priors[key]
            # The prior is the extra cost the pattern adds: removing it saves p/(1+p) of affected spend.
            share = p / (1 + p)
            add(label, claude_spend * share * 0.25, claude_spend * share + other_spend * share * 0.25,
                f"Anthropic prior +{p:.0%} cost (Claude Opus 5.5, toy benchmark). Low = 25% of prior on Claude spend; high = full prior on Claude + 25% on other models.",
                [fid], "low")

    # 3. Loops: cost of sessions with loop score >= 3 (upper bound = those sessions' excess turns).
    loop_cost = 0.0
    for sid, sc in scores.items():
        c = costs.get(sid)
        if c and sc.get("loop_score", 0) >= 3 and sc.get("assistant_turns"):
            loop_cost += c * min(0.6, sc["loop_score"] / sc["assistant_turns"])
    if loop_cost:
        add("Loops and retried failing commands", loop_cost / weeks * 0.3, loop_cost / weeks,
            "Per looping session: cost x (loop turns / turns), capped at 60%. Low assumes fixes remove 30% of it.",
            [f["id"] for f in rf if f["id"] in ("R01", "R02", "R03", "R05")], "medium")

    # 4. Truncated turns: work thrown away.
    trunc_cost = sum((costs.get(sid) or 0) for sid, sc in scores.items() if sc.get("truncations"))
    if trunc_cost:
        add("Output truncation (thrown-away turns)", trunc_cost / weeks * 0.1, trunc_cost / weeks * 0.5,
            "Spend of sessions with truncated turns; 10–50% of it is assumed wasted.", ["R11", "O04"], "low")

    # 5. Tool surface (Kimi measurement) when many MCP servers are enabled.
    if any(f["id"] == "U15" for f in sf):
        kimi_spend = sum(costs.get(s["session_id"]) or 0 for s in sessions if "kimi" in (s.get("primary_model") or "").lower()) / weeks
        add("Smaller tool surface", (kimi_spend + other_spend * 0.3) * 0.05, (kimi_spend + other_spend * 0.3) * priors["tool_trim_kimi_output"],
            "One Claude Code + Kimi test: 28->11 tools cut output 20% and thinking 42%. Applied to Kimi spend plus 30% of other non-Claude spend.",
            ["U15"], "low")

    # Quality-side findings without a dollar estimate.
    quality = sorted({f["id"] for f in sf + rf if f["id"] in ("O02", "R13", "R12", "M02", "M03", "U13", "R06", "R07", "C02", "S01")})
    total_low = sum(g["weekly_usd_low"] for g in groups)
    total_high = sum(g["weekly_usd_high"] for g in groups)
    res = {"weeks_of_history": round(weeks, 2), "sessions_per_week": round(sessions_week, 1), "weekly_spend_observed": round(weekly_spend, 2),
           "pricing_loaded": bool(pricing), "groups": groups, "total_weekly_usd": [round(total_low, 2), round(total_high, 2)],
           "quality_findings_unpriced": quality,
           "notes": ["Ranges overlap: do not add groups that act on the same spend as if they were independent (the total is an upper bound).",
                     "Quality findings (reasoning passthrough, wrong model, contradictions) usually matter more than token savings; they change success rate, which only labels or an eval set can measure."]}
    if not pricing:
        res["notes"].insert(0, "No pricing file: copy assets/pricing.example.json to .harness-audit/pricing.json and fill your gateway prices; token-based groups are skipped.")
    write_json(od / "gain-estimate.json", res)
    md = ["# Estimated gain (prioritization only)", "", f"Observed spend: ${res['weekly_spend_observed']}/week over {res['weeks_of_history']} weeks, {res['sessions_per_week']} sessions/week.", "",
          "| Group | USD/week (low–high) | Confidence | Method |", "|---|---|---|---|"]
    for g in sorted(groups, key=lambda g: -g["weekly_usd_high"]):
        md.append(f"| {g['group']} | {g['weekly_usd_low']}–{g['weekly_usd_high']} | {g['confidence']} | {g['method']} |")
    md += ["", f"Unpriced quality findings: {', '.join(quality) or 'none'}", ""] + [f"- {n}" for n in res["notes"]]
    (od / "gain-estimate.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
