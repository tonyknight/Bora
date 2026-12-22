"""Read commits back: check ownership rules, and find a ticket's work."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .bugs import FILENAME
from .git import GitError, git_ok, is_agent_email, run_git
from .lint import LintIssue
from .paths import project_tickets_dir
from .routing import briefing_frontmatter
from .ticket import load_all_tickets

GITHUB_WEB = "noreply@github.com"  # committer of merges made on the website
_COAUTHOR_RE = re.compile(r"^co-authored-by:.*<([^>]*)>", re.IGNORECASE | re.MULTILINE)
_TICKET_RE = re.compile(r"^Ticket:[ \t]*(\S+)[ \t]*$", re.MULTILINE)
_AGENT_RE = re.compile(r"^Agent:.*$", re.MULTILINE)
_FORMAT = "%H%x1f%ae%x1f%ce%x1f%B%x1e"


@dataclass
class Commit:
    sha: str
    author: str
    committer: str
    message: str

    @property
    def trailers(self) -> str:
        """The last paragraph. Body text can wrap to look like a trailer."""
        return re.split(r"\n[ \t]*\n", self.message.strip())[-1]

    @property
    def tickets(self) -> list[str]:
        return list(dict.fromkeys(_TICKET_RE.findall(self.trailers)))


def read_commits(root: Path, *revisions: str) -> list[Commit]:
    out = run_git(root, "log", "--no-merges", f"--format={_FORMAT}", *revisions, "--")
    return [Commit(*item.strip("\n").split("\x1f", 3)) for item in out.split("\x1e") if item.strip()]


def _problems(commit: Commit) -> list[str]:
    found = []
    if is_agent_email(commit.author):
        found.append(f"the author is an agent ({commit.author})")
    if is_agent_email(commit.committer) and commit.committer != GITHUB_WEB:
        found.append(f"the committer is an agent ({commit.committer})")
    for email in _COAUTHOR_RE.findall(commit.message):
        if is_agent_email(email):
            found.append(f"an agent is listed as co-author ({email})")
    if len(commit.tickets) > 1:
        found.append("it names more than one ticket")
    agents = _AGENT_RE.findall(commit.trailers)
    if agents:
        if commit.trailers.splitlines()[-1] != agents[-1] or len(agents) > 1:
            found.append("Agent: must appear once, on the last line")
        if any("@" in line for line in agents):
            found.append("Agent: must not contain an email address")
    return found


def lint_commits(root: Path, project_path: str) -> list[LintIssue]:
    """Check commits on the feature branch since it left its origin branch."""
    briefing = briefing_frontmatter(root, project_path)
    origin, feature = briefing.get("origin_branch"), briefing.get("feature_branch")
    if not origin or not feature or origin == feature:
        return []
    if not all(git_ok(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{b}") for b in (origin, feature)):
        return []
    known = {t.id for t in load_all_tickets(project_tickets_dir(root, project_path))}
    issues = []
    for commit in read_commits(root, f"refs/heads/{origin}..refs/heads/{feature}"):
        where = Path(f"commit {commit.sha[:7]}")
        issues.extend(LintIssue(where, "error", problem) for problem in _problems(commit))
        issues.extend(
            LintIssue(where, "warning", f"names a ticket this project does not have: {t}")
            for t in commit.tickets if t not in known
        )
    return issues


def ticket_files(root: Path, project_path: str) -> dict[str, set[str]]:
    """Map ticket id to the files changed by its own commits.

    Project docs and the bug backlog are left out: they record the work.
    """
    feature = briefing_frontmatter(root, project_path).get("feature_branch")
    revisions = ["HEAD"]
    if feature and git_ok(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{feature}"):
        revisions.append(f"refs/heads/{feature}")
    known = {t.id for t in load_all_tickets(project_tickets_dir(root, project_path))}
    found: dict[str, set[str]] = {}
    try:
        for commit in read_commits(root, *revisions):
            for ticket in known.intersection(commit.tickets):
                names = run_git(root, "show", "--format=", "--name-only", "-z", commit.sha).split("\0")
                files = {n.strip("\n") for n in names if n.strip("\n")}
                found.setdefault(ticket, set()).update(
                    f for f in files if not f.startswith("docs/ai/") and not f.endswith(FILENAME)
                )
    except (GitError, OSError):
        return {}
    return found
