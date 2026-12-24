#!/usr/bin/env python3
"""Tests of the numbers: tokens, costs and scores. Missing data must never look like zero.
Synthetic history only, no model or network calls.

Usage: selftest_numbers.py [NAME ...]
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from selftest_safety import NOW, RULES, Box, collected, main, reply, result, ts  # noqa: E402

PRICES = {"models": {"sonnet": {"input": 0, "output": 100}, "haiku": {"input": 0.2}, "opus": {"input": 1, "output": 1, "cache_read": 0.1}}}


def total(sid: str, usd) -> dict:
    return {"type": "cost-state", "sessionId": sid, "totalCostUSD": usd}


def cut(rec: dict, **message) -> dict:
    """A copy of a record with parts of its message replaced; None removes them."""
    m = {**rec["message"], **message}
    return {**rec, "message": {k: v for k, v in m.items() if v is not None}}


def setup(b: Box, prices=PRICES, labels: int = 0, usd="") -> Path:
    b.commit({"AGENTS.md": RULES})
    od = b.repo / ".harness-audit"
    b.write({"pricing.json": prices, "labels.csv": "session_id,success,cost_usd\n" + "".join(f"s{i},1,{usd}\n" for i in range(labels))}, od)
    return od


def compared(b: Box) -> dict:
    b.weekly()
    return b.j("metrics-compare.json")


def half(b: Box, change, n: int = 6) -> dict:
    """n sessions of two replies before and n after; `change(sid, first, second)` returns the records of the later ones."""
    for i in range(2 * n):
        sid, days = f"s{i}", 10 if i < n else 2
        one, two = (reply(sid, f"{sid}r{k}", b.repo, k, text=f"Finished {k}.", out=10_000, days=days) for k in (1, 2))
        b.session(sid, change(sid, one, two) if i >= n else change(sid, one, two, False))
    return compared(b)


def f04_incomplete_replies(b: Box):
    setup(b, labels=12)
    c = half(b, lambda s, x, y, new=True: [x, y])
    b.check("control: complete data gives both values", all((c[k]["cost_per_success"], c[k]["output_tokens_mean"]) == (2, 20_000) for k in ("baseline", "candidate")), c)
    cases = {
        "a reply without usage": (lambda s, x, y, new=True: [x, cut(y, usage=None) if new else y], True),
        "a reply without input tokens": (lambda s, x, y, new=True: [x, cut(y, usage={"output_tokens": 5}) if new else y], False),
        "an answer with zero tokens": (lambda s, x, y, new=True: [x, cut(y, usage={"input_tokens": 0, "output_tokens": 0}) if new else y], True),
        "odd counts": (lambda s, x, y, new=True: [x, cut(y, usage={"input_tokens": 1, "output_tokens": "many"}) if new else y], True),
        "a price without output rate": (lambda s, x, y, new=True: [x, cut(y, model="claude-haiku-5") if new else y], False),
        "no price": (lambda s, x, y, new=True: [x, cut(y, model="glm-5") if new else y], False),
        "cache tokens without a cache price": (lambda s, x, y, new=True: [x, cut(y, usage={"input_tokens": 1, "output_tokens": 10_000, "cache_read_input_tokens": 9}) if new else y], False),
        "an unreadable line": (lambda s, x, y, new=True: [x, '{"type": "assistant", "mess' if new else y], True),
        "an unusable reply": (lambda s, x, y, new=True: [x, cut(y, content=123) if new else y], True)}
    for name, (change, tokens) in cases.items():
        c = half(b, change)
        shown = {"cost_per_success", "cost_per_session", "cost_total"} | ({"output_tokens_mean"} if tokens else set())
        b.check(f"{name}: no value shown, with the coverage", all(c["candidate"][k] is None and c["baseline"][k] is not None for k in shown) and c["candidate"]["cost_coverage"] == "0/6" and any("0/6" in w for w in c["warnings"]),
                c["candidate"])
    b.check("the report says unavailable", "| cost_per_success | 2 (6/6 labeled, 6/6 of them with complete cost) | unavailable (6/6 labeled, 0/6 of them with complete cost) |" in b.report(), [x for x in b.report().splitlines() if "cost_per" in x])


def f04_cache_counts(b: Box):
    """Cached tokens are paid. A reply that does not say how many it used has an unknown cost, not a lower one."""
    od = setup(b, labels=12, prices={"models": {"sonnet": {"input": 0, "output": 100, "cache_read": 100, "cache_write": 100}}})
    full = {"input_tokens": 1, "output_tokens": 10_000, "cache_read_input_tokens": 10_000, "cache_creation_input_tokens": 0}
    without = lambda k: {x: v for x, v in full.items() if x != k}  # noqa: E731
    for name, usage, cost in (("control", full, 4), ("a real zero", {**full, "cache_read_input_tokens": 0}, 3), ("no cache reads", without("cache_read_input_tokens"), None), ("empty cache reads", {**full, "cache_read_input_tokens": None}, None),
                              ("no cache writes", without("cache_creation_input_tokens"), None)):
        c = half(b, lambda s, x, y, new=True: [cut(x, usage=full), cut(y, usage=usage if new else full)])
        b.check(f"{name}: cost {cost}", (c["baseline"]["cost_per_session"], c["candidate"]["cost_per_session"]) == (4, cost), c["candidate"])
        b.check(f"{name}: cache rate {'known' if cost else 'unknown'}", (c["candidate"]["cache_hit_mean"] is None) == (cost is None), c["candidate"])
    b.write({"pricing.json": {"models": {"sonnet": {"input": 0, "output": 100}}}}, od)
    c = half(b, lambda s, x, y, new=True: [x, y])
    b.check("a model without cache prices needs no cache counts", c["candidate"]["cost_per_session"] == 2, c["candidate"])


def f04_late_subagents(b: Box):
    """Claude's recorded total covers a subagent only when it was written after the subagent's last reply."""
    od = setup(b, prices={})

    def task(cost_at, kid_at=20, back=11, **kid):
        b.session("s", [reply("s", "m", b.repo, 0, tools=[("t", "Agent", {"prompt": "x"})], out=100), result("s", "t", b.repo, "ok", back), {**total("s", 2.0), **({"timestamp": ts(1, cost_at)} if cost_at else {})}])
        rec = {**reply("s", "k", b.repo, kid_at, text="Sub", out=100), **kid}
        b.write({"-shop/s/subagents/agent-1.jsonl": json.dumps({k: v for k, v in rec.items() if v is not None}) + "\n"}, b.hist)
        return compared(b)["candidate"]
    b.check("a total from after it counts, once", (lambda c: (c["cost_total"], c["output_tokens_mean"]))(task(30)) == (2, 200))
    b.check("one from before it does not", task(12)["cost_total"] is None)
    b.check("without its own time, the records before it decide", task(None, back=25)["cost_total"] == 2 and task(None)["cost_total"] is None)
    b.check("a subagent reply without a time is not proof", task(30, timestamp=None)["cost_total"] is None)
    b.write({"pricing.json": {"models": {"sonnet": {"input": 0, "output": 10_000}}}}, od)
    b.check("prices for the whole task help", task(12)["cost_total"] == 2)
    b.write({"labels.csv": "session_id,success,cost_usd\ns,1,9\n"}, od)
    b.check("and so does a bill", task(12)["cost_total"] == 9)
    b.write({"labels.csv": "session_id,success,cost_usd\n", "pricing.json": {}}, od)
    b.check("nobody knows when a subagent that was left out ended", task(30, cwd=str(b.tmp / "elsewhere"))["cost_total"] is None)


def f05_reused_ids(b: Box):
    """A gateway that gives every reply the same id: a message in between starts a new reply."""
    setup(b)

    def two(between, stop="end_turn", mid="chatcmpl-0", **k):
        x, y = (cut(reply("s", mid, b.repo, sec, text=f"Answer {sec}", out=100, **k), stop_reason=stop) for sec in (0, 9))
        b.session("s", [x, *between, y])
        s = collected(b)["s"]
        return s["usage"]["output"], s["assistant_turns"]
    ask = {"type": "user", "sessionId": "s", "cwd": str(b.repo), "timestamp": ts(1, 5), "uuid": "q", "message": {"content": "And now?"}}
    tool = result("s", "t", b.repo, "ok", 5)
    b.check("pieces of one reply are one reply", two([]) == (100, 1))
    b.check("a question in between", two([ask]) == (200, 2) == two([ask], stop=None), two([ask]))
    b.check("a tool result after a finished reply", two([tool], stop="tool_use") == (200, 2))
    b.check("a tool result, and nothing says that the reply had ended: unknown", two([tool], stop=None)[0] is None)
    b.check("ids that are never reused stay one reply", two([tool, ask], stop=None, mid="msg_" + "a1B2" * 6) == (100, 1))
    b.check("and so do replies with a request id", two([ask], requestId="r1") == (100, 1))


def f08_partial_data(b: Box):
    """Rates of one period: what nobody recorded is unknown, what was seen stays."""
    setup(b)
    run = lambda *stops, extra=(): (b.session("s", [cut(reply("s", f"m{i}", b.repo, i, text=f"Step {i}"), stop_reason=x) for i, x in enumerate(stops)] + list(extra)), compared(b)["candidate"])[1]  # noqa: E731
    b.check("all endings known", run("end_turn", "end_turn")["truncation_rate"] == 0)
    b.check("one ending unknown", run("end_turn", None)["truncation_rate"] is None)
    b.check("a truncation that was seen counts", run("max_tokens", None)["truncation_rate"] == 1)
    b.check("messages nobody bills have no ending", run("end_turn", extra=[cut(reply("s", "e", b.repo, 5, text="API Error"), model="<synthetic>")])["truncation_rate"] == 0)
    b.check("the coverage is that of the value", "| truncation_rate | unavailable (0/0 sessions known) | unavailable (0/1 sessions known) |" in (run("end_turn", None), b.report())[1], b.report())
    c = run("end_turn", extra=['{"type": "assistant", "mess'])
    b.check("a damaged history hides loops, errors and turns", [c[k] for k in ("loop_sessions_rate", "truncation_rate", "user_correction_rate", "assistant_turns_mean")] == [None] * 4, c)


def f09_no_claims(b: Box):
    """0.1.1 shows two periods and their coverage. It does not say that something changed."""
    od = setup(b, labels=7, usd=2)
    c = half(b, lambda s, x, y, new=True: [x, y])
    b.weekly()
    text = {n: (b.rd / n).read_text(encoding="utf-8") for n in ("report.md", "metrics-compare.md", "metrics-compare.json", "gain-estimate.md", "gain-estimate.json")}
    text["console"] = b.tool("metrics", "compare", "--repo", b.repo, "--out", b.rd, "--split", ts(5), "--labels", od / "labels.csv").stdout
    for name, t in text.items():
        if name == "report.md":
            t = t[t.index("## Two periods"):t.index("## Cleanup plan")]
        words = re.findall(r"(?i)\d%|→|\bdelta|\bci95|\bsav(?:ed?|ings?)\b|\b(?:better|worse|improve\w*|cheaper|gains?)\b(?!-)", t)
        b.check(f"{name}: no change, arrow or judgment", not words, words)
        if "gain" not in name:
            b.check(f"{name}: says that this is no proof", "do not prove" in t)
    b.check("labels are counted beside the values that need them", all("| 2 (1/6 labeled, 1/1 of them with complete cost) |" in text[n] and "| 1 (6/6 labeled) | 1 (1/6 labeled) |" in text[n] for n in ("report.md", "metrics-compare.md", "console")), text["metrics-compare.md"])
    b.check("also in the data, with a warning", c["candidate"]["label_coverage"] == "1/6" and any("1/6" in w and "label" in w for w in c["warnings"]), c)
    b.check("the estimate calls itself a prior", all("not a result" in text[n] for n in ("report.md", "gain-estimate.md", "gain-estimate.json")))


def f04_recorded_totals(b: Box):
    setup(b, prices={})
    c = half(b, lambda s, x, y, new=True: [x, total(s, 1.0), y] + ([] if new else [total(s, 2.0)]))
    b.check("a total from before the last reply is not the cost", c["candidate"]["cost_coverage"] == "0/6" and c["baseline"]["cost_per_session"] == 2, c["candidate"])
    c = half(b, lambda s, x, y, new=True: [x, y, total(s, 0 if new else 2.0)])
    b.check("a recorded zero for real tokens is unknown", c["candidate"]["cost_coverage"] == "0/6", c["candidate"])
    c = half(b, lambda s, x, y, new=True: [x, y, total(s, 2.0), {**cut(y, model="<synthetic>", id=f"{s}e", usage={"input_tokens": 0, "output_tokens": 0}), "uuid": f"{s}e"}])
    b.check("a message nobody bills changes nothing", c["candidate"]["cost_coverage"] == "6/6" and c["candidate"]["cost_per_session"] == 2 and c["candidate"]["token_coverage"] == "6/6", c["candidate"])


def f04_bill(b: Box):
    od = setup(b, labels=12, usd="2")
    c = half(b, lambda s, x, y, new=True: [x, cut(y, usage=None) if new else y])
    b.check("a bill for the task is enough for the cost, but not for tokens", c["candidate"]["cost_per_success"] == 2 and c["candidate"]["output_tokens_mean"] is None, c["candidate"])
    b.write({"labels.csv": "session_id,success,cost_usd\n" + "".join(f"s{i},{'maybe' if i == 7 else 1},{'$5' if i == 6 else 2}\n" for i in range(12))}, od)
    c = compared(b)
    text = (od / "labels.csv").read_text()
    b.write({"labels.csv": "\ufeff" + text}, od)
    b.check("a byte order mark, as Excel writes it, hides no labels", compared(b)["candidate"]["labeled_sessions"] == 5)
    b.check("an unreadable bill or label is unknown, neither another price nor a failure", c["candidate"]["cost_coverage"] == "5/6" and c["candidate"]["labeled_sessions"] == 5 and c["candidate"]["success_rate"] == 1 and any("not yes or no" in w for w in c["warnings"]), c["candidate"])


def f04_opencode(b: Box):
    setup(b, prices={})
    now = NOW.timestamp() * 1000 - 9e7

    def run(second: dict) -> dict:
        first = {"role": "assistant", "modelID": "glm", "time": {"created": now}, "tokens": {"input": 5, "output": 10}, "cost": 1}
        msgs = [{"info": x, "parts": [{"type": "text", "text": "Finished"}]} for x in (first, {**first, "time": {"created": now + 1}, **second})]
        for m in msgs:
            m["info"] = {k: v for k, v in m["info"].items() if v is not None}
        b.write({"oc.json": {"info": {"id": "s", "directory": str(b.repo)}, "messages": msgs}}, b.tmp)
        b.weekly("--opencode-export", b.tmp / "oc.json")
        return b.j("metrics-compare.json")["candidate"]
    b.check("complete", (run({})["cost_total"], run({})["output_tokens_mean"]) == (2, 20))
    b.check("a reply without cost and tokens", (run({"cost": None, "tokens": None})["cost_total"], run({"tokens": None})["output_tokens_mean"]) == (None, None))
    b.check("cost 0 for used tokens means no price", run({"cost": 0})["cost_total"] is None)
    b.check("an answer with cost 0 and no tokens was not counted by the gateway", run({"cost": 0, "tokens": {"input": 0, "output": 0}})["cost_total"] is None)


def f04_opencode_reasoning(b: Box):
    """OpenCode stores reasoning apart from output and bills both at the output rate."""
    setup(b, prices={"models": {"glm": {"input": 0, "output": 1_000_000}}})

    def cost(tokens: dict):
        info = {"role": "assistant", "modelID": "glm", "time": {"created": NOW.timestamp() * 1000 - 9e7}, "tokens": tokens, "cost": 0}
        b.write({"oc.json": {"info": {"id": "s", "directory": str(b.repo)}, "messages": [{"info": info, "parts": [{"type": "text", "text": "Finished"}]}]}}, b.tmp)
        b.weekly("--opencode-export", b.tmp / "oc.json")
        return b.j("metrics-compare.json")["candidate"]["cost_total"]
    b.check("reasoning is part of the cost", cost({"input": 1, "output": 2, "reasoning": 3}) == 5, cost({"input": 1, "output": 2, "reasoning": 3}))
    b.check("a missing count is unknown", cost({"input": 1, "output": 2}) is None)


def f04_invalid_records(b: Box):
    setup(b)
    b.session("s", [reply("s", "good", b.repo, text="A valid answer", out=42), cut(reply("s", "other", b.repo, 1), content=123), {**result("s", "t", b.repo, "x", 2), "message": None},
                    cut(reply("s", "mixed", b.repo, 3, text="Kept", out=1), content=["x", {"type": "text", "text": "Kept"}])])
    s = collected(b)["s"]
    got = b.j("collect-summary.json")["skipped"]
    b.check("a skipped record leaves no turn", (s["assistant_turns"], s["user_turns"], s["turns"][1]["text"]) == (2, 0, "Kept") and got.get("records") == 2 and got.get("parts") == 1, (s, got))


def f05_one_session_two_files(b: Box):
    setup(b, prices={})
    one, two, three = (reply("same", f"r{k}", b.repo, k, text=f"Part {k}", out=100) for k in (1, 2, 3))
    old, new = [one, total("same", 1)], [one, total("same", 1), two, total("same", 2)]
    for name, files, usd, out in (("a file that holds everything gives the total", (old, new), 2, 200), ("in any order", (new, old), 2, 200), ("alone", (new, []), 2, 200),
                                  ("parts have no total", (old, [two, total("same", 1.5)]), None, 200), ("an older total in the longer file does not count", (old, [one, total("same", 1), two]), None, 200),
                                  ("three replies over two files", ([one, two, total("same", 2)], [two, three, total("same", 9)]), None, 300)):
        b.session("first", files[0])
        b.session("second", files[1] or [{"type": "summary"}], folder="-moved")
        s = collected(b)["same"]
        b.check(name, (s["cost_recorded"], s["usage"]["output"]) == (usd, out), (s["cost_recorded"], s["usage"]))
    short = cut(two, usage={"input_tokens": 1, "output_tokens": 3})
    b.session("first", [one, short])
    b.session("second", [two, three], folder="-moved")
    b.check("the final usage of a reply wins over a cut-off copy", collected(b)["same"]["usage"]["output"] == 300)
    b.session("first", [two])
    b.session("second", [one, short], folder="-moved")
    b.check("also when the cut-off copy is in the file with every message", collected(b)["same"]["usage"]["output"] == 200, collected(b)["same"]["usage"])


def f05_distinct_sessions(b: Box):
    setup(b)
    for i in range(2):
        b.session(f"s{i}", [{**reply(f"s{i}", "chatcmpl-0", b.repo, text="OK", out=5 + i), "uuid": f"uid-{i}"}])
    s = collected(b)
    b.check("equal time, text and gateway id, but other record ids: two sessions", {k: v["usage"]["output"] for k, v in s.items()} == {"s0": 5, "s1": 6}, s.keys())
    for i in range(2):
        b.session(f"s{i}", [{**reply(f"s{i}", "chatcmpl-0", b.repo, text="OK", out=5), "uuid": f"uid-{i}"}])
    b.check("also with equal usage", len(collected(b)) == 2)
    for i in range(2):
        rec = reply(f"s{i}", "chatcmpl-0", b.repo, text="OK", out=5 + i)
        del rec["uuid"]
        b.session(f"s{i}", [rec])
    b.check("without record ids, other usage: two sessions", len(collected(b)) == 2)
    a = [reply("s0", "m1", b.repo, 0, text="First", out=7), reply("s0", "m2", b.repo, 1, text="Second", out=8)]
    b.session("s0", a)
    b.session("s1", [{**x, "sessionId": "s1"} for x in a] + [reply("s1", "m3", b.repo, 9, text="New", out=1)])
    b.check("a real copy still counts once", {k: v["usage"]["output"] for k, v in collected(b).items()} == {"s0": 15, "s1": 1})


def f05_subagents(b: Box):
    """What a subagent used belongs to its task, also at the edge of the window and when it was left out."""
    od = setup(b)
    price = {"models": {"sonnet": {"input": 0, "output": 1_000_000 / 100}}}
    b.write({"pricing.json": price}, od)

    def task(sid: str, days: float, cwd=None, late: float = 0):
        b.session(sid, [reply(sid, f"{sid}m", b.repo, out=100, text="Hi", days=days)])
        b.write({f"-shop/{sid}/subagents/agent-1.jsonl": json.dumps(reply(sid, f"{sid}k", cwd or b.repo, late, out=100, text="Sub", days=days)) + "\n"}, b.hist)
    task("plain", 2)
    c = compared(b)["candidate"]
    b.check("tokens and cost of a subagent count in its task", (c["sessions"], c["output_tokens_mean"], c["cost_total"]) == (1, 200, 2), c)
    task("plain", 2, cwd=b.tmp / "elsewhere")
    c = compared(b)["candidate"]
    b.check("a subagent that was left out makes the task unknown", (c["output_tokens_mean"], c["cost_total"], c["cost_coverage"]) == (None, None, "0/1"), c)
    task("plain", 2)
    r = b.tool("collect_history", "--repo", b.repo, "--claude-dir", b.hist, "--opencode-db", "none", "--until", ts(2, 60))
    task("plain", 2, late=600)
    b.tool("collect_history", "--repo", b.repo, "--claude-dir", b.hist, "--opencode-db", "none", "--until", ts(2, 60))
    n = len((od / "sessions.jsonl").read_text().splitlines())
    b.check("the window does not cut a task in two", n == 2, (n, r.stderr[-200:]))
    (b.hist / "-shop/plain.jsonl").unlink()
    c = compared(b)
    b.check("a subagent without its parent is a warning, not a cheaper period", c["candidate"]["sessions"] == 0 and c["candidate"]["cost_total"] is None and any("no parent" in w for w in c["warnings"]), c)


def f06_observed_spend(b: Box):
    od = setup(b, prices={}, labels=2, usd="5")
    for i in range(2):
        b.session(f"s{i}", [reply(f"s{i}", f"m{i}", b.repo, out=10, text="Done", days=1 + i)])
    gain = lambda: (b.weekly(), b.j("gain-estimate.json"), (b.rd / "gain-estimate.md").read_text())[1:]  # noqa: E731
    for name, prices in (("no prices", {}), ("prices", PRICES), ("no prices again", {})):
        b.write({"pricing.json": prices}, od)
        g, text = gain()
        b.check(f"bills are the observed spend ({name})", g["weekly_spend_observed"] == 10 == b.j("metrics-compare.json")["candidate"]["cost_total"] and "Observed spend: $10.0/week" in text, text[:300])
    b.write({"labels.csv": "session_id,success,cost_usd\ns0,1,5\n"}, od)
    g, text = gain()
    b.check("a part of the spend is not shown as the spend", g["weekly_spend_observed"] is None and "Observed spend: unknown" in text and "1/2" in text, text[:300])
    b.commit({"AGENTS.md": "- Always double-check your work.\n"})
    g, text = gain()
    b.check("no estimate without the costs it needs", not g["groups"] and "Not estimated: Verification rituals" in text, text)
    b.write({"labels.csv": "session_id,success,cost_usd\ns0,1,5\ns1,1,5\n"}, od)
    b.check("with them there is one", gain()[0]["groups"][0]["weekly_usd_high"] > 0)


def f07_scores_match_data(b: Box):
    od = setup(b)
    hist = ("--claude-dir", b.hist, "--opencode-db", "none")

    def write(last: bool):
        for i in range(12):
            recs = []
            for k in range(3):
                recs.append(reply(f"s{i}", f"m{i}{k}", b.repo, k * 2, tools=[(f"t{i}-{k}", "Bash", {"command": "./gradlew :app:test"})], days=10 if i < 6 else 2))
                if k < 2 or last:
                    recs.append(result(f"s{i}", f"t{i}-{k}", b.repo, "e: x\nBUILD FAILED", k * 2 + 1, True, days=10 if i < 6 else 2))
            b.session(f"s{i}", recs)
        b.tool("collect_history", "--repo", b.repo, *hist)
    rate = lambda: (b.tool("metrics", "compare", "--repo", b.repo, "--split", ts(5)), json.loads((od / "metrics-compare.json").read_text()))[1]["candidate"]  # noqa: E731
    write(False)
    b.tool("reasoning_audit", "--repo", b.repo)
    b.check("scores of this data are used", rate()["score_coverage"] == "6/6")
    write(True)
    c = rate()
    b.check("scores from before the last result came in are not", c["score_coverage"] == "0/6" and c["loop_sessions_rate"] is None, c)
    b.tool("reasoning_audit", "--repo", b.repo)
    b.check("scoring again helps", rate()["loop_sessions_rate"] == 1.0)
    b.check("nobody recorded why replies ended: unknown, not zero", rate()["truncation_rate"] is None)


def f08_one_side(b: Box):
    setup(b, labels=1, usd="2")
    b.session("s0", [reply("s0", "m", b.repo, text="Done", out=10)])
    b.weekly()
    text = b.report()
    b.check("a value known on one side is shown", "| cost_per_success | unavailable (0/0 labeled, 0/0 of them with complete cost) | 2 (1/1 labeled" in text and "| success_rate | unavailable (0/0 labeled) | 1 (1/1 labeled) |" in text, text)


def f09_large_own_files(b: Box):
    from hx_common import append_jsonl, read_json, write_json
    from weekly_cleanup import findings_of
    big = {"findings": [{"id": "N11", "evidence": "x" * 1000}] * 21_000}
    write_json(b.tmp / "output-findings.json", big)
    b.check("a findings file over 20 MB is read whole", len(findings_of(b.tmp, "output")) == 21_000 and len(read_json(b.tmp / "output-findings.json", {})["findings"]) == 21_000)
    (b.tmp / "ledger.jsonl").write_text((json.dumps({"usd": 1, "x": "y" * 1000}) + "\n") * 21_000)
    append_jsonl(b.tmp / "ledger.jsonl", {"usd": 2})
    lines = (b.tmp / "ledger.jsonl").read_text().splitlines()
    b.check("a ledger over 20 MB keeps every line", len(lines) == 21_001 and all(json.loads(x) for x in lines[-2:]))
    (b.tmp / "static-findings.json").write_text('{"findings": [')
    try:
        findings_of(b.tmp, "static")
        b.check("a damaged findings file is not an empty one", False)
    except SystemExit as e:
        b.check("a damaged findings file is not an empty one", "cannot be read" in str(e))


def f13_gradle_origin(b: Box):
    kmp = {"AGENTS.md": RULES, "settings.gradle.kts": 'includeBuild("../lib")\n', "build.gradle.kts": 'plugins { kotlin("multiplatform") }\n// disableNativeCache\n'}
    user = b.tmp / "home/.gradle/gradle.properties"

    def run(project: str, own: str | None = None):
        b.commit({**kmp, "gradle.properties": project})
        user.parent.mkdir(exist_ok=True)
        user.write_text(own or "")
        b.weekly()
        return [(f["file"], f["line"]) for f in b.j("cleanup-plan.json")["safe_fixes"]], {f["id"]: (f["file"], f["line"]) for f in b.ids("workspace")}
    on, off = "org.gradle.configureondemand=true\n", "org.gradle.configureondemand=false\n"
    safe, at = run("a=1\n" + on)
    b.check("set in the project only: a safe fix with its line", safe == [("gradle.properties", 2)] and at["B14"] == ("gradle.properties", 2), (safe, at))
    safe, at = run(off, "x=1\n\n" + on)
    b.check("set by the user: points there, never safe", not safe and at["B14"] == ("~/.gradle/gradle.properties", 3), (safe, at))
    safe, at = run(on, on)
    b.check("set in both: not safe", not safe and "B14" in at, (safe, at))
    safe, at = run(on + "b=2\n" + on)
    b.check("set twice: not safe", not safe and at["B14"] == ("gradle.properties", 3), (safe, at))
    safe, at = run(on, off)
    b.check("switched off by the user: no finding", not safe and "B14" not in at, at)
    safe, at = run("org.gradle.caching=true\norg.gradle.daemon : false\n", "org.gradle.caching=false\n")
    b.check("the other settings name their source too", at["B11"] == ("~/.gradle/gradle.properties", 1) and at["B12"] == ("gradle.properties", 2) and at["B15"] == ("build.gradle.kts", 2) and at["B20"] == ("settings.gradle.kts", 1), at)
    custom = b.tmp / "gradle-home"
    b.write({"gradle.properties": on}, custom)
    b.env["GRADLE_USER_HOME"] = str(custom)
    safe, at = run(off)
    b.check("GRADLE_USER_HOME is respected", not safe and at["B14"][0] == str(custom / "gradle.properties"), at)


def f13_every_finding_has_a_fix(b: Box):
    b.commit({"AGENTS.md": "- Build with `./gradlew :gone:test` or `make verify`.\n", "Makefile": "check:\n", "opencode.json": "{bad"})
    b.weekly()
    ids = {f["id"] for f in b.ids()}
    b.check("each with a fix", {"O01", "U10"} <= ids and all(f["fix"] for f in b.ids()), [f["id"] for f in b.ids() if not f["fix"]])


def n_verdicts(b: Box):
    b.write({"static-findings.json": {"findings": []}}, b.tmp / "d")
    rows = "check_id,verdict,reason\nN11,correct,useful_fix\n"
    for name, data in (("a byte order mark", b"\xef\xbb\xbf" + rows.encode()), ("an odd byte", rows.encode() + b"caf\xe9,x,y\n")):
        (b.tmp / "v.csv").write_bytes(data)
        r = b.tool("feedback_export", "--dir", b.tmp / "d", "--verdicts", b.tmp / "v.csv")
        b.check(f"verdicts survive {name}", r.returncode == 0 and len(json.loads(r.stdout)["reviews"]) == 1, (r.stdout, r.stderr[-200:]))
    r = b.tool("feedback_export", "--dir", b.tmp / "d", "--verdicts", b.tmp / "gone.csv")
    b.check("a missing verdicts file is an error", r.returncode and "--verdicts" in r.stderr and "Traceback" not in r.stderr, r.stderr[-200:])


def n_hidden_failures(b: Box):
    setup(b)
    b.session("s", [x for k in range(4) for x in (reply("s", f"m{k}", b.repo, k * 2, tools=[(f"t{k}", "Bash", {"command": "./gradlew :app:test | tail"})]), *([result("s", f"t{k}", b.repo, "e: bad type\nBUILD FAILED", k * 2 + 1)] if k < 3 else []))])
    b.weekly()
    p = b.j("command-families.json")["families"][0]
    b.check("failures the exit code hides are listed apart, calls without a result are not successes", (p["calls"], p["fail_rate"], p["says_failed_rate"]) == (4, 0, 1), p)


if __name__ == "__main__":
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    raise SystemExit(main(globals()))
