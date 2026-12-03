from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's own EI_* variables from leaking into tests."""
    import os

    for name in list(os.environ):
        if name.startswith("EI_"):
            monkeypatch.delenv(name)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A minimal project root: pyproject.toml with the right name, and a config dir."""
    root = tmp_path / "proj with spaces (1)"  # mirrors the real macOS folder name
    (root / "config").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "email-intelligence"\n')
    return root
