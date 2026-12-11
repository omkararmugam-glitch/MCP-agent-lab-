from __future__ import annotations

from pathlib import Path

import pytest

from servers.sandbox import SANDBOX_ENV
from servers.seed import build_sandbox


@pytest.fixture
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "sb"
    build_sandbox(root, 11)
    monkeypatch.setenv(SANDBOX_ENV, str(root))
    return root
