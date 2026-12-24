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
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hx_common import (VERSION, as_dict, as_list, keep, known, out_dir, output_stats, owner, parse_date, read_jsonl, read_text, redact,  # noqa: E402
                       redact_all, write_json, write_text)

TEXT_LIMIT = 4000
VALUE_LIMIT = 600  # one value of a tool input
COMMAND_LIMIT = 4000
INPUT_LIMIT = 12000  # one whole tool input
UNIQUE_ID_RE = re.compile(r"(msg|toolu)_[0-9A-Za-z]{20,}")
USAGE_KEYS = ("input", "output", "reasoning", "cache_read", "cache_write")
FIRST_KEYS = ("command", "cmd", "file_path", "filePath", "path", "file", "old_string", "new_string", "oldString", "newString")


class Stats:
    """What was left out, for the summary and the report."""

    def __init__(self):
        self.skipped, self.excluded, self.replayed = Counter(), Counter(), 0
        self.lost_subagents: Counter = Counter()  # parent session id -> subagent sessions that were left out


def _str(v) -> str | None:
    return v if isinstance(v, str) and v else None


def _name(v) -> str | None:
    """A short field such as a model or tool name. It is stored like any other text, so it is redacted too."""
    return _clip(v, 200) if _str(v) else None


def _time(v):
    return v if parse_date(v) else None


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


def _usage(*values) -> dict:
    """Token counts in the order of USAGE_KEYS. A count that is missing or odd is left out: it is unknown, not zero."""
    return {k: int(v) for k, v in zip(USAGE_KEYS, values) if known(v) is not None}


def _result(call_id, full: str, is_error: bool, seconds) -> dict:
    full = redact(full)
    return {"tool_use_id": call_id, "is_error": is_error, "content": _clip_ends(full), "stats": output_stats(full),
            "duration_s": round(seconds, 1) if seconds is not None else None}


def in_scope(project, repo: Path | None, st: Stats, parent=None) -> bool:
    """The same rule for every history source. Sessions of unknown origin are left out."""
    who = owner(_str(project), repo) if repo else "ok"
    if who != "ok":
        st.excluded[who] += 1
        st.lost_subagents[_str(parent)] += 1
    return who == "ok"


# ------------------------------------------------------------------ Claude Code
def _claude_tool_result_text(block: dict) -> str:
    c = block.get("content")
    if isinstance(c, list):
        return " ".join(x["text"] for x in c if isinstance(x, dict) and isinstance(x.get("text"), str))
    return c if isinstance(c, str) else ""


def parse_claude_file(path: Path, st: Stats) -> dict | None:
    """One file as a session. Besides turns, `turns` holds markers for recorded cost totals and for damage, at their
    place in the file: a total covers only what comes before it."""
    sess = {"source": "claude-code", "session_id": path.stem, "file": str(path), "project": None, "projects": [], "parent_id": None,
            "harness_version": None, "turns": [], "cost_recorded": None, "is_subagent_file": "subagents" in path.parts}
    turns, replies, call_ts, skipped, seen = sess["turns"], {}, {}, Counter(), 0
    for d in read_jsonl(path, skipped):
        if skipped["unreadable"] > seen:
            seen = skipped["unreadable"]
            turns.append({"role": "damage"})
        try:
            if _str(d.get("cwd")) and d["cwd"] not in sess["projects"]:
                sess["projects"].append(d["cwd"])  # a session can move on to another folder
                sess["project"] = sess["projects"][0]
            sess["harness_version"] = sess["harness_version"] or _name(d.get("version"))
            if _str(d.get("sessionId")):
                sess["session_id"] = f"{d['sessionId']}:{path.stem}" if sess["is_subagent_file"] else d["sessionId"]
                sess["parent_id"] = d["sessionId"] if sess["is_subagent_file"] else None
            kind = d.get("type")
            good = True
            if kind == "cost-state":
                good = known(d.get("totalCostUSD")) is not None
                turns.append({"role": "cost", "total": float(d["totalCostUSD"]), "ts": d.get("timestamp")} if good else {"role": "damage"})
            elif kind == "assistant":
                good = _claude_reply(d, turns, replies, call_ts, skipped)
                if not good:
                    turns.append({"role": "damage"})
            elif kind == "user":
                good = _claude_user(d, turns, call_ts, skipped)
            skipped["records"] += not good
        except Exception as e:  # one odd record must not cost the rest of the history
            skipped["records"] += 1
            turns.append({"role": "damage"})
            print(f"[warn] {path.name}: skipped a record ({type(e).__name__})", file=sys.stderr)
    if skipped["unreadable"] > seen:
        turns.append({"role": "damage"})
    st.skipped.update({k: n for k, n in skipped.items() if k != "unreadable"})
    return sess if any(t["role"] not in MARKERS for t in turns) else None


MARKERS = ("cost", "damage")


def _blocks(content, skipped: Counter) -> list[dict] | None:
    """Content blocks of a message; None when the message cannot be used at all."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return None
    blocks = [b for b in content if isinstance(b, dict)]
    skipped["parts"] += len(content) - len(blocks)
    return blocks if blocks or not content else None


def _claude_reply(d: dict, turns: list, replies: dict, call_ts: dict, skipped: Counter) -> bool:
    """One streamed piece of a reply. Pieces share the message id; the last one carries the final usage.
    Returns False, and changes nothing, when the record is not usable."""
    m = as_dict(d.get("message"))
    blocks = _blocks(m.get("content", []), skipped) if m else None
    if blocks is None:
        return False
    u = as_dict(m.get("usage"))
    usage = _usage(u.get("input_tokens"), u.get("output_tokens"), as_dict(u.get("output_tokens_details")).get("thinking_tokens"),
                   u.get("cache_read_input_tokens"), u.get("cache_creation_input_tokens"))
    texts, thoughts, calls, error = [], [], [], "api_error" if d.get("isApiErrorMessage") else None
    for b in blocks:
        bt = b.get("type")
        if bt == "text" and _str(b.get("text")):
            texts.append(b["text"])
            if b["text"].startswith("API Error"):
                error = _clip(b["text"], 200)
        elif bt == "thinking" and _str(b.get("thinking")):
            thoughts.append(b["thinking"])
        elif bt == "tool_use":
            calls.append({"id": _str(b.get("id")), "name": _name(b.get("name")) or "", "input": _tool_input(b.get("input"))})
    key = (_str(m.get("id")) or _str(d.get("requestId")) or _str(d.get("uuid")) or len(turns), _str(d.get("requestId")))
    a = replies.get(key)
    if a and not key[1] and not UNIQUE_ID_RE.fullmatch(str(key[0])):  # a gateway may give every reply the same id
        between = {t["role"] for t in turns[a["_at"]:]}
        if "user" in between or ("tool" in between and a["stop_reason"]):
            a = None  # another request
        elif "tool" in between:
            turns.append({"role": "damage"})  # one reply or two: the usage is unknown
    if a is None:
        a = replies[key] = {"role": "assistant", "ts": _time(d.get("timestamp")), "model": _name(m.get("model")), "requested_model": _name(d.get("requestedModel")), "effort": _name(d.get("effort")),
                            "is_sidechain": bool(d.get("isSidechain")), "text": "", "reasoning": "", "tool_calls": [], "stop_reason": None, "error": None, "usage": {},
                            "_id": key, "_uuids": set(), "_text": [], "_reasoning": []}
        turns.append(a)
    if _str(d.get("uuid")):
        a["_uuids"].add(d["uuid"])
    if usage and usage.get("output", 0) >= a["usage"].get("output", 0):
        a["usage"] = usage
    a["stop_reason"] = _name(m.get("stop_reason")) or a["stop_reason"]
    a["error"] = error if error != "api_error" else a["error"] or error
    a["_text"] += texts
    a["_reasoning"] += thoughts
    a["tool_calls"] += calls
    a["_at"] = len(turns)
    call_ts.update({c["id"]: parse_date(d.get("timestamp")) for c in calls})
    return True


def _claude_user(d: dict, turns: list, call_ts: dict, skipped: Counter) -> bool:
    blocks = _blocks(as_dict(d.get("message")).get("content"), skipped)
    if blocks is None:
        return False
    turn = {"role": "user", "ts": _time(d.get("timestamp")), "is_sidechain": bool(d.get("isSidechain")), "text": "", "tool_results": [],
            "_id": None, "_uuids": {d["uuid"]} if _str(d.get("uuid")) else set()}
    for b in blocks:
        if b.get("type") == "tool_result":
            cid = _str(b.get("tool_use_id"))
            start, end = call_ts.get(cid), parse_date(d.get("timestamp"))
            turn["tool_results"].append(_result(cid, _claude_tool_result_text(b), bool(b.get("is_error")), (end - start).total_seconds() if start and end else None))
    turn["text"] = _clip("".join(b["text"] for b in blocks if b.get("type") == "text" and _str(b.get("text"))), TEXT_LIMIT)
    turn["role"] = "tool" if turn["tool_results"] and not turn["text"] else "user"
    turns.append(turn)
    return True


# ---------------------------------------------------- copies of the same message
def _unique_ids(t: dict) -> set:
    """Ids that no other message has: record uuids, and Anthropic's message and call ids. Gateways may reuse theirs."""
    ids = [*(t["_id"] or ())[:1], *(r["tool_use_id"] for r in t.get("tool_results", []))]
    return t["_uuids"] | {i for i in ids if isinstance(i, str) and UNIQUE_ID_RE.fullmatch(i)}


def _content(t: dict) -> str:
    return json.dumps([t["role"], t["_id"], t["ts"], t["text"], t.get("_text"), t.get("tool_calls"), t.get("tool_results"), t.get("model"), t.get("usage")], default=str)


def _same(t: dict, u: dict) -> bool:
    """Is it one message? Different record uuids say no, even when time and text are equal."""
    if _unique_ids(t) & _unique_ids(u):
        return True
    return not (t["_uuids"] and u["_uuids"]) and t["ts"] is not None and _content(t) == _content(u)


def _turns(s: dict) -> list[dict]:
    return [t for t in s["turns"] if t["role"] not in MARKERS]


def _span(s: dict) -> tuple:
    times = [t for t in (parse_date(x["ts"]) for x in _turns(s)) if t]
    return (min(times).timestamp(), max(times).timestamp()) if times else (0, 0)


def merge_files(sessions: list[dict], st: Stats) -> list[dict]:
    """One session can have several files, for example after a move to another folder. Each message counts once.
    A recorded total is used only when one file holds the whole session: totals of parts cannot be combined."""
    groups: dict = {}
    for s in sorted(sessions, key=lambda s: (*_span(s), s["file"])):
        groups.setdefault(s["session_id"], []).append(s)
    for group in groups.values():
        first = group[0]
        first["projects"] = list(dict.fromkeys(p for s in group for p in s["projects"] or [None]))  # None: nobody knows where a part comes from
        if len(group) == 1:
            continue
        merged, by_id, by_content, holds = [], {}, {}, []
        for s in group:
            holds.append(set())
            for t in _turns(s):
                ids, text = _unique_ids(t), _content(t)
                old = next((by_id[i] for i in ids if i in by_id), None) or next((u for u in by_content.get(text, ()) if _same(t, u)), None)
                if old is None:
                    merged.append(t)
                    by_content.setdefault(text, []).append(t)
                elif t["role"] == "assistant":
                    st.replayed += 1
                    old["usage"] = t["usage"] = max(old["usage"], t["usage"], key=lambda u: u.get("output", 0))  # one file may stop in the middle of the reply
                by_id.update(dict.fromkeys(ids, old or t))
                holds[-1].add(id(old or t))
        whole = next((s for s, held in zip(group, holds) if len(held) == len(merged)), None)
        damage = [t for s in group if s is not whole for t in s["turns"] if t["role"] == "damage"]
        if whole:
            first["turns"] = whole["turns"] + damage
        else:
            if all(t["ts"] is not None for t in merged):
                merged.sort(key=lambda t: parse_date(t["ts"]))
            first["turns"] = merged + damage
            first["cost_note"] = "the session is spread over several files, so its recorded total is not used"
    return [g[0] for g in groups.values()]


def drop_replays(sessions: list[dict], st: Stats) -> list[dict]:
    """A resumed or forked session starts with a copy of the earlier one. Count each message once, in the session
    that started first. Copies are found by unique ids; without one, only a full copy of an earlier session counts.
    The recorded total of a session with copies may include the earlier spend, so it is not used."""
    seen: set = set()
    earlier: dict = {}  # first message -> the sessions that start with it
    out = []
    for s in sorted(sessions, key=lambda s: (*_span(s), s["is_subagent_file"], s["file"])):
        dated = [t for t in _turns(s) if t["ts"] is not None]
        start = _content(dated[0]) if dated else None
        copy = max((len(e) for e in earlier.get(start, []) if len(e) <= len(dated) and all(map(_same, e, dated))), default=0)
        if dated:
            earlier.setdefault(start, []).append(dated)
        copies = {id(t) for t in dated[:copy]} | {id(t) for t in _turns(s) if _unique_ids(t) & seen}
        for t in _turns(s):
            seen |= _unique_ids(t)
        if copies:
            st.replayed += sum(1 for t in s["turns"] if id(t) in copies and t["role"] == "assistant")
            s["turns"] = [t for t in s["turns"] if id(t) not in copies and t["role"] != "cost"]
            s["cost_note"] = "the recorded total may include the earlier session, so it is not used"
        if _turns(s):
            out.append(s)
    return out


def settle(s: dict) -> dict:
    """Replace the markers by what they say: the recorded total, if it covers every reply, and the damage."""
    total = at = last = None
    for t in s["turns"]:
        if t["role"] == "cost":
            total, at = t["total"], parse_date(t["ts"]) or last
        elif t["role"] == "damage" or (t["role"] == "assistant" and t["model"] != SYNTHETIC):
            total = None
        if t["role"] not in MARKERS and parse_date(t["ts"]):
            last = max(filter(None, (last, parse_date(t["ts"]))))
    s["cost_recorded"], s["_cost_at"] = total, at
    s["damaged"] = sum(1 for t in s["turns"] if t["role"] == "damage")
    s["turns"] = _turns(s)
    return s


def check_totals(sessions: list[dict]) -> None:
    """A recorded total includes the subagents that had finished. It is not used when one replied after it, or may have."""
    by_id = {s["session_id"]: s for s in sessions}
    for s in sessions:
        parent = by_id.get(s["parent_id"])
        if not parent or parent["cost_recorded"] is None:
            continue
        times = [parse_date(t["ts"]) for t in s["turns"] if t["role"] == "assistant" and t["model"] != SYNTHETIC]
        if s["damaged"] or not parent["_cost_at"] or None in times or max(times, default=parent["_cost_at"]) > parent["_cost_at"]:
            parent["cost_recorded"], parent["cost_note"] = None, "a subagent may have replied after the recorded total"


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


def collect_claude(base: Path, repo: Path | None, st: Stats) -> list[dict]:
    out, elsewhere = [], set()
    for f in sorted(base.rglob("*.jsonl")) if base.is_dir() else []:
        s = parse_claude_file(f, st)
        if s and in_scope(s["project"], repo, st, s["parent_id"]):
            out.append(s)
        if s and repo and any(owner(p, repo) != "ok" for p in s["projects"] or [None]):
            elsewhere.add(s["session_id"])
    mixed = elsewhere & {s["session_id"] for s in out}  # one session, several projects
    if mixed:
        st.excluded["mixed_projects"] = len(mixed)
        st.lost_subagents.update(_str(s["parent_id"]) for s in out if s["session_id"] in mixed)
        out = [s for s in out if not mixed & {s["session_id"], s["parent_id"]}]
    out = [settle(s) for s in drop_replays(merge_files(out, st), st)]
    check_totals(out)
    for s in out:
        s.pop("_cost_at")
        for t in s["turns"]:
            if t["role"] == "assistant":
                t["text"], t["reasoning"] = _clip("".join(t["_text"]), TEXT_LIMIT), _clip("".join(t["_reasoning"]), TEXT_LIMIT)
            for k in ("_id", "_uuids", "_text", "_reasoning", "_at"):
                t.pop(k, None)
    return out


# --------------------------------------------------------------------- OpenCode
def _oc_message_to_turn(info: dict, parts: list) -> list[dict]:
    parts = [p for p in as_list(parts) if isinstance(p, dict)]
    ts = _time(as_dict(info.get("time")).get("created"))

    def text(kind: str) -> str:
        return _clip("".join(p["text"] for p in parts if p.get("type") == kind and _str(p.get("text"))), TEXT_LIMIT)
    if info.get("role") == "user":
        return [{"role": "user", "ts": ts, "is_sidechain": False, "text": text("text"), "tool_results": []}]
    tok = as_dict(info.get("tokens"))
    cache = as_dict(tok.get("cache"))
    model = _name(info.get("modelID")) or _name(info.get("model"))
    a = {"role": "assistant", "ts": ts, "model": model, "requested_model": _name(info.get("modelID")), "provider": _name(info.get("providerID")),
         "effort": _name(info.get("variant")) or _name(info.get("reasoningEffort")), "agent": _name(info.get("agent")) or _name(info.get("mode")),
         "is_sidechain": False, "text": text("text"), "reasoning": text("reasoning"), "tool_calls": [], "stop_reason": _name(info.get("finish")), "error": None,
         "usage": _usage(tok.get("input"), tok.get("output"), tok.get("reasoning"), cache.get("read"), cache.get("write")),
         "cost": known(info.get("cost"))}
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
        a["tool_calls"].append({"id": cid, "name": _name(p.get("tool")) or "", "input": _tool_input(st.get("input"))})
        if st.get("status") in ("completed", "error"):
            full = st.get("output") or st.get("error") or ""
            tm = as_dict(st.get("time"))
            timed = all(known(tm.get(k)) for k in ("start", "end"))
            # A shell command that fails is stored as "completed", with its exit code in the metadata.
            failed = st["status"] == "error" or bool(as_dict(st.get("metadata")).get("exit"))
            results.append(_result(cid, full if isinstance(full, str) else json.dumps(redact_all(full), default=str), failed, (tm["end"] - tm["start"]) / 1000 if timed else None))
    return [a, {"role": "tool", "ts": ts, "is_sidechain": False, "text": "", "tool_results": results}] if results else [a]


def _new_oc_session(sid: str, directory, parent, version) -> dict:
    return {"source": "opencode", "session_id": sid, "project": directory, "parent_id": _str(parent), "harness_version": _name(version),
            "turns": [], "cost_recorded": None, "damaged": 0, "is_subagent_file": bool(_str(parent))}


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
        s["damaged"] += 1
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
        parent = r.get("parent_id") or data.get("parentID")
        if in_scope(directory, repo, st, parent):
            sessions[r["id"]] = _new_oc_session(str(r["id"]), directory, parent, r.get("version") or data.get("version"))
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
            else:
                sessions[r["session_id"]]["damaged"] += 1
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
        if not in_scope(info.get("directory"), repo, st, info.get("parentID")):
            continue
        s = _new_oc_session(_str(info.get("id")) or Path(f).stem, _str(info.get("directory")), info.get("parentID"), info.get("version"))
        for m in as_list(d.get("messages")):
            if isinstance(m, dict) and isinstance(m.get("info"), dict):
                _add_message(s, m["info"], m.get("parts"), st)
            else:
                st.skipped["records"] += 1
                s["damaged"] += 1
        if s["turns"]:
            out.append(s)
    return out


# --------------------------------------------------------------------- finalize
SYNTHETIC = "<synthetic>"  # Claude Code's own messages, such as an API error; nobody bills them


def finalize(s: dict, st: Stats, repo: Path) -> dict:
    """Totals of a session. A total is None when a part of it is unknown: a partial sum would look like a saving."""
    s["tool_version"], s["collected_for"] = VERSION, str(repo)
    times = [t for t in (parse_date(t.get("ts")) for t in s["turns"]) if t]
    s["started"] = min(times).isoformat() if times else None
    s["ended"] = max(times).isoformat() if times else None
    replies = [t for t in s["turns"] if t["role"] == "assistant"]
    models = Counter(t["model"] for t in replies if t.get("model"))
    s["models"] = dict(models)
    s["primary_model"] = models.most_common(1)[0][0] if models else None
    billed = [t for t in replies if t.get("model") != SYNTHETIC]
    for t in billed:
        if t["usage"] and not any(t["usage"].values()) and (t["text"] or t["reasoning"] or t["tool_calls"]):
            t["usage"] = {}  # an answer without tokens: the gateway did not count them
        if t.get("cost") == 0 and (any(t["usage"].values()) or not t["usage"]):
            t["cost"] = None  # OpenCode writes 0 for a model without a price
    s["usage"] = {k: sum(t["usage"][k] for t in billed) if not s["damaged"] and all(k in t["usage"] for t in billed) else None for k in USAGE_KEYS}
    if s["source"] == "opencode":
        costs = [t.get("cost") for t in billed]
        s["cost_recorded"] = round(sum(costs), 6) if costs and None not in costs and not s["damaged"] else None
    elif s["cost_recorded"] == 0 and any(any(t["usage"].values()) or not t["usage"] for t in billed):
        s["cost_recorded"] = None
    s["subagents_left_out"] = st.lost_subagents[s["session_id"]]
    s["assistant_turns"] = len(replies)
    s["user_turns"] = sum(1 for t in s["turns"] if t["role"] == "user")
    return s


def starts(sessions: list[dict]):
    """When the task of a session started. Subagents belong to the task of their parent: a window that cuts between
    the two would lose their cost."""
    by_id = {s["session_id"]: s for s in sessions}

    def start(s: dict):
        seen = {s["session_id"]}
        while s.get("parent_id") in by_id and s["parent_id"] not in seen:
            seen.add(s["parent_id"])
            s = by_id[s["parent_id"]]
        return parse_date(s["started"])
    return start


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
    od = out_dir(repo, a.out, a.outfile)
    path = od / a.outfile
    keep(os.path.expanduser(a.opencode_db), *(glob.glob(os.path.expanduser(a.opencode_export)) if a.opencode_export else ()))
    if path.exists() and path.stat().st_size and not {"session_id", "turns"} <= next(read_jsonl(path), {}).keys():
        raise SystemExit(f"{path} is not a history that this tool collected, so it is not replaced. Move it, or choose another name or folder.")

    st = Stats()
    opencode = {s["session_id"]: s for s in collect_opencode_exports(a.opencode_export, scope, st)} if a.opencode_export else {}
    opencode.update({s["session_id"]: s for s in collect_opencode_db(Path(os.path.expanduser(a.opencode_db)), scope, st)})  # a session can be in both
    sessions = collect_claude(Path(os.path.expanduser(a.claude_dir)), scope, st) + drop_opencode_forks(list(opencode.values()), st)
    sessions = [finalize(s, st, repo) for s in sessions]
    start = starts(sessions)
    kept = [s for s in sessions if not start(s) or since <= start(s) < until]

    write_text(path, "".join(json.dumps(s, ensure_ascii=False, default=str) + "\n" for s in kept))
    summary = {"tool_version": VERSION, "sessions": len(kept), "by_source": dict(Counter(s["source"] for s in kept)),
               "by_model": dict(Counter(s["primary_model"] or "?" for s in kept)), "window": [since.isoformat(), until.isoformat()],
               "excluded": dict(st.excluded), "skipped": dict(st.skipped), "replayed_replies": st.replayed,
               "recorded_cost_not_used": sum(1 for s in kept if s.get("cost_note")), "without_date": sum(1 for s in kept if not s["started"]), "file": str(path)}
    write_json(od / "collect-summary.json", summary)
    print(json.dumps(summary, indent=2))
    if not kept:
        print("[info] no sessions found. Check --claude-dir/--opencode-db, the --repo scope, or pass --all-projects.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
