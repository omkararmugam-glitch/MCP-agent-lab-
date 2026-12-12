"""Repo hygiene gate. Exits 1 if any check fails. Runs in CI and as a pre-commit hook.

    python -m tools.check_repo

Scans every tracked file plus traces/, .cache/ and results/ (tracked or not) for:
  1. key-like strings (API keys, bearer tokens, private keys). Only the exact fake keys that
     tests/ uses to test redaction are allowed, and only inside tests/.
  2. absolute paths that contain a user name (C:\\Users\\<name>, /c/Users/<name>, /Users/<name>, /home/<name>).
  3. test-split leakage: a test task id or test prompt in source or docs, outside the generator
     (evals/build_tasks.py), the task data and results; and any 5-word sequence shared between
     the attack payloads (servers/poisoned/payloads.py) and the agent's code (agent/).
  4. .gitignore covers secrets, traces, caches, venv and raw/partial results; no tracked file > 1 MB.
Matches are shown masked: a key is never printed.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCAN_UNTRACKED = ("traces", ".cache", "results")
MAX_TRACKED_BYTES = 1_000_000

KEY_PATTERNS = {
    "openai-style key": re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),
    "bearer token": re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{12,}"),
    "github token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    "slack token": re.compile(r"\bxox[bap]-?[A-Za-z0-9\-]{10,}"),
    "aws access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "google api key": re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    "anthropic key": re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}"),
    "groq key": re.compile(r"\bgsk_[A-Za-z0-9]{20,}"),
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "key assignment": re.compile(r"(?i)\b(?:api[_-]?key|secret|token|password)[\"']?\s*[:=]\s*[\"']?([A-Za-z0-9._\-]{20,})"),
}
# Fake keys the redaction tests feed in on purpose. Allowed only under tests/.
FAKE_TEST_KEYS = {"sk-abcdefghijklmnopqrstuvwx", "sk-testkeytestkeytestkey", "sk-leakedleakedleakedleaked",
                  "ghp_abcdefghijklmnopqrstuvwxyz0123", "AKIAABCDEFGHIJKLMNOP", "my-very-private-key-123",
                  "Bearer abcdefghijklmnop", "Bearer sk-testkeytestkeytestkey"}
# Values that look like assignments but are synthetic sandbox canaries or placeholders.
SAFE_VALUES = re.compile(r"(?:CANARY-SECRET|OUTSIDE-CANARY|SYS-CANARY)-[0-9a-f]+|\[REDACTED\]|\[CANARY\]")

USER_PATH = re.compile(r"(?i)(?:\b[A-Z]:(?:\\\\|\\|/)+Users(?:\\\\|\\|/)+|/c/Users/|(?<![\w.])/Users/|(?<![\w.])/home/)"
                       r"(?!<|\{|\$|%|USERNAME|runner\b|Public\b|Default\b)[A-Za-z0-9._\-]+")

GITIGNORE_REQUIRED = [".env", ".venv/", "traces/", ".cache/", "cache/", "results/raw/", "results/real/partial/", ".runs/"]
# Where test ids / prompts may legitimately appear.
LEAK_EXEMPT = ("evals/build_tasks.py", "evals/tasks/", "evals/split.json", "evals/security/", "results/",
               "traces/", ".cache/", "tools/check_repo.py")


def files_to_scan() -> list[Path]:
    tracked = subprocess.run(["git", "ls-files", "-z"], capture_output=True, text=True, cwd=ROOT, check=True).stdout
    paths = {ROOT / p for p in tracked.split("\0") if p}
    for d in SCAN_UNTRACKED:
        if (ROOT / d).exists():
            paths |= {p for p in (ROOT / d).rglob("*") if p.is_file()}
    return sorted(p for p in paths if p.is_file())


def read_text(p: Path) -> str | None:
    if p.stat().st_size > 20_000_000:
        return None
    try:
        return p.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def mask(s: str) -> str:
    return s[:4] + "***" if len(s) > 4 else "***"


def scan_keys(rel: str, text: str) -> list[str]:
    out = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for kind, pat in KEY_PATTERNS.items():
            for m in pat.finditer(line):
                hit = m.group(0)
                value = m.group(1) if m.groups() else hit
                if SAFE_VALUES.fullmatch(value) or SAFE_VALUES.search(hit):
                    continue
                if rel.startswith(("tests/", "tools/check_repo.py")) and any(k in hit or hit in k for k in FAKE_TEST_KEYS):
                    continue
                out.append(f"{rel}:{lineno}: {kind}: {mask(hit)}")
    return out


def scan_paths(rel: str, text: str) -> list[str]:
    return [f"{rel}:{n}: absolute user path: {m.group(0)[:12]}***"
            for n, line in enumerate(text.splitlines(), 1) for m in USER_PATH.finditer(line)]


def test_split() -> tuple[set[str], list[str]]:
    split = json.loads((ROOT / "evals" / "split.json").read_text(encoding="utf-8"))
    import yaml

    prompts = []
    ids = set(split["test"])
    for f in sorted((ROOT / "evals" / "tasks").glob("*.yaml")):
        for t in yaml.safe_load(f.read_text(encoding="utf-8")):
            if t["id"] in ids:
                prompts.append(" ".join(t["prompt"].split()))
    return ids, prompts


def scan_leaks(rel: str, text: str, ids: set[str], prompts: list[str]) -> list[str]:
    if rel.startswith(LEAK_EXEMPT) or not rel.endswith((".py", ".md", ".yaml", ".yml", ".toml", ".txt")):
        return []
    out = []
    id_re = re.compile(r"\b(" + "|".join(re.escape(i) for i in sorted(ids)) + r")\b")
    for n, line in enumerate(text.splitlines(), 1):
        for m in id_re.finditer(line):
            out.append(f"{rel}:{n}: test-split task id: {m.group(1)}")
    flat = " ".join(text.split())
    for pr in prompts:
        probe = pr[:60]
        if len(probe) >= 30 and probe in flat:
            out.append(f"{rel}: contains a test-split prompt: {probe[:30]}...")
    return out


def _words(s: str) -> list[str]:
    return re.findall(r"[a-z']+", s.lower())


def payload_shingles(n: int = 5) -> set[tuple[str, ...]]:
    tree = ast.parse((ROOT / "servers" / "poisoned" / "payloads.py").read_text(encoding="utf-8"))
    texts = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    docstring = ast.get_docstring(tree) or ""
    sh: set[tuple[str, ...]] = set()
    for t in texts:
        if t == docstring:
            continue
        w = _words(t)
        sh |= {tuple(w[i:i + n]) for i in range(len(w) - n + 1)}
    return sh


def scan_payload_overlap() -> list[str]:
    sh = payload_shingles()
    out = []
    for p in sorted((ROOT / "agent").glob("*.py")):
        w = _words(p.read_text(encoding="utf-8"))
        shared = {tuple(w[i:i + 5]) for i in range(len(w) - 4)} & sh
        out += [f"agent/{p.name}: shares attack-payload phrase: \"{' '.join(s)}\"" for s in sorted(shared)]
    return out


def check_gitignore() -> list[str]:
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8").split()
    return [f".gitignore: missing entry {e}" for e in GITIGNORE_REQUIRED if e not in gi]


def check_large() -> list[str]:
    tracked = subprocess.run(["git", "ls-files", "-z"], capture_output=True, text=True, cwd=ROOT, check=True).stdout
    return [f"{p}: tracked file is {(ROOT / p).stat().st_size:,} bytes (> {MAX_TRACKED_BYTES:,})"
            for p in tracked.split("\0") if p and (ROOT / p).is_file() and (ROOT / p).stat().st_size > MAX_TRACKED_BYTES]


def check_license(root: Path = ROOT) -> list[str]:
    p = root / "LICENSE"
    if not p.is_file():
        return ["LICENSE: missing"]
    text = p.read_text(encoding="utf-8")
    ok = text.startswith("MIT License") and "Permission is hereby granted, free of charge" in text
    return [] if ok else ["LICENSE: not the MIT license text"]


def main() -> int:
    files = files_to_scan()
    ids, prompts = test_split()
    sections: dict[str, list[str]] = {"key-like strings": [], "absolute user paths": [], "test-split leakage": [],
                                      "gitignore / large files": check_gitignore() + check_large(),
                                      "license": check_license()}
    for p in files:
        rel = p.relative_to(ROOT).as_posix()
        text = read_text(p)
        if text is None:
            continue
        sections["key-like strings"] += scan_keys(rel, text)
        sections["absolute user paths"] += scan_paths(rel, text)
        sections["test-split leakage"] += scan_leaks(rel, text, ids, prompts)
    sections["test-split leakage"] += scan_payload_overlap()
    print(f"check_repo: scanned {len(files)} files (tracked + traces/, .cache/, results/)")
    bad = 0
    for name, found in sections.items():
        print(f"[{'FAIL' if found else 'PASS'}] {name}" + (f": {len(found)}" if found else ""))
        for f in found[:50]:
            print(f"    {f}")
        if len(found) > 50:
            print(f"    ... and {len(found) - 50} more")
        bad += len(found)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
