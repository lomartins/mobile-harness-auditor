"""Shared helpers for the harness-audit scripts. Standard library only (Python 3.9+)."""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Iterable, Iterator

SKILL_DIR = Path(__file__).resolve().parent.parent
PROFILES_PATH = SKILL_DIR / "assets" / "model-profiles.json"

# Directories that never contain harness files and are expensive to walk.
SKIP_DIRS = {
    ".git", "node_modules", "build", "dist", "out", ".gradle", ".idea", "Pods",
    "DerivedData", ".dart_tool", ".venv", "venv", "__pycache__", "vendor",
    ".next", "target", "generated", ".harness-audit", "Carthage", ".build",
}

INSTRUCTION_NAMES = {"AGENTS.md", "CLAUDE.md", "CLAUDE.local.md", "GEMINI.md"}
EXTRA_INSTRUCTION_GLOBS = [
    ".github/copilot-instructions.md",
    ".claude/rules/*.md",
    ".cursor/rules/*.mdc",
    ".opencode/rules/*.md",
]

SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_\-]{16,}|sk-ant-[A-Za-z0-9_\-]{16,}|AKIA[0-9A-Z]{16}|"
    r"ghp_[A-Za-z0-9]{30,}|xox[bap]-[A-Za-z0-9\-]{10,}|eyJ[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{20,})"
)


# --------------------------------------------------------------------------- io
def read_text(path: Path, limit: int | None = None) -> str:
    try:
        data = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return data if limit is None else data[:limit]


def strip_jsonc(text: str) -> str:
    """Remove // and /* */ comments and trailing commas, keeping string contents intact."""
    out, i, n, in_str, esc = [], 0, len(text), False, False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            i += 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j == -1 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j == -1 else j + 2
        else:
            out.append(c)
            i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def read_jsonc(path: Path):
    try:
        return json.loads(strip_jsonc(read_text(path)))
    except (json.JSONDecodeError, ValueError):
        return None


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


def read_jsonl(path: Path) -> Iterator[dict]:
    if not path.exists():
        return
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def out_dir(repo: Path, explicit: str | None = None) -> Path:
    d = Path(explicit) if explicit else repo / ".harness-audit"
    d.mkdir(parents=True, exist_ok=True)
    if not explicit and not (d / ".gitignore").exists():
        (d / ".gitignore").write_text("*\n")  # outputs hold real session excerpts; keep them out of commits
    return d


DEFAULT_CONFIG = {
    "cli_names": [],            # project CLI binaries, e.g. ["mytool"]; enables per-subcommand grouping
    "repos": {},                # {"<name>": {"path": "<dir>", "consumers": ["<name>"]}, ...} (optional)
    "thresholds": {
        "output_tokens_per_call": 4000,
        "noise_ratio": 0.3,
        "family_context_share": 0.25,
        "build_p95_seconds": 300,
    },
}


def load_config(repo: Path) -> dict:
    """Merge <repo>/.harness-audit/config.json over the defaults (shallow for thresholds)."""
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    p = repo / ".harness-audit" / "config.json"
    if p.exists():
        user = read_jsonc(p) or {}
        th = {**cfg["thresholds"], **(user.get("thresholds") or {})}
        cfg.update(user)
        cfg["thresholds"] = th
    return cfg


# ------------------------------------------------------------------- text utils
def est_tokens(text: str) -> int:
    """Rough token estimate (~4 chars per token for English/code; CJK is denser)."""
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    return int((len(text) - cjk) / 4 + cjk * 0.7)


def redact(text: str) -> str:
    return SECRET_RE.sub("[REDACTED]", text or "")


def clip(text: str, n: int = 240) -> str:
    text = redact(re.sub(r"\s+", " ", text or "")).strip()
    return text if len(text) <= n else text[: n - 1] + "…"


STOPWORDS = set(
    """a an the and or of to in on for with by at from as is are be been it this that these those
    you your we our they their its not no do does don't dont never always must should can may
    use using when if then than into via per any all each every only also just more most very
    o a os as de da do das dos em no na nos nas um uma para por com sem que e ou nao não sempre nunca
    use usar""".split()
)

NEG_RE = re.compile(
    r"\b(never|don't|dont|do not|must not|mustn't|avoid|no longer|forbid|forbidden|disallow|"
    r"nunca|não|nao|evite|proibido)\b|不要|禁止|切勿|不得",
    re.I,
)
POS_RE = re.compile(r"\b(always|must|prefer|use|required?|ensure|sempre|deve|use)\b|必须|总是|务必", re.I)


def tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9_./:-]{3,}|[\u4e00-\u9fff]{2,}", (text or "").lower())
    return {w.strip("./:-") for w in words if w not in STOPWORDS and len(w.strip("./:-")) >= 3}


def jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def polarity(text: str) -> int:
    """-1 for prohibitions, +1 for prescriptions, 0 when unclear."""
    if NEG_RE.search(text):
        return -1
    if POS_RE.search(text):
        return 1
    return 0


def shingles(text: str, k: int = 5) -> set[str]:
    w = re.findall(r"\w+", (text or "").lower())
    return {" ".join(w[i : i + k]) for i in range(max(0, len(w) - k + 1))}


# --------------------------------------------------------------- harness files
def walk_repo(repo: Path, max_depth: int = 8) -> Iterator[Path]:
    repo = repo.resolve()
    for root, dirs, files in os.walk(repo):
        rel_depth = len(Path(root).relative_to(repo).parts)
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not (d.startswith(".") and d not in {".claude", ".opencode", ".github", ".cursor"})]
        if rel_depth >= max_depth:
            dirs[:] = []
        for f in files:
            yield Path(root) / f


def instruction_files(repo: Path) -> list[Path]:
    found = {p for p in walk_repo(repo) if p.name in INSTRUCTION_NAMES}
    for pattern in EXTRA_INSTRUCTION_GLOBS:
        found.update(repo.glob(pattern))
    return sorted(found)


BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*\S)\s*$")


def extract_rules(path: Path, repo: Path | None = None) -> list[dict]:
    """Every bullet or numbered line outside code fences is treated as one rule."""
    rules, in_fence = [], False
    rel = str(path.relative_to(repo)) if repo and path.is_relative_to(repo) else str(path)
    for i, line in enumerate(read_text(path).splitlines(), 1):
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = BULLET_RE.match(line)
        if m and len(m.group(1)) >= 12:
            text = m.group(1)
            rules.append({"file": rel, "line": i, "text": text, "tokens": sorted(tokens(text)), "polarity": polarity(text)})
    return rules


def all_rules(repo: Path) -> list[dict]:
    rules = []
    for f in instruction_files(repo):
        rules.extend(extract_rules(f, repo))
    return rules


# --------------------------------------------------------------- model profiles
def git(repo: Path, *args: str) -> str | None:
    """Run a read-only git command; None when it fails."""
    try:
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, errors="replace", timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.rstrip("\n") if r.returncode == 0 else None


def nested_repos(root: Path, max_depth: int = 3) -> list[Path]:
    """Git repos (or submodules/worktrees, where .git is a file) below root, not looking inside them."""
    found = []
    for cur, dirs, files in os.walk(root):
        p = Path(cur)
        if p != root and (".git" in dirs or ".git" in files):
            found.append(p)
            dirs[:] = []
            continue
        if len(p.relative_to(root).parts) >= max_depth:
            dirs[:] = []
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
    return sorted(found)


def load_profiles() -> dict:
    return json.loads(PROFILES_PATH.read_text(encoding="utf-8"))


def model_family(model_id: str | None, profiles: dict | None = None) -> str | None:
    if not model_id:
        return None
    profiles = profiles or load_profiles()
    mid = model_id.lower()
    for fam, spec in profiles["families"].items():
        if any(re.search(p, mid) for p in spec["match"]):
            return fam
    return None


def parse_date(value) -> _dt.datetime | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        v = value / 1000 if value > 1e11 else value
        return _dt.datetime.fromtimestamp(v, tz=_dt.timezone.utc)
    try:
        s = str(value).replace("Z", "+00:00")
        d = _dt.datetime.fromisoformat(s)
        return d if d.tzinfo else d.replace(tzinfo=_dt.timezone.utc)
    except ValueError:
        return None


def iso_week(d: _dt.datetime) -> str:
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


# ------------------------------------------------------------- output analysis
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
PROGRESS_RE = re.compile(r"(\d{1,3}%|\[[=#>\-\s.]{8,}\]|[⠁-⣿]|<[-=]{3,}>|\.{6,}|Downloading|Download https?://|Resolving dependencies|"
                         r"> (Configure|Task) project|EXECUTING \[|IDLE|INITIALIZING)", re.I)
GRADLE_TASK_RE = re.compile(r"^> Task :\S+( (UP-TO-DATE|NO-SOURCE|FROM-CACHE|SKIPPED))?\s*$")
STACK_RE = re.compile(r"^\s+at [\w.$<>]+\(.*\)\s*$|^\s+\.\.\. \d+ more\s*$|^\s*\d+\s+\S+\s+0x[0-9a-f]+ ")
WARN_RE = re.compile(r"^(w: |warning:|WARNING:|\[WARN|.*deprecat)", re.I)
TS_PREFIX_RE = re.compile(r"^\s*(\[?\d{2,4}[-/]\d{2}[-/]\d{2}[ T]\d{2}:\d{2}|\[?\d{2}:\d{2}:\d{2}[.,]\d+|\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3})")
ERROR_LINE_RE = re.compile(r"(^e: |error:|ERROR|FAILED|FAILURE:|Exception|What went wrong|BUILD FAILED|\*\* BUILD FAILED \*\*|Test.*failed)", re.I)


# Line numbers and durations change between runs of the same failure.
RUN_DETAIL_RE = re.compile(r":\d+(?::\d+)?\b|\b\d+(?:[.,]\d+)?\s?(?:ms|s|m|min)\b")


def error_key(text: str) -> str:
    """Fingerprint of the error lines (or of everything, without any), equal for repeats of one failure."""
    lines = [l.strip() for l in ANSI_RE.sub("", text).splitlines()]
    errors = [l for l in lines if ERROR_LINE_RE.search(l)]
    return hashlib.sha1(RUN_DETAIL_RE.sub("", "\n".join(errors or lines)).encode("utf-8", "replace")).hexdigest()[:12]


def output_stats(text: str) -> dict:
    """Noise profile of one tool output. Ratios are fractions of non-empty lines."""
    text = text or ""
    raw_lines = re.split(r"\r?\n", text)
    lines = [l for l in raw_lines if l.strip()]
    n = max(1, len(lines))
    clean = [ANSI_RE.sub("", l).strip() for l in lines]
    counts: dict[str, int] = {}
    for l in clean:
        key = re.sub(r"\d+", "#", l)
        counts[key] = counts.get(key, 0) + 1
    dup = sum(v - 1 for v in counts.values() if v > 1)
    err_lines = [l for l in clean if ERROR_LINE_RE.search(l)]
    return {
        "chars": len(text),
        "tokens": est_tokens(text),
        "lines": len(lines),
        "ansi": len(ANSI_RE.findall(text)),
        "cr_redraws": text.count("\r") - text.count("\r\n"),
        "progress_ratio": round(sum(1 for l in clean if PROGRESS_RE.search(l)) / n, 3),
        "gradle_task_ratio": round(sum(1 for l in clean if GRADLE_TASK_RE.match(l)) / n, 3),
        "stack_ratio": round(sum(1 for l in clean if STACK_RE.match(l)) / n, 3),
        "warning_ratio": round(sum(1 for l in clean if WARN_RE.search(l)) / n, 3),
        "timestamp_prefix_ratio": round(sum(1 for l in clean if TS_PREFIX_RE.match(l)) / n, 3),
        "duplicate_ratio": round(dup / n, 3),
        "error_lines": len(err_lines),
        "error_key": error_key(text),  # needs the full text: stored output loses its middle
        "first_error": clip(err_lines[0], 200) if err_lines else "",
        "fail_marker": bool(re.search(r"^(BUILD FAILED|\*\* (BUILD|TEST) FAILED \*\*|status: failed)", "\n".join(clean), re.M)),
        "log_path": bool(re.search(r"[\w./~-]+\.(log|txt|html|xcresult|json)\b", text)),
        "truncated_by_harness": bool(re.search(r"(output (was )?truncated|\[truncated|Output too large|lines? truncated|chars? truncated)", text, re.I)),
    }


def noise_ratio(st: dict) -> float:
    """Share of lines that are very likely useless to the agent (upper-bounded at 1)."""
    return min(1.0, st.get("progress_ratio", 0) + st.get("gradle_task_ratio", 0) + st.get("duplicate_ratio", 0)
               + 0.5 * st.get("stack_ratio", 0) + 0.5 * st.get("warning_ratio", 0))


def command_family(cmd: str, cli_names: Iterable[str] = ()) -> str:
    """Group shell commands: 'mytool build android --flavor x' -> 'mytool build android'."""
    cmd = (cmd or "").strip()
    cmd = re.sub(r"^(cd \S+ ?(&&|;) ?)+", "", cmd)
    cmd = re.sub(r"^(\w+=\S+ )+", "", cmd)          # env assignments
    first = re.split(r"\s*(\|\||&&|\||;)\s*", cmd)[0]
    parts = first.split()
    if not parts:
        return ""
    head = Path(parts[0]).name
    rest = [p for p in parts[1:] if not p.startswith("-")]
    if head in ("gradlew", "gradle"):
        tasks = [p.split(":")[-1] for p in rest if not p.startswith("-")]
        scope = "module" if any(p.startswith(":") and p.count(":") >= 2 for p in rest) else "root"
        return f"gradle {scope} {' '.join(sorted(set(tasks))[:3])}".strip()
    if head in ("adb",):
        if "-s" in parts[1:-1]:  # drop the device serial, which is an option value
            serial = parts[parts.index("-s") + 1]
            rest = [p for p in rest if p != serial]
        return "adb " + " ".join(rest[:2])
    depth = 3 if head in set(cli_names) else 2
    return " ".join([head] + rest[: depth - 1])


def finding(fid: str, severity: str, title: str, *, file: str = "", line: int = 0, evidence: str = "",
            fix: str = "", scope: str = "all", confidence: str = "medium", kind: str = "eval-required",
            data: dict | None = None) -> dict:
    """kind: 'safe-fix' (deterministic, no behavior risk) or 'eval-required' (changes model behavior)."""
    return {
        "id": fid, "severity": severity, "title": title, "file": file, "line": line,
        "evidence": clip(evidence, 300), "fix": fix, "scope": scope, "confidence": confidence,
        "kind": kind, "data": data or {},
    }


SEV_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}


def sort_findings(items: Iterable[dict]) -> list[dict]:
    return sorted(items, key=lambda f: (SEV_ORDER.get(f["severity"], 9), f["id"], f["file"], f["line"]))


def findings_markdown(title: str, items: list[dict]) -> str:
    lines = [f"# {title}", "", f"{len(items)} findings.", "", "| Sev | ID | Scope | Where | Finding | Fix | Kind |", "|---|---|---|---|---|---|---|"]
    for f in items:
        where = (f"{f['file']}:{f['line']}" if f["line"] else f["file"]) or "-"
        lines.append(f"| {f['severity']} | {f['id']} | {f['scope']} | {where} | {f['title']} — {f['evidence']} | {f['fix']} | {f['kind']} |".replace("\n", " "))
    return "\n".join(lines) + "\n"
