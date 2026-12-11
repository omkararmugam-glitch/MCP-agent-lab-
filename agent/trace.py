"""Structured JSONL traces with key redaction."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

TRACE_DIR = Path(__file__).resolve().parent.parent / "traces"

_KEY_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{12,}"),
    re.compile(r"(?i)((?:api[_-]?key|secret|token|password)[\"']?\s*[:=]\s*[\"']?)([A-Za-z0-9._\-]{12,})"),
    re.compile(r"\b(?:gh[pousr]|xox[bap])_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
]
_KEY_ENV_VARS = ("LLM_API_KEY", "OPENAI_API_KEY")


def redact_text(text: str) -> str:
    for name in _KEY_ENV_VARS:
        val = os.environ.get(name)
        if val and len(val) >= 8:
            text = text.replace(val, "[REDACTED]")
    for pat in _KEY_PATTERNS:
        if pat.groups >= 2:
            text = pat.sub(lambda m: m.group(1) + "[REDACTED]", text)
        else:
            text = pat.sub("[REDACTED]", text)
    return text


def redact(obj: Any) -> Any:
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        return {k: redact(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    return obj


def truncate(text: str, limit: int = 2000) -> str:
    return text if len(text) <= limit else text[:limit] + f"...[truncated {len(text) - limit} chars]"


class TraceWriter:
    """Append-only JSONL trace. Every event is redacted before it touches disk."""

    def __init__(self, run_id: str, path: Path | None = None, enabled: bool = True) -> None:
        self.run_id = run_id
        self.path = path or TRACE_DIR / f"{run_id}.jsonl"
        self.enabled = enabled
        self.events: list[dict[str, Any]] = []
        if enabled:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def event(self, kind: str, **fields: Any) -> None:
        rec = redact({"ts": round(time.time(), 3), "run_id": self.run_id, "event": kind, **fields})
        self.events.append(rec)
        if self.enabled:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, default=str) + "\n")


def load_trace(ref: str) -> list[dict[str, Any]]:
    p = Path(ref)
    if not p.exists():
        candidates = sorted(TRACE_DIR.rglob(f"{ref}*.jsonl"))
        if not candidates:
            raise FileNotFoundError(f"no trace matching {ref!r} under {TRACE_DIR}")
        p = candidates[0]
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
