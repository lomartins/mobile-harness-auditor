#!/usr/bin/env python3
"""Static audit of a repository's agent harness (instruction files, skills, subagents, configs).

Usage:
  static_audit.py --repo . [--include-user] [--models claude,deepseek,kimi,glm] [--out DIR]

Writes <out>/static-findings.json, <out>/static-findings.md and <out>/rules.json.
Findings are candidates: a human or the agent running the skill decides what to change.
Check IDs are documented in references/rule-catalog.md.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hx_common import (SECRET_RE, SKIP_DIRS, all_rules, clip, est_tokens, finding, findings_markdown, instruction_files,  # noqa: E402
                       jaccard, load_profiles, model_family, read_jsonc, read_text, sort_findings, walk_repo, write_json)

ROOT_MAX_LINES = 300
ROOT_MAX_TOKENS = 4000
NESTED_MAX_TOKENS = 2500

BOOSTER_RE = re.compile(r"\b(MUST|NEVER|ALWAYS|IMPORTANT|CRITICAL|MANDATORY|REQUIRED)\b|!{2,}")
RITUAL_RE = re.compile(r"(double[- ]check|triple[- ]check|verify your (own )?work|re-?check (everything|your)|"
                       r"review your (own )?(work|changes) (again|carefully)|make sure (that )?you (have )?(checked|verified)|"
                       r"revise seu trabalho|confira (novamente|duas vezes))", re.I)
STEP_RE = re.compile(r"(think step[- ]by[- ]step|reason (very )?carefully|take a deep breath|pense passo a passo|一步一步)", re.I)
DELEGATE_RE = re.compile(r"\b(always|must|mandatory|required to|sempre|obrigat\w+)\b.{0,40}\b(delegate|spawn|use|hand off|send)\b.{0,30}\b(sub-?agents?|task tool|agents?)\b", re.I)
REVIEW_EACH_RE = re.compile(r"(after (each|every) (tool call|step|edit|change)).{0,60}(review|check|verify|validate)|"
                            r"(review|check|verify|validate).{0,40}(after|on) (each|every) (tool call|step|edit)", re.I)
VOLATILE_RE = re.compile(r"(?i:\b(20\d\d-\d\d-\d\d|today|this week|current sprint|sprint \d+|hoje|esta semana)\b)|\b[A-Z]{2,10}-\d{2,6}\b")
DIALOGUE_RE = re.compile(r"^\s*(User|Human|Assistant|AI|Usuário)\s*:", re.M)
PATH_RE = re.compile(r"`([^`\s]+)`")
CMD_RE = re.compile(r"\b(?:npm run|pnpm(?: run)?|yarn(?: run)?)\s+([a-zA-Z0-9:_\-]+)|\bmake\s+([a-zA-Z0-9_\-]+)|\./gradlew\s+(:[a-zA-Z0-9_\-:]+):[a-zA-Z0-9]+")
ANTHROPIC_HOSTS = ("api.anthropic.com",)

MOBILE_MARKERS = ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "Podfile", "Package.swift", "project.pbxproj", "pubspec.yaml")
MOBILE_FORBIDDEN_HINTS = ("build/", "generated", "DerivedData", "Pods", ".gradle", "xcuserdata")


class Ctx:
    def __init__(self, repo: Path, include_user: bool, models: set[str] | None):
        self.repo = repo
        self.profiles = load_profiles()
        self.findings: list[dict] = []
        self.models_seen: dict[str, set[str]] = defaultdict(set)  # family -> ids
        self.include_user = include_user
        self.forced_models = models

    def add(self, *a, **k):
        self.findings.append(finding(*a, **k))

    def rel(self, p: Path) -> str:
        try:
            return str(p.relative_to(self.repo))
        except ValueError:
            return str(p).replace(str(Path.home()), "~")

    def note_model(self, mid: str | None):
        fam = model_family(mid, self.profiles) if isinstance(mid, str) else None
        if fam:
            self.models_seen[fam].add(mid)
        return fam

    def families(self) -> set[str]:
        return self.forced_models or set(self.models_seen)


# ----------------------------------------------------------- instruction files
def check_instruction_files(c: Ctx):
    files = instruction_files(c.repo)
    if not files:
        c.add("U08", "high", "No agent instruction file", fix="Add a short root AGENTS.md (map, canonical commands, boundaries) and symlink CLAUDE.md to it.",
              kind="eval-required", confidence="high")
        return
    for f in files:
        text = read_text(f)
        lines = text.splitlines()
        is_root = f.parent == c.repo
        tok = est_tokens(text)
        rel = c.rel(f)
        if is_root and (len(lines) > ROOT_MAX_LINES or tok > ROOT_MAX_TOKENS):
            c.add("U01", "medium", "Root instruction file is large", file=rel,
                  evidence=f"{len(lines)} lines, ~{tok} tokens loaded on every turn",
                  fix="Keep the root file a map (<~300 lines); move module detail to nested AGENTS.md and task runbooks to skills.",
                  data={"tokens": tok, "lines": len(lines)})
        elif not is_root and tok > NESTED_MAX_TOKENS:
            c.add("U01", "low", "Nested instruction file is large", file=rel, evidence=f"~{tok} tokens",
                  fix="Split runbooks into skills; keep the nested file to what the module owns, its commands and traps.", data={"tokens": tok})
        boosters = [(i, l) for i, l in enumerate(lines, 1) if BOOSTER_RE.search(l)]
        if len(boosters) >= 5 or (lines and len(boosters) / len(lines) > 0.05):
            c.add("U02", "medium", "Booster words (MUST/NEVER/IMPORTANT/CRITICAL)", file=rel, line=boosters[0][0],
                  evidence=f"{len(boosters)} lines with emphasis, e.g. {boosters[0][1].strip()}",
                  fix="State the rule and the reason in plain words; keep emphasis only for real hard limits (security, data loss).",
                  scope="claude (measured); others: test", data={"count": len(boosters)})
        for i, l in enumerate(lines, 1):
            if RITUAL_RE.search(l):
                c.add("U03", "medium", "Generic verification ritual", file=rel, line=i, evidence=l,
                      fix="Replace with concrete completion criteria and the exact command that proves them (e.g. `scripts/android-check.sh :feature:cart`). Claude 5.x verifies on its own; weaker models need the command, not the exhortation.",
                      scope="claude: remove; deepseek/glm/kimi: make concrete")
            if STEP_RE.search(l):
                c.add("U04", "low", "'Think step by step' style instruction", file=rel, line=i, evidence=l,
                      fix="Remove; all four model families reason natively. Control depth with the effort setting instead.", kind="safe-fix", confidence="high")
            if DELEGATE_RE.search(l):
                c.add("U05", "medium", "Mandatory delegation to subagents", file=rel, line=i, evidence=l,
                      fix="Say when delegation is worthwhile (parallel work, large read-only searches) and let the model decide.", scope="all")
            if REVIEW_EACH_RE.search(l):
                c.add("U06", "high", "Review/verification after every step", file=rel, line=i, evidence=l,
                      fix="Use one check of the finished work against completion criteria (tests, lint, build), not a review per tool call.")
            if VOLATILE_RE.search(l) and not l.strip().startswith("#"):
                c.add("U07", "low", "Volatile content in an always-loaded file", file=rel, line=i, evidence=l,
                      fix="Move dates, ticket ids and sprint notes to the task prompt or a plan file; they break the prompt cache prefix.", kind="safe-fix")
        if len(DIALOGUE_RE.findall(text)) >= 4:
            c.add("U18", "low", "Worked example dialogues in instructions", file=rel,
                  fix="Prefer describing the interface or output contract; DeepSeek's R1 research found few-shot degraded results; test before keeping.")
        check_dead_refs(c, f, text)
    check_claude_agents_md_divergence(c, files)


def check_dead_refs(c: Ctx, f: Path, text: str):
    rel = c.rel(f)
    # Files inside a nested repo use paths relative to that repo, so resolve against every ancestor.
    bases = [f.parent] + [p for p in f.parent.parents if p == c.repo or c.repo in p.parents]
    project = next((b for b in bases if (b / ".git").exists()), c.repo)
    pkg_scripts = set()
    pkg = project / "package.json"
    if pkg.exists():
        data = read_jsonc(pkg) or {}
        pkg_scripts = set((data.get("scripts") or {}).keys())
    make_targets = set(re.findall(r"^([a-zA-Z0-9_\-]+):", read_text(project / "Makefile"), re.M)) if (project / "Makefile").exists() else None
    in_fence = False
    for i, line in enumerate(text.splitlines(), 1):
        if line.strip().startswith("```"):
            in_fence = not in_fence
        for m in PATH_RE.finditer(line):
            tok = m.group(1).strip().rstrip(".,;:")
            if not _looks_like_path(tok):
                continue
            if any(seg in SKIP_DIRS for seg in tok.strip("/").split("/")) or tok.lower() in {"and/or", "e/ou", "input/output", "read/write"}:
                continue  # build outputs and generated dirs legitimately may not exist in a clean checkout
            cands = [b / tok for b in bases]
            if not any(p.exists() for p in cands) and not any(ch in tok for ch in "*{}<>$"):
                c.add("U09", "medium", "Instruction references a path that does not exist", file=rel, line=i, evidence=tok,
                      fix="Update or delete the reference; stale paths send agents searching and are a common source of loops.", kind="safe-fix", confidence="high")
        for m in CMD_RE.finditer(line):
            script, target, gmod = m.groups()
            if script and pkg_scripts and script not in pkg_scripts and script not in {"install", "test", "ci", "exec", "dlx", "add"}:
                c.add("U10", "medium", "Instruction references a missing package script", file=rel, line=i, evidence=m.group(0),
                      fix="Fix the command or add the script; agents copy these lines verbatim.", kind="safe-fix", confidence="high")
            if target and make_targets is not None and target not in make_targets:
                c.add("U10", "medium", "Instruction references a missing make target", file=rel, line=i, evidence=m.group(0), kind="safe-fix", confidence="high")
            if gmod:
                mod = gmod.strip(":").replace(":", "/")
                if not any((b / mod).exists() for b in bases):
                    c.add("U10", "medium", "Instruction references a Gradle module that does not exist", file=rel, line=i, evidence=m.group(0), kind="safe-fix", confidence="medium")


def _looks_like_path(tok: str) -> bool:
    if tok.startswith(("http", "-", "@", "$", "~")) or " " in tok or len(tok) < 4:
        return False
    if not re.match(r"^[\w.\-/]+$", tok) or tok.startswith("/") or re.match(r"^\d", tok):
        return False
    if "/" in tok:
        # Gradle coordinates (a:b:c) and package names never contain '/', so a slash means a path.
        return True
    return bool(re.match(r"^[\w.\-]+\.(md|sh|py|kts|gradle|json|jsonc|yml|yaml|toml|swift|kt|ts|js)$", tok))


def check_claude_agents_md_divergence(c: Ctx, files: list[Path]):
    for d in {f.parent for f in files}:
        a, cl = d / "AGENTS.md", d / "CLAUDE.md"
        if a.exists() and cl.exists() and not cl.is_symlink() and not a.is_symlink():
            ct = read_text(cl)
            if "@AGENTS.md" in ct or "AGENTS.md" in ct[:400]:
                continue
            c.add("U11", "medium", "CLAUDE.md and AGENTS.md are separate copies", file=c.rel(cl),
                  fix="Symlink CLAUDE.md -> AGENTS.md or import it (`@AGENTS.md`) and keep only a short Claude overlay; otherwise Claude and OpenCode agents drift apart.",
                  kind="safe-fix")


# --------------------------------------------------------- rule-level analysis
VAGUE_RE = re.compile(r"\b(as needed|when necessary|if necessary|when appropriate|if appropriate|as appropriate|appropriately|properly|"
                      r"correctly|reasonable|where possible|if possible|when relevant|best practices|clean code|etc\.?|"
                      r"quando necessário|se necessário|adequad\w+|corretamente|boas práticas)(?!\w)", re.I)
UNREACHABLE_RE = re.compile(r"\b(ask (the )?\w+( team)?|see (the )?wiki|confluence|notion|slack|google doc|sharepoint|pergunte|fale com)\b", re.I)
ALTERNATIVE_RE = re.compile(r"\b(instead|use|prefer|rather|unless|except|because|since|only|use o|prefira|porque)\b|[;:—]", re.I)
DONE_RE = re.compile(r"(definition of done|\bdone when\b|before (you )?(finish|commit|open|declar)\w*|acceptance criteria|completion criteria|"
                     r"task is (done|complete)|antes de (finalizar|concluir|commitar))", re.I)


def check_ambiguity(c: Ctx, rules: list[dict]):
    for r in rules:
        where = {"file": r["file"], "line": r["line"], "evidence": r["text"]}
        m = VAGUE_RE.search(r["text"])
        if m:
            c.add("A01", "medium", f"Vague wording: \"{m.group(0)}\"", **where, confidence="low",
                  fix="State the observable condition and the expected result (file glob, command, exit code) so two readers would act the same way.")
        if UNREACHABLE_RE.search(r["text"]):
            c.add("A02", "medium", "Rule depends on knowledge the agent cannot reach", **where, confidence="low",
                  fix="Put the fact in the repo and link the file, or expose the source through a tool.")
        if r["polarity"] < 0 and not ALTERNATIVE_RE.search(r["text"]):
            c.add("A03", "low", "Prohibition without alternative or reason", **where, confidence="low",
                  fix="Add what to do instead, or why; a bare prohibition leaves the agent to guess.")
    text = "\n".join(read_text(f) for f in instruction_files(c.repo))
    if text and not DONE_RE.search(text):
        c.add("A04", "medium", "No completion criteria in any instruction file", confidence="medium",
              fix="Say what proves a task is finished: the command, the expected exit code and the evidence to attach.")


def check_rules(c: Ctx) -> list[dict]:
    rules = all_rules(c.repo)
    check_ambiguity(c, rules)
    # Duplicates across files
    seen = []
    for r in rules:
        t = set(r["tokens"])
        for s in seen:
            if s["file"] != r["file"] and len(t) >= 3 and jaccard(t, set(s["tokens"])) >= 0.85:
                c.add("U12", "low", "Duplicated rule across files", file=r["file"], line=r["line"],
                      evidence=f"{clip(r['text'], 120)}  ~=  {s['file']}:{s['line']}",
                      fix="Keep the rule in the most specific file that needs it; duplicates drift and later contradict.", kind="safe-fix",
                      data={"other": f"{s['file']}:{s['line']}"})
                break
        seen.append(r)
    # Contradiction candidates: opposite polarity, overlapping subject
    for i, r in enumerate(rules):
        if r["polarity"] == 0:
            continue
        ti = set(r["tokens"])
        for s in rules[i + 1 :]:
            if s["polarity"] == 0 or s["polarity"] == r["polarity"]:
                continue
            ts = set(s["tokens"])
            shared = ti & ts
            if len(shared) >= 2 and jaccard(ti, ts) >= 0.4:
                c.add("U13", "high", "Possible contradiction between rules", file=r["file"], line=r["line"],
                      evidence=f"\"{clip(r['text'], 110)}\" vs {s['file']}:{s['line']} \"{clip(s['text'], 110)}\"",
                      fix="Read both; if they conflict, keep one and state the scope of each (which module, which situation). Contradictions show up as hesitation or loops in reasoning.",
                      confidence="low", data={"a": f"{r['file']}:{r['line']}", "b": f"{s['file']}:{s['line']}", "shared": sorted(shared)})
    return rules


# ---------------------------------------------------------------- Claude Code
def claude_settings_files(c: Ctx) -> list[Path]:
    fs = [c.repo / ".claude" / "settings.json", c.repo / ".claude" / "settings.local.json"]
    if c.include_user:
        fs.append(Path.home() / ".claude" / "settings.json")
    return [f for f in fs if f.exists()]


def check_claude(c: Ctx):
    for f in claude_settings_files(c):
        data = read_jsonc(f) or {}
        env = data.get("env") or {}
        rel = c.rel(f)
        for k, why in c.profiles["deprecated_env"].items():
            if k in env:
                c.add("C01", "low", f"Deprecated env var {k}", file=rel, evidence=k, fix=why, kind="safe-fix", confidence="high", scope="claude-code")
        for k in c.profiles["claude_code_slot_vars"] + ["ANTHROPIC_MODEL"]:
            c.note_model(env.get(k))
        c.note_model(data.get("model"))
        base = env.get("ANTHROPIC_BASE_URL", "")
        if base and not any(h in base for h in ANTHROPIC_HOSTS):
            missing = [k for k in c.profiles["claude_code_slot_vars"] if k not in env]
            if missing:
                c.add("C02", "high", "Third-party endpoint with unmapped Claude Code model slots", file=rel, evidence=", ".join(missing),
                      fix="Map every slot (main, opus, sonnet, haiku, subagent). An unmapped slot fails silently and background tasks stop.", scope="claude-code + non-Claude model", confidence="high")
            if "CLAUDE_CODE_MAX_CONTEXT_TOKENS" not in env and "CLAUDE_CODE_AUTO_COMPACT_WINDOW" not in env:
                c.add("C03", "medium", "Context window not declared for a non-Claude model", file=rel,
                      fix="Set CLAUDE_CODE_MAX_CONTEXT_TOKENS and CLAUDE_CODE_AUTO_COMPACT_WINDOW to the model's real window; Claude Code cannot infer it.", scope="claude-code + non-Claude model")
            if base.rstrip("/").endswith("/v1"):
                c.add("C04", "high", "ANTHROPIC_BASE_URL ends with /v1", file=rel, evidence=base, fix="Drop the /v1 suffix; Claude Code appends it.", kind="safe-fix", confidence="high")
            if "deepseek" in base and not base.rstrip("/").endswith("/anthropic"):
                c.add("D05", "high", "DeepSeek base URL without /anthropic", file=rel, evidence=base, fix="Use https://api.deepseek.com/anthropic for Claude Code.", kind="safe-fix", scope="deepseek")
            if "z.ai" in base or "bigmodel" in base:
                if int(env.get("API_TIMEOUT_MS", "0") or 0) < 600000:
                    c.add("G04", "low", "Low API timeout for GLM", file=rel, fix="Z.ai's guide uses API_TIMEOUT_MS=3000000 for long reasoning turns.", scope="glm")
        if "ANTHROPIC_AUTH_TOKEN" in env and "ANTHROPIC_API_KEY" in env:
            c.add("C05", "medium", "Both ANTHROPIC_AUTH_TOKEN and ANTHROPIC_API_KEY set", file=rel, fix="Keep the one your provider documents; the pair causes 401s.", kind="safe-fix")
        for k, v in env.items():
            if isinstance(v, str) and SECRET_RE.search(v) and f.name == "settings.json" and f.parent.parent == c.repo:
                c.add("S01", "high", "Secret in a committed settings file", file=rel, evidence=k,
                      fix="Move it to settings.local.json, the OS keychain or the gateway; rotate the key.", confidence="high", scope="security")
    agents_dir = c.repo / ".claude" / "agents"
    agents = sorted(agents_dir.glob("*.md")) if agents_dir.exists() else []
    unpinned = []
    for a in agents:
        fm = _frontmatter(read_text(a))
        c.note_model(fm.get("model"))
        if not fm.get("model") or fm.get("model") == "inherit":
            unpinned.append(a.name)
        body = read_text(a)
        if RITUAL_RE.search(body) or BOOSTER_RE.findall(body).__len__() > 5:
            c.add("U02", "low", "Subagent prompt uses rituals or booster words", file=c.rel(a), fix="Same as for instruction files.")
    if unpinned:
        c.add("C06", "medium", "Subagents without a pinned model", file=".claude/agents/", evidence=", ".join(unpinned[:8]),
              fix="Pin `model:` (and `effort:`) per subagent; unpinned subagents inherit the main session's model, which defeats cheap-tier routing.", scope="claude-code")
    if len(agents) >= 6:
        c.add("U14", "low", "Many fixed subagent roles", file=".claude/agents/", evidence=f"{len(agents)} subagents",
              fix="Anthropic found one agent with skills often beats a fixed team of specialists; keep roles that own a distinct context or model tier.")
    check_skills(c, c.repo / ".claude" / "skills")
    mcp = read_jsonc(c.repo / ".mcp.json") if (c.repo / ".mcp.json").exists() else None
    if mcp and len((mcp.get("mcpServers") or {})) > 6:
        c.add("U15", "medium", "Many MCP servers enabled for the project", file=".mcp.json", evidence=f"{len(mcp['mcpServers'])} servers",
              fix="Tool schemas can dominate input tokens (63–81% in one Claude Code + Kimi test). Enable per task or use tool search/deferred loading.")


def _frontmatter(text: str) -> dict:
    m = re.match(r"^---\s*\n(.*?)\n---", text, re.S)
    out = {}
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                out[k.strip()] = v.strip().strip("'\"")
    return out


def check_skills(c: Ctx, base: Path):
    if not base.exists():
        return
    for s in base.rglob("SKILL.md"):
        fm = _frontmatter(read_text(s))
        desc = fm.get("description", "")
        if len(desc) < 60 or not re.search(r"\b(use when|use for|when\b|triggers?)", desc, re.I):
            c.add("U16", "low", "Skill description too thin to trigger reliably", file=c.rel(s), evidence=desc or "(missing)",
                  fix="Describe what the skill does and when to use it in one or two sentences; skills under-trigger when the description is vague.")
        if est_tokens(read_text(s)) > 5000:
            c.add("U17", "low", "Large SKILL.md", file=c.rel(s), fix="Keep SKILL.md under ~500 lines; move detail to references/ loaded on demand.")


# ------------------------------------------------------------------- OpenCode
def opencode_configs(c: Ctx) -> list[Path]:
    fs = [c.repo / n for n in ("opencode.json", "opencode.jsonc", ".opencode/opencode.json", ".opencode/opencode.jsonc")]
    if c.include_user:
        xdg = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "opencode"
        fs += [xdg / "opencode.json", xdg / "opencode.jsonc"]
    return [f for f in fs if f.exists()]


def check_opencode(c: Ctx):
    for f in opencode_configs(c):
        data = read_jsonc(f)
        rel = c.rel(f)
        if data is None:
            c.add("O01", "high", "OpenCode config does not parse", file=rel, kind="safe-fix", confidence="high")
            continue
        c.note_model(data.get("model"))
        c.note_model(data.get("small_model"))
        providers = data.get("provider") or {}
        for pid, p in providers.items():
            npm = p.get("npm", "")
            opts = p.get("options") or {}
            if isinstance(opts.get("apiKey"), str) and SECRET_RE.search(opts["apiKey"]) and f.parent == c.repo:
                c.add("S01", "high", "API key literal in committed OpenCode config", file=rel, evidence=f"provider.{pid}.options.apiKey",
                      fix="Use {env:VAR} or {file:...} substitution.", scope="security", confidence="high")
            for mid, m in (p.get("models") or {}).items():
                fam = c.note_model(mid) or c.note_model(m.get("id") if isinstance(m, dict) else None)
                if not isinstance(m, dict):
                    continue
                _check_model_params(c, rel, f"provider.{pid}.models.{mid}", fam, mid, {**(m.get("options") or {}), **{k: v for k, v in m.items() if k in ("temperature", "top_p")}})
                spec = c.profiles["families"].get(fam or "", {})
                if spec.get("reasoning_passthrough") and "openai-compatible" in npm and not m.get("interleaved"):
                    c.add("O02", "high", "Reasoning model on a custom OpenAI-compatible provider without `interleaved`", file=rel,
                          evidence=f"{pid}/{mid}", scope=fam,
                          fix=f"Add \"interleaved\": {{\"field\": \"{spec.get('reasoning_field', 'reasoning_content')}\"}} so prior reasoning is sent back. Without it you get 400s or an agent that silently stops; also confirm the gateway preserves the field.",
                          confidence="medium")
                limit = m.get("limit") or {}
                if fam and not limit.get("context"):
                    c.add("O03", "medium", "Custom model without limit.context/limit.output", file=rel, evidence=f"{pid}/{mid}", scope=fam,
                          fix="Declare the real context and output limits; OpenCode cannot know them for gateway models and compacts at the wrong time.")
                out_lim = limit.get("output")
                if fam and isinstance(out_lim, int) and out_lim < spec.get("min_output_tokens", 0):
                    c.add("O04", "medium", "Output limit below the model's reasoning headroom", file=rel, evidence=f"{pid}/{mid} output={out_lim}", scope=fam,
                          fix=f"Raise to >= {spec['min_output_tokens']}. {spec.get('output_note', '')}")
            if "openrouter" in (opts.get("baseURL", "") + pid).lower():
                for mid in (p.get("models") or {}):
                    if model_family(mid, c.profiles) == "kimi":
                        c.add("K05", "medium", "Kimi routed through OpenRouter", file=rel, evidence=mid, scope="kimi",
                              fix="Tool-schema errors were reported on this route; prefer the Moonshot endpoint or the Kimi Code plan.")
        agents = data.get("agent") or data.get("agents") or {}
        sub_unpinned = []
        for name, ag in agents.items():
            if not isinstance(ag, dict):
                continue
            model = ag.get("model")
            if isinstance(model, dict):
                model = f"{model.get('providerID')}/{model.get('model')}"
            fam = c.note_model(model)
            _check_model_params(c, rel, f"agent.{name}", fam, model, ag)
            if ag.get("mode") == "subagent" and not model:
                sub_unpinned.append(name)
            prompt = ag.get("prompt") or ""
            if isinstance(prompt, str) and (RITUAL_RE.search(prompt) or len(BOOSTER_RE.findall(prompt)) > 5):
                c.add("U02", "low", "Agent prompt uses rituals or booster words", file=rel, evidence=f"agent.{name}")
        if sub_unpinned:
            c.add("O05", "medium", "OpenCode subagents without a model", file=rel, evidence=", ".join(sub_unpinned),
                  fix="Subagents without `model` inherit the caller's model; pin the cheap tier explicitly.", scope="opencode")
        mcp = data.get("mcp") or {}
        enabled = [k for k, v in mcp.items() if not (isinstance(v, dict) and v.get("enabled") is False)]
        if len(enabled) > 6:
            c.add("U15", "medium", "Many MCP servers enabled in OpenCode", file=rel, evidence=f"{len(enabled)} enabled",
                  fix="Disable by default and enable per agent; large tool lists hurt DeepSeek and Kimi most.")
    for d in (c.repo / ".opencode" / "agent", c.repo / ".opencode" / "agents"):
        if d.exists():
            for a in d.glob("*.md"):
                fm = _frontmatter(read_text(a))
                c.note_model(fm.get("model"))
                if fm.get("mode") == "subagent" and not fm.get("model"):
                    c.add("O05", "medium", "OpenCode subagent without a model", file=c.rel(a), scope="opencode",
                          fix="Pin `model:` in the frontmatter.")
    check_skills(c, c.repo / ".opencode" / "skills")


def _check_model_params(c: Ctx, rel: str, where: str, fam: str | None, model_id, params: dict):
    if not fam:
        return
    spec = c.profiles["families"][fam]
    mid = (model_id or "").lower()
    for legacy in spec.get("legacy_ids", []):
        if mid.split("/")[-1].split("[")[0] == legacy:
            c.add("M01", "medium", "Legacy or retired model id", file=rel, evidence=f"{where}: {model_id}", fix=spec.get("legacy_note", ""),
                  scope=fam, kind="safe-fix", confidence="high")
    for p in spec.get("ignored_or_rejected_params", []):
        if p in params:
            c.add("M02", "high" if fam in ("claude", "kimi") else "medium", f"Sampling parameter `{p}` set for {fam}", file=rel,
                  evidence=f"{where}.{p}={params[p]}", fix=f"Remove it. {spec.get('param_note', '')}", scope=fam, kind="safe-fix", confidence="high")
    for p in spec.get("forbidden_params", []):
        if p in params:
            c.add("M03", "medium", f"Parameter `{p}` should not be sent to {fam}", file=rel, evidence=where, fix=spec.get("forbidden_note", ""), scope=fam, kind="safe-fix")
    for dotted, bad in (spec.get("forbidden_values") or {}).items():
        cur = params
        for k in dotted.split("."):
            cur = cur.get(k) if isinstance(cur, dict) else None
        if isinstance(cur, (str, bool)) and str(cur).lower() in bad:
            c.add("M03", "high", f"`{dotted}={cur}` is rejected by {fam}", file=rel, evidence=where, fix=spec.get("forbidden_note", ""), scope=fam, kind="safe-fix", confidence="high")
    if fam == "glm" and params.get("clear_thinking") is not False and "clear_thinking" in json.dumps(params):
        c.add("G02", "medium", "GLM preserved thinking disabled", file=rel, evidence=where,
              fix="For coding agents Z.ai recommends clear_thinking=false with reasoning_content returned unmodified and in order.", scope="glm")


# -------------------------------------------------------------------- mobile
def check_mobile(c: Ctx):
    markers = [p for p in walk_repo(c.repo, max_depth=4) if p.name in MOBILE_MARKERS]
    if not markers:
        return
    blob = "\n".join(read_text(f) for f in instruction_files(c.repo))
    if not any(h in blob for h in MOBILE_FORBIDDEN_HINTS):
        c.add("U19", "medium", "Mobile repo without declared no-edit paths", file="AGENTS.md",
              fix="List generated and build output paths agents must not edit (build/, generated/, DerivedData, Pods, codegen output).", scope="mobile")
    if not re.search(r"(gradlew|xcodebuild|fastlane|tuist|xcodegen|maestro|scripts/\S*check)", blob):
        c.add("U20", "medium", "No canonical build/test command for the mobile app", file="AGENTS.md",
              fix="Add one script per target OS that builds, runs the targeted tests and prints only errors; agents otherwise run full builds and flood their context.", scope="mobile")
    big_modules = []
    for p in markers:
        d = p.parent
        if d != c.repo and not (d / "AGENTS.md").exists() and not (d / "CLAUDE.md").exists():
            big_modules.append(c.rel(d))
    if len(big_modules) >= 5:
        c.add("U21", "info", "Modules without a nested AGENTS.md", evidence=", ".join(sorted(set(big_modules))[:10]),
              fix="Add a short AGENTS.md to the modules agents edit most (what it owns, its test target, local traps). Use history hot spots to pick them.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--include-user", action="store_true", help="Also read ~/.claude/settings.json and ~/.config/opencode")
    ap.add_argument("--models", help="Comma list of families to check even if not detected")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    repo = Path(a.repo).resolve()
    c = Ctx(repo, a.include_user, set(a.models.split(",")) if a.models else None)
    check_instruction_files(c)
    rules = check_rules(c)
    check_claude(c)
    check_opencode(c)
    check_mobile(c)
    items = sort_findings(c.findings)
    from hx_common import out_dir
    od = out_dir(repo, a.out)
    write_json(od / "static-findings.json", {"repo": str(repo), "families": {k: sorted(v) for k, v in c.models_seen.items()}, "findings": items})
    write_json(od / "rules.json", rules)
    (od / "static-findings.md").write_text(findings_markdown("Static harness audit", items), encoding="utf-8")
    counts = defaultdict(int)
    for f in items:
        counts[f["severity"]] += 1
    print(json.dumps({"findings": len(items), "by_severity": counts, "rules": len(rules),
                      "families": {k: sorted(v) for k, v in c.models_seen.items()}, "out": str(od)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
