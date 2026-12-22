"""The tests must never touch the developer's own files."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from bora.skill import TOOLS

pwd = pytest.importorskip("pwd")  # the real home, whatever $HOME says


def test_home_is_temporary():
    real = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    assert Path.home().resolve() != real
    for tool in TOOLS.values():
        assert real / ".claude" not in tool.global_dir.resolve().parents
        assert Path.home() in tool.global_dir.parents, tool.key
