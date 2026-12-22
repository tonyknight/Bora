"""Shared helpers for 0.9.0 tests: isolated repositories, never the real one."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from bora.cli import main

PROJECT = "Istanbul/MetadataOptimization"


def git(root: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise AssertionError(f"git {args} failed: {result.stderr}")
    return result.stdout.strip()


def bora(*args: str):
    return CliRunner().invoke(main, ["dev", *args])


def ticket_file(root: Path, number: int = 1, project: str = PROJECT) -> Path:
    tickets = root / "docs" / "ai" / project / "tickets"
    return next(p for p in sorted(tickets.glob("*.md")) if f"-{number:02d}-" in p.name)


def complete_ticket(path: Path, outcome: str = "Dates import correctly.", files: str = "app.py") -> None:
    text = path.read_text()
    for name, value in {
        "Outcome": outcome, "Files": files, "Errors": "none", "Verify": "pytest, 3 passed",
    }.items():
        text = text.replace(f"- **{name}:**\n", f"- **{name}:** {value}\n")
    path.write_text(text.replace("status: todo", "status: done"))


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A committed repository on `main` with one Bora project and no Orca."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / ".gitconfig"))
    for name in list(__import__("os").environ):
        if name.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_", "ORCA_")):
            monkeypatch.delenv(name)
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Ada User")
    git(root, "config", "user.email", "ada@example.com")
    monkeypatch.chdir(root)
    assert bora("init", PROJECT, "--no-routing").exit_code == 0
    assert bora("ticket", "new", PROJECT, "Fix imported dates", "--no-edit").exit_code == 0
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "setup")
    return root
