"""bora init keeps the settings of an existing .bora/profile.json."""

import json

import pytest
from click.testing import CliRunner

from bora.cli import main
from bora.profile import CURRENT_VERSION, write_profile

EXISTING = {
    "version": "0.6.0",
    "profile": "dev",
    "initialized_at": "2026-01-01T00:00:00+00:00",
    "config": {"auto_archive": False, "research_log_mode": "full_interaction"},
    "custom": "kept",
}


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".bora").mkdir()
    return tmp_path


def profile_file(root):
    return root / ".bora" / "profile.json"


def test_second_project_leaves_profile_unchanged(root):
    # Formatting differs from Bora's own, so any rewrite would show.
    before = json.dumps(EXISTING)
    profile_file(root).write_text(before)
    result = CliRunner().invoke(main, ["dev", "init", "Istanbul/Two"])
    assert result.exit_code == 0, result.output
    assert profile_file(root).read_text() == before
    assert "Created .bora/profile.json" not in result.output


def test_first_project_creates_profile(root):
    result = CliRunner().invoke(main, ["dev", "init", "Istanbul/One"])
    assert result.exit_code == 0, result.output
    assert "Created .bora/profile.json" in result.output
    data = json.loads(profile_file(root).read_text())
    assert data["profile"] == "dev" and data["version"] == CURRENT_VERSION
    assert data["initialized_at"]


def test_changing_profile_type_keeps_other_settings(root):
    profile_file(root).write_text(json.dumps(EXISTING))
    result = CliRunner().invoke(main, ["write", "init", "--force"])
    assert result.exit_code == 0, result.output
    assert json.loads(profile_file(root).read_text()) == {**EXISTING, "profile": "write"}
    assert "Updated .bora/profile.json" in result.output


@pytest.mark.parametrize("content", ["{not json", "[]"])
def test_unreadable_profile_is_replaced(root, content):
    profile_file(root).write_text(content)
    write_profile(root, "dev")
    data = json.loads(profile_file(root).read_text())
    assert data["profile"] == "dev" and data["initialized_at"]
