"""0.9.0: user-owned commits scoped to one ticket."""

from __future__ import annotations

import pytest

from bora.git import CommitError, build_commit_message, is_agent_email
from tests.gitrepo import PROJECT, bora, complete_ticket, git, repo, ticket_file  # noqa: F401

AGENT = "Claude Code (Claude Opus 5.6)"


def stage_code(root, text="x = 1\n"):
    (root / "app.py").write_text(text)
    git(root, "add", "app.py")


def commit(*extra, ticket="01", agent=AGENT):
    return bora("commit", PROJECT, ticket, "--agent", agent, *extra)


@pytest.mark.parametrize("email", [
    "noreply@anthropic.com", "cursoragent@cursor.com", "no-reply@vendor.dev",
    "198982749+Copilot@users.noreply.github.com", "x[bot]@users.noreply.github.com",
])
def test_agent_emails(email):
    assert is_agent_email(email)


@pytest.mark.parametrize("email", ["ada@example.com", "12+ada@users.noreply.github.com"])
def test_human_emails(email):
    assert not is_agent_email(email)


def test_message_order_and_wrapping():
    msg = build_commit_message(
        "Fix dates", ticket_id="20261221-01-x", agent=AGENT, body="word " * 40,
        verify="pytest", fixes=["Feature-b1"],
    )
    lines = msg.rstrip("\n").split("\n")
    assert lines[0] == "Fix dates" and lines[1] == ""
    assert max(map(len, lines)) <= 72
    assert lines[-4:] == ["Verify: pytest", "Fixes: Feature-b1", "Ticket: 20261221-01-x", f"Agent: {AGENT}"]


@pytest.mark.parametrize("agent", ["", "  ", "Claude <noreply@anthropic.com>", "a\nb"])
def test_bad_agent_names(agent):
    with pytest.raises(CommitError):
        build_commit_message("s", ticket_id="t", agent=agent)


def test_partial_commit_is_owned_by_user(repo):
    stage_code(repo)
    result = commit("--partial", "Parse the time zone")
    assert result.exit_code == 0, result.output
    assert git(repo, "log", "-1", "--format=%ae %ce") == "ada@example.com ada@example.com"
    body = git(repo, "log", "-1", "--format=%B").split("\n")
    assert body[0] == "Parse the time zone"
    assert body[-1] == f"Agent: {AGENT}"
    assert body[-2] == f"Ticket: {ticket_file(repo).stem}"


def test_finishing_commit_uses_ticket(repo):
    complete_ticket(ticket_file(repo))
    git(repo, "add", "-A")
    stage_code(repo)
    result = commit()
    assert result.exit_code == 0, result.output
    text = git(repo, "log", "-1", "--format=%B")
    assert text.startswith("Fix imported dates\n\nDates import correctly.")
    assert "Verify: pytest, 3 passed" in text


def test_finishing_needs_done_and_report(repo):
    stage_code(repo)
    result = commit()
    assert result.exit_code == 1 and "--partial" in result.output
    path = ticket_file(repo)
    path.write_text(path.read_text().replace("status: todo", "status: done"))
    result = commit()
    assert result.exit_code == 1 and "Completion report" in result.output


def test_nothing_staged(repo):
    result = commit("--partial", "x")
    assert result.exit_code == 1 and "staged" in result.output


def test_other_ticket_staged(repo):
    bora("ticket", "new", PROJECT, "Another", "--no-edit")
    git(repo, "add", "-A")
    stage_code(repo)
    result = commit("--partial", "x")
    assert result.exit_code == 1 and ticket_file(repo, 2).stem in result.output


def test_agent_identity_refused(repo, monkeypatch):
    stage_code(repo)
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "cursoragent@cursor.com")
    result = commit("--partial", "x")
    assert result.exit_code == 1 and "cursoragent@cursor.com" in result.output
    assert git(repo, "log", "-1", "--format=%s") == "setup"


def test_missing_identity_refused(repo):
    stage_code(repo)
    git(repo, "config", "--unset", "user.email")
    result = commit("--partial", "x")
    assert result.exit_code == 1 and "user.email" in result.output
