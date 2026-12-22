"""Named worktrees: one naming table for Orca and plain git.

Bora records the worktrees it creates in the shared .git directory. Cleanup
only ever considers recorded worktrees, and never forces a deletion.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

from .branch import (
    BranchError,
    branch_exists,
    current_branch,
    infer_branch,
    set_briefing_fields,
)
from .git import GitError, git_ok, run_git
from .hook import common_dir
from .paths import project_dir, project_file
from .routing import briefing_frontmatter

DOCS = Path("docs") / "ai"


class WorktreeError(ValueError):
    """The worktree cannot be created, adopted, or removed safely."""


@dataclass
class Record:
    """A worktree Bora created or adopted."""

    project: str
    branch: str
    path: str
    target: str  # the branch this one merges into
    start: str  # commit the work started from
    tool: str  # "orca" | "git"
    ticket: str = ""


@dataclass
class Tree:
    """One entry from `git worktree list`."""

    path: Path
    branch: str = ""
    locked: bool = False


# ---- names -----------------------------------------------------------------


def worktree_folder(branch: str) -> str:
    return branch.replace("/", "-")


def ticket_suffix(ticket_id: str) -> str:
    match = re.match(r"^\d{8}-\d+", ticket_id)
    return f"--{match.group(0) if match else ticket_id}"


def names(root: Path, project_path: str, ticket_id: str = "") -> tuple[str, str]:
    """Return (branch, folder) for a feature or one of its tickets."""
    branch = infer_branch(root, project_path).name
    if ticket_id:
        branch += ticket_suffix(ticket_id)
    return branch, worktree_folder(branch)


# ---- repository state ------------------------------------------------------


def list_trees(root: Path) -> list[Tree]:
    """Every worktree; the main checkout is always first."""
    trees: list[Tree] = []
    for line in run_git(root, "worktree", "list", "--porcelain").splitlines():
        key, _, value = line.partition(" ")
        if key == "worktree":
            trees.append(Tree(Path(value)))
        elif key == "branch":
            trees[-1].branch = value.removeprefix("refs/heads/")
        elif key == "locked":
            trees[-1].locked = True
    return trees


def main_checkout(root: Path) -> Path:
    return list_trees(root)[0].path


def _registry(root: Path) -> Path:
    return common_dir(root) / "bora" / "worktrees.json"


def load_records(root: Path) -> list[Record]:
    path = _registry(root)
    if not path.is_file():
        return []
    try:
        return [Record(**item) for item in json.loads(path.read_text(encoding="utf-8"))]
    except (ValueError, TypeError) as exc:
        raise WorktreeError(f"{path} is unreadable: {exc}") from exc


def _save_records(root: Path, records: list[Record]) -> None:
    path = _registry(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([asdict(r) for r in records], indent=2) + "\n", encoding="utf-8")


def _record(root: Path, record: Record) -> None:
    others = [r for r in load_records(root) if r.path != record.path]
    _save_records(root, [*others, record])


# ---- Orca ------------------------------------------------------------------


def _orca_command() -> Optional[str]:
    command = os.environ.get("ORCA_CLI_COMMAND")
    if command:
        return command
    # On Linux, a bare `orca` outside Orca's terminals is the screen reader.
    if sys.platform.startswith("linux") and not os.environ.get("ORCA_TERMINAL_HANDLE"):
        return None
    return shutil.which("orca")


def _orca(root: Path, *args: str) -> dict:
    command = _orca_command()
    if command is None:
        raise WorktreeError("the Orca command was not found")
    try:
        result = subprocess.run(
            [command, *args, "--json"], cwd=root, capture_output=True, text=True, timeout=300
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorktreeError(f"Orca did not respond: {exc}") from exc
    if result.returncode != 0:
        raise WorktreeError(f"Orca failed: {(result.stderr or result.stdout).strip()}")
    try:
        return json.loads(result.stdout)
    except ValueError as exc:
        raise WorktreeError("Orca returned an unexpected reply") from exc


def orca_manages(main: Path) -> bool:
    """True when Orca is running here and knows this repository."""
    if _orca_command() is None:
        return False
    try:
        return bool(_orca(main, "repo", "show", "--repo", f"path:{main}").get("ok"))
    except WorktreeError:
        return False


# ---- project docs ----------------------------------------------------------


def _docs_ignored(main: Path, project_path: str) -> bool:
    briefing = project_dir(main, project_path) / "Status.md"
    return git_ok(main, "check-ignore", "-q", briefing.relative_to(main).as_posix())


def _exclude(root: Path, pattern: str) -> None:
    """Ignore a path in this clone only."""
    path = common_dir(root) / "info" / "exclude"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if pattern not in text.splitlines():
        path.write_text(text.rstrip("\n") + f"\n{pattern}\n" if text else f"{pattern}\n", encoding="utf-8")


def link_docs(main: Path, path: Path) -> None:
    """Share the one copy of gitignored project docs with a worktree."""
    link = path / DOCS
    if link.is_symlink():
        return
    if link.exists():
        raise WorktreeError(f"{link} already exists, so the project docs cannot be linked")
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(main / DOCS, target_is_directory=True)
    except OSError as exc:
        raise WorktreeError(f"the project docs could not be linked: {exc}") from exc
    if not git_ok(path, "check-ignore", "-q", DOCS.as_posix()):
        _exclude(main, f"/{DOCS.as_posix()}")


def _missing_docs(root: Path, project_path: str, docs: str) -> bool:
    """True when project docs are uncommitted, so a new worktree would lack them.

    Bora itself edits a committed briefing, so that change alone is allowed.
    """
    briefing = project_file(root, project_path).relative_to(root).as_posix()
    entries = [e for e in run_git(root, "status", "--porcelain", "-z", "--", docs).split("\0") if e]
    return any(e[3:] != briefing or e[:2] == "??" for e in entries)


# ---- create ----------------------------------------------------------------


@dataclass
class CreateResult:
    record: Record
    reused: bool = False
    warning: str = ""


def _target_branch(root: Path, main: Path, project_path: str, start_from: str) -> str:
    target = start_from or briefing_frontmatter(root, project_path).get("origin_branch") or current_branch(main)
    if not target:
        raise WorktreeError("the main checkout is not on a branch. Pass --from <branch>.")
    if not branch_exists(main, str(target)):
        raise WorktreeError(f"{target} is not a local branch")
    return str(target)


def _merge_base(root: Path, a: str, b: str) -> str:
    return run_git(root, "merge-base", a, b).strip()


def create(
    root: Path,
    project_path: str,
    *,
    ticket_id: str = "",
    start_from: str = "",
    tool: str = "auto",
) -> CreateResult:
    main = main_checkout(root)
    feature = infer_branch(root, project_path).name
    branch, folder = names(root, project_path, ticket_id)
    trees = list_trees(root)
    existing = next((t for t in trees if t.branch == branch), None)
    if existing is not None:
        if existing.path == main:
            raise WorktreeError(
                f"{branch} is checked out in the main checkout. Switch that folder to "
                "another branch first, or keep working there."
            )
        known = next((r for r in load_records(root) if Path(r.path) == existing.path), None)
        return CreateResult(
            known or Record(project_path, branch, str(existing.path), "", "", "git", ticket_id), reused=True
        )

    if ticket_id:
        if not branch_exists(main, feature):
            raise WorktreeError(f"create the feature worktree first: {feature} does not exist")
        target = feature
    else:
        target = _target_branch(root, main, project_path, start_from)

    ignored = _docs_ignored(main, project_path)
    docs = project_dir(root, project_path).relative_to(root).as_posix()
    if not ignored and _missing_docs(root, project_path, docs):
        raise WorktreeError(
            f"{docs} has uncommitted changes, which the new worktree would not contain. "
            "Commit the project docs first."
        )
    warning = ""
    if run_git(root, "status", "--porcelain").strip():
        warning = "uncommitted changes in this folder will not carry over to the worktree"

    use_orca = tool == "orca" or (tool == "auto" and orca_manages(main))
    if branch_exists(main, branch):
        # Orca can only make new branches, so an existing one uses plain git.
        path = _plain_path(main, folder)
        run_git(main, "worktree", "add", "--quiet", str(path), branch)
        start, used = _merge_base(main, branch, target), "git"
    elif use_orca:
        parent = next((t.path for t in trees[1:] if ticket_id and t.branch == feature), None)
        lineage = ["--parent-worktree", f"path:{parent}"] if parent else ["--no-parent"]
        reply = _orca(
            main, "worktree", "create", "--repo", f"path:{main}", "--name", folder,
            "--branch", branch, "--base-branch", target, *lineage,
        )
        try:
            path = Path(reply["result"]["worktree"]["path"])
        except (KeyError, TypeError) as exc:
            raise WorktreeError("Orca did not report where it created the worktree") from exc
        actual = current_branch(path)
        if actual != branch:
            raise WorktreeError(
                f"Orca created {actual} instead of {branch}, at {path}. "
                "Nothing was removed; ask the user how to continue."
            )
        start, used = run_git(path, "rev-parse", "HEAD").strip(), "orca"
    else:
        path = _plain_path(main, folder)
        run_git(main, "worktree", "add", "--quiet", "-b", branch, str(path), target)
        start, used = run_git(path, "rev-parse", "HEAD").strip(), "git"

    record = Record(project_path, branch, str(path), target, start, used, ticket_id)
    _record(root, record)
    _finish_setup(main, path, record, ignored)
    return CreateResult(record, warning=warning)


def _plain_path(main: Path, folder: str) -> Path:
    path = main / ".worktrees" / folder
    if path.exists():
        raise WorktreeError(f"{path} already exists but is not this branch's worktree")
    if not git_ok(main, "check-ignore", "-q", ".worktrees/x"):
        _exclude(main, "/.worktrees/")
    return path


def _finish_setup(main: Path, path: Path, record: Record, ignored: bool) -> None:
    if ignored:
        link_docs(main, path)
    if not record.ticket:
        set_briefing_fields(path, record.project, {
            "origin_branch": record.target, "feature_branch": record.branch, "worktree": True,
        })


# ---- adopt -----------------------------------------------------------------


def adopt(
    root: Path,
    project_path: str,
    *,
    ticket_id: str = "",
    start_from: str = "",
    apply: bool = False,
) -> tuple[str, str]:
    """Rename the current worktree's branch. Returns (old, new)."""
    main = main_checkout(root)
    if root.resolve() == main.resolve():
        raise WorktreeError("this is the main checkout, not a worktree")
    old = current_branch(root)
    if not old:
        raise WorktreeError("this worktree is not on a branch")
    new, _ = names(root, project_path, ticket_id)
    if old != new:
        remotes = run_git(root, "for-each-ref", "--format=%(refname:lstrip=3)", "refs/remotes").split()
        if old in remotes:
            raise WorktreeError(f"{old} has been pushed, so renaming it would affect others")
        if branch_exists(root, new):
            raise WorktreeError(f"{new} already exists")
    if ticket_id:
        target = infer_branch(root, project_path).name
        if not branch_exists(root, target):
            raise WorktreeError(f"create the feature worktree first: {target} does not exist")
    else:
        target = _target_branch(root, main, project_path, start_from)
    if target == old:
        raise WorktreeError("pass --from <branch> to say which branch this work merges into")
    if apply:
        if old != new:
            run_git(root, "branch", "-m", old, new)
        record = Record(project_path, new, str(root.resolve()), target, _merge_base(root, new, target), "git", ticket_id)
        if orca_manages(main):
            record.tool = "orca"
        _record(root, record)
        _finish_setup(main, root, record, _docs_ignored(main, project_path))
    return old, new


# ---- clean -----------------------------------------------------------------


def _blocker(root: Path, record: Record, trees: list[Tree], here: Path) -> str:
    """Why a worktree must stay, or an empty string if it is safe to remove."""
    path = Path(record.path)
    tree = next((t for t in trees if t.path.resolve() == path.resolve()), None)
    if tree is None:
        return "git no longer lists it"
    if tree.locked:
        return "it is locked"
    if here == path.resolve() or path.resolve() in here.parents:
        return "it is the current folder"
    if tree.branch != record.branch:
        return "it is on a different branch than Bora recorded"
    if run_git(path, "status", "--porcelain").strip():
        return "it has uncommitted changes"
    if run_git(path, "rev-parse", "HEAD").strip() == record.start:
        return "it has no commits yet"
    if not git_ok(root, "merge-base", "--is-ancestor", record.branch, record.target):
        return f"it is not merged into {record.target}"
    return ""


def review(root: Path, project_path: str) -> list[tuple[Record, str]]:
    """Each recorded worktree still on disk, with its blocker if any."""
    trees = list_trees(root)
    here = Path.cwd().resolve()
    return [
        (r, _blocker(root, r, trees, here))
        for r in load_records(root)
        if r.project == project_path and Path(r.path).exists()
    ]


def remove(root: Path, record: Record) -> str:
    """Remove a worktree that `review` found safe. Returns a note, if any."""
    main = main_checkout(root)
    path = Path(record.path)
    link = path / DOCS
    linked = link.is_symlink()
    if linked:
        link.unlink()  # removes only the link, so the real docs cannot be touched
    try:
        if record.tool == "orca" and orca_manages(main):
            _orca(main, "worktree", "rm", "--worktree", f"path:{path}")
        else:
            run_git(main, "worktree", "remove", str(path))
    except (GitError, WorktreeError):
        if linked and path.exists():
            link_docs(main, path)
        raise
    _save_records(root, [r for r in load_records(root) if r.path != record.path])
    if not branch_exists(main, record.branch):
        return ""
    # `branch -d` checks against HEAD, so run it where the target is checked out.
    base = next((t.path for t in list_trees(main) if t.branch == record.target), main)
    try:
        run_git(base, "branch", "-d", record.branch)
    except GitError:
        return f"git kept the branch {record.branch}"
    return ""


__all__ = [
    "BranchError", "CreateResult", "Record", "WorktreeError", "adopt", "create",
    "link_docs", "names", "remove", "review", "ticket_suffix", "worktree_folder",
]
