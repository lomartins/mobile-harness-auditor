#!/usr/bin/env python3
"""Collect Claude Code and OpenCode session history into one normalized JSONL file.

Usage:
  collect_history.py --repo . [--days 30] [--since 2026-12-01] [--until 2026-12-08]
                     [--claude-dir ~/.claude/projects] [--opencode-db PATH]
                     [--opencode-export 'exports/*.json'] [--all-projects] [--out DIR]

Output: <out>/sessions.jsonl, one normalized session per line (schema in references/history-sources.md),
and <out>/collect-summary.json with what was left out and why.
Nothing is uploaded anywhere. Known secret formats are redacted before text is shortened.
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import hashlib
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hx_common import (VERSION, as_dict, as_list, inside, number, out_dir, output_stats, parse_date, read_jsonl, read_text, redact,  # noqa: E402
                       redact_all, write_json, write_text)

TEXT_LIMIT = 4000
VALUE_LIMIT = 600  # one value of a tool input
COMMAND_LIMIT = 4000
INPUT_LIMIT = 12000  # one whole tool input
UNIQUE_ID_RE = re.compile(r"(msg|toolu)_[0-9A-Za-z]{20,}")
FIRST_KEYS = ("command", "cmd", "file_path", "filePath", "path", "file", "old_string", "new_string", "oldString", "newString")


class Stats:
    """What was left out, for the summary and the report."""

    def __init__(self):
        self.skipped, self.excluded, self.replayed = Counter(), Counter(), 0


def _str(v) -> str | None:
    return v if isinstance(v, str) and v else None


def _clip(s: str, n: int) -> str:
    s = redact(s)
    return s if len(s) <= n else s[:n] + "…"


def _clip_ends(s: str, head: int = 400, tail: int = 600) -> str:
    """Keep the start and the end of a (redacted) tool output: errors and summaries usually sit at the end."""
    return s if len(s) <= head + tail + 20 else f"{s[:head]}\n…[{len(s) - head - tail} chars omitted]…\n{s[-tail:]}"


def _shorten(v, n: int):
    """Shorten strings inside a tool input. The hash keeps two long values with the same start apart."""
    if isinstance(v, str) and len(v) > n:
        return f"{v[: n * 2 // 3]}…[{len(v)} chars, {hashlib.sha1(v.encode('utf-8', 'replace')).hexdigest()[:10]}]…{v[-(n // 3):]}"
    if isinstance(v, (dict, list)):
        s = json.dumps(v, ensure_ascii=False, default=str)
        return v if len(s) <= n else _shorten(s, n)
    return v


def _tool_input(v) -> str:
    """Tool input as valid JSON of limited size. Fields are shortened one by one: cutting the serialized text
    would lose the command, and with it every check of that call."""
    if not isinstance(v, dict):
        return json.dumps(_shorten(redact_all(v), COMMAND_LIMIT), ensure_ascii=False)
    v = redact_all(v)
    out, size = {}, 0
    for k in [k for k in FIRST_KEYS if k in v] + [k for k in v if k not in FIRST_KEYS]:
        x = _shorten(v[k], COMMAND_LIMIT if k in ("command", "cmd") else VALUE_LIMIT)
        size += len(k) + len(x if isinstance(x, str) else json.dumps(x, default=str))
        if size > INPUT_LIMIT:
            out["…"] = f"{len(v) - len(out)} fields omitted, {hashlib.sha1(json.dumps(v, sort_keys=True, default=str).encode()).hexdigest()[:10]}"
            break
        out[k] = x
    return json.dumps(out, ensure_ascii=False)


def _usage(inp=0, out=0, reasoning=0, cache_read=0, cache_write=0) -> dict:
    return {k: int(number(v)) for k, v in (("input", inp), ("output", out), ("reasoning", reasoning), ("cache_read", cache_read), ("cache_write", cache_write))}


def _result(call_id, full: str, is_error: bool, seconds) -> dict:
    full = redact(full)
    return {"tool_use_id": call_id, "is_error": is_error, "content": _clip_ends(full), "stats": output_stats(full),
            "duration_s": round(seconds, 1) if seconds is not None else None}


@lru_cache(maxsize=None)
def _owner(project, repo: Path) -> str:
    """Whose session is it: "ok" (started in the repo), "other_project" or "unknown_project"."""
    if not isinstance(project, str) or not os.path.isabs(project):
        return "unknown_project"
    return "ok" if inside(project, repo) else "other_project"


def in_scope(project, repo: Path | None, st: Stats) -> bool:
    """The same rule for every history source. Sessions of unknown origin are left out."""
    who = _owner(_str(project), repo) if repo else "ok"
    if who != "ok":
        st.excluded[who] += 1
    return who == "ok"


# ------------------------------------------------------------------ Claude Code
def _claude_tool_result_text(block: dict) -> str:
    c = block.get("content")
    if isinstance(c, list):
        return " ".join(x["text"] for x in c if isinstance(x, dict) and isinstance(x.get("text"), str))
    return c if isinstance(c, str) else ""


def parse_claude_file(path: Path, st: Stats) -> dict | None:
    sess = {"source": "claude-code", "session_id": path.stem, "file": str(path), "project": None, "parent_id": None,
            "harness_version": None, "turns": [], "cost_recorded": None, "is_subagent_file": "subagents" in path.parts}
    replies: dict = {}
    call_ts: dict = {}
    for d in read_jsonl(path, st.skipped):
        try:
            sess["project"] = sess["project"] or _str(d.get("cwd"))
            sess["harness_version"] = sess["harness_version"] or _str(d.get("version"))
            if _str(d.get("sessionId")):
                sess["session_id"] = f"{d['sessionId']}:{path.stem}" if sess["is_subagent_file"] else d["sessionId"]
                sess["parent_id"] = d["sessionId"] if sess["is_subagent_file"] else None
            odd = False
            if d.get("type") == "cost-state":
                cost = d.get("totalCostUSD")
                if number(cost) == cost:
                    sess["turns"].append({"role": "cost", "total": float(cost)})
                odd = number(cost) != cost
            elif d.get("type") == "assistant":
                odd = _claude_reply(d, sess["turns"], replies, call_ts)
            elif d.get("type") == "user":
                odd = _claude_user(d, sess["turns"], call_ts)
            st.skipped["records"] += odd
        except Exception as e:  # one odd record must not cost the rest of the history
            st.skipped["records"] += 1
            print(f"[warn] {path.name}: skipped a record ({type(e).__name__})", file=sys.stderr)
    return sess if any(t["role"] != "cost" for t in sess["turns"]) else None


def _claude_reply(d: dict, turns: list, replies: dict, call_ts: dict) -> bool:
    """One streamed piece of a reply. Pieces share the message id; the last one carries the final usage."""
    m, u = as_dict(d.get("message")), as_dict(as_dict(d.get("message")).get("usage"))
    key = (_str(m.get("id")) or _str(d.get("requestId")) or _str(d.get("uuid")) or len(turns), _str(d.get("requestId")))
    a = replies.get(key)
    if a is None:
        a = replies[key] = {"role": "assistant", "ts": d.get("timestamp"), "model": _str(m.get("model")), "requested_model": _str(d.get("requestedModel")), "effort": _str(d.get("effort")),
                            "is_sidechain": bool(d.get("isSidechain")), "text": "", "reasoning": "", "tool_calls": [], "stop_reason": None, "error": None, "usage": _usage(),
                            "_id": key, "_uuids": set(), "_text": [], "_reasoning": []}
        turns.append(a)
    if _str(d.get("uuid")):
        a["_uuids"].add(d["uuid"])
    if number(u.get("output_tokens")) >= a["usage"]["output"] and u:
        a["usage"] = _usage(u.get("input_tokens"), u.get("output_tokens"), as_dict(u.get("output_tokens_details")).get("thinking_tokens"),
                            u.get("cache_read_input_tokens"), u.get("cache_creation_input_tokens"))
    a["stop_reason"] = _str(m.get("stop_reason")) or a["stop_reason"]
    if d.get("isApiErrorMessage"):
        a["error"] = a["error"] or "api_error"
    c = m.get("content")
    blocks = [{"type": "text", "text": c}] if isinstance(c, str) else [b for b in as_list(c) if isinstance(b, dict)]
    for b in blocks:
        bt = b.get("type")
        if bt == "text" and _str(b.get("text")):
            a["_text"].append(b["text"])
            if b["text"].startswith("API Error"):
                a["error"] = _clip(b["text"], 200)
        elif bt == "thinking" and _str(b.get("thinking")):
            a["_reasoning"].append(b["thinking"])
        elif bt == "tool_use":
            cid = _str(b.get("id"))
            a["tool_calls"].append({"id": cid, "name": _str(b.get("name")) or "", "input": _tool_input(b.get("input"))})
            call_ts[cid] = parse_date(d.get("timestamp"))
    return not m or not isinstance(m.get("content", []), (str, list)) or len(blocks) < len(as_list(c))


def _claude_user(d: dict, turns: list, call_ts: dict) -> bool:
    c = as_dict(d.get("message")).get("content")
    turn = {"role": "user", "ts": d.get("timestamp"), "is_sidechain": bool(d.get("isSidechain")), "text": "", "tool_results": [],
            "_id": None, "_uuids": {d["uuid"]} if _str(d.get("uuid")) else set()}
    blocks = [{"type": "text", "text": c}] if isinstance(c, str) else [b for b in as_list(c) if isinstance(b, dict)]
    for b in blocks:
        if b.get("type") == "tool_result":
            cid = _str(b.get("tool_use_id"))
            start, end = call_ts.get(cid), parse_date(d.get("timestamp"))
            turn["tool_results"].append(_result(cid, _claude_tool_result_text(b), bool(b.get("is_error")), (end - start).total_seconds() if start and end else None))
    turn["text"] = _clip("".join(b["text"] for b in blocks if b.get("type") == "text" and _str(b.get("text"))), TEXT_LIMIT)
    turn["role"] = "tool" if turn["tool_results"] and not turn["text"] else "user"
    turns.append(turn)
    return not isinstance(c, (str, list)) or (isinstance(c, list) and len(blocks) < len(c))


def drop_replays(sessions: list[dict], st: Stats) -> list[dict]:
    """A resumed or forked session starts with a copy of the earlier one. Count each message once, in the
    session that started first. Copies are found by record uuid and by Anthropic's unique ids. Some gateways
    reuse ids; without a unique one, only a full copy of an earlier session counts as a replay."""
    def stamp(s):
        times = [t for t in (parse_date(x.get("ts")) for x in s["turns"]) if t]
        return (min(times).timestamp(), max(times).timestamp()) if times else (0, 0)

    def unique(t) -> set:
        ids = [*(t["_id"] or ())[:1], *(r["tool_use_id"] for r in t.get("tool_results", []))]
        return t["_uuids"] | {i for i in ids if isinstance(i, str) and UNIQUE_ID_RE.fullmatch(i)}

    def content(t) -> str:
        return json.dumps([t["_id"], t["ts"], t["text"], t.get("_text"), t.get("tool_calls"), t.get("tool_results")], default=str)
    seen: set = set()
    earlier: dict = {}  # first record -> all records of the sessions that start with it
    out = []
    for s in sorted(sessions, key=lambda s: (*stamp(s), s["is_subagent_file"], s["file"])):
        whole = [content(t) for t in s["turns"] if t["role"] != "cost" and t["ts"] is not None]
        copy = max((len(e) for e in earlier.get(whole[0] if whole else None, []) if whole[: len(e)] == e), default=0)
        if whole:
            earlier.setdefault(whole[0], []).append(whole)
        kept, new, base, copied, at = [], set(), None, False, 0
        for t in s["turns"]:
            if t["role"] == "cost":
                if copied and not any(k["role"] != "cost" for k in kept):
                    base = t["total"]  # spend copied from, or restored for, the earlier session
                else:
                    kept.append(t)
                continue
            at += t["ts"] is not None
            if unique(t) & seen or (t["ts"] is not None and at <= copy):
                copied = True
                st.replayed += t["role"] == "assistant"
                continue
            new |= unique(t)
            kept.append(t)
        seen |= new
        totals = [t["total"] for t in kept if t["role"] == "cost"]
        s["turns"] = [t for t in kept if t["role"] != "cost"]
        if totals and not copied:
            s["cost_recorded"] = totals[-1]
        elif totals and base is not None and totals[-1] >= base:
            s["cost_recorded"] = round(totals[-1] - base, 6)
        elif totals:
            s["cost_note"] = "recorded total may include the earlier session, so it is not used"
        if s["turns"]:
            out.append(s)
    return out


def drop_opencode_forks(sessions: list[dict], st: Stats) -> list[dict]:
    """An OpenCode fork copies messages under new ids and keeps their time, cost, tokens and call ids. Two or more
    equal messages at the start of two sessions are such a copy; it counts in the session that is first."""
    earlier: dict = {}
    out = []
    for s in sorted(sessions, key=lambda s: s["session_id"]):  # OpenCode ids ascend with time
        whole = [json.dumps(t, sort_keys=True, default=str) for t in s["turns"]]
        copy = 0
        for e in earlier.get(whole[0], []) if s["turns"][0].get("ts") is not None else []:
            same = next((i for i, (x, y) in enumerate(zip(e, whole)) if x != y), min(len(e), len(whole)))
            copy = max(copy, same if same >= 2 else 0)
        earlier.setdefault(whole[0], []).append(whole)
        st.replayed += sum(1 for t in s["turns"][:copy] if t["role"] == "assistant")
        s["turns"] = s["turns"][copy:]
        if s["turns"]:
            out.append(s)
    return out


def merge_same_id(sessions: list[dict]) -> list[dict]:
    """A session that moved to another folder has two files. Labels and scores are per session id."""
    by_id: dict = {}
    for s in sessions:
        first = by_id.setdefault((s["source"], s["session_id"]), s)
        if first is not s:
            first["turns"] += s["turns"]
            costs = [c for c in (first["cost_recorded"], s["cost_recorded"]) if c is not None]
            first["cost_recorded"] = max(costs) if len(costs) == 2 else None
    return list(by_id.values())


def collect_claude(base: Path, repo: Path | None, st: Stats) -> list[dict]:
    out = []
    for f in sorted(base.rglob("*.jsonl")) if base.is_dir() else []:
        s = parse_claude_file(f, st)
        if s and in_scope(s["project"], repo, st):
            out.append(s)
    out = merge_same_id(drop_replays(out, st))
    for s in out:
        for t in s["turns"]:
            if t["role"] == "assistant":
                t["text"], t["reasoning"] = _clip("".join(t["_text"]), TEXT_LIMIT), _clip("".join(t["_reasoning"]), TEXT_LIMIT)
            for k in ("_id", "_uuids", "_text", "_reasoning"):
                t.pop(k, None)
    return out


# --------------------------------------------------------------------- OpenCode
def _oc_message_to_turn(info: dict, parts: list) -> list[dict]:
    parts = [p for p in as_list(parts) if isinstance(p, dict)]
    ts = as_dict(info.get("time")).get("created")

    def text(kind: str) -> str:
        return _clip("".join(p["text"] for p in parts if p.get("type") == kind and _str(p.get("text"))), TEXT_LIMIT)
    if info.get("role") == "user":
        return [{"role": "user", "ts": ts, "is_sidechain": False, "text": text("text"), "tool_results": []}]
    tok = as_dict(info.get("tokens"))
    cache = as_dict(tok.get("cache"))
    model = _str(info.get("modelID")) or _str(info.get("model"))
    cost = info.get("cost")
    a = {"role": "assistant", "ts": ts, "model": model, "requested_model": _str(info.get("modelID")), "provider": _str(info.get("providerID")),
         "effort": _str(info.get("variant")) or _str(info.get("reasoningEffort")), "agent": _str(info.get("agent")) or _str(info.get("mode")),
         "is_sidechain": False, "text": text("text"), "reasoning": text("reasoning"), "tool_calls": [], "stop_reason": _str(info.get("finish")), "error": None,
         "usage": _usage(tok.get("input"), tok.get("output"), tok.get("reasoning"), cache.get("read"), cache.get("write")),
         "cost": cost if number(cost) == cost else None}
    if info.get("error"):
        err = info["error"]
        msg = as_dict(as_dict(err).get("data")).get("message") or err
        a["error"] = _clip(msg if isinstance(msg, str) else json.dumps(redact_all(msg), default=str), 300)
    results = []
    for p in parts:
        if p.get("type") != "tool":
            continue
        st = as_dict(p.get("state"))
        cid = _str(p.get("callID")) or _str(p.get("id"))
        a["tool_calls"].append({"id": cid, "name": _str(p.get("tool")) or "", "input": _tool_input(st.get("input"))})
        if st.get("status") in ("completed", "error"):
            full = st.get("output") or st.get("error") or ""
            tm = as_dict(st.get("time"))
            timed = all(number(tm.get(k)) for k in ("start", "end"))
            # A shell command that fails is stored as "completed", with its exit code in the metadata.
            failed = st["status"] == "error" or bool(as_dict(st.get("metadata")).get("exit"))
            results.append(_result(cid, full if isinstance(full, str) else json.dumps(redact_all(full), default=str), failed, (tm["end"] - tm["start"]) / 1000 if timed else None))
    return [a, {"role": "tool", "ts": ts, "is_sidechain": False, "text": "", "tool_results": results}] if results else [a]


def _new_oc_session(sid: str, directory, parent, version) -> dict:
    return {"source": "opencode", "session_id": sid, "project": directory, "parent_id": _str(parent), "harness_version": _str(version),
            "turns": [], "cost_recorded": None, "is_subagent_file": bool(_str(parent))}


def _object(raw, st: Stats) -> dict | None:
    try:
        d = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        d = None
    if not isinstance(d, dict):
        st.skipped["records"] += 1
        return None
    return d


def _add_message(s: dict, info, parts, st: Stats) -> None:
    try:
        s["turns"] += _oc_message_to_turn(info, parts)
    except Exception as e:  # as for Claude Code: skip the record, keep the session
        st.skipped["records"] += 1
        print(f"[warn] {s['session_id']}: skipped a message ({type(e).__name__})", file=sys.stderr)


def collect_opencode_db(db: Path, repo: Path | None, st: Stats) -> list[dict]:
    if not db.is_file():
        return []
    try:
        return _read_opencode_db(db, repo, st)
    except sqlite3.Error as e:
        st.skipped["files"] += 1
        print(f"[warn] cannot read the OpenCode database {db} ({e}); use --opencode-export instead", file=sys.stderr)
        return []


def _read_opencode_db(db: Path, repo: Path | None, st: Stats) -> list[dict]:
    con = sqlite3.connect(f"file:{quote(str(db))}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    con.text_factory = lambda raw: raw.decode("utf-8", "replace")
    cols = {t: {r[1] for r in con.execute(f"PRAGMA table_info({t})")} for t in ("session", "message", "part")}
    if "id" not in cols["session"] or not {"id", "session_id", "data"} <= cols["message"] or not {"id", "message_id", "data"} <= cols["part"]:
        raise sqlite3.DatabaseError("unrecognized schema")
    sessions = {}
    for r in map(dict, con.execute("SELECT * FROM session")):
        data = (_object(r["data"], st) or {}) if r.get("data") else {}
        directory = _str(r.get("directory")) or _str(data.get("directory"))
        if in_scope(directory, repo, st):
            sessions[r["id"]] = _new_oc_session(str(r["id"]), directory, r.get("parent_id") or data.get("parentID"), r.get("version") or data.get("version"))
    parts: dict = {}
    for r in map(dict, con.execute("SELECT * FROM part ORDER BY id")):
        if "session_id" not in r or r["session_id"] in sessions:
            p = _object(r["data"], st)
            if p:
                parts.setdefault(r["message_id"], []).append(p)
    for r in map(dict, con.execute("SELECT * FROM message ORDER BY id")):
        if r["session_id"] in sessions:
            info = _object(r["data"], st)
            if info:
                _add_message(sessions[r["session_id"]], info, parts.get(r["id"], []), st)
    con.close()
    return [s for s in sessions.values() if s["turns"]]


def collect_opencode_exports(pattern: str, repo: Path | None, st: Stats) -> list[dict]:
    out = []
    for f in sorted(glob.glob(os.path.expanduser(pattern))):
        d = _object(read_text(Path(f), limit=500_000_000), Stats())
        if d is None:
            st.skipped["files"] += 1
            print(f"[warn] skipped {f}: not a session export", file=sys.stderr)
            continue
        info = as_dict(d.get("info"))
        if not in_scope(info.get("directory"), repo, st):
            continue
        s = _new_oc_session(_str(info.get("id")) or Path(f).stem, _str(info.get("directory")), info.get("parentID"), info.get("version"))
        for m in as_list(d.get("messages")):
            if isinstance(m, dict) and isinstance(m.get("info"), dict):
                _add_message(s, m["info"], m.get("parts"), st)
            else:
                st.skipped["records"] += 1
        if s["turns"]:
            out.append(s)
    return out


# --------------------------------------------------------------------- finalize
def finalize(s: dict) -> dict:
    s["tool_version"] = VERSION
    times = [t for t in (parse_date(t.get("ts")) for t in s["turns"]) if t]
    s["started"] = min(times).isoformat() if times else None
    s["ended"] = max(times).isoformat() if times else None
    replies = [t for t in s["turns"] if t["role"] == "assistant"]
    models = Counter(redact(t["model"]) for t in replies if t.get("model"))
    s["models"] = dict(models)
    s["primary_model"] = models.most_common(1)[0][0] if models else None
    tot = Counter()
    for t in replies:
        tot.update(t["usage"])
    s["usage"] = dict(tot)
    if s["source"] == "opencode":
        costs = [t.get("cost") for t in replies]
        s["cost_recorded"] = round(sum(costs), 6) if costs and None not in costs else None
    s["assistant_turns"] = len(replies)
    s["user_turns"] = sum(1 for t in s["turns"] if t["role"] == "user")
    return s


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".", help="Project root; sessions outside it are skipped unless --all-projects")
    ap.add_argument("--all-projects", action="store_true", help="Every session on this machine, also those of unknown origin")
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
    if not since or not until:
        ap.error("--since and --until need a date such as 2026-12-01")
    if Path(a.outfile).name != a.outfile:
        ap.error("--outfile is a file name; use --out for the folder")
    od = out_dir(repo, a.out)

    st = Stats()
    opencode = {s["session_id"]: s for s in collect_opencode_exports(a.opencode_export, scope, st)} if a.opencode_export else {}
    opencode.update({s["session_id"]: s for s in collect_opencode_db(Path(os.path.expanduser(a.opencode_db)), scope, st)})  # a session can be in both
    sessions = collect_claude(Path(os.path.expanduser(a.claude_dir)), scope, st) + drop_opencode_forks(list(opencode.values()), st)
    kept = [s for s in map(finalize, sessions) if not s["started"] or since <= parse_date(s["started"]) < until]

    path = od / a.outfile
    write_text(path, "".join(json.dumps(s, ensure_ascii=False, default=str) + "\n" for s in kept))
    summary = {"tool_version": VERSION, "sessions": len(kept), "by_source": dict(Counter(s["source"] for s in kept)),
               "by_model": dict(Counter(s["primary_model"] or "?" for s in kept)), "window": [since.isoformat(), until.isoformat()],
               "excluded": dict(st.excluded), "skipped": dict(st.skipped), "replayed_replies": st.replayed,
               "unknown_resumed_cost": sum(1 for s in kept if s.get("cost_note")), "file": str(path)}
    write_json(od / "collect-summary.json", summary)
    print(json.dumps(summary, indent=2))
    if not kept:
        print("[info] no sessions found. Check --claude-dir/--opencode-db, the --repo scope, or pass --all-projects.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
