#!/usr/bin/env python3
"""Audit session history and reasoning for loops, rule friction, contradictions and stale rules.

Usage:
  reasoning_audit.py --repo . [--sessions .harness-audit/sessions.jsonl] [--rules FILE] [--out DIR]

Sessions come from collect_history.py, and rules from the repo itself. Writes <out>/reasoning-findings.json/.md
and <out>/session-scores.json (per-session loop score, used by metrics.py only for the same data).

Note: Claude Code stores thinking blocks empty unless thinking display is enabled, so for Claude
sessions the audit relies on visible text and the tool-call sequence. DeepSeek, Kimi and GLM
sessions in OpenCode keep reasoning text and get the full analysis.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from collect_history import SYNTHETIC  # noqa: E402
from hx_common import (VERSION, all_rules, clip, error_key, finding, findings_markdown, jaccard, keep, load_sessions, out_dir, read_json,  # noqa: E402
                       redact, session_digest, shingles, sort_findings, tokens, write_json, write_text)

CONFLICT_RE = re.compile(
    r"(contradict\w*|conflict\w*|inconsistent|on the other hand the (rules?|instructions?)|"
    r"(but|however),? (the )?(rules?|instructions?|agents\.md|claude\.md|guidelines?) (says?|states?|tells?|require\w*)|"
    r"(another|a different|the other|one) (rule|instruction)s? (says?|states?|requires?|forbids?)|(which|what) (rule|instruction) (should|takes)|both (rules|instructions)|i was told (not )?to|"
    r"contradiz|conflit\w*|mas a regra|porém a instrução|"
    r"矛盾|冲突|但是(规则|指令|说明)|指令要求.*但)", re.I)
STALE_RE = re.compile(
    r"(does not exist|doesn't exist|no such file|not found|cannot find|can't find|was (removed|renamed|deleted)|"
    r"outdated|deprecated|no longer (exists|used)|não existe|não encontr\w+|desatualizad\w+|不存在|找不到|已弃用|过时)", re.I)
HESITATE_RE = re.compile(r"\b(but|however|although|unless|wait|actually|hmm|mas|porém|embora|na verdade)\b|但是|不过|等等|其实", re.I)
PREMATURE_RE = re.compile(r"\b(next,? i('ll| will)|now i('ll| will)|let me (now )?(continue|proceed)|i will now|em seguida vou|agora vou|vou agora)\b|接下来我将|下一步", re.I)
CORRECTION_RE = re.compile(r"^\s*(no[,.! ]|wrong|that's not|stop|don't|revert|undo|não[,.! ]|errado|para[,.! ]|pare\b|desfaz|reverte)", re.I)

READ_TOOLS = {"Read", "read", "view", "cat", "read_file"}
EDIT_TOOLS = {"Edit", "MultiEdit", "edit", "str_replace_editor", "patch", "apply_patch", "Write", "write"}


def _hash(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()[:12]


def _input(tc) -> dict:
    try:
        v = json.loads(tc.get("input") or "{}")
        return v if isinstance(v, dict) else {"raw": v}
    except (ValueError, TypeError):
        return {"raw": tc.get("input")}


def _path_of(inp: dict) -> str | None:
    for k in ("file_path", "filePath", "path", "file"):
        if isinstance(inp.get(k), str):
            return inp[k]
    return None


def _cmd_of(inp: dict) -> str | None:
    for k in ("command", "cmd"):
        if isinstance(inp.get(k), str):
            return re.sub(r"\s+", " ", inp[k]).strip()
    return None


def count_stalled(seen: dict, key: str, edits: int, failure: str | None) -> int:
    """Length of the current run of `key` calls that could not or did not make progress: no edit since
    the previous one, or the same known failure as before. An edit with a new result starts a new run.
    `failure` is None for a call that passed and "" for a failure whose cause is not visible."""
    last_edits, last_failure, n = seen.get(key, (edits, None, 0))
    n = n + 1 if edits == last_edits or (failure and failure == last_failure) else 1
    seen[key] = (edits, failure, n)
    return n


def best_rule(text: str, rules: list[dict], min_score: float = 0.34):
    t = tokens(text)
    best, score = None, 0.0
    for r in rules:
        rt = set(r["tokens"])
        if len(rt) < 2:
            continue
        overlap = len(t & rt) / len(rt)
        if overlap > score:
            best, score = r, overlap
    return (best, score) if score >= min_score else (None, score)


def sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?。！？])\s+|\n+", text or "") if len(s.strip()) > 12]


def audit_session(s: dict, rules: list[dict], findings: list, rule_hits: Counter, rule_friction: Counter):
    sid = s["session_id"]
    model = s.get("primary_model") or "?"
    turns, digest = s["turns"], session_digest(s)
    call_counts: Counter = Counter()
    fail_counts: Counter = Counter()
    seen_calls: dict = {}
    seen_fails: dict = {}
    edits = 0
    reads: Counter = Counter()
    edits_by_file = defaultdict(list)
    results_by_id = {}
    for t in turns:
        for r in t.get("tool_results") or []:
            results_by_id[r.get("tool_use_id")] = r
    loop_turns = 0
    prev_shingles = None
    repeated_reasoning = 0
    truncations = 0
    errors = 0
    corrections = 0
    a_idx = 0
    for idx, t in enumerate(turns):
        if t["role"] == "user" and CORRECTION_RE.search(t.get("text") or ""):
            corrections += 1
        if t["role"] != "assistant":
            continue
        a_idx += 1
        if (t.get("stop_reason") or "") in ("max_tokens", "length"):
            truncations += 1
        if t.get("error"):
            errors += 1
        for tc in t.get("tool_calls") or []:
            inp = _input(tc)
            sig = f"{tc.get('name')}|{_hash(json.dumps(inp, sort_keys=True, default=str))}"
            res = results_by_id.get(tc.get("id"))
            failure, stats = None, (res or {}).get("stats") or {}
            cmd = _cmd_of(inp)
            if res and (res.get("is_error") or (cmd and stats.get("fail_marker"))):  # `gradlew ... | tail` fails with exit code 0
                failure = stats["error_key"] if "error_key" in stats else error_key(redact(res.get("content")))
            stalled = count_stalled(seen_calls, sig, edits, failure)
            call_counts[sig] = max(call_counts[sig], stalled)
            if stalled >= 3:
                loop_turns += 1
            if failure is not None and cmd:
                fail_counts[cmd] = max(fail_counts[cmd], count_stalled(seen_fails, cmd, edits, failure))
            elif res and cmd:
                seen_fails.pop(cmd, None)  # it passed: a later failure is a new problem
            if tc.get("name") in EDIT_TOOLS and res and not res.get("is_error"):
                edits += 1
            p = _path_of(inp)
            if p and tc.get("name") in READ_TOOLS:
                reads[p] += 1
            if p and tc.get("name") in EDIT_TOOLS:
                edits_by_file[p].append((inp.get("old_string") or inp.get("oldString"), inp.get("new_string") or inp.get("newString"), idx))
        text_blob = "\n".join(x for x in (t.get("reasoning"), t.get("text")) if x)
        sh = shingles(text_blob)
        if prev_shingles and sh and jaccard(sh, prev_shingles) > 0.6:
            repeated_reasoning += 1
        prev_shingles = sh or prev_shingles
        for sent in sentences(text_blob):
            r, sc = best_rule(sent, rules)
            if r:
                key = f"{r['file']}:{r['line']}"
                rule_hits[key] += 1
                if HESITATE_RE.search(sent):
                    rule_friction[key] += 1
            if CONFLICT_RE.search(sent):
                findings.append(finding("R06", "high" if r else "medium", "Agent reasoning mentions conflicting instructions",
                                        file=r["file"] if r else "", line=r["line"] if r else 0,
                                        evidence=f"[{model} {sid[:12]} turn {a_idx}] {sent}",
                                        fix="Find the two instructions the agent is weighing; keep one or state the scope of each.",
                                        scope=model, confidence="medium" if r else "low", data={"session": sid, "turn": idx}))
            if STALE_RE.search(sent) and r:
                findings.append(finding("R08", "medium", "Agent hit a stale instruction (missing path, renamed thing)",
                                        file=r["file"], line=r["line"], evidence=f"[{model} {sid[:12]}] {sent}",
                                        fix="Update or delete the rule; confirm against the repo.", scope=model,
                                        data={"session": sid, "turn": idx}))
    # session-level patterns
    for sig, n in call_counts.items():
        if n >= 3:
            findings.append(finding("R01", "medium", "Identical tool call repeated", evidence=f"[{model} {sid[:12]}] {sig.split('|')[0]} x{n}",
                                    fix="Look at what the agent expected to change between calls; usually missing feedback (truncated output, silent failure) or a rule that sends it back.",
                                    scope=model, data={"session": sid, "count": n}))
    for cmd, n in fail_counts.items():
        if n >= 2:
            findings.append(finding("R02", "high" if n >= 3 else "medium", "Same failing command retried", evidence=f"[{model} {sid[:12]}] x{n}: {clip(cmd, 120)}",
                                    fix="If the command is from an instruction file, fix it there; else give the agent a working canonical command or a filtered error output.",
                                    scope=model, data={"session": sid, "count": n, "command": clip(cmd, 200)}))
    for p, n in reads.items():
        if n >= 4:
            findings.append(finding("R04", "low", "Same file read many times", evidence=f"[{model} {sid[:12]}] {p} x{n}",
                                    fix="Often a sign the file is too large or the agent lost context after compaction; consider a module AGENTS.md or splitting the file.",
                                    scope=model, data={"session": sid, "path": p, "count": n}))
    for p, eds in edits_by_file.items():
        for i in range(len(eds)):
            for j in range(i + 1, len(eds)):
                if eds[i][1] and eds[j][0] and eds[i][1] == eds[j][0] and eds[j][1] == eds[i][0]:
                    findings.append(finding("R03", "high", "Edit reverted by a later edit (oscillation)", evidence=f"[{model} {sid[:12]}] {p}",
                                            fix="Two goals pull in opposite directions: usually a lint/test rule vs an instruction, or two rules. Read the reasoning around both edits.",
                                            scope=model, data={"session": sid, "path": p}))
                    break
    if repeated_reasoning >= 3:
        findings.append(finding("R05", "medium", "Reasoning repeats itself across turns", evidence=f"[{model} {sid[:12]}] {repeated_reasoning} near-duplicate turns",
                                fix="The agent is circling. Check for missing tool feedback, contradictory rules, or a task without completion criteria.",
                                scope=model, data={"session": sid}))
    last = next((t for t in reversed(turns) if t["role"] == "assistant"), None)
    if last and not last.get("tool_calls") and PREMATURE_RE.search(last.get("text") or "") and s.get("assistant_turns", 0) > 3:
        findings.append(finding("R10", "medium", "Session ended announcing a next step instead of doing it", evidence=f"[{model} {sid[:12]}] {clip(last.get('text'), 160)}",
                                fix="Keep open items in a checklist file and state the completion condition up front; Claude 5.5 docs also suggest an automatic continuation.",
                                scope=model, data={"session": sid}))
    if truncations:
        findings.append(finding("R11", "high", "Turns truncated by the output limit", evidence=f"[{model} {sid[:12]}] {truncations} truncated turns",
                                fix="Raise max output (thinking counts toward it) or lower effort. OpenCode does not re-prompt after a cut-off.",
                                scope=model, data={"session": sid, "count": truncations}))
    mism = {(t.get("requested_model"), t.get("model")) for t in turns if t["role"] == "assistant" and t.get("requested_model") and t.get("model")
            and t["requested_model"].split("[")[0] not in t["model"] and t["model"] not in t["requested_model"]}
    if mism:
        findings.append(finding("R12", "high", "Responses came from a different model than requested", evidence=f"[{sid[:12]}] {sorted(mism)[:3]}",
                                fix="Check gateway fallbacks and alias mapping; quality regressions often come from silent model substitution.",
                                scope="gateway", data={"session": sid}))
    for t in turns:
        if t.get("error") and re.search(r"reasoning_content|thinking", str(t["error"]), re.I):
            findings.append(finding("R13", "high", "Reasoning passthrough error (reasoning_content/thinking)", evidence=f"[{model} {sid[:12]}] {clip(t['error'], 160)}",
                                    fix="Client or gateway drops reasoning between turns. Configure `interleaved` in OpenCode and make the gateway forward the field unmodified.",
                                    scope=model, data={"session": sid}))
            break
    score = loop_turns + 2 * sum(1 for n in fail_counts.values() if n >= 2) + repeated_reasoning
    replies = [t for t in turns if t["role"] == "assistant"]
    if not truncations and any(not t.get("stop_reason") and t.get("model") != SYNTHETIC for t in replies):
        truncations = None  # nothing says why a reply ended: unknown, not zero
    return {"session_id": sid, "model": model, "source": s.get("source"), "inputs": digest, "loop_score": score, "truncations": truncations,
            "errors": errors, "user_corrections": corrections, "assistant_turns": s.get("assistant_turns", 0),
            # Scores are comparable only when this version both collected and scored the session.
            "tool_version": VERSION if s.get("tool_version") == VERSION else "mixed"}


def dedupe(items: list[dict]) -> list[dict]:
    seen, out = {}, []
    for f in items:
        # R06/R08 fire once per sentence, so collapse them per session; the rest are already one per pattern.
        per_session = f["id"] in ("R06", "R08") and f["data"].get("session")
        k = (f["id"], f["file"], f["line"], per_session or f["evidence"])
        if k in seen:
            seen[k]["data"]["occurrences"] = seen[k]["data"].get("occurrences", 1) + 1
            continue
        seen[k] = f
        out.append(f)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--sessions")
    ap.add_argument("--rules")
    ap.add_argument("--min-sessions-for-coverage", type=int, default=20)
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    repo = Path(a.repo).resolve()
    od = out_dir(repo, a.out)
    keep(a.sessions, a.rules)
    sessions = load_sessions(Path(a.sessions)) if a.sessions else load_sessions(od / "sessions.jsonl", repo)
    rules = read_json(Path(a.rules), []) if a.rules else all_rules(repo)  # never a rules.json left in the folder: it may be old, or another repo's

    findings, scores = [], []
    rule_hits, rule_friction = Counter(), Counter()
    for s in sessions:
        scores.append(audit_session(s, rules, findings, rule_hits, rule_friction))

    for key, n in rule_friction.items():
        total = rule_hits[key]
        if n >= 3 and n / max(total, 1) >= 0.4:
            f, l = key.rsplit(":", 1)
            r = next((x for x in rules if x["file"] == f and str(x["line"]) == l), None)
            findings.append(finding("R07", "medium", "Rule often appears next to hesitation in reasoning", file=f, line=int(l),
                                    evidence=f"{n}/{total} mentions hesitant: {clip(r['text'] if r else '', 140)}",
                                    fix="The rule may be ambiguous, too broad, or clash with another rule or tool behavior. Rewrite with its scope and reason.",
                                    confidence="low", data={"hits": total, "friction": n}))
    if len(sessions) >= a.min_sessions_for_coverage:
        for r in rules:
            key = f"{r['file']}:{r['line']}"
            if rule_hits[key] == 0 and len(r["tokens"]) >= 3:
                findings.append(finding("R09", "info", "Rule never surfaced in reasoning or replies", file=r["file"], line=r["line"],
                                        evidence=clip(r["text"], 140),
                                        fix="Candidate for removal or move to a skill if it is not a hard boundary. Low confidence: rules can work silently.",
                                        confidence="low", data={"sessions": len(sessions)}))
    items = sort_findings(dedupe(findings))
    write_json(od / "reasoning-findings.json", {"sessions": len(sessions), "findings": items,
                                                "rule_hits": dict(rule_hits), "rule_friction": dict(rule_friction)})
    write_json(od / "session-scores.json", scores)
    write_text(od / "reasoning-findings.md", findings_markdown("Reasoning and history audit", items))
    by_id = Counter(f["id"] for f in items)
    with_reasoning = sum(1 for s in sessions if any(t.get("reasoning") for t in s["turns"]))
    print(json.dumps({"sessions": len(sessions), "sessions_with_reasoning_text": with_reasoning,
                      "findings": len(items), "by_id": by_id, "out": str(od)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
