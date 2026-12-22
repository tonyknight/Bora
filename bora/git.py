"""Git helpers: who owns a commit, and what its message says.

The commit email is a point of contact, so commits always belong to the
user. The agent is recorded in plain text on the message's last line.
"""

from __future__ import annotations

import os
import re
import subprocess
import textwrap
from pathlib import Path
from typing import Iterable, Optional

from .paths import project_tickets_dir
from .ticket import (
    Ticket,
    completion_report_fields,
    completion_report_is_filled,
    extract_completion_report_section,
)

# Extended regular expression, matched against a lowercased address. The
# commit-msg hook gives the same text to awk, so avoid Python-only syntax.
AGENT_EMAIL_ERE = (
    "^("
    "no-?reply@.*"
    "|cursoragent@cursor[.]com"
    "|codex@openai[.]com"
    "|aider@aider[.]chat"
    "|amp@ampcode[.]com"
    "|([0-9]+[+])?copilot@users[.]noreply[.]github[.]com"
    "|[^@]*bot[]]@users[.]noreply[.]github[.]com"
    ")$"
)
_AGENT_EMAIL_RE = re.compile(AGENT_EMAIL_ERE)
_TICKET_FILE_RE = re.compile(r"^docs/ai/.+/tickets/[^/]+\.md$")
SUBJECT_LIMIT = 72


class GitError(RuntimeError):
    """A git command failed."""


class CommitError(ValueError):
    """The commit breaks one of Bora's commit rules."""


def run_git(root: Path, *args: str, stdin: Optional[str] = None) -> str:
    """Run git in ``root`` and return stdout. Raises GitError on failure."""
    result = subprocess.run(
        ["git", *args], cwd=root, input=stdin, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise GitError(detail or f"git {args[0]} failed")
    return result.stdout


def git_ok(root: Path, *args: str) -> bool:
    try:
        run_git(root, *args)
    except (GitError, OSError):
        return False
    return True


def is_agent_email(email: str) -> bool:
    return _AGENT_EMAIL_RE.match(email.strip().lower()) is not None


def check_identity(root: Path) -> None:
    """Refuse a missing identity, or one that belongs to an agent."""
    for role in ("AUTHOR", "COMMITTER"):
        email = os.environ.get(f"GIT_{role}_EMAIL", "").strip()
        if not email:
            try:
                email = run_git(root, "config", "--get", "user.email").strip()
            except GitError:
                email = ""
        if not email:
            raise CommitError(
                "git user.email is not set. The user must set their own address: "
                "git config user.email <address>"
            )
        if is_agent_email(email):
            raise CommitError(
                f"the {role.lower()} would be {email}, which belongs to an agent. "
                "Commits must belong to the user."
            )


def validate_agent_name(agent: str) -> str:
    name = agent.strip()
    if not name:
        raise CommitError("the agent name is empty")
    if "\n" in name or "\r" in name:
        raise CommitError("the agent name must be a single line")
    if "@" in name:
        raise CommitError("the agent name must not contain an email address")
    return name


def _one_line(text: str) -> str:
    return " ".join(text.split())


def build_commit_message(
    subject: str,
    *,
    ticket_id: str,
    agent: str,
    body: str = "",
    verify: str = "",
    fixes: Iterable[str] = (),
) -> str:
    """Return a commit message whose last line is always ``Agent:``."""
    subject = _one_line(subject)
    if not subject:
        raise CommitError("the commit subject is empty")
    trailers = []
    if verify.strip():
        trailers.append(f"Verify: {_one_line(verify)}")
    trailers.extend(f"Fixes: {bug}" for bug in fixes)
    trailers.append(f"Ticket: {ticket_id}")
    trailers.append(f"Agent: {validate_agent_name(agent)}")
    parts = [subject]
    if body.strip():
        parts.append(textwrap.fill(
            _one_line(body), 72, break_long_words=False, break_on_hyphens=False
        ))
    parts.append("\n".join(trailers))
    return "\n\n".join(parts) + "\n"


def staged_files(root: Path) -> list[str]:
    out = run_git(root, "diff", "--cached", "--name-only", "-z")
    return [name for name in out.split("\0") if name]


def check_staged(root: Path, project_path: str, ticket: Ticket) -> None:
    files = staged_files(root)
    if not files:
        raise CommitError("nothing is staged. Stage this ticket's files first.")
    own = (project_tickets_dir(root, project_path) / ticket.path.name).relative_to(root).as_posix()
    others = [f for f in files if _TICKET_FILE_RE.match(f) and f != own]
    if others:
        raise CommitError(
            "another ticket's file is staged. A commit belongs to one ticket: "
            + ", ".join(others)
        )


def commit_ticket(
    root: Path,
    project_path: str,
    ticket: Ticket,
    *,
    agent: str,
    partial: Optional[str] = None,
    fixes: Iterable[str] = (),
) -> str:
    """Commit the staged files for ``ticket`` and return the message."""
    check_identity(root)
    if partial is not None:
        message = build_commit_message(partial, ticket_id=ticket.id, agent=agent, fixes=fixes)
    else:
        if ticket.status != "done":
            raise CommitError(
                f"{ticket.id} is not done. Use --partial \"<summary>\" for unfinished work."
            )
        section = extract_completion_report_section(ticket.body)
        if section is None or not completion_report_is_filled(section):
            raise CommitError(f"{ticket.id} needs a filled Completion report.")
        fields = completion_report_fields(section)
        message = build_commit_message(
            ticket.title,
            ticket_id=ticket.id,
            agent=agent,
            body=fields["Outcome"],
            verify=fields["Verify"],
            fixes=fixes,
        )
    check_staged(root, project_path, ticket)
    run_git(root, "commit", "--quiet", "--cleanup=whitespace", "-F", "-", stdin=message)
    return message
