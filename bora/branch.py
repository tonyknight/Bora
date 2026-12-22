"""Infer ReleaseTrain/Feature branch names from the project path."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .git import GitError, git_ok, run_git
from .paths import parse_project_path, project_file
from .routing import briefing_frontmatter


class BranchError(ValueError):
    """The branch cannot be chosen or created without the user."""


@dataclass
class BranchPlan:
    name: str
    exists: bool  # as a local branch
    reason: str


def ref_component(text: str) -> str:
    """Make one path segment usable in a git ref, keeping its case."""
    text = re.sub(r"[\s~^:?*\[\]\\\x00-\x1f\x7f]+", "", text)
    text = re.sub(r"\.{2,}", ".", text).replace("@{", "")
    text = re.sub(r"\.lock$", "", text)
    return text.strip(".-") or "project"


def train_and_feature(project_path: str) -> tuple[str, str]:
    """The last two segments, skipping parking folders such as ``~Backlog``."""
    segments = [s for s in parse_project_path(project_path) if not s.startswith("~")]
    if len(segments) < 2:
        raise BranchError(f"{project_path} has no release train and feature")
    return ref_component(segments[-2]), ref_component(segments[-1])


def legacy_branch(project_path: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", project_path.lower()).strip("-")
    return f"bora/{slug}"


def _branches(root: Path) -> list[tuple[str, int, bool]]:
    """Every (branch, commit time, is_local), without the remote's name."""
    remotes = sorted(run_git(root, "remote").split(), key=len, reverse=True)
    out = run_git(
        root, "for-each-ref", "--format=%(refname)%09%(committerdate:unix)",
        "refs/heads", "refs/remotes",
    )
    found = []
    for line in out.splitlines():
        ref, _, stamp = line.partition("\t")
        when = int(stamp or 0)
        if ref.startswith("refs/heads/"):
            found.append((ref[len("refs/heads/"):], when, True))
            continue
        rest = ref[len("refs/remotes/"):]
        remote = next((r for r in remotes if rest.startswith(r + "/")), None)
        if remote and rest != f"{remote}/HEAD":
            found.append((rest[len(remote) + 1:], when, False))
    return found


def branch_exists(root: Path, name: str) -> bool:
    return git_ok(root, "show-ref", "--verify", "--quiet", f"refs/heads/{name}")


def current_branch(root: Path) -> str:
    """The checked-out branch, or an empty string when HEAD is detached."""
    return run_git(root, "branch", "--show-current").strip()


def infer_branch(root: Path, project_path: str) -> BranchPlan:
    recorded = briefing_frontmatter(root, project_path).get("feature_branch")
    if recorded:
        return BranchPlan(str(recorded), branch_exists(root, str(recorded)), "recorded on the briefing")

    train, feature = train_and_feature(project_path)
    branches = _branches(root)
    local = {name for name, _, is_local in branches if is_local}
    legacy = legacy_branch(project_path)
    if legacy in local:
        return BranchPlan(legacy, True, "existing branch from an earlier Bora version")

    style = re.compile(rf"^(?:\d{{4}}-)?{re.escape(train)}$", re.IGNORECASE)
    in_train = [b for b in branches if style.match(b[0].split("/", 1)[0])]
    same = [b for b in in_train if b[0].partition("/")[2].lower() == feature.lower()]
    if same:
        name = max(same, key=lambda b: (b[1], b[2]))[0]
        return BranchPlan(name, name in local, "existing feature branch")

    latest: dict[str, int] = {}
    for name, when, _ in in_train:
        prefix = name.split("/", 1)[0]
        latest[prefix] = max(when, latest.get(prefix, 0))
    if latest:
        newest = max(latest.values())
        winners = sorted(p for p, when in latest.items() if when == newest)
        if len(winners) > 1:
            raise BranchError(
                f"release train styles are tied: {', '.join(winners)}. "
                "Ask the user, then pass --use <branch>."
            )
        prefix, reason = winners[0], "most recently used release train style"
    else:
        prefix, reason = train, "no existing branches in this release train"

    name = f"{prefix}/{feature}"
    names = {b[0] for b in branches}
    if prefix in names:
        raise BranchError(
            f"a branch named {prefix} exists, so git cannot create {name}. "
            "A release train always includes a feature; ask the user how to rename it."
        )
    nested = sorted(n for n in names if n.startswith(name + "/"))
    if nested:
        raise BranchError(f"{nested[0]} exists, so git cannot create {name}. Ask the user.")
    return BranchPlan(name, False, reason)


def set_briefing_fields(root: Path, project_path: str, fields: dict[str, Any]) -> None:
    """Set frontmatter keys on the briefing without reformatting the rest."""
    path = project_file(root, project_path)
    text = path.read_text(encoding="utf-8")
    match = re.match(r"\A---[ \t]*\n(.*?\n)---[ \t]*\n", text, re.DOTALL)
    if match is None:
        raise BranchError(f"{path.name} has no YAML frontmatter")
    block = match.group(1)
    for key, value in fields.items():
        line = yaml.safe_dump({key: value}, allow_unicode=True, width=10_000)
        pattern = re.compile(rf"^{re.escape(key)}:.*\n", re.MULTILINE)
        if pattern.search(block):
            block = pattern.sub(lambda _: line, block, count=1)
        else:
            block += line
    path.write_text(text[: match.start(1)] + block + text[match.end(1):], encoding="utf-8")


def use_branch(root: Path, project_path: str, name: str) -> bool:
    """Work on ``name`` in this folder. Returns True if it was created."""
    if not git_ok(root, "check-ref-format", "--branch", name):
        raise BranchError(f"{name!r} is not a valid branch name")
    before = current_branch(root)
    created = False
    if before != name:
        if run_git(root, "status", "--porcelain").strip():
            raise BranchError("there are uncommitted changes. Commit or stash them first.")
        remote = any(b == name for b, _, is_local in _branches(root) if not is_local)
        created = not branch_exists(root, name) and not remote
        try:
            run_git(root, "switch", *(["-c"] if created else []), name)
        except GitError as exc:
            raise BranchError(str(exc)) from exc
    fields: dict[str, Any] = {"feature_branch": name, "worktree": False}
    if before and before != name and not briefing_frontmatter(root, project_path).get("origin_branch"):
        fields = {"origin_branch": before, **fields}
    set_briefing_fields(root, project_path, fields)
    return created
