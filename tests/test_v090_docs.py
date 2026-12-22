"""0.9.0: skills, AGENTS.md, templates, and README teach the new git rules."""

from __future__ import annotations

from pathlib import Path

import pytest

from bora.skill_pack import SKILL_TEMPLATES
from bora.templates import AGENTS_MD, REQUIREMENTS_MD_TEMPLATE

README = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
ALL = {**SKILL_TEMPLATES, "AGENTS.md": AGENTS_MD, "Requirements": REQUIREMENTS_MD_TEMPLATE, "README": README}


def flat(text):
    return " ".join(text.split())


@pytest.mark.parametrize("name", sorted(ALL))
@pytest.mark.parametrize("old", [
    "{ticket-id} {task-id}", "One commit per plan task", "Each task is one commit",
    "bora/<project_path-as-slug>", "consent once", "Consent (once per project)", "worktree consent",
])
def test_old_rules_are_gone(name, old):
    assert old not in flat(ALL[name])


@pytest.mark.parametrize("name,phrases", {
    "bora": ["bora dev commit", "Backlog_Bugs.md", "bora dev bug add"],
    "bora-tdd": ["bora dev commit", "--partial", "bora dev bug add"],
    "bora-plan": ["one ticket"],
    "bora-execute": ["bora dev worktree create", "bora dev commit", "before starting the next ticket", "Status.md"],
    "bora-worktree": ["ReleaseTrain/Feature", "bora dev worktree create", "adopt", "clean", "Never invent", "--use"],
    "bora-review": ["Ticket: <ticket-id>", "Backlog_Bugs.md"],
    "bora-debug": ["bora dev bug add", "Ask the user"],
    "bora-finish": ["bora dev bug list", "squash", "bora dev worktree clean", "bora dev bug carry"],
    "AGENTS.md": ["bora dev commit", "Agent:", "Backlog_Bugs.md", "feature_branch", "ReleaseTrain/Feature", "~Backlog"],
    "Requirements": ["Agent:", "one ticket"],
    "README": ["bora dev commit", "bora dev worktree", "bora dev branch", "bora dev bug", "Backlog_Bugs.md", "0.8.0 → 0.9.0"],
}.items())
def test_new_rules_are_present(name, phrases):
    for phrase in phrases:
        assert phrase in flat(ALL[name]), (name, phrase)


def test_agents_never_credit_themselves():
    for name in ("bora", "AGENTS.md"):
        assert "Co-authored-by" in ALL[name] and "never" in ALL[name].lower()
