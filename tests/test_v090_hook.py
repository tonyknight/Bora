"""0.9.0: the commit-msg hook keeps agents out of the author fields."""

from __future__ import annotations

import os
import subprocess

import pytest

from bora.hook import MARKER, install_hook
from tests.gitrepo import PROJECT, bora, git, repo  # noqa: F401

CURSOR = "Co-authored-by: Cursor <cursoragent@cursor.com>"
CLAUDE = "Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
HUMAN = "Co-authored-by: Grace <grace@example.com>"


def commit(root, message, *args):
    git(root, "commit", "-q", "--allow-empty", "-m", message, *args)
    return git(root, "log", "-1", "--format=%B")


@pytest.fixture
def hooked(repo):
    assert (repo / ".git/hooks/commit-msg").exists()  # installed by init
    return repo


def test_agent_coauthors_become_agent_line(hooked):
    text = commit(hooked, f"Work\n\n{HUMAN}\n{CURSOR}\n{CLAUDE}")
    assert text == f"Work\n\n{HUMAN}\nAgent: Cursor, Claude Opus 5"


def test_agent_line_moves_last_and_is_not_duplicated(hooked):
    text = commit(hooked, f"Work\n\nTicket: t-1\nAgent: Claude Code\n{HUMAN}\n{CURSOR}")
    assert text == f"Work\n\nTicket: t-1\n{HUMAN}\nAgent: Claude Code"


def test_agent_paragraph_after_body(hooked):
    assert commit(hooked, f"Work\n\nSome detail.\n\n{CURSOR}") == "Work\n\nSome detail.\n\nAgent: Cursor"


def test_subject_only_gets_blank_line(hooked):
    assert commit(hooked, f"Work\n{CURSOR}") == "Work\n\nAgent: Cursor"


def test_human_commit_unchanged(hooked):
    text = f"Work\n\nBody  with   spacing\n\n{HUMAN}"
    assert commit(hooked, text) == text


def test_agent_email_in_agent_line_removed(hooked):
    assert commit(hooked, "Work\n\nAgent: Claude <noreply@anthropic.com>") == "Work\n\nAgent: Claude"


def test_agent_author_rejected(hooked):
    result = subprocess.run(
        ["git", "commit", "--allow-empty", "-m", "x", "--author", "Cursor <cursoragent@cursor.com>"],
        cwd=hooked, capture_output=True, text=True,
    )
    assert result.returncode != 0 and "agent" in result.stderr


def test_verbose_scissors_section_is_kept_last(hooked, tmp_path):
    msg = tmp_path / "m"
    msg.write_text(f"Work\n\n{CURSOR}\n# ------------------------ >8 ------------------------\ndiff\n")
    subprocess.run([str(hooked / ".git/hooks/commit-msg"), str(msg)], cwd=hooked, check=True)
    text = msg.read_text()
    assert text.index("Agent: Cursor") < text.index(">8") < text.index("diff")


def test_existing_hook_untouched(repo):
    hook = repo / ".git/hooks/commit-msg"
    hook.write_text("#!/bin/sh\nexit 0\n")
    result = install_hook(repo)
    assert result.action == "blocked" and "bora/commit-msg" in result.advice
    assert hook.read_text() == "#!/bin/sh\nexit 0\n"
    assert (repo / ".git/bora/commit-msg").exists()


def test_custom_hooks_path_untouched(repo, tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    git(repo, "config", "core.hooksPath", str(shared))
    assert install_hook(repo).action == "blocked"
    assert list(shared.iterdir()) == []


def test_upgrade_refreshes_and_dry_run_does_not(repo):
    hook = repo / ".git/hooks/commit-msg"
    hook.write_text(f"#!/bin/sh\n# {MARKER}\nold\n")
    bora("upgrade", "--dry-run")
    assert "old" in hook.read_text()
    assert bora("upgrade", "--agents-only").exit_code == 0
    assert "old" not in hook.read_text()
    assert os.access(hook, os.X_OK)


def test_no_git_repo(tmp_path):
    assert install_hook(tmp_path).action == "skipped"


def test_hook_applies_in_worktrees(hooked, tmp_path):
    tree = tmp_path / "tree"
    git(hooked, "worktree", "add", "-q", "-b", "side", str(tree))
    assert commit(tree, f"Work\n\n{CURSOR}").endswith("Agent: Cursor")


BODY = "Turns names into an\nAgent: line in the body."


@pytest.mark.parametrize("message,expected", [
    (f"Work\n\n{BODY}\n\nTicket: t\nAgent: X", f"Work\n\n{BODY}\n\nTicket: t\nAgent: X"),
    (f"Work\n\n{BODY}\n\nTicket: t\n{CURSOR}", f"Work\n\n{BODY}\n\nTicket: t\nAgent: Cursor"),
    (f"Work\n\n{BODY}", f"Work\n\n{BODY}"),
    ("Agent: rename the class", "Agent: rename the class"),
])
def test_body_lines_starting_with_agent_are_kept(hooked, message, expected):
    assert commit(hooked, message) == expected


@pytest.mark.parametrize("extra", [HUMAN, CURSOR])
def test_agent_line_found_above_a_separate_trailer_paragraph(hooked, extra):
    text = commit(hooked, f"Work\n\nTicket: t\nAgent: X\n\n{extra}")
    assert text.endswith("\nAgent: X") and text.count("Agent:") == 1


def test_agent_line_directly_under_subject(hooked):
    assert commit(hooked, f"Work\nAgent: X\n{CURSOR}") == "Work\n\nAgent: X"
