"""0.9.0: worktree names, creation, adoption, and safe cleanup."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from bora.routing import briefing_frontmatter
from bora.worktree import ticket_suffix, worktree_folder
from tests.gitrepo import PROJECT, bora, git, repo, ticket_file  # noqa: F401

FEATURE = "Istanbul/MetadataOptimization"
FOLDER = "Istanbul-MetadataOptimization"


def tree(root, name=FOLDER) -> Path:
    return root / ".worktrees" / name


def create(*args):
    result = bora("worktree", "create", PROJECT, "--tool", "git", *args)
    assert result.exit_code == 0, result.output
    return result


def work(path: Path, name="work.py"):
    (path / name).write_text("x = 1\n")
    git(path, "add", name)
    git(path, "commit", "-q", "-m", name)


@pytest.fixture
def ignored(repo):
    """The same repository with project docs gitignored, as in Bora itself."""
    (repo / ".gitignore").write_text("docs/*\n")
    git(repo, "rm", "-rq", "--cached", "docs")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "ignore docs")
    return repo


def test_names():
    assert worktree_folder("2026-Istanbul/Meta") == "2026-Istanbul-Meta"
    assert ticket_suffix("20261221-03-report-build") == "--20261221-03"


def test_create_feature(repo):
    create()
    path = tree(repo)
    assert git(path, "branch", "--show-current") == FEATURE
    fm = briefing_frontmatter(path, PROJECT)
    assert (fm["origin_branch"], fm["feature_branch"], fm["worktree"]) == ("main", FEATURE, True)
    assert git(repo, "status", "--porcelain") == ""  # main checkout stays clean


def test_create_again_reuses(repo):
    create()
    assert "already" in create().output
    assert len(git(repo, "worktree", "list").splitlines()) == 2


def test_create_ticket_worktree(repo):
    create()
    ticket = ticket_file(repo).stem
    create("--ticket", "01")
    suffix = ticket_suffix(ticket)
    path = tree(repo, FOLDER + suffix)
    assert git(path, "branch", "--show-current") == FEATURE + suffix


def test_ticket_needs_feature_branch(repo):
    result = bora("worktree", "create", PROJECT, "--ticket", "01", "--tool", "git")
    assert result.exit_code == 1 and "feature" in result.output


def test_create_from_inside_a_worktree_uses_main_checkout(repo, monkeypatch):
    create()
    monkeypatch.chdir(tree(repo))
    create("--ticket", "01")
    assert not (tree(repo) / ".worktrees").exists()


def test_uncommitted_project_docs_stop(repo):
    (repo / "docs/ai" / PROJECT / "note.md").write_text("x")
    result = bora("worktree", "create", PROJECT, "--tool", "git")
    assert result.exit_code == 1 and "docs" in result.output


def test_uncommitted_new_project_stops(repo):
    assert bora("init", "Istanbul/Brand New", "--no-routing").exit_code == 0
    result = bora("worktree", "create", "Istanbul/Brand New", "--tool", "git")
    assert result.exit_code == 1 and "docs" in result.output


def test_other_uncommitted_changes_warn(repo):
    (repo / "x.txt").write_text("x")
    assert "will not carry over" in create().output


def test_branch_in_main_checkout_stops(repo):
    bora("branch", PROJECT, "--create")
    git(repo, "commit", "-qam", "docs")
    result = bora("worktree", "create", PROJECT, "--tool", "git")
    assert result.exit_code == 1 and "main checkout" in result.output


def test_ignored_docs_are_linked(ignored):
    create()
    link = tree(ignored) / "docs/ai"
    assert link.is_symlink() and link.resolve() == (ignored / "docs/ai").resolve()
    assert git(tree(ignored), "status", "--porcelain") == ""


def test_clean_never_deletes_linked_docs(ignored):
    create()
    work(tree(ignored))
    git(ignored, "merge", "-q", FEATURE)
    result = bora("worktree", "clean", PROJECT, "--yes")
    assert result.exit_code == 0, result.output
    assert not tree(ignored).exists()
    assert ticket_file(ignored).exists()


def test_clean_previews_then_removes_merged(repo):
    create()
    path = tree(repo)
    git(path, "commit", "-qam", "docs")
    work(path)
    git(repo, "merge", "-q", "--no-ff", "--no-edit", FEATURE)
    assert "Would remove" in bora("worktree", "clean", PROJECT).output and path.exists()
    assert bora("worktree", "clean", PROJECT, "--yes").exit_code == 0
    assert not path.exists()
    assert git(repo, "branch", "--list", FEATURE) == ""


def keep(repo, reason):
    result = bora("worktree", "clean", PROJECT, "--yes")
    assert reason in result.output, result.output
    assert tree(repo).exists()
    assert git(repo, "branch", "--list", FEATURE) != ""


def test_clean_keeps_unstarted(ignored):
    create()
    keep(ignored, "no commits yet")


def test_clean_keeps_unmerged(ignored):
    create()
    work(tree(ignored))
    keep(ignored, "not merged")


def test_clean_keeps_dirty(ignored):
    create()
    work(tree(ignored))
    git(ignored, "merge", "-q", FEATURE)
    (tree(ignored) / "new.txt").write_text("x")
    keep(ignored, "uncommitted")


def test_clean_keeps_locked(ignored):
    create()
    work(tree(ignored))
    git(ignored, "merge", "-q", FEATURE)
    git(ignored, "worktree", "lock", str(tree(ignored)))
    keep(ignored, "locked")


def test_clean_keeps_current_folder(ignored, monkeypatch):
    create()
    work(tree(ignored))
    git(ignored, "merge", "-q", FEATURE)
    monkeypatch.chdir(tree(ignored))
    keep(ignored, "current folder")


def test_clean_keeps_switched_branch(ignored):
    create()
    work(tree(ignored))
    git(ignored, "merge", "-q", FEATURE)
    git(tree(ignored), "switch", "-q", "-c", "other")
    keep(ignored, "different branch")


def test_clean_ignores_unrecorded(repo, tmp_path):
    git(repo, "worktree", "add", "-q", "-b", "mine", str(tmp_path / "mine"))
    result = bora("worktree", "clean", PROJECT, "--yes")
    assert (tmp_path / "mine").exists() and "mine" not in result.output


def test_clean_ticket_merged_into_feature(ignored):
    create()
    create("--ticket", "01")
    suffix = ticket_suffix(ticket_file(ignored).stem)
    path = tree(ignored, FOLDER + suffix)
    work(path)
    git(tree(ignored), "merge", "-q", FEATURE + suffix)
    result = bora("worktree", "clean", PROJECT, "--yes")
    assert not path.exists(), result.output
    assert git(ignored, "branch", "--list", FEATURE + suffix) == ""
    assert tree(ignored).exists()


def test_adopt(repo, tmp_path, monkeypatch):
    path = tmp_path / "narwhal"
    git(repo, "worktree", "add", "-q", "-b", "narwhal", str(path))
    monkeypatch.chdir(path)
    result = bora("worktree", "adopt", PROJECT, "--from", "main")
    assert "Would rename" in result.output and git(path, "branch", "--show-current") == "narwhal"
    result = bora("worktree", "adopt", PROJECT, "--from", "main", "--yes")
    assert result.exit_code == 0, result.output
    assert git(path, "branch", "--show-current") == FEATURE
    assert briefing_frontmatter(path, PROJECT)["origin_branch"] == "main"


def test_adopt_refuses_pushed_branch(repo, tmp_path, monkeypatch):
    path = tmp_path / "narwhal"
    git(repo, "worktree", "add", "-q", "-b", "narwhal", str(path))
    git(repo, "remote", "add", "origin", "https://example.invalid/x.git")
    git(repo, "update-ref", "refs/remotes/origin/narwhal", "HEAD")
    monkeypatch.chdir(path)
    result = bora("worktree", "adopt", PROJECT, "--from", "main", "--yes")
    assert result.exit_code == 1 and "pushed" in result.output


def test_adopt_refuses_main_checkout(repo):
    result = bora("worktree", "adopt", PROJECT, "--from", "main", "--yes")
    assert result.exit_code == 1 and "main checkout" in result.output


FAKE_ORCA = """#!{python}
import json, os, subprocess, sys
args = sys.argv[1:]
with open({log!r}, "a") as f: f.write(json.dumps(args) + "\\n")
opt = lambda n: args[args.index(n) + 1]
if args[:2] == ["repo", "show"]: print(json.dumps({{"ok": True}}))
elif args[:2] == ["worktree", "create"]:
    path = os.path.join({home!r}, opt("--name"))
    branch = opt("--branch") + {suffix!r}
    subprocess.run(["git", "worktree", "add", "-q", "-b", branch, path, opt("--base-branch")], cwd={repo!r}, check=True)
    print(json.dumps({{"ok": True, "result": {{"worktree": {{"path": path, "branch": "refs/heads/" + branch}}}}}}))
elif args[:2] == ["worktree", "rm"]:
    path = opt("--worktree")[5:]
    subprocess.run(["git", "worktree", "remove", path], cwd={repo!r}, check=True)
    print(json.dumps({{"ok": True}}))
"""


@pytest.fixture
def orca(ignored, tmp_path, monkeypatch):
    def make(suffix=""):
        home, log, exe = tmp_path / "orca", tmp_path / "log", tmp_path / "fake-orca"
        home.mkdir()
        exe.write_text(FAKE_ORCA.format(python=sys.executable, log=str(log), home=str(home), repo=str(ignored), suffix=suffix))
        exe.chmod(0o755)
        monkeypatch.setenv("ORCA_CLI_COMMAND", str(exe))
        return home, lambda: [json.loads(line) for line in log.read_text().splitlines()]
    return make


def test_orca_create_and_clean(ignored, orca):
    home, calls = orca()
    result = bora("worktree", "create", PROJECT)
    assert result.exit_code == 0, result.output
    call = next(c for c in calls() if c[:2] == ["worktree", "create"])
    for flag, value in {"--name": FOLDER, "--branch": FEATURE, "--base-branch": "main"}.items():
        assert call[call.index(flag) + 1] == value
    assert "--no-parent" in call
    assert (home / FOLDER / "docs/ai").is_symlink()
    result = bora("worktree", "create", PROJECT, "--ticket", "01")
    assert result.exit_code == 0, result.output
    call = [c for c in calls() if c[:2] == ["worktree", "create"]][-1]
    assert call[call.index("--parent-worktree") + 1] == f"path:{home / FOLDER}"
    work(home / FOLDER)
    git(ignored, "merge", "-q", FEATURE)
    bora("worktree", "clean", PROJECT, "--yes")
    assert not (home / FOLDER).exists()
    assert any(c[:2] == ["worktree", "rm"] and "--force" not in c for c in calls())
    assert ticket_file(ignored).exists()


def test_orca_changed_branch_name_detected(ignored, orca):
    orca(suffix="-2")
    result = bora("worktree", "create", PROJECT)
    assert result.exit_code == 1 and f"{FEATURE}-2" in result.output


def test_name_command(repo):
    result = bora("worktree", "name", PROJECT, "--ticket", "01")
    suffix = ticket_suffix(ticket_file(repo).stem)
    assert FEATURE + suffix in result.output and FOLDER + suffix in result.output


def test_list(repo):
    create()
    assert FEATURE in bora("worktree", "list", PROJECT).output


def test_bug_in_linked_worktree_leaves_it_clean(ignored, monkeypatch):
    create()
    monkeypatch.chdir(tree(ignored))
    assert bora("bug", "add", PROJECT, "Dates shift", "--details", "d").exit_code == 0
    assert (ignored / "docs/ai/Istanbul/Backlog_Bugs.md").exists()
    assert git(tree(ignored), "status", "--porcelain") == ""
