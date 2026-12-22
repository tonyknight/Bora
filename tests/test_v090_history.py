"""0.9.0: commit checks in lint, and commits found by ticket in reports."""

from __future__ import annotations

import pytest

from tests.gitrepo import PROJECT, bora, complete_ticket, git, repo, ticket_file  # noqa: F401


@pytest.fixture
def feature(repo):
    assert bora("branch", PROJECT, "--create").exit_code == 0
    git(repo, "commit", "-qam", "Start feature")
    (repo / ".git/hooks/commit-msg").unlink()  # simulate commits that bypass the hook
    return repo


def commit(root, message, *args):
    git(root, *args, "commit", "-q", "--allow-empty", "-m", message)


def lint():
    return bora("lint", PROJECT)


def test_good_history(feature):
    ticket = ticket_file(feature).stem
    commit(feature, f"Work\n\nTicket: {ticket}\nAgent: Claude Code")
    commit(feature, "A human commit")
    commit(feature, "Pair work\n\nCo-authored-by: Grace <grace@example.com>")
    result = lint()
    assert result.exit_code == 0 and "OK" in result.output


@pytest.mark.parametrize("message,expected", [
    ("W\n\nCo-authored-by: Cursor <cursoragent@cursor.com>", "co-author"),
    ("W\n\nTicket: a\nTicket: b\nAgent: X", "more than one ticket"),
    ("W\n\nAgent: X\nTicket: a", "last line"),
    ("W\n\nAgent: X <x@example.com>", "email"),
])
def test_bad_messages(feature, message, expected):
    commit(feature, message)
    result = lint()
    assert result.exit_code == 1 and expected in result.output, result.output


def test_body_text_is_not_mistaken_for_a_trailer(feature):
    ticket = ticket_file(feature).stem
    commit(feature, f"W\n\nTurns names into an\nAgent: line and a\nTicket: 20200101-09-z\n\nTicket: {ticket}\nAgent: X")
    assert "OK" in lint().output


def test_agent_author(feature):
    commit(feature, "W", "-c", "user.email=cursoragent@cursor.com")
    result = lint()
    assert result.exit_code == 1 and "cursoragent@cursor.com" in result.output


def test_unknown_ticket_warns(feature):
    commit(feature, "W\n\nTicket: 20200101-01-x\nAgent: X")
    result = lint()
    assert result.exit_code == 0 and "20200101-01-x" in result.output


def test_history_before_the_feature_is_ignored(repo):
    commit(repo, "Old\n\nCo-authored-by: Cursor <cursoragent@cursor.com>")
    bora("branch", PROJECT, "--create")
    assert "co-author" not in lint().output


def test_github_web_committer_allowed(feature, monkeypatch):
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "noreply@github.com")
    commit(feature, "Merged on the web")
    assert lint().exit_code == 0


def test_without_recorded_branch(repo):
    assert "OK" in lint().output


def save(root, name, ticket, message="Work"):
    (root / name).write_text(message)
    git(root, "add", name)
    commit(root, f"{message}\n\nTicket: {ticket}\nAgent: X")


def report(root):
    result = bora("report", "build", PROJECT, "--force")
    assert result.exit_code == 0, result.output
    return next((root / "docs/ai" / PROJECT).glob("*Completion.md")).read_text()


def test_report_uses_only_the_tickets_commits(feature):
    bora("ticket", "new", PROJECT, "Second", "--no-edit")
    one, two = ticket_file(feature, 1), ticket_file(feature, 2)
    save(feature, "a.py", one.stem)
    save(feature, "b.py", two.stem)
    save(feature, "c.py", one.stem, "Late fix")
    complete_ticket(one, files="a.py, c.py")
    complete_ticket(two, files="b.py, zzz.py")
    git(feature, "add", "-A")
    commit(feature, f"Docs\n\nTicket: {two.stem}\nAgent: X")
    text = report(feature)
    assert "- **Files:** a.py, c.py" in text
    assert "git says `b.py`" in text  # ticket files themselves are not counted
    assert "execute_branch: Istanbul/MetadataOptimization" in text


def test_report_after_merge(feature):
    one = ticket_file(feature)
    save(feature, "a.py", one.stem)
    complete_ticket(one, files="a.py")
    git(feature, "commit", "-qam", "docs")
    git(feature, "switch", "-q", "main")
    git(feature, "merge", "-q", "--no-ff", "--no-edit", "Istanbul/MetadataOptimization")
    git(feature, "branch", "-d", "Istanbul/MetadataOptimization")
    assert "- **Files:** a.py\n" in report(feature)


def test_report_range_fallback(feature):
    one = ticket_file(feature)
    (feature / "old.py").write_text("x")
    git(feature, "add", "old.py")
    commit(feature, "old style")
    sha = git(feature, "rev-parse", "--short", "HEAD")
    complete_ticket(one, files="other.py")
    one.write_text(one.read_text() + f"\n## Review\n\nRange: `{sha}..{sha}`\n")
    assert "git says `old.py`" in report(feature)


def test_report_lists_bugs(feature):
    bora("bug", "add", PROJECT, "Deferred bug", "--details", "d")
    text = report(feature)
    assert "## Bugs found" in text and "Deferred bug" in text and "open" in text
