#!/usr/bin/env python3
"""Measure harness performance from normalized history, for one period or for two side by side.

Subcommands:
  summary  --repo . [--group-by model|source|week|harness] [--labels labels.csv]
  compare  --repo . (--change ID | --split 2026-12-15 | --baseline FILE --candidate FILE) [--labels labels.csv]
  tag      --repo . --id ID --description "..."   (records a harness change point in changes.jsonl)

Cost comes from recorded cost when the tool stores it (OpenCode, Claude Code cost-state), else from
--pricing (USD per million tokens, see assets/pricing.example.json). Prefer your gateway's billing
export when you have it: pass it as --labels with a cost_usd column.

The cost and tokens of subagents are counted once, in their parent session. A mean or total is shown only when
every value it needs is known: a missing usage record, price or score is never taken as zero.
`compare` shows the values of both periods with their coverage. It does not judge them: this is no proof of an effect.

Success: labels.csv (session_id,success[,cost_usd,notes]) is the ground truth. Without labels the
script reports proxy signals only and says so; proxies are not success.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from collect_history import SYNTHETIC  # noqa: E402
from hx_common import (VERSION, append_jsonl, as_dict, git, iso_week, keep, known, load_sessions, md, out_dir, parse_date, read_json, read_jsonl,  # noqa: E402
                       read_text, redact, session_digest, write_json, write_text)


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
    """Cost of one session, or None when any part of it is unknown: a partial sum would be too low."""
    bill = str((labels.get(s["session_id"]) or {}).get("cost_usd") or "").strip()
    if bill:
        try:
            cost = known(float(bill))
        except ValueError:
            cost = None
        return cost, "label" if cost is not None else "unreadable label"
    if known(s.get("cost_recorded")) is not None:
        return float(s["cost_recorded"]), "recorded"
    billed = [t for t in s["turns"] if t["role"] == "assistant" and t.get("model") != SYNTHETIC]
    if s.get("damaged") or not s["turns"]:
        return None, "incomplete history"
    total = 0.0
    for t in billed:
        used = {k: known(t["usage"].get(k)) for k in ("input", "output", "cache_read", "cache_write")}
        if used["input"] is None or used["output"] is None:
            return None, "incomplete usage"
        if s.get("source") == "opencode":  # its output count leaves reasoning out, and both cost the same; Claude Code's includes it
            if known(t["usage"].get("reasoning")) is None:
                return None, "incomplete usage"
            used["output"] += t["usage"]["reasoning"]
        price = price_for(t.get("model"), pricing) or {}
        for k, n in used.items():
            if n is None and known(price.get(k)):  # this model has a paid cache, and the reply does not say how much it used
                return None, "incomplete usage"
            if n:
                if known(price.get(k)) is None:
                    return None, "incomplete price"
                total += n * price[k] / 1e6
    return round(total, 6), "priced" if billed else "no replies"


TOKENS = ("input", "output", "reasoning", "cache_read", "cache_write")


def roll_up(sessions: list[dict], pricing: dict, labels: dict) -> tuple[dict, set, set]:
    """Cost and tokens per top-level session with its subagents added once; the subagent sessions already paid for by
    their parent; and those whose parent is not in the data. The total Claude Code records already includes its
    subagents, and a cost_usd label is taken as the cost of the whole task: in both cases nothing is added."""
    by_id = {s["session_id"]: s for s in sessions}
    own = {i: session_cost(s, pricing, labels) for i, s in by_id.items()}

    def covers(s: dict) -> bool:
        how = own[s["session_id"]][1]
        return how == "label" or (s.get("source") == "claude-code" and how == "recorded")
    total = {i: {"cost": own[i][0], **{k: known(s["usage"].get(k)) for k in TOKENS}} for i, s in by_id.items() if not s.get("is_subagent_file")}
    included, orphans = set(), set()

    def lost(top: str, s: dict, paid: bool):
        if s.get("subagents_left_out"):  # collected for this task, but not kept: what they used is unknown
            total[top].update({k: None for k in TOKENS}, **({} if paid else {"cost": None}))
    for i, s in by_id.items():
        if not s.get("is_subagent_file"):
            lost(i, s, own[i][1] == "label")  # nobody knows whether a recorded total covers them
            continue
        parent, seen, paid = s, {i}, False
        while parent is not None and parent.get("is_subagent_file") and parent.get("parent_id") not in seen:
            seen.add(parent.get("parent_id"))
            parent = by_id.get(parent.get("parent_id"))
            paid = paid or (parent is not None and covers(parent))
        if parent is None or parent.get("is_subagent_file"):
            orphans.add(i)
            continue
        top = total[parent["session_id"]]
        add = {k: known(s["usage"].get(k)) for k in TOKENS}
        if paid:
            included.add(i)
        else:
            add["cost"] = own[i][0]
        top.update({k: None if v is None or top[k] is None else top[k] + v for k, v in add.items()})
        lost(parent["session_id"], s, paid or covers(s))
    return total, included, orphans


def load_labels(path: str | None) -> dict:
    if not path:
        return {}
    try:
        rows = list(csv.DictReader(io.StringIO(read_text(Path(path), None).replace("\0", "").lstrip("\ufeff"))))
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
RATES = {"loop_sessions_rate": ("loop_score", 3), "truncation_rate": ("truncations", 1), "error_rate": ("errors", 1), "user_correction_rate": ("user_corrections", 1)}
SUCCESS = {**dict.fromkeys(("1", "true", "yes", "y", "ok", "pass", "passed", "success"), True), **dict.fromkeys(("0", "false", "no", "n", "fail", "failed", "failure"), False)}


def fresh_score(s: dict, scores: dict) -> dict:
    """The score of a session, unless it was computed from other data than this. Of another version only its name."""
    sc = scores.get(s["session_id"]) or {}
    if sc and sc.get("tool_version") != VERSION:
        return {"tool_version": sc.get("tool_version")}
    return sc if sc and sc.get("inputs") == session_digest(s) else {}


def load_scores(path: Path) -> dict:
    return {x["session_id"]: x for x in read_json(path, []) if isinstance(x, dict) and isinstance(x.get("session_id"), str)}


def enrich(sessions: list[dict], scores: dict, pricing: dict, labels: dict, repo: Path, with_git: bool, separate_subagents: bool = False) -> list[dict]:
    rows = []
    totals, included, orphans = roll_up(sessions, pricing, labels)
    for s in sessions:
        sid = s["session_id"]
        if separate_subagents or sid not in totals:
            cost, cost_src = (0.0, "in parent") if sid in included else session_cost(s, pricing, labels)
            u = {k: known(s["usage"].get(k)) for k in TOKENS}
        else:
            cost, cost_src, u = totals[sid]["cost"], session_cost(s, pricing, labels)[1], totals[sid]
        sc = fresh_score(s, scores)
        success = str((labels.get(sid) or {}).get("success") or "").strip().lower()
        cache_known = None not in (u["input"], u["cache_read"], u["cache_write"])
        denom = u["input"] + u["cache_read"] + u["cache_write"] if cache_known else 0
        damaged = bool(s.get("damaged"))
        st = parse_date(s.get("started"))
        rows.append({
            "session_id": sid, "source": s.get("source"), "model": s.get("primary_model") or "?",
            "started": s.get("started"), "week": iso_week(st) if st else "?",
            "harness": git_harness_rev(repo, s.get("started")) if with_git else None,
            "damaged": damaged, "assistant_turns": None if damaged else known(s.get("assistant_turns")), "user_turns": known(s.get("user_turns")),
            **{k: u[k] for k in TOKENS}, "cache_known": cache_known, "cache_hit": (u["cache_read"] / denom) if denom else None,
            "cost": cost, "cost_source": cost_src, "success": SUCCESS.get(success), "bad_label": bool(success) and success not in SUCCESS,
            **{k: known(sc.get(k)) for k in SCORES},
            "versions": {s.get("tool_version") or "unknown"}, "score_version": sc.get("tool_version") or "unknown" if sc else None,
            "is_subagent": bool(s.get("is_subagent_file")), "orphan": sid in orphans,
        })
    return rows


def _mean(xs: list):
    """Mean of all values; None when there are none, or when one of them is unknown."""
    return statistics.fmean(xs) if xs and None not in xs else None


def aggregate(rows: list[dict], orphans: int = 0) -> dict:
    """Means and rates of one group. A value is None when part of the data it needs is missing.
    `orphans`: subagent sessions of this group whose parent, and so whose task, is not in the data."""
    n = len(rows)
    labeled = [r for r in rows if r["success"] is not None]
    costs, lab_costs = [r["cost"] for r in rows], [r["cost"] for r in labeled]
    succ = sum(1 for r in labeled if r["success"])

    def have(values: list) -> str:
        return f"{sum(1 for v in values if v is not None)}/{len(values)}"

    # What a damaged history shows did happen, but it cannot show that nothing did.
    rates = {name: [None if r[key] is None or (r["damaged"] and r[key] < least) else float(r[key] >= least) for r in rows] for name, (key, least) in RATES.items()}
    return {
        "sessions": n,
        "assistant_turns_mean": _mean([r["assistant_turns"] for r in rows]),
        "output_tokens_mean": _mean([r["output"] for r in rows]),
        "reasoning_tokens_mean": _mean([r["reasoning"] for r in rows]),
        "turn_coverage": have([r["assistant_turns"] for r in rows]),
        "token_coverage": have([r["output"] for r in rows]),
        "reasoning_coverage": have([r["reasoning"] for r in rows]),
        "cache_coverage": have([r["cache_known"] or None for r in rows]),
        "cache_hit_mean": _mean([r["cache_hit"] for r in rows if r["cache_hit"] is not None]) if all(r["cache_known"] for r in rows) else None,
        "cost_total": round(sum(costs), 4) if costs and None not in costs and not orphans else None,
        "cost_per_session": _mean(costs),
        "cost_coverage": have(costs),
        **{name: _mean(values) for name, values in rates.items()},
        **{f"{name}_coverage": have(values) for name, values in rates.items()},
        "score_coverage": have([r["loop_score"] for r in rows]),
        "labeled_sessions": len(labeled),
        "label_coverage": f"{len(labeled)}/{n}",
        "success_rate": (succ / len(labeled)) if labeled else None,
        "cost_per_success": (sum(lab_costs) / succ) if succ and None not in lab_costs else None,
        "labeled_cost_coverage": have(lab_costs),
    }


def _complete(coverage: str) -> bool:
    have, _, want = coverage.partition("/")
    return have == want


NOTE = "These numbers do not prove an effect: the tasks of two periods differ, and so do many other things."


def compare(base: list[dict], cand: list[dict], undated: int = 0) -> dict:
    warnings = []
    lonely = [sum(1 for r in rows if r["orphan"]) for rows in (base, cand)]
    base, cand = ([r for r in rows if not r["orphan"]] for rows in (base, cand))
    versions = set().union(*(r["versions"] for r in base + cand)) if base or cand else set()
    if versions - {VERSION}:
        warnings.append(f"Sessions were collected by version {', '.join(sorted(map(str, versions)))} of this skill, not only {VERSION}, which count differently. Collect the history again.")
    if {r["score_version"] for r in base + cand if r["score_version"]} - {VERSION}:
        warnings.append(f"Loop, error and correction scores come from another version and are left out. Run reasoning_audit.py {VERSION} on history collected with the same version.")
    A, B = aggregate(base, lonely[0]), aggregate(cand, lonely[1])
    both = lambda k: _complete(A[k]) and _complete(B[k])  # noqa: E731
    if min(len(base), len(cand)) < 20:
        warnings.append("Fewer than 20 sessions on one side: a few unusual tasks decide its values.")
    if not both("label_coverage"):
        warnings.append(f"Success labels exist for {A['label_coverage']} sessions before and {B['label_coverage']} after. Success rate and cost per success describe only those. Label all sessions of both periods.")
    bad = sum(1 for r in base + cand if r["bad_label"])
    if bad:
        warnings.append(f"{bad} labels have a success value that is not yes or no, such as 1 or 0. Those sessions count as not labeled.")
    for key, what in (("cost_coverage", "sessions"), ("labeled_cost_coverage", "labeled sessions")):
        if not both(key) and (key == "cost_coverage" or A[key] != A["cost_coverage"] or B[key] != B["cost_coverage"]):
            warnings.append(f"Costs are known for {A[key]} {what} before and {B[key]} after. A cost is unavailable when one of them is missing. Add missing prices to pricing.json, or the cost of whole tasks to labels.csv. A model with cache prices also needs the cache counts of every reply; leave those prices out only when its cache is not billed.")
    if not both("token_coverage"):
        warnings.append(f"Token counts are complete for {A['token_coverage']} sessions before and {B['token_coverage']} after: a reply without a usage record is unknown, not zero.")
    if not both("score_coverage"):
        warnings.append(f"Scores exist for {A['score_coverage']} sessions before and {B['score_coverage']} after: loop, truncation, error and correction rates are unavailable, not zero. Run reasoning_audit.py on the same sessions.jsonl first, also after collecting again.")
    if sum(lonely):
        warnings.append(f"{sum(lonely)} subagent sessions have no parent in this data. Their tasks are left out, and with them the total cost.")
    if undated:
        warnings.append(f"{undated} sessions have no date and are on neither side.")
    mix_a, mix_b = Counter(r["model"] for r in base), Counter(r["model"] for r in cand)
    if set(mix_a) != set(mix_b):
        warnings.append(f"Model mix differs between the periods ({dict(mix_a)} vs {dict(mix_b)}); look at one model with --model.")
    return {"tool_version": VERSION, "note": NOTE, "baseline": A, "candidate": B, "warnings": warnings}


# What each value is based on: the coverage it needs, in words.
BASIS = {"assistant_turns_mean": "{turn_coverage} sessions complete", "output_tokens_mean": "{token_coverage} sessions complete", "reasoning_tokens_mean": "{reasoning_coverage} sessions complete",
         "cache_hit_mean": "{cache_coverage} sessions complete", "cost_total": "{cost_coverage} with complete cost", "cost_per_session": "{cost_coverage} with complete cost",
         **{name: f"{{{name}_coverage}} sessions known" for name in RATES},
         "success_rate": "{label_coverage} labeled", "cost_per_success": "{label_coverage} labeled, {labeled_cost_coverage} of them with complete cost"}


def period_table(res: dict, metrics=tuple(BASIS)) -> list[str]:
    """The values of both periods side by side, each with its coverage."""
    sides = [res["baseline"], res["candidate"]]
    lines = [NOTE, "", "| Metric | Before | After |", "|---|---|---|", f"| sessions | {sides[0]['sessions']} | {sides[1]['sessions']} |"]
    for k in metrics:
        cells = [f"{'unavailable' if known(x[k]) is None else format(x[k], '.4g')} ({BASIS[k].format(**x)})" for x in sides]
        lines.append(f"| {k} | {' | '.join(cells)} |")
    return lines


def fmt_md_compare(res: dict) -> str:
    warnings = [f"> Warning: {md(w)}" for w in res["warnings"]]
    return "\n".join(["# Two periods side by side", "", *warnings, "", *period_table(res), "", "Cost and tokens of subagents are part of their parent session."]) + "\n"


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
        rec = {"id": redact(a.id), "at": dt.datetime.now(dt.timezone.utc).isoformat(), "git": git(repo, "rev-parse", "--short", "HEAD"), "description": redact(a.description)}
        append_jsonl(od / "changes.jsonl", rec)
        print(json.dumps(rec, indent=2))
        return 0

    keep(a.pricing, a.labels, a.sessions, a.baseline, a.candidate)
    pricing = load_pricing(a.pricing or str(od / "pricing.json"))
    labels = load_labels(a.labels or str(od / "labels.csv"))
    scores = load_scores(od / "session-scores.json")

    def rows_from(path: str | None) -> list[dict]:
        sessions = load_sessions(Path(path)) if path else load_sessions(od / "sessions.jsonl", repo)
        rows = enrich(sessions, scores, pricing, labels, repo, with_git=a.group_by == "harness", separate_subagents=a.include_subagents)
        if a.include_subagents:
            rows = [{**r, "orphan": False} for r in rows]
        else:
            rows = [r for r in rows if r["orphan"] or not r["is_subagent"]]
        if a.model:
            rows = [r for r in rows if a.model.lower() in r["model"].lower()]
        return rows

    if a.cmd == "summary":
        rows = rows_from(a.sessions)
        lonely = sum(1 for r in rows if r["orphan"])
        rows = [r for r in rows if not r["orphan"]]
        groups = defaultdict(list)
        for r in rows:
            groups["all" if a.group_by == "none" else str(r.get(a.group_by))].append(r)
        res = {k: aggregate(v, lonely) for k, v in sorted(groups.items())}
        res["_note"] = "success_rate is null without labels. Loop, truncation, error and correction rates are proxies, not success, and null when a session has no score. Means and totals are null when a value they need is unknown; see the coverage. Subagent costs and tokens are part of their parent session unless --include-subagents is given."
        if lonely:
            res["_warning"] = f"{lonely} subagent sessions have no parent in this data. Their tasks are left out, and with them the total cost."
        write_json(od / "metrics-summary.json", res)
        print(json.dumps(res, indent=2, default=str))
        return 0

    # compare
    undated = 0
    if a.baseline and a.candidate:
        base, cand = rows_from(a.baseline), rows_from(a.candidate)
    else:
        rows = rows_from(a.sessions)
        split = a.split
        if a.change:
            ch = [c for c in read_jsonl(od / "changes.jsonl") if c.get("id") == redact(a.change)]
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
        undated = len(rows) - len(base) - len(cand)
    res = compare(base, cand, undated)
    write_json(od / "metrics-compare.json", res)
    write_text(od / "metrics-compare.md", fmt_md_compare(res))
    print(fmt_md_compare(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
