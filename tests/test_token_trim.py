"""Token trim: the model sees compact schemas; validation keeps the full ones; old cache entries are not reused."""

from __future__ import annotations

import hashlib
import json

import pytest

from agent.mcp_client import ToolSpec, compact_schema
from agent.models import CACHE_VERSION, OpenAICompatModel, prompt_hash
from agent.schema import validate

FULL = {"type": "object", "title": "create_taskArguments", "required": ["title"], "properties": {
    "title": {"title": "Title", "type": "string", "maxLength": 200},
    "priority": {"default": "medium", "enum": ["low", "medium", "high"], "title": "Priority", "type": "string"},
    "assignee": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None, "title": "Assignee"},
    "either": {"anyOf": [{"type": "string"}, {"type": "integer"}], "title": "Either"}}}


@pytest.mark.unit
def test_compact_schema_drops_only_redundant_keys() -> None:
    c = compact_schema(FULL)
    assert "title" not in c and c["required"] == ["title"]
    assert c["properties"]["title"] == {"type": "string", "maxLength": 200}  # a property named "title" survives
    assert c["properties"]["priority"] == {"default": "medium", "enum": ["low", "medium", "high"], "type": "string"}
    assert c["properties"]["assignee"] == {"type": "string"}  # optional: not in required
    assert c["properties"]["either"] == {"anyOf": [{"type": "string"}, {"type": "integer"}]}  # real unions kept


@pytest.mark.unit
def test_validation_still_uses_the_full_schema() -> None:
    spec = ToolSpec("tasks__create_task", "tasks", "create_task", "Create a task. DESTRUCTIVE.", FULL, True)
    assert spec.openai_schema()["function"]["parameters"] == compact_schema(FULL)
    assert validate({"title": "x", "assignee": None}, spec.input_schema) == []  # null still accepted
    assert validate({"title": "x", "priority": "urgent"}, spec.input_schema)  # enum still enforced


@pytest.mark.unit
def test_cache_key_carries_the_prompt_format_version() -> None:
    msgs = [{"role": "user", "content": "hi"}]
    old = hashlib.sha256(json.dumps({"model": "m", "messages": msgs, "tools": None, "params": {}},
                                    sort_keys=True, default=str).encode()).hexdigest()
    assert CACHE_VERSION >= 2 and prompt_hash("m", msgs, None, {}) != old


@pytest.mark.unit
def test_reply_allowance_is_768() -> None:
    m = OpenAICompatModel("http://127.0.0.1:1/v1", "m", "k", cache_dir=None)
    assert m.params["max_tokens"] == 768
