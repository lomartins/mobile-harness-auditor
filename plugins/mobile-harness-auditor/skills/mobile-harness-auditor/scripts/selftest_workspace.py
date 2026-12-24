#!/usr/bin/env python3
"""Self-test for workspace_audit.py and deep_audit.py. Uses a throwaway workspace and a fake `claude`
binary, so it makes no model calls."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import deep_audit  # noqa: E402
import static_audit  # noqa: E402
import workspace_audit  # noqa: E402

FAKE = '''#!{python}
import json, re, sys
p = sys.argv[sys.argv.index("-p") + 1]
if "Try to refute" in p:
    ids = re.findall(r'"id": "(F-[0-9a-f]+)"', p)
    out = {{"verdicts": [{{"id": i, "verdict": "confirmed", "reason": "ok"}} for i in ids]}}
elif "Known findings" in p:
    out = {{"checklist": [], "findings": [], "signals": []}}
else:
    def f(title, quote, line, impact):
        return {{"category": "build", "title": title, "claim": "c", "impact": impact, "likelihood": 4, "confidence": "high",
                "evidence": [{{"path": "liba/gradle.properties", "line_start": line, "line_end": line, "quote": quote}}],
                "fix": {{"action": "a", "effort": "S", "verify": "v"}}}}
    items = [{{"item": int(n), "result": "clean"}} for n in re.findall(r"^(\d+)\. ", p, re.M)]
    out = {{"checklist": items, "signals": ["weak"], "findings": [f("real", "org.gradle.daemon=false", 9, 4), f("minor", "android.useAndroidX=true", 1, 1), f("invented", "not in file", 1, 4)]}}
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.01, "structured_output": out}}))
'''


def sh(cwd: Path, *args: str) -> None:
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


def commit(repo: Path) -> None:
    sh(repo, "git", "init", "-q")
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init")


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


def build(root: Path) -> None:
    write(root, {".gitignore": "liba/\n.harness-audit/\n", "CLAUDE.md": "- Run the tests as needed.\n- Never touch signing.\n- Ask the release team about flavors.\n",
                 "scripts/evidence.sh": "adb logcat > log.txt\nadb shell screencap -p > a.png\nxcodebuild test | xcbeautify\n"})
    for lib, kotlin in (("liba", "2.2.0"), ("libb", "2.3.0")):
        write(root / lib, {"AGENTS.md": "- Module docs are in `docs/guide.md` for every feature.\n", "docs/guide.md": "x\n", "settings.gradle.kts": "",
                           "gradle.properties": "android.useAndroidX=true\norg.gradle.daemon=false\n",
                           "build.gradle.kts": "repositories { mavenLocal() }\n", "gradle/libs.versions.toml": f'[versions]\nkotlin = "{kotlin}"\n'})
    write(root / "liba", {".claude/settings.json": '{"hooks": {"PreToolUse": []}}', ".env": "KEY=1\n"})
    sh(root, "git", "init", "-q")
    sh(root, "git", "add", ".gitignore", "CLAUDE.md", "scripts")
    sh(root, "git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init")
    commit(root / "liba")
    commit(root / "libb")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="workspace-selftest-")).resolve()
    root = tmp / "ws"
    root.mkdir()
    build(root)
    before = [subprocess.run(["git", "status", "--porcelain"], cwd=root / d, capture_output=True, text=True).stdout for d in (".", "liba", "libb")]
    od = root / ".harness-audit"
    workspace_audit.main(["--repo", str(root)])
    static_audit.main(["--repo", str(root)])
    ws = json.loads((od / "workspace-findings.json").read_text())["findings"]
    st = json.loads((od / "static-findings.json").read_text())["findings"]
    ids = {f["id"] for f in ws}
    want = {"W01", "W02", "W05", "W06", "W08", "W10", "W11", "B10", "B11", "B12", "B13", "B16", "B23", "E01", "E03"}

    fake = tmp / "bin" / "claude"
    write(tmp, {"bin/claude": FAKE.format(python=sys.executable)})
    fake.chmod(0o755)
    os.environ["PATH"] = f"{fake.parent}{os.pathsep}{os.environ['PATH']}"
    rc = deep_audit.main(["run", "--repo", str(root), "--max-units", "2"])
    first = len((od / "deep" / "sessions.jsonl").read_text().splitlines())
    rc2 = deep_audit.main(["run", "--repo", str(root)])
    state = json.loads((od / "deep" / "state.json").read_text())
    found = json.loads((od / "deep" / "findings.json").read_text())
    total = len((od / "deep" / "sessions.jsonl").read_text().splitlines())
    deep_audit.main(["run", "--repo", str(root)])
    again = len((od / "deep" / "sessions.jsonl").read_text().splitlines())
    after = [subprocess.run(["git", "status", "--porcelain"], cwd=root / d, capture_output=True, text=True).stdout for d in (".", "liba", "libb")]
    checks = {
        f"workspace findings (missing: {sorted(want - ids)})": want <= ids,
        "hidden repo is the ignored one": [f["file"] for f in ws if f["id"] == "W01"] == ["liba"],
        "ambiguity findings": {"A01", "A02", "A03", "A04"} <= {f["id"] for f in st},
        "paths in nested repos resolve": not any(f["id"] == "U09" for f in st),
        "deep audit exit codes": rc == 0 and rc2 == 0,
        "resume finishes the remaining units": first < total and all(u["status"] == "done" for u in state["units"]),
        "finished audit starts no new session": again == total,
        "findings ranked, deduplicated and verified": [(f["title"], f["status"]) for f in found] == [("real", "confirmed"), ("minor", "unverified")],
        "wrong line number corrected": found[0]["evidence"][0]["line_start"] == 2,
        "invented quote rejected": any(x["title"] == "invented" for x in state["rejected"]),
        "secret files left out of the snapshot": not (od / "deep" / "snapshot" / "liba" / ".env").exists(),
        "audited repos unchanged": before == after,
    }
    for name, ok in checks.items():
        print(("PASS " if ok else "FAIL ") + name)
    shutil.rmtree(tmp, ignore_errors=True)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
