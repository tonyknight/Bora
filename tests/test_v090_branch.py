"""0.9.0: ReleaseTrain/Feature branch names."""

from __future__ import annotations

import pytest

from bora.branch import BranchError, infer_branch, set_briefing_fields, train_and_feature
from bora.routing import briefing_frontmatter
from tests.gitrepo import PROJECT, bora, git, repo  # noqa: F401


def branch_at(root, name, day):
    """Create a branch whose latest commit has a known date."""
    tree = git(root, "rev-parse", "HEAD^{tree}")
    import os, subprocess
    stamp = f"2026-{day}T12:00:00+0000"
    env = {**os.environ, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
    sha = subprocess.run(["git", "commit-tree", tree, "-m", name], cwd=root, env=env,
                         capture_output=True, text=True, check=True).stdout.strip()
    git(root, "update-ref", name if name.startswith("refs/") else f"refs/heads/{name}", sha)


@pytest.mark.parametrize("path,expected", [
    ("Istanbul/MetadataOptimization", ("Istanbul", "MetadataOptimization")),
    ("QromaCore/Hamburg/Gallery Refactor", ("Hamburg", "GalleryRefactor")),
    ("Istanbul/Phase 1.5 - Mbox", ("Istanbul", "Phase1.5-Mbox")),
    ("Istanbul/~Backlog/RealmRemoval", ("Istanbul", "RealmRemoval")),
    ("Bora/v0.9.0/What? Why: *this*", ("v0.9.0", "WhatWhythis")),
])
def test_train_and_feature(path, expected):
    assert train_and_feature(path) == expected


def test_no_existing_train(repo):
    assert infer_branch(repo, PROJECT).name == "Istanbul/MetadataOptimization"


def test_year_prefix(repo):
    branch_at(repo, "2026-Istanbul/Other", "12-01")
    assert infer_branch(repo, PROJECT).name == "2026-Istanbul/MetadataOptimization"


def test_remote_only_train(repo):
    git(repo, "remote", "add", "origin", "https://example.invalid/x.git")
    branch_at(repo, "refs/remotes/origin/2026-Istanbul/Other", "12-01")
    assert infer_branch(repo, PROJECT).name == "2026-Istanbul/MetadataOptimization"


@pytest.mark.parametrize("year_day,plain_day,expected", [
    ("12-15", "10-30", "2026-Istanbul"), ("10-30", "12-15", "Istanbul"),
])
def test_most_recent_style_wins(repo, year_day, plain_day, expected):
    branch_at(repo, "2026-Istanbul/A", year_day)
    branch_at(repo, "Istanbul/B", plain_day)
    assert infer_branch(repo, PROJECT).name == f"{expected}/MetadataOptimization"


def test_tie_asks(repo):
    branch_at(repo, "2026-Istanbul/A", "12-15")
    branch_at(repo, "2025-Istanbul/B", "12-15")
    with pytest.raises(BranchError, match="2025-Istanbul.*2026-Istanbul"):
        infer_branch(repo, PROJECT)


def test_similar_train_names_ignored(repo):
    branch_at(repo, "2026-IstanbulNorth/A", "12-15")
    assert infer_branch(repo, PROJECT).name == "Istanbul/MetadataOptimization"


def test_bare_train_branch_stops(repo):
    git(repo, "branch", "2026-Istanbul")
    with pytest.raises(BranchError, match="2026-Istanbul"):
        infer_branch(repo, PROJECT)


def test_nested_branch_stops(repo):
    git(repo, "branch", "Istanbul/MetadataOptimization/old")
    with pytest.raises(BranchError, match="old"):
        infer_branch(repo, PROJECT)


def test_existing_feature_branch_reused_over_newer_style(repo):
    branch_at(repo, "Istanbul/MetadataOptimization", "10-01")
    branch_at(repo, "2026-Istanbul/A", "12-15")
    plan = infer_branch(repo, PROJECT)
    assert plan.name == "Istanbul/MetadataOptimization" and plan.exists


def test_legacy_branch_reused(repo):
    git(repo, "branch", "bora/istanbul-metadataoptimization")
    assert infer_branch(repo, PROJECT).name == "bora/istanbul-metadataoptimization"


def test_recorded_branch_wins(repo):
    set_briefing_fields(repo, PROJECT, {"feature_branch": "custom/name"})
    assert infer_branch(repo, PROJECT).name == "custom/name"


def test_briefing_fields_keep_the_rest(repo):
    path = next((repo / "docs/ai" / PROJECT).glob("*Optimization.md"))
    before = path.read_text()
    set_briefing_fields(repo, PROJECT, {"origin_branch": "main", "worktree": False})
    set_briefing_fields(repo, PROJECT, {"origin_branch": "develop"})
    after = path.read_text()
    assert briefing_frontmatter(repo, PROJECT)["origin_branch"] == "develop"
    assert after.replace("origin_branch: develop\nworktree: false\n", "") == before


def test_command_shows_without_changing(repo):
    result = bora("branch", PROJECT)
    assert result.exit_code == 0 and "Istanbul/MetadataOptimization" in result.output
    assert git(repo, "branch", "--show-current") == "main"


def test_create(repo):
    result = bora("branch", PROJECT, "--create")
    assert result.exit_code == 0, result.output
    assert git(repo, "branch", "--show-current") == "Istanbul/MetadataOptimization"
    fm = briefing_frontmatter(repo, PROJECT)
    assert (fm["origin_branch"], fm["feature_branch"], fm["worktree"]) == ("main", "Istanbul/MetadataOptimization", False)


def test_use_named_branch(repo):
    git(repo, "branch", "my-work")
    assert bora("branch", PROJECT, "--use", "my-work").exit_code == 0
    assert git(repo, "branch", "--show-current") == "my-work"
    assert briefing_frontmatter(repo, PROJECT)["feature_branch"] == "my-work"


def test_use_current_branch_keeps_origin_unset(repo):
    git(repo, "switch", "-q", "-c", "my-work")
    assert bora("branch", PROJECT, "--use", "my-work").exit_code == 0
    assert "origin_branch" not in briefing_frontmatter(repo, PROJECT)


def test_dirty_tree_refused(repo):
    (repo / "x.txt").write_text("x")
    result = bora("branch", PROJECT, "--create")
    assert result.exit_code == 1 and "uncommitted" in result.output
    assert git(repo, "branch", "--show-current") == "main"
