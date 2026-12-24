#!/usr/bin/env python3
"""Collect Claude Code and OpenCode session history into one normalized JSONL file.

Usage:
  collect_history.py --repo . [--days 30] [--since 2026-12-01] [--until 2026-12-08]
                     [--claude-dir ~/.claude/projects] [--opencode-db PATH]
                     [--opencode-export 'exports/*.json'] [--all-projects] [--out DIR]

Output: <out>/sessions.jsonl, one normalized session per line (schema in references/history-sources.md).
Nothing is uploaded anywhere; text is clipped and obvious secrets are redacted.
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import sqlite3
import sys
from collections import Counter, OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hx_common import out_dir, output_stats, parse_date, read_jsonl, redact, write_json  # noqa: E402

TEXT_LIMIT = 4000
TOOL_INPUT_LIMIT = 1500


def _clip(s, n):
    s = redact(s if isinstance(s, str) else json.dumps(s, ensure_ascii=False, default=str))
    return s if len(s) <= n else s[:n] + "…"


def _clip_ends(s: str, head: int = 400, tail: int = 600) -> str:
    """Keep the start and the end of a tool output: errors and summaries usually sit at the end."""
    s = redact(s or "")
    return s if len(s) <= head + tail + 20 else f"{s[:head]}\n…[{len(s) - head - tail} chars omitted]…\n{s[-tail:]}"


def _usage(inp=0, out=0, reasoning=0, cache_read=0, cache_write=0):
    return {"input": int(inp or 0), "output": int(out or 0), "reasoning": int(reasoning or 0),
            "cache_read": int(cache_read or 0), "cache_write": int(cache_write or 0)}


# ------------------------------------------------------------------ Claude Code
def _claude_tool_result_text(block) -> str:
    c = block.get("content")
    if isinstance(c, list):
        return " ".join(x.get("text", "") for x in c if isinstance(x, dict))
    return c if isinstance(c, str) else ""


def parse_claude_file(path: Path) -> dict | None:
    sess = {"source": "claude-code", "session_id": path.stem, "file": str(path), "project": None,
            "harness_version": None, "turns": [], "cost_recorded": None, "is_subagent_file": "subagents" in path.parts}
    assistants: "OrderedDict[str, dict]" = OrderedDict()
    call_ts: dict = {}
    order = []  # ("a", key) or ("u", turn)
    for d in read_jsonl(path):
        t = d.get("type")
        sess["project"] = sess["project"] or d.get("cwd")
        sess["harness_version"] = sess["harness_version"] or d.get("version")
        if d.get("sessionId"):
            sess["session_id"] = d["sessionId"] if not sess["is_subagent_file"] else f"{d['sessionId']}:{path.stem}"
        if t == "cost-state" and d.get("totalCostUSD") is not None:
            sess["cost_recorded"] = float(d["totalCostUSD"])
        if t == "assistant":
            m = d.get("message") or {}
            key = m.get("id") or d.get("requestId") or d.get("uuid")
            a = assistants.get(key)
            if a is None:
                u = m.get("usage") or {}
                a = {"role": "assistant", "ts": d.get("timestamp"), "model": m.get("model"),
                     "requested_model": d.get("requestedModel"), "effort": d.get("effort"),
                     "is_sidechain": bool(d.get("isSidechain")), "text": "", "reasoning": "",
                     "tool_calls": [], "stop_reason": m.get("stop_reason"), "error": None,
                     "usage": _usage(u.get("input_tokens"), u.get("output_tokens"),
                                     (u.get("output_tokens_details") or {}).get("thinking_tokens"),
                                     u.get("cache_read_input_tokens"), u.get("cache_creation_input_tokens"))}
                assistants[key] = a
                order.append(("a", key))
            a["stop_reason"] = m.get("stop_reason") or a["stop_reason"]
            if d.get("isApiErrorMessage"):
                a["error"] = "api_error"
            for b in m.get("content") or []:
                bt = b.get("type")
                if bt == "text":
                    a["text"] = _clip(a["text"] + b.get("text", ""), TEXT_LIMIT)
                    if b.get("text", "").startswith("API Error"):
                        a["error"] = b["text"][:200]
                elif bt in ("thinking", "redacted_thinking"):
                    a["reasoning"] = _clip(a["reasoning"] + (b.get("thinking") or ""), TEXT_LIMIT)
                elif bt == "tool_use":
                    a["tool_calls"].append({"id": b.get("id"), "name": b.get("name"), "input": _clip(b.get("input"), TOOL_INPUT_LIMIT)})
                    call_ts[b.get("id")] = parse_date(d.get("timestamp"))
        elif t == "user":
            m = d.get("message") or {}
            c = m.get("content")
            turn = {"role": "user", "ts": d.get("timestamp"), "is_sidechain": bool(d.get("isSidechain")),
                    "text": "", "tool_results": []}
            if isinstance(c, str):
                turn["text"] = _clip(c, TEXT_LIMIT)
            elif isinstance(c, list):
                for b in c:
                    if b.get("type") == "tool_result":
                        full = _claude_tool_result_text(b)
                        start, end = call_ts.get(b.get("tool_use_id")), parse_date(d.get("timestamp"))
                        turn["tool_results"].append({"tool_use_id": b.get("tool_use_id"), "is_error": bool(b.get("is_error")),
                                                     "content": _clip_ends(full), "stats": output_stats(full),
                                                     "duration_s": round((end - start).total_seconds(), 1) if start and end else None})
                    elif b.get("type") == "text":
                        turn["text"] = _clip(turn["text"] + b.get("text", ""), TEXT_LIMIT)
            role = "tool" if turn["tool_results"] and not turn["text"] else "user"
            turn["role"] = role
            order.append(("u", turn))
    for kind, item in order:
        sess["turns"].append(assistants[item] if kind == "a" else item)
    if not sess["turns"]:
        return None
    return sess


def collect_claude(base: Path, repo: Path | None) -> list[dict]:
    out = []
    if not base.exists():
        return out
    for f in sorted(base.rglob("*.jsonl")):
        s = parse_claude_file(f)
        if not s:
            continue
        if repo and s["project"] and not str(Path(s["project"]).resolve()).startswith(str(repo)):
            continue
        out.append(s)
    return out


# --------------------------------------------------------------------- OpenCode
def _oc_message_to_turn(info: dict, parts: list[dict]) -> list[dict]:
    role = info.get("role")
    ts = (info.get("time") or {}).get("created")
    if role == "user":
        text = " ".join(p.get("text", "") for p in parts if p.get("type") == "text")
        return [{"role": "user", "ts": ts, "is_sidechain": False, "text": _clip(text, TEXT_LIMIT), "tool_results": []}]
    tok = info.get("tokens") or {}
    cache = tok.get("cache") or {}
    a = {"role": "assistant", "ts": ts, "model": info.get("modelID") or info.get("model"),
         "requested_model": info.get("modelID"), "provider": info.get("providerID"),
         "effort": info.get("variant") or info.get("reasoningEffort"), "agent": info.get("agent") or info.get("mode"),
         "is_sidechain": False, "text": "", "reasoning": "", "tool_calls": [],
         "stop_reason": info.get("finish"), "error": None,
         "usage": _usage(tok.get("input"), tok.get("output"), tok.get("reasoning"), cache.get("read"), cache.get("write")),
         "cost": info.get("cost")}
    if info.get("error"):
        err = info["error"]
        a["error"] = _clip(err.get("data", {}).get("message") if isinstance(err, dict) and isinstance(err.get("data"), dict) else err, 300)
    results = []
    for p in parts:
        pt = p.get("type")
        if pt == "text":
            a["text"] = _clip(a["text"] + (p.get("text") or ""), TEXT_LIMIT)
        elif pt == "reasoning":
            a["reasoning"] = _clip(a["reasoning"] + (p.get("text") or ""), TEXT_LIMIT)
        elif pt == "tool":
            st = p.get("state") or {}
            cid = p.get("callID") or p.get("id")
            a["tool_calls"].append({"id": cid, "name": p.get("tool"), "input": _clip(st.get("input"), TOOL_INPUT_LIMIT)})
            if st.get("status") in ("completed", "error"):
                full = st.get("output") or st.get("error") or ""
                full = full if isinstance(full, str) else json.dumps(full, default=str)
                tm = st.get("time") or {}
                dur = (tm["end"] - tm["start"]) / 1000 if isinstance(tm.get("start"), (int, float)) and isinstance(tm.get("end"), (int, float)) else None
                results.append({"tool_use_id": cid, "is_error": st.get("status") == "error",
                                "content": _clip_ends(full), "stats": output_stats(full),
                                "duration_s": round(dur, 1) if dur is not None else None})
    turns = [a]
    if results:
        turns.append({"role": "tool", "ts": ts, "is_sidechain": False, "text": "", "tool_results": results})
    return turns


def _new_oc_session(sid, directory, title, parent=None, created=None):
    return {"source": "opencode", "session_id": sid, "project": directory, "title": title,
            "parent_id": parent, "harness_version": None, "turns": [], "cost_recorded": None,
            "is_subagent_file": bool(parent), "started_hint": created}


def collect_opencode_db(db: Path, repo: Path | None) -> list[dict]:
    if not db.exists():
        return []
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    cols = {t: {r[1] for r in con.execute(f"PRAGMA table_info({t})")} for t in ("session", "message", "part")}
    if not cols["message"] or "data" not in cols["message"]:
        print(f"[warn] unrecognized OpenCode schema in {db}; use --opencode-export instead", file=sys.stderr)
        return []
    sessions = {}
    for r in con.execute("SELECT * FROM session"):
        r = dict(r)
        data = json.loads(r["data"]) if "data" in r and r.get("data") else {}
        directory = r.get("directory") or data.get("directory")
        if repo and directory and not str(Path(directory).resolve()).startswith(str(repo)):
            continue
        sessions[r["id"]] = _new_oc_session(r["id"], directory, r.get("title") or data.get("title"),
                                            r.get("parent_id") or data.get("parentID"), r.get("time_created"))
        sessions[r["id"]]["harness_version"] = r.get("version") or data.get("version")
    parts_by_msg: dict[str, list] = {}
    for r in con.execute("SELECT * FROM part ORDER BY id"):
        r = dict(r)
        if r.get("session_id") and r["session_id"] not in sessions:
            continue
        try:
            parts_by_msg.setdefault(r["message_id"], []).append(json.loads(r["data"]))
        except (TypeError, json.JSONDecodeError):
            pass
    for r in con.execute("SELECT * FROM message ORDER BY id"):
        r = dict(r)
        if r["session_id"] not in sessions:
            continue
        try:
            info = json.loads(r["data"])
        except (TypeError, json.JSONDecodeError):
            continue
        sessions[r["session_id"]]["turns"].extend(_oc_message_to_turn(info, parts_by_msg.get(r["id"], [])))
    con.close()
    return [s for s in sessions.values() if s["turns"]]


def collect_opencode_exports(pattern: str, repo: Path | None) -> list[dict]:
    out = []
    for f in glob.glob(os.path.expanduser(pattern)):
        try:
            d = json.loads(Path(f).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        info = d.get("info") or {}
        s = _new_oc_session(info.get("id") or Path(f).stem, info.get("directory"), info.get("title"), info.get("parentID"))
        s["harness_version"] = info.get("version")
        for m in d.get("messages") or []:
            s["turns"].extend(_oc_message_to_turn(m.get("info") or {}, m.get("parts") or []))
        if s["turns"]:
            out.append(s)
    return out


# --------------------------------------------------------------------- finalize
def finalize(s: dict) -> dict:
    times = [parse_date(t.get("ts")) for t in s["turns"] if t.get("ts") is not None]
    times = [t for t in times if t]
    s["started"] = min(times).isoformat() if times else None
    s["ended"] = max(times).isoformat() if times else None
    models = Counter(t.get("model") for t in s["turns"] if t["role"] == "assistant" and t.get("model"))
    s["models"] = dict(models)
    s["primary_model"] = models.most_common(1)[0][0] if models else None
    tot = Counter()
    for t in s["turns"]:
        for k, v in (t.get("usage") or {}).items():
            tot[k] += v
    s["usage"] = dict(tot)
    if s["cost_recorded"] is None:
        costs = [t.get("cost") for t in s["turns"] if isinstance(t.get("cost"), (int, float))]
        s["cost_recorded"] = round(sum(costs), 6) if costs else None
    s["assistant_turns"] = sum(1 for t in s["turns"] if t["role"] == "assistant")
    s["user_turns"] = sum(1 for t in s["turns"] if t["role"] == "user")
    return s


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".", help="Project root; sessions outside it are skipped unless --all-projects")
    ap.add_argument("--all-projects", action="store_true")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--since")
    ap.add_argument("--until")
    ap.add_argument("--claude-dir", default="~/.claude/projects")
    ap.add_argument("--opencode-db", default=os.environ.get("OPENCODE_DB") or "~/.local/share/opencode/opencode.db")
    ap.add_argument("--opencode-export", help="Glob of `opencode session export` JSON files")
    ap.add_argument("--out")
    ap.add_argument("--outfile", default="sessions.jsonl")
    a = ap.parse_args(argv)

    repo = Path(a.repo).resolve()
    scope = None if a.all_projects else repo
    now = dt.datetime.now(dt.timezone.utc)
    since = parse_date(a.since) if a.since else now - dt.timedelta(days=a.days)
    until = parse_date(a.until) if a.until else now + dt.timedelta(days=1)

    sessions = collect_claude(Path(os.path.expanduser(a.claude_dir)), scope)
    sessions += collect_opencode_db(Path(os.path.expanduser(a.opencode_db)), scope)
    if a.opencode_export:
        sessions += collect_opencode_exports(a.opencode_export, scope)

    kept = []
    for s in map(finalize, sessions):
        st = parse_date(s["started"])
        if st and not (since <= st < until):
            continue
        kept.append(s)

    od = out_dir(repo, a.out)
    path = od / a.outfile
    with path.open("w", encoding="utf-8") as fh:
        for s in kept:
            fh.write(json.dumps(s, ensure_ascii=False, default=str) + "\n")
    summary = {"sessions": len(kept), "by_source": dict(Counter(s["source"] for s in kept)),
               "by_model": dict(Counter(s["primary_model"] for s in kept)), "window": [since.isoformat(), until.isoformat()],
               "file": str(path)}
    write_json(od / "collect-summary.json", summary)
    print(json.dumps(summary, indent=2))
    if not kept:
        print("[info] no sessions found. Check --claude-dir/--opencode-db, the --repo scope, or pass --all-projects.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
